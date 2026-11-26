"""Run the flagship benchmark against a loopback development API and export actual evidence."""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "datasets" / "retail-v1"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:3000")
    parser.add_argument("--output", type=Path, default=ROOT / ".axiom" / "benchmark-actual.json")
    parser.add_argument("--groq", action="store_true", help="Enable Groq for this synthetic benchmark workspace and require a live response")
    args = parser.parse_args()
    if urlparse(args.api).hostname not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("This benchmark uses loopback development authentication")
    identity = "benchmark-" + uuid4().hex

    def request(path, method="GET", data=None):
        raw = None if data is None else json.dumps(data).encode()
        headers = {"X-Dev-User": identity, "Content-Type": "application/json"}
        with urlopen(Request(args.api.rstrip("/") + path, data=raw, method=method, headers=headers), timeout=30) as result:
            return json.load(result)

    def wait(path, expected):
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            state = request(path)
            if state["status"] == expected:
                return
            if state["status"] in {"failed", "cancelled", "deleted"}:
                raise RuntimeError(state.get("error") or state["status"])
            time.sleep(.4)
        raise TimeoutError(path)

    workspace = request("/v1/workspaces", "POST", {"name": "Benchmark"})
    base = f"/v1/workspaces/{workspace['id']}"
    try:
        if args.groq:
            request(base + "/provider-consent", "POST")
        dataset = request(base + "/demo", "POST")
        wait(base + f"/dataset-versions/{dataset['id']}", "ready")
        thread = request(base + "/threads", "POST", {"dataset_id": dataset["id"], "title": "Retail benchmark"})
        cases = json.loads((FIXTURE / "cases.json").read_text())
        question = cases["cases"][0]["input"]["question"]
        run = request(base + f"/threads/{thread['id']}/runs", "POST", {"question": question})
        path = base + f"/runs/{run['id']}"
        wait(path, "succeeded")
        report = request(path + "/result")
        assert report["outcome"] == "success"
        if args.groq:
            assert report["mode"].startswith("Groq · "), "The run did not receive a verified Groq response"
        observed = {key: value for key, value in report["evidence"].items() if key != "query"}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(observed, indent=2) + "\n")
        subprocess.run([sys.executable, str(FIXTURE / "verify.py"), "--actual", str(args.output)], check=True)
        print(f"Application evidence saved to {args.output}")
    finally:
        request(base, "DELETE")


if __name__ == "__main__":
    main()
