from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from pathlib import Path

from .contracts import RETAIL_COLUMNS, Plan, Window
from .ingest import connect, ident, load_canonical, serialize

NUMERIC_TYPES = {"integer", "decimal"}
TOTALS = (
    "lines", "units", "returned_units", "gross_sales_cents", "discounts_cents", "refunds_cents",
    "net_revenue_cents", "cogs_cents", "return_handling_cents", "profit_cents",
)
EFFECTS = {
    "list_price": ("gross_sales_cents", 1),
    "discount": ("discounts_cents", -1),
    "refund": ("refunds_cents", -1),
    "product_cost": ("cogs_cents", -1),
    "return_handling": ("return_handling_cents", -1),
}
CONCENTRATIONS = {"discount": 0, "product_cost": 1, "refund": 2}
METRICS = {
    "net_revenue": "net_revenue_cents", "profit": "profit_cents", "margin": "margin_pct",
    "returns": "return_rate_pct",
}


def rounded(value, places):
    if value is None:
        return None
    value = Fraction(value)
    result = Decimal(value.numerator) / Decimal(value.denominator)
    return format(result.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP), "f")


def ratio(numerator, denominator):
    return Fraction(100 * numerator, denominator) if denominator else None


def totals(values):
    data = dict(zip(TOTALS, values))
    for field in TOTALS:
        data[field] = int(data[field])
    return {
        **data,
        "margin_pct": rounded(ratio(data["profit_cents"], data["net_revenue_cents"]), 6),
        "return_rate_pct": rounded(ratio(data["returned_units"], data["units"]), 6),
    }


def clean_profile(profile):
    return {
        "rows": profile["rows"],
        "columns": [item["key"] for item in profile["columns"]],
        "date_min": next((item["min"] for item in profile["columns"] if item["key"] == "order_date"), None),
        "date_max": next((item["max"] for item in profile["columns"] if item["key"] == "order_date"), None),
        "duplicate_rows": profile["duplicate_rows"],
        "campaign_null_count": next(
            (item["null_count"] for item in profile["columns"] if item["key"] == "campaign"), None
        ),
        "sha256": profile["sha256"],
    }


def execute(path: Path, plan: Plan, profile: dict, mapping=None):
    columns = {item["key"]: item["type"] for item in profile["columns"]}
    if plan.intent == "profile":
        return {"profile": clean_profile(profile)}
    with connect(path.parent) as conn:
        load_canonical(conn, path)
        if plan.intent in {"aggregate", "association"}:
            validate_measure(plan, columns)
            where, params = filters_for(plan, columns)
            if plan.intent == "association":
                return association(conn, plan, where, params)
            return aggregate(conn, plan, where, params)
        if plan.intent != "retail":
            raise ValueError("Unsupported execution intent")
        table = "dataset"
        if mapping:
            fields = ", ".join(f"{ident(mapping[field])} AS {ident(field)}" for field in sorted(RETAIL_COLUMNS))
            conn.execute(f"CREATE VIEW retail_data AS SELECT {fields} FROM dataset")
            columns = {field: columns[source] for field, source in mapping.items()}
            table = "retail_data"
        where, params = filters_for(plan, columns)
        if not RETAIL_COLUMNS <= columns.keys():
            raise ValueError("This dataset does not contain the retail contribution fields")
        verify_retail_profile(conn, columns, table)
        query, summary_query, args, labels = grouping_query(plan, where, params, table)
        rows = conn.execute(query, args).fetchall()
        if not rows:
            return {}
        observed_periods = {row[0] for row in rows}
        missing_periods = [label for index, label in enumerate(labels) if index not in observed_periods]
        if missing_periods:
            return {"missing_periods": missing_periods}
        result = rollup(rows, labels, profile)
        direct = totals(conn.execute(summary_query, args).fetchone())
        if result["overall"] != direct:
            raise ValueError("Grouped results do not reconcile to the ungrouped total")
        if plan.group == "bridge" and len(result["quarters"]) == 2:
            result["profit_bridge"] = profit_bridge(rows, labels, result["quarters"])
        result["query"] = {"sql": query, "parameters": [str(item) for item in args]}
        return result


def filters_for(plan, columns):
    parts = []
    args = []
    for item in plan.filters:
        kind = columns.get(item.column)
        if kind is None:
            raise ValueError("Unknown filter column")
        if kind == "text" and item.op == "eq":
            parts.append(f"lower({ident(item.column)}) = lower(?)")
        else:
            operator = {"eq": "=", "gte": ">=", "lte": "<="}[item.op]
            parts.append(f"{ident(item.column)} {operator} ?")
        args.append(item.value)
    return (" WHERE " + " AND ".join(parts) if parts else ""), args


