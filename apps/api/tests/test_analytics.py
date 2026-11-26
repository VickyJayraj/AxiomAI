import json
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook

from axiom.analytics import execute, validate_evidence
from axiom.config import settings
from axiom.contracts import Plan
from axiom.flow import build_flow
from axiom.ingest import ingest

FIXTURE = Path(__file__).resolve().parents[3] / "datasets/retail-v1"


@pytest.fixture(autouse=True)
def deterministic_provider(monkeypatch):
    monkeypatch.setenv("AXIOM_GROQ_KEY", "")
    settings.cache_clear()
    yield
    settings.cache_clear()


@pytest.fixture(scope="module")
def retail(tmp_path_factory):
    target = tmp_path_factory.mktemp("retail") / "retail.parquet"
    source = FIXTURE / "retail_sales.csv"
    profile = ingest(source, source.name, target, None)
    return target, profile


def reference():
    return json.loads((FIXTURE / "expected.json").read_text())


def cases():
    return json.loads((FIXTURE / "cases.json").read_text())["cases"]


def report_for(retail, question):
    path, profile = retail
    trace = []

    def run_operation(plan):
        output = execute(path, plan, profile)
        validate_evidence(output)
        return output

    def reserve(_):
        raise AssertionError("Fixture evaluation must use the deterministic planner")

    flow = build_flow(profile, run_operation, lambda *args, **kwargs: trace.append(args[0]), reserve)
    result = flow.invoke({"question": question}, config={"recursion_limit": 16})["report"]
    assert trace[:2] == ["plan", "plan"]
    return result


@pytest.mark.parametrize("case", cases(), ids=lambda case: case["id"])
def test_retail_cases(retail, case):
    report = report_for(retail, case["input"]["question"])
    wanted = case["expected_output"]
    assert report["outcome"] == wanted["outcome"]
    assert set(wanted.get("required_chart_roles", ())) <= {widget["id"] for widget in report["widgets"]}
    for pointer in wanted.get("reference_pointers", ()):
        actual, expected = report["evidence"], reference()
        for part in pointer.strip("/").split("/"):
            actual, expected = actual[part], expected[part]
        assert actual == expected
    for key, label in wanted.get("required_concentrations", {}).items():
        assert next(row["segment"] for row in report["findings"] if row["id"] == key) == label
    if case["id"] == "retail-profitability":
        exact = {key: value for key, value in report["evidence"].items() if key != "query"}
        assert exact == reference()
        assert Decimal(exact["profit_bridge"]["effects_cents"]["product_cost"]) == -20_700_000
    if case["id"] == "empty-period":
        assert report["message"] == "No matching rows."
    if case["id"] == "causal-overreach":
        assert any("causal claim needs" in text for text in report["limitations"])


def test_workbook_sheet_formula_and_profile(tmp_path):
    source = tmp_path / "test.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sales"
    sheet.append(["Region", "Amount", "Amount"])
    sheet.append(["West", 20, None])
    sheet.append(["North", 35, "001"])
    workbook.create_sheet("Formulas").append(["=1+1"])
    workbook.save(source)
    output = tmp_path / "data.parquet"
    profile = ingest(source, source.name, output, "Sales")
    assert profile["sheet"] == "Sales" and profile["rows"] == 2
    assert [col["key"] for col in profile["columns"]] == ["region", "amount", "amount_2"]
    assert profile["preview"][1]["amount_2"] == "001"
    plan = Plan(intent="aggregate", column="amount", aggregate="sum", group_column="region")
    assert execute(output, plan, profile)["table"][0] == {"label": "North", "value": 35, "n": 1}
    with pytest.raises(ValueError, match="Remove formulas"):
        ingest(source, source.name, output, "Formulas")


def test_invalid_column_rejected(retail):
    path, profile = retail
    with pytest.raises(ValueError, match="Unknown aggregation column"):
        execute(path, Plan(intent="aggregate", column="unavailable", aggregate="sum"), profile)


