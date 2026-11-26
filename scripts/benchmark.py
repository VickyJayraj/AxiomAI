"""Run the release benchmark on a throwaway loopback Axiom installation."""

import argparse
import csv
import io
import json
import math
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "apps/api"
WEB = ROOT / "apps/web"
RETAIL = ROOT / "datasets/retail-v1"
MAX_ROWS = 250_000


def run(command, *, cwd=ROOT, env=None, capture=False):
    return subprocess.run(command, cwd=cwd, env=env, check=True, text=True, capture_output=capture)


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def wait_for(predicate, *, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = predicate()
            if value:
                return value
        except httpx.TransportError:
            pass
        time.sleep(.08)
    raise TimeoutError("The test service did not reach the expected state")


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sample_stats(samples):
    ordered = sorted(samples)
    return {
        "samples": len(samples),
        **{f"p{point}_ms": round(ordered[math.ceil(point / 100 * len(ordered)) - 1], 2) for point in (50, 95, 99)},
    }


@contextmanager
def service(command, *, env, log, cwd=API):
    with log.open("w") as output:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


class ScratchPostgres:
    def __init__(self, directory):
        self.cluster = directory / "postgres"
        self.log = directory / "postgres.log"
        self.port = free_port()
        self.dsn = f"postgresql://benchmark@127.0.0.1:{self.port}/postgres"
        self.running = False

    def start(self):
        run(["pg_ctl", "-D", str(self.cluster), "-l", str(self.log), "-w", "-s", "-o",
             f"-h 127.0.0.1 -p {self.port}", "start"], capture=True)
        self.running = True

    def stop(self):
        if self.running:
            run(["pg_ctl", "-D", str(self.cluster), "-w", "-s", "-m", "fast", "stop"], capture=True)
            self.running = False

    def __enter__(self):
        run(["initdb", "-D", str(self.cluster), "-U", "benchmark",
             "--encoding=UTF8", "--no-locale", "--auth=trust"], capture=True)
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()


def build_web(directory):
    source = directory / "web"
    source.mkdir()
    for name in ("app", "public"):
        shutil.copytree(WEB / name, source / name)
    for name in ("package.json", "pnpm-lock.yaml", "next.config.ts", "tsconfig.json"):
        shutil.copyfile(WEB / name, source / name)
    env = os.environ | {"NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY": "", "NEXT_TELEMETRY_DISABLED": "1"}
    run(["pnpm", "install", "--frozen-lockfile"], cwd=source, env=env)
    run(["pnpm", "build"], cwd=source, env=env)
    return source / "out"


def api_environment(directory, db, web_dir, app_url, *, live_groq):
    env = os.environ | {
        "AXIOM_ENV": "test",
        "AXIOM_DATABASE_URL": db.dsn,
        "AXIOM_TEST_DATABASE_URL": db.dsn,
        "AXIOM_DEV_AUTH": "true",
        "AXIOM_ALLOWED_ORIGINS": app_url,
        "AXIOM_DATA_DIR": str(directory / "objects"),
        "AXIOM_WEB_DIR": str(web_dir),
        "AXIOM_BUCKET": "",
        "AXIOM_CLERK_ISSUER": "",
        "AXIOM_CLERK_SECRET_KEY": "",
        "AXIOM_RUNNER_SOCKET": str(directory / "runner.sock"),
        "AXIOM_DEMO_FILE": str(RETAIL / "retail_sales.csv"),
    }
    if not live_groq:
        env["AXIOM_GROQ_KEY"] = ""
    return env


def response_data(response, code):
    if response.status_code != code:
        raise AssertionError(f"{response.request.method} {response.request.url.path}: expected {code}, received {response.status_code}")
    return response.json()


class Workspace:
    def __init__(self, client):
        self.client = client
        self.headers = {"X-Dev-User": f"bench-{uuid4().hex}"}
        response = self.client.post("/v1/workspaces", headers=self.headers, json={"name": "Release benchmark"})
        self.base = "/v1/workspaces/" + response_data(response, 201)["id"]

    def request(self, method, path, *, status=200, **kwargs):
        headers = self.headers | kwargs.pop("headers", {})
        return response_data(self.client.request(method, self.base + path, headers=headers, **kwargs), status)

    def upload(self, filename, payload):
        item = self.request("POST", "/uploads", status=201, json={
            "filename": filename, "content_length": len(payload),
        })
        path = f'/uploads/{item["id"]}'
        self.request("PUT", path + "/bytes", content=payload)
        self.request("POST", path + "/complete", status=202, json={})
        return item["id"]

    def dataset(self, dataset_id, *, expected="ready"):
        def read():
            data = self.request("GET", f"/dataset-versions/{dataset_id}")
            if data["status"] == expected:
                return data
            if data["status"] in {"failed", "deleted"}:
                raise AssertionError(f'Dataset ended {data["status"]}: {data.get("error")}')
            return None
        return wait_for(read, timeout=65)

    def demo(self):
        data = self.request("POST", "/demo", status=202)
        return self.dataset(data["id"])

    def enqueue(self, thread_id, question):
        return self.request("POST", f"/threads/{thread_id}/runs", status=202, json={"question": question})["id"]

    def thread(self, dataset_id):
        return self.request("POST", "/threads", status=201, json={"dataset_id": dataset_id})["id"]

    def report(self, run_id):
        def read():
            state = self.request("GET", f"/runs/{run_id}")
            if state["status"] == "succeeded":
                return self.request("GET", f"/runs/{run_id}/result")
            if state["status"] in {"failed", "cancelled"}:
                raise AssertionError(f'Run ended {state["status"]}: {state.get("error")}')
            return None
        return wait_for(read, timeout=75)


def question_cases():
    return json.loads((RETAIL / "cases.json").read_text())["cases"]


def baseline():
    return json.loads((RETAIL / "expected.json").read_text())


def at_path(payload, pointer):
    for part in pointer.strip("/").split("/"):
        payload = payload[part]
    return payload


def evaluate(report, case, expected):
    wanted = case["expected_output"]
    issues = []
    if report["outcome"] != wanted["outcome"]:
        issues.append(f'outcome {report["outcome"]} instead of {wanted["outcome"]}')
    widgets = {widget["id"]: widget for widget in report["widgets"]}
    if not set(wanted.get("required_chart_roles", ())) <= widgets.keys():
        issues.append("required report components")
    for pointer in wanted.get("reference_pointers", ()):
        try:
            if at_path(report["evidence"], pointer) == at_path(expected, pointer):
                continue
        except (KeyError, TypeError):
            pass
        issues.append(pointer)
    actual_findings = {finding["id"]: finding["segment"] for finding in report["findings"]}
    if any(actual_findings.get(key) != segment for key, segment in wanted.get("required_concentrations", {}).items()):
        issues.append("contribution concentrations")
    if case["id"] == "regional-ranking" and "breakdown" in widgets:
        before, after = (expected["segments"]["region"][f"2025-Q{i}"] for i in (1, 2))
        deltas = {region: after[region]["profit_cents"] - before[region]["profit_cents"] for region in before}
        rows = [{"label": key, "profit_delta": deltas[key]} for key in sorted(deltas, key=lambda key: (deltas[key], key))]
        if widgets["breakdown"]["rows"] != rows:
            issues.append("regional ranking order")
    if case["id"] == "regional-ranking" and "breakdown" not in widgets:
        issues.append("regional ranking view")
    if case["id"] == "unit-return-rate" and report["outcome"] == "success":
        kpis = widgets.get("quarter_kpis", {}).get("cards", [])
        wanted_rate = expected["segments"]["channel"]["2025-Q2"]["Marketplace"]["return_rate_pct"]
        if not any(card["label"] == "Unit return rate" and card["value"] == wanted_rate for card in kpis):
            issues.append("headline return rate must use Marketplace scope")
    if case["id"] == "causal-overreach" and not any(
        "causal" in item.lower() for item in report["limitations"]
    ):
        issues.append("causality qualification")
    if wanted["outcome"] != "success" and widgets:
        issues.append("non-answer displayed numerical widgets")
    return issues


def measure_evals(workspace, thread_id):
    expected = baseline()
    results = []
    for case in question_cases():
        start = time.perf_counter()
        try:
            run_id = workspace.enqueue(thread_id, case["input"]["question"])
            report = workspace.report(run_id)
            issues = evaluate(report, case, expected)
            mode = report.get("planner", report["mode"])
            if case["id"] == "retail-profitability":
                evidence = {key: value for key, value in report["evidence"].items() if key != "query"}
                if evidence != expected:
                    issues.append("full independent SQLite snapshot")
        except (AssertionError, TimeoutError, httpx.HTTPError) as error:
            issues, mode = [str(error)], "unavailable"
        results.append({
            "case": case["id"], "passed": not issues, "issues": issues, "planner": mode,
            "elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
        })
    return results


def api_load(workspace):
    results = []
    paths = ("/datasets", "/dashboard", "/dashboard/settings")
    for concurrency, count in ((1, 60), (8, 160), (32, 320)):
        def call(index):
            started = time.perf_counter()
            response = workspace.client.get(workspace.base + paths[index % len(paths)], headers=workspace.headers)
            return response.status_code, (time.perf_counter() - started) * 1000

        started = time.perf_counter()
        with ThreadPoolExecutor(concurrency) as workers:
            samples = list(workers.map(call, range(count)))
        seconds = time.perf_counter() - started
        successes = sum(status == 200 for status, _ in samples)
        results.append({
            "concurrency": concurrency, "requests": count, "successes": successes,
            "requests_per_second": round(count / seconds, 1),
            **sample_stats([latency for _, latency in samples]),
        })
    return results


def ingestion(workspace):
    results = []
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet()
    sheet.append(["Region", "Sales"])
    for i in range(1024):
        sheet.append(["West", i])
    xlsx = io.BytesIO()
    workbook.save(xlsx)
    csv_bytes = io.StringIO()
    writer = csv.writer(csv_bytes, lineterminator="\n")
    writer.writerow(["Region", "Sales"])
    writer.writerows(("West" if i % 2 else "East", i) for i in range(MAX_ROWS + 1))
    large_csv = csv_bytes.getvalue().encode()
    allowed_csv = large_csv[:large_csv.rfind(b"\n", 0, -1) + 1]
    for filename, raw, rows, status in (
        ("ordinary.xlsx", xlsx.getvalue(), 1024, "ready"),
        ("at-row-limit.csv", allowed_csv, MAX_ROWS, "ready"),
        ("past-row-limit.csv", large_csv, MAX_ROWS + 1, "failed"),
    ):
        begin = time.perf_counter()
        dataset_id = workspace.upload(filename, raw)
        try:
            result = workspace.dataset(dataset_id, expected=status)
        except AssertionError as error:
            raise AssertionError(f"{filename}: {error}") from error
        sample = {"scenario": filename, "rows": rows, "result": result["status"],
                  "upload_and_ingest_ms": round((time.perf_counter() - begin) * 1000, 2)}
        if status == "ready":
            if result["profile"]["rows"] != rows:
                raise AssertionError(f"{filename}: incorrect row count")
            start_query = time.perf_counter()
            run_id = workspace.enqueue(workspace.thread(dataset_id), "Sum Sales")
            report = workspace.report(run_id)
            if report["evidence"]["table"][0]["value"] != rows * (rows - 1) // 2:
                raise AssertionError(f"{filename}: incorrect sum")
            sample["analysis_ms"] = round((time.perf_counter() - start_query) * 1000, 2)
        elif "Row limit" not in result["error"]:
            raise AssertionError("The excessive row count should fail explicitly")
        results.append(sample)
    return results


def queue_burst(client):
    expected_margin = baseline()["quarters"]["2025-Q2"]["margin_pct"]
    participants = []
    for _ in range(4):
        space = Workspace(client)
        did = space.demo()["id"]
        participants.extend((space, space.thread(did)) for _ in range(2))

    def analyze(member):
        workspace, thread_id = member
        started = time.perf_counter()
        run_id = workspace.enqueue(thread_id, "Show profit margin in Q2 2025.")
        report = workspace.report(run_id)
        if report["evidence"]["quarters"]["2025-Q2"]["margin_pct"] != expected_margin:
            raise AssertionError("A burst job produced an incorrect report")
        return (time.perf_counter() - started) * 1000

    start = time.perf_counter()
    with ThreadPoolExecutor(len(participants)) as workers:
        results = list(workers.map(analyze, participants))
    return {"jobs": len(results), "elapsed_ms": round((time.perf_counter() - start) * 1000, 2), **sample_stats(results)}


def recover_database(client, postgres, workspace, thread_id, worker):
    postgres.stop()
    try:
        begin = time.perf_counter()
        unavailable = client.get("/health/ready")
        protected = client.get(workspace.base + "/datasets", headers=workspace.headers)
        if unavailable.status_code != 503 or protected.status_code != 503 or worker.poll() is not None:
            raise AssertionError("The application or worker did not handle the database outage")
        blocked_ms = round((time.perf_counter() - begin) * 1000, 2)
    finally:
        postgres.start()
    restarted = time.perf_counter()
    wait_for(lambda: client.get("/health/ready").status_code == 200, timeout=20)
    if worker.poll() is not None:
        raise AssertionError("The worker exited during the database restart")
    rid = workspace.enqueue(thread_id, "Show profit margin in Q2 2025.")
    if workspace.report(rid)["outcome"] != "success":
        raise AssertionError("A new job did not complete after database recovery")
    return {
        "outage_responses": [unavailable.status_code, protected.status_code],
        "two_failure_responses_ms": blocked_ms,
        "restart_to_successful_report_ms": round((time.perf_counter() - restarted) * 1000, 2),
    }


def suite_counts(path):
    suite = ET.parse(path).getroot()
    rows = [suite] if suite.tag == "testsuite" else suite.findall("testsuite")
    counts = {key: sum(int(row.get(key, "0")) for row in rows) for key in ("tests", "failures", "errors", "skipped")}
    return counts | {"passed": counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"]}


def browser_suite(directory, app_url):
    report = directory / "playwright.xml"
    env = os.environ | {
        "AXIOM_TEST_WEB_URL": app_url, "AXIOM_TEST_CLERK": "", "PLAYWRIGHT_JUNIT_OUTPUT_FILE": str(report),
    }
    run(["pnpm", "exec", "playwright", "test", "--workers=1", "--reporter=junit",
         "--output", str(directory / "browser-artifacts")], cwd=WEB, env=env)
    return suite_counts(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="store_true", help="Run the Chromium end-to-end suite")
    parser.add_argument("--live-groq", action="store_true", help="Also send only the synthetic fixture prompts to Groq")
    parser.add_argument("--output", type=Path, default=ROOT / ".axiom/benchmark.json")
    args = parser.parse_args()
    summary = {"schema_version": 1, "started_at": utc_now(),
               "environment": {"system": platform.system(), "architecture": platform.machine(), "cpus": os.cpu_count()}}
    passed = False
    try:
        with TemporaryDirectory(prefix="axiom-benchmark-") as name, ExitStack() as stack:
            directory = Path(name)
            web_dir = build_web(directory)
            db = stack.enter_context(ScratchPostgres(directory))
            app_url = f"http://127.0.0.1:{free_port()}"
            env = api_environment(directory, db, web_dir, app_url, live_groq=args.live_groq)
            server = [sys.executable, "-m", "uvicorn"]
            stack.enter_context(service(
                [*server, "axiom.runner:service", "--uds", env["AXIOM_RUNNER_SOCKET"], "--no-access-log"],
                env={"PATH": os.defpath, "LANG": "C.UTF-8"}, log=directory / "runner.log",
            ))
            with httpx.Client(transport=httpx.HTTPTransport(uds=env["AXIOM_RUNNER_SOCKET"]), timeout=3) as runner:
                wait_for(lambda: runner.get("http://runner/health").status_code == 200)
            pytest_xml = directory / "pytest.xml"
            pytest_result = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", f"--junitxml={pytest_xml}"], cwd=API, env=env, check=False,
            )
            backend = summary["backend"] = suite_counts(pytest_xml)
            if pytest_result.returncode or not backend["tests"] or backend["passed"] != backend["tests"]:
                raise AssertionError("Backend regression tests did not pass in full")
            stack.enter_context(service(
                [*server, "axiom.api:app", "--host", "127.0.0.1", "--port", app_url.rsplit(":", 1)[1], "--no-access-log"],
                env=env, log=directory / "api.log",
            ))
            worker = stack.enter_context(service(
                [sys.executable, "-m", "axiom.worker"], env=env, log=directory / "worker.log",
            ))
            client = stack.enter_context(httpx.Client(
                base_url=app_url, timeout=8, limits=httpx.Limits(max_connections=64, max_keepalive_connections=48),
            ))
            wait_for(lambda: client.get("/health/ready").status_code == 200)
            home = client.get("/")
            if home.status_code != 200 or "Follow the" not in home.text:
                raise AssertionError("The served frontend build is missing")
            workspace = Workspace(client)
            dataset = workspace.demo()
            thread_id = workspace.thread(dataset["id"])
            summary["offline_evals"] = measure_evals(workspace, thread_id)
            summary["ingestion"] = ingestion(workspace)
            summary["queue_burst"] = queue_burst(client)
            summary["api_load"] = api_load(workspace)
            summary["database_recovery"] = recover_database(client, db, workspace, thread_id, worker)
            if args.browser:
                browser = summary["browser"] = browser_suite(directory, app_url)
                if not browser["tests"] or browser["passed"] != browser["tests"]:
                    raise AssertionError("Browser regression tests did not pass in full")
            if args.live_groq:
                model_workspace = Workspace(client)
                model_workspace.request("POST", "/provider-consent")
                model_dataset = model_workspace.demo()
                summary["live_groq"] = measure_evals(model_workspace, model_workspace.thread(model_dataset["id"]))
            passed = bool(summary["offline_evals"]) and all(case["passed"] for case in summary["offline_evals"])
            if args.live_groq:
                passed = passed and all(case["passed"] for case in summary["live_groq"])
                passed = passed and any(case["planner"].startswith("Groq") for case in summary["live_groq"])
            passed = passed and all(row["requests"] == row["successes"] and row["p95_ms"] < 250 for row in summary["api_load"])
    except (AssertionError, OSError, ValueError, TimeoutError, subprocess.SubprocessError, httpx.HTTPError) as error:
        summary["error"] = str(error)
    finally:
        summary["finished_at"] = utc_now()
        summary["passed"] = passed
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(summary, indent=2) + "\n")
        print(f"Benchmark {'passed' if passed else 'failed'} · {args.output}")
        if summary.get("error"):
            print(summary["error"], file=sys.stderr)
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