def validate_measure(plan, columns):
    column = plan.column
    group = plan.group_column
    if plan.intent == "association":
        if not column or not group or column == group or any(
            columns.get(key) not in NUMERIC_TYPES for key in (column, group)
        ):
            raise ValueError("Choose two distinct numeric columns for association")
    elif plan.intent == "aggregate":
        if (column and column not in columns) or (group and group not in columns):
            raise ValueError("Unknown aggregation column")
        if plan.aggregate not in {"count", "distinct"} and columns.get(column) not in NUMERIC_TYPES:
            raise ValueError("This operation needs a numeric column")
        if plan.aggregate == "distinct" and not column:
            raise ValueError("Distinct count needs a column")
    if plan.intent in {"aggregate", "association"} and plan.windows:
        raise ValueError("Use a filter on a specific date column for this dataset")


def aggregate(conn, plan, where, params):
    column = plan.column
    group = plan.group_column
    func = {"sum": "sum", "mean": "avg", "min": "min", "max": "max", "count": "count", "distinct": "count"}
    operand = ("DISTINCT " if plan.aggregate == "distinct" else "") + (ident(column) if column else "*")
    prefix = f"{ident(group)} AS label, " if group else ""
    grouping = ' GROUP BY 1 ORDER BY value DESC NULLS LAST, label NULLS LAST LIMIT 101' if group else ""
    query = f"SELECT {prefix}{func[plan.aggregate]}({operand}) AS value, count(*) AS n FROM dataset{where}{grouping}"
    keys = ["label", "value", "n"] if group else ["value", "n"]
    rows = serialize(keys, conn.execute(query, params).fetchall())
    return {
        "table": rows[:100] if rows and rows[0]["n"] else [],
        "truncated": len(rows) > 100,
        "query": {"sql": query, "parameters": params},
        "aggregate": plan.aggregate, "column": column, "group": group,
    }


def association(conn, plan, where, params):
    x, y = plan.column, plan.group_column
    left, right = ident(x), ident(y)
    pairs = f"SELECT {left} AS x,{right} AS y FROM dataset{where}"
    query = f"SELECT count(*),corr(x,y),min(x),max(x),min(y),max(y) FROM ({pairs}) WHERE x IS NOT NULL AND y IS NOT NULL"
    count, coefficient, xmin, xmax, ymin, ymax = conn.execute(query, params).fetchone()
    if count < 3 or xmin == xmax or ymin == ymax:
        return {}
    from math import isfinite

    if coefficient is None or not isfinite(coefficient):
        return {}
    points = conn.execute(
        f"SELECT x,y FROM ({pairs}) WHERE x IS NOT NULL AND y IS NOT NULL ORDER BY hash(x,y),x,y LIMIT 300", params,
    ).fetchall()
    return {
        "association": {"pearson_r": round(coefficient, 6), "valid_pairs": count, "x": x, "y": y},
        "points": serialize(["x", "y"], points), "query": {"sql": query, "parameters": params},
    }


def verify_retail_profile(conn, columns, table):
    integer_fields = RETAIL_COLUMNS - {"order_line_id", "order_date", "region", "category", "channel", "currency"}
    if columns["order_date"] != "date" or any(columns[col] != "integer" for col in integer_fields):
        raise ValueError("Retail profile requires ISO dates and integer cents")
    null_check = " OR ".join(f"{ident(col)} IS NULL" for col in sorted(RETAIL_COLUMNS))
    check = conn.execute(f"""
        SELECT count(DISTINCT order_line_id), count(*), count(DISTINCT currency),
          count(*) FILTER (WHERE {null_check} OR currency <> 'USD' OR units<=0 OR returned_units<0
            OR returned_units>units OR list_price_cents<0 OR discount_per_unit_cents<0
            OR discount_per_unit_cents>list_price_cents OR unit_cost_cents<0 OR return_handling_per_unit_cents<0
            OR units>1000000000 OR greatest(list_price_cents, unit_cost_cents, return_handling_per_unit_cents)>1000000000)
        FROM {table}
    """).fetchone()
    if check[0] != check[1] or check[2] != 1 or check[3]:
        raise ValueError("Retail profile needs unique IDs, valid USD amounts, and complete required columns")


def grouping_query(plan, where, params, table):
    windows: list[Window] = sorted(plan.windows, key=lambda window: window.start)
    labels = [window.label for window in windows] or ["All dates"]
    args = []
    clauses = []
    for index, window in enumerate(windows):
        if window.start >= window.end or index and windows[index - 1].end > window.start:
            raise ValueError("Choose non-overlapping periods with a start before the end")
        clauses.append(f"WHEN order_date>=? AND order_date<? THEN {index}")
        args.extend([window.start, window.end])
    if len(labels) != len(set(labels)):
        raise ValueError("Period names must be distinct")
    period = f"CASE {' '.join(clauses)} ELSE NULL END" if clauses else "0"
    cte = f"""
      WITH amounts AS (
        SELECT {period} AS period, strftime(order_date, '%Y-%m') AS month,
          region, category, channel, units, returned_units,
          units::HUGEINT*list_price_cents AS gross,
          units::HUGEINT*discount_per_unit_cents AS discounts,
          returned_units::HUGEINT*(list_price_cents-discount_per_unit_cents) AS refunds,
          units::HUGEINT*unit_cost_cents AS cogs,
          returned_units::HUGEINT*return_handling_per_unit_cents AS handling
        FROM {table}{where}
      )
    """
    measures = """
        count(*),sum(units),sum(returned_units),sum(gross),sum(discounts),sum(refunds),
        sum(gross-discounts-refunds),sum(cogs),sum(handling),sum(gross-discounts-refunds-cogs-handling)
    """
    scope = "FROM amounts WHERE period IS NOT NULL"
    query = f"{cte} SELECT period,month,region,category,channel,{measures} {scope} GROUP BY ALL ORDER BY 1,2,3,4,5 LIMIT 10001"
    summary_query = f"{cte} SELECT {measures} {scope}"
    return query.strip(), summary_query, args + params, labels