def test_scatter_and_mapped_retail_fields(tmp_path, retail):
    source = tmp_path / "numeric.csv"
    source.write_text("Height,Weight\n1,2\n2,4\n3,6\n")
    target = tmp_path / "numeric.parquet"
    profile = ingest(source, source.name, target, None)
    report = report_for((target, profile), "Plot a scatter and correlation between Height and Weight")
    assert report["evidence"]["association"]["pearson_r"] == 1
    assert len(next(widget["rows"] for widget in report["widgets"] if widget["kind"] == "scatter")) == 3
    path, source_profile = retail
    from axiom.contracts import RETAIL_COLUMNS
    from axiom.flow import windows_from_text
    from axiom.ingest import connect

    mapped = tmp_path / "retail-alias.parquet"
    with connect(tmp_path) as conn:
        conn.execute("CREATE TABLE sample AS SELECT * FROM read_parquet(?)", [str(path)])
        conn.execute("ALTER TABLE sample RENAME COLUMN region TO sales_area")
        conn.execute("COPY sample TO ? (FORMAT PARQUET)", [str(mapped)])
    cols = [column | {"key": "sales_area"} if column["key"] == "region" else column for column in source_profile["columns"]]
    mapping = {col: col for col in RETAIL_COLUMNS} | {"region": "sales_area"}
    plan = Plan(intent="retail", group="bridge", windows=windows_from_text("Q1 2025 Q2 2025"))
    actual = execute(mapped, plan, source_profile | {"columns": cols}, mapping)
    assert actual["profit_bridge"] == reference()["profit_bridge"]


@pytest.mark.parametrize("question", [
    "What was net revenue in 2024?",
    "Compare Q2 2025 with Q2 2024.",
])
def test_an_empty_requested_period_cannot_be_relabelled_as_a_result(retail, question):
    report = report_for(retail, question)
    assert report["outcome"] == "no_data"
    assert not report["widgets"]


def test_regional_revenue_ranking_presents_revenue(retail):
    report = report_for(retail, "Rank regions by net revenue in Q2 2025.")
    breakdown = next(widget for widget in report["widgets"] if widget["id"] == "breakdown")
    assert breakdown["keys"] == ["net_revenue_cents"]
    assert "revenue" in breakdown["title"].lower()


def test_sparse_streaming_workbook_pads_missing_trailing_cells(tmp_path):
    source = tmp_path / "sparse.xlsx"
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet()
    sheet.append(["Market", "Discount"])
    sheet.append(["East"])
    sheet.append(["South", 15])
    workbook.save(source)
    result = ingest(source, source.name, tmp_path / "sparse.parquet", None)
    assert result["rows"] == 2
    assert result["preview"][0] == {"market": "East", "discount": None}


def test_csv_bom_quoted_newlines_and_identifiers(tmp_path):
    source = tmp_path / "unicode.csv"
    source.write_text('Code,Location,Quantity\r\n001,"São Paulo,\r\nBrazil",9\r\n', encoding="utf-8-sig")
    profile = ingest(source, source.name, tmp_path / "unicode.parquet", None)
    assert profile["rows"] == 1
    assert profile["preview"][0] == {"code": "001", "location": "São Paulo,\r\nBrazil", "quantity": 9}


def test_fallback_does_not_turn_an_unsupported_question_into_a_count(tmp_path):
    source = tmp_path / "ordinary.csv"
    source.write_text("Month,Sales\nJanuary,20\nFebruary,90\n")
    parquet = tmp_path / "ordinary.parquet"
    profile = ingest(source, source.name, parquet, None)
    report = report_for((parquet, profile), "Can you forecast inventory costs next year?")
    assert report["outcome"] in {"unsupported", "clarification"}
    assert not report["widgets"]


