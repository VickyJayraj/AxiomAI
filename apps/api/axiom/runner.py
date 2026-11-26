"""Bounded private worker protocol: a JSON metadata line followed by one data file."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from .analytics import execute, validate_evidence
from .config import MAX_CANONICAL, settings
from .contracts import Plan
from .ingest import ingest

MAX_META = 512 * 1024
MAX_RESULT = 1024 * 1024


def child(root: Path):
    data = json.loads((root / "input.json").read_text())
    source = root / "source"
    try:
        if data["operation"] == "ingest":
            result = ingest(source, data["filename"], root / "data.parquet", data.get("sheet"))
            preview = result["preview"]
            while len(json.dumps(preview, ensure_ascii=False).encode()) > 128 * 1024 and preview:
                preview.pop()
        elif data["operation"] == "analyze":
            result = execute(source, Plan.model_validate(data["plan"]), data["profile"], data.get("mapping"))
            validate_evidence(result)
        else:
            raise ValueError("Unknown operation")
        payload = json.dumps({"result": result}, allow_nan=False).encode()
        if len(payload) > MAX_RESULT:
            raise ValueError("Result is too large; narrow the question or dataset")
    except (ValueError, OSError, ArithmeticError) as error:
        payload = json.dumps({"error": str(error)[:200] if isinstance(error, ValueError) else "Invalid input"}).encode()
    except Exception:
        payload = b'{"error":"The input could not be parsed or analyzed with this schema"}'
    (root / "result.json").write_bytes(payload)


def run_child(root):
    env = {
        "PATH": os.defpath,
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "TMPDIR": str(root),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        "PYTHONHASHSEED": "0",
        "OPENBLAS_NUM_THREADS": "1",
    }
    try:
        subprocess.run(
            [sys.executable, "-m", "axiom.runner", str(root)], cwd=root, env=env, timeout=60,
            capture_output=True, check=True,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("Dataset operation exceeded the processing time limit") from error
    except subprocess.CalledProcessError as error:
        raise ValueError("The data runner could not complete the operation") from error
    payload = json.loads((root / "result.json").read_bytes())
    if "error" in payload:
        raise ValueError(payload["error"])
    return payload["result"]


def chunks(path):
    with path.open("rb") as source:
        while part := source.read(256 * 1024):
            yield part


def invoke(path, metadata, output=None):
    socket = settings().runner_socket
    if socket is None:
        import shutil

        with TemporaryDirectory(prefix="axiom-runner-") as temp:
            root = Path(temp)
            shutil.copyfile(path, root / "source")
            (root / "input.json").write_text(json.dumps(metadata))
            result = run_child(root)
            if output:
                shutil.copyfile(root / "data.parquet", output)
            return result

    def packet():
        yield json.dumps(metadata).encode() + b"\n"
        yield from chunks(path)

    transport = httpx.HTTPTransport(uds=str(socket))
    with httpx.Client(transport=transport, timeout=70) as client, client.stream(
        "POST", "http://runner/execute", content=packet()
    ) as response:
        if response.status_code == 422:
            response.read()
            raise ValueError(response.json().get("detail", "Invalid dataset or operation"))
        response.raise_for_status()
        pending = bytearray()
        result = None
        count = 0
        target = output.open("wb") if output else None
        try:
            for part in response.iter_bytes():
                if result is None:
                    pending.extend(part)
                    index = pending.find(b"\n")
                    if index < 0:
                        if len(pending) > MAX_RESULT:
                            raise ValueError("Runner response exceeds its limit")
                        continue
                    if index > MAX_RESULT:
                        raise ValueError("Runner response exceeds its limit")
                    result = json.loads(pending[:index])
                    part = pending[index + 1:]
                    pending.clear()
                if part:
                    count += len(part)
                    if count > MAX_CANONICAL or target is None:
                        raise ValueError("Unexpected runner output size")
                    target.write(part)
        finally:
            if target:
                target.close()
    if result is None or output and count == 0:
        raise ValueError("Runner returned an incomplete result")
    return result


service = FastAPI(title="Axiom private runner", docs_url=None, openapi_url=None, redoc_url=None)


@service.get("/health")
def health():
    return {"status": "ok"}


@service.post("/execute")
async def private_execute(request: Request):
    temp = TemporaryDirectory(prefix="axiom-private-")
    root = Path(temp.name)
    pending = bytearray()
    count = 0
    header = None
    try:
        with (root / "source").open("wb") as target:
            async for part in request.stream():
                if header is None:
                    pending.extend(part)
                    index = pending.find(b"\n")
                    if index < 0:
                        if len(pending) > MAX_META:
                            raise HTTPException(413, "Operation metadata is too large")
                        continue
                    if index > MAX_META:
                        raise HTTPException(413, "Operation metadata is too large")
                    header = json.loads(pending[:index])
                    part = pending[index + 1:]
                    pending.clear()
                count += len(part)
                if count > MAX_CANONICAL:
                    raise HTTPException(413, "Operation input is too large")
                target.write(part)
        if header is None or not count:
            raise HTTPException(422, "Operation input is incomplete")
        (root / "input.json").write_text(json.dumps(header))
        result = await run_in_threadpool(run_child, root)
    except ValueError as error:
        temp.cleanup()
        raise HTTPException(422, str(error)) from error
    except BaseException:
        temp.cleanup()
        raise

    def output():
        try:
            yield json.dumps(result).encode() + b"\n"
            if (root / "data.parquet").is_file():
                yield from chunks(root / "data.parquet")
        finally:
            temp.cleanup()

    return StreamingResponse(output(), media_type="application/octet-stream")


if __name__ == "__main__":
    child(Path(sys.argv[1]))