def add(buckets, key, amounts):
    values = buckets.setdefault(key, [0] * len(TOTALS))
    for index, amount in enumerate(amounts):
        values[index] += amount


def rollup(rows, labels, profile):
    if len(rows) > 10_000:
        raise ValueError("Analysis has too many groups; narrow the filters")
    overall, quarters, months = {}, {}, {}
    segments = {key: {} for key in ("region", "category", "channel")}
    for period, month, region, category, channel, *amounts in rows:
        label = labels[period]
        add(overall, "all", amounts)
        add(quarters, label, amounts)
        add(months, month, amounts)
        for dimension, value in zip(segments, (region, category, channel)):
            add(segments[dimension].setdefault(label, {}), value, amounts)
    comparison = {}
    if len(labels) == 2 and all(label in quarters for label in labels):
        old, new = (dict(zip(TOTALS, quarters[label])) for label in labels)
        for field in ("net_revenue", "profit"):
            metric = f"{field}_cents"
            comparison[f"{field}_change_pct"] = rounded(ratio(new[metric]-old[metric], old[metric]), 6)
        for field, numerator, denominator in (
            ("margin", "profit_cents", "net_revenue_cents"),
            ("return_rate", "returned_units", "units"),
        ):
            baseline = ratio(old[numerator], old[denominator])
            current = ratio(new[numerator], new[denominator])
            comparison[f"{field}_change_pp"] = rounded(
                current - baseline if current is not None and baseline is not None else None, 6
            )
    return {
        "schema_version": 1,
        "profile": clean_profile(profile),
        "overall": totals(overall["all"]),
        "quarters": {key: totals(value) for key, value in quarters.items()},
        "comparison": comparison,
        "months": {key: totals(value) for key, value in months.items()},
        "segments": {
            dimension: {
                period: {label: totals(metrics) for label, metrics in groups.items()}
                for period, groups in periods.items()
            }
            for dimension, periods in segments.items()
        },
    }


def profit_bridge(rows, labels, periods):
    segments = [{}, {}]
    for period, _, region, category, channel, *values in rows:
        add(segments[period], (region, category, channel), values)
    baseline, current = segments
    effects = dict.fromkeys(("volume_mix", *EFFECTS), Fraction())
    concentrations = {key: {} for key in CONCENTRATIONS}
    for key in sorted(baseline.keys() | current.keys()):
        if key not in baseline or key not in current:
            effect = current[key][-1] if key in current else -baseline[key][-1]
            effects["segment_entry_exit"] = effects.get("segment_entry_exit", Fraction()) + effect
            continue
        old, new = (dict(zip(TOTALS, group[key])) for group in segments)
        scale = Fraction(new["units"], old["units"])
        effects["volume_mix"] += (scale - 1) * old["profit_cents"]
        for name, (metric, sign) in EFFECTS.items():
            value = sign * (new[metric] - scale * old[metric])
            effects[name] += value
            if name in concentrations:
                dim = key[CONCENTRATIONS[name]]
                parts = concentrations[name]
                parts[dim] = parts.get(dim, Fraction()) + value
    delta = periods[labels[1]]["profit_cents"] - periods[labels[0]]["profit_cents"]
    if sum(effects.values()) != delta:
        raise ValueError("Bridge could not reconcile with the contribution profit change")
    ranked = sorted((value, key) for key, value in effects.items() if value < 0)
    return {
        "profit_delta_cents": delta,
        "effects_cents": {key: rounded(value, 2) for key, value in effects.items()},
        "top_three_adverse_effects": [key for _, key in ranked[:3]],
        "concentrations_cents": {
            key: {label: rounded(amount, 2) for label, amount in parts.items()}
            for key, parts in concentrations.items()
        },
    }


def validate_evidence(result):
    if "overall" not in result:
        return
    for totals_group in (result["quarters"], result["months"]):
        for field in TOTALS:
            if sum(row[field] for row in totals_group.values()) != result["overall"][field]:
                raise ValueError("Grouped totals could not be reconciled")
    for row in [result["overall"], *result["quarters"].values(), *result["months"].values()]:
        if row["gross_sales_cents"] - row["discounts_cents"] - row["refunds_cents"] != row["net_revenue_cents"]:
            raise ValueError("Net revenue could not be reconciled")
        if row["net_revenue_cents"] - row["cogs_cents"] - row["return_handling_cents"] != row["profit_cents"]:
            raise ValueError("Contribution profit could not be reconciled")