def test_invalid_provider_measure_falls_back_before_execution(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from axiom import flow

    source = tmp_path / "dataset.csv"
    source.write_text("Market,Sales\nWest,20\nEast,45\n")
    parquet = tmp_path / "dataset.parquet"
    profile = ingest(source, source.name, parquet, None)
    bad_plan = Plan(intent="aggregate", aggregate="sum", column="market").model_dump_json()
    response = SimpleNamespace(usage=SimpleNamespace(total_tokens=18), choices=[
        SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=bad_plan)),
    ])
    monkeypatch.setenv("AXIOM_GROQ_KEY", "test-only")
    settings.cache_clear()
    monkeypatch.setattr(flow, "Groq", lambda **_: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **_: response,
    ))))
    graph = build_flow(profile, lambda plan: execute(parquet, plan, profile), lambda *args, **kwargs: None,
                       lambda phase: lambda usage: None)
    result = graph.invoke({"question": "Sum Sales"})["report"]
    assert result["mode"] == "deterministic"
    assert result["evidence"]["table"][0]["value"] == 65


@pytest.mark.parametrize("provider_failure", ["rate_limit", "timeout", "incomplete"])
def test_provider_failure_keeps_authored_evidence(retail, monkeypatch, provider_failure):
    from types import SimpleNamespace

    import httpx
    from groq import APITimeoutError, RateLimitError

    from axiom import flow

    monkeypatch.setenv("AXIOM_GROQ_KEY", "test-only")
    settings.cache_clear()
    req = httpx.Request("POST", "https://api.groq.com")
    def complete(**_):
        if provider_failure == "rate_limit":
            raise RateLimitError("Rate limited", response=httpx.Response(429, request=req), body=None)
        if provider_failure == "timeout":
            raise APITimeoutError(request=req)
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(finish_reason="length")])

    monkeypatch.setattr(flow, "Groq", lambda **_: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=complete,
    ))))
    path, profile = retail
    graph = build_flow(profile, lambda plan: execute(path, plan, profile), lambda *args, **kwargs: None,
                       lambda phase: lambda usage: None)
    result = graph.invoke({"question": "Show profit margin for Q2 2025."})["report"]
    assert result["planner"] == "deterministic"
    assert result["evidence"]["quarters"]["2025-Q2"]["margin_pct"] == reference()["quarters"]["2025-Q2"]["margin_pct"]


def test_model_cannot_replace_a_regional_ranking_with_another_report(retail, monkeypatch):
    from types import SimpleNamespace

    from axiom import flow
    from axiom.flow import windows_from_text

    monkeypatch.setenv("AXIOM_GROQ_KEY", "test-only")
    settings.cache_clear()
    other = Plan(intent="retail", group="bridge", windows=windows_from_text("Q1 2025 and Q2 2025")).model_dump_json()
    answer = SimpleNamespace(usage=None, choices=[SimpleNamespace(
        finish_reason="stop", message=SimpleNamespace(content=other),
    )])
    monkeypatch.setattr(flow, "Groq", lambda **_: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **_: answer,
    ))))
    path, profile = retail
    graph = build_flow(profile, lambda plan: execute(path, plan, profile), lambda *args, **kwargs: None,
                       lambda phase: lambda usage: None)
    result = graph.invoke({"question": "Rank regions by the largest profit decline from Q1 to Q2 2025."})["report"]
    assert result["planner"] == "deterministic"
    breakdown = next(widget for widget in result["widgets"] if widget["id"] == "breakdown")
    assert breakdown["rows"][0]["label"] == "West"


def test_model_cannot_supply_periods_from_an_unavailable_spreadsheet(retail):
    from axiom.flow import local_plan, respect_question_scope, windows_from_text

    _, profile = retail
    names = [column["key"] for column in profile["columns"]]
    question = "Compare the periods I used in my spreadsheet last week."
    expected = local_plan(question, names)
    proposed = Plan(intent="retail", windows=windows_from_text("Q1 2025 and Q2 2025"))
    with pytest.raises(ValueError, match="clarification"):
        respect_question_scope(proposed, expected)
