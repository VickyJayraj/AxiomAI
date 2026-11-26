import os
from uuid import uuid4

import pytest

from axiom.config import settings

TEST_DB = os.environ.get("AXIOM_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="Set AXIOM_TEST_DATABASE_URL to a disposable Postgres database")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AXIOM_ENV", "test")
    monkeypatch.setenv("AXIOM_DEV_AUTH", "true")
    monkeypatch.setenv("AXIOM_DATABASE_URL", TEST_DB)
    monkeypatch.setenv("AXIOM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AXIOM_GROQ_KEY", "")
    settings.cache_clear()
    from fastapi.testclient import TestClient
    from axiom.db import migrate
    migrate()
    from axiom.api import app
    with TestClient(app) as api:
        yield api
    settings.cache_clear()


def headers(identity):
    return {"X-Dev-User": identity}


def test_workspace_isolation_viewer_and_invite_reuse(client):
    owner = "owner-" + uuid4().hex
    viewer = "viewer-" + uuid4().hex
    owned = client.post("/v1/workspaces", headers=headers(owner), json={"name": "Verified workspace"})
    assert owned.status_code == 201
    base = "/v1/workspaces/" + owned.json()["id"]
    assert client.get(base + "/datasets", headers=headers(viewer)).status_code == 404
    bad_origin = client.post("/v1/workspaces", headers={**headers(owner), "Origin": "https://untrusted.example"},
                             json={"name": "Untrusted origin"})
    assert bad_origin.status_code == 403
    invitation = client.post(base + "/invitations", headers=headers(owner), json={
        "email": f"{viewer}@example.test", "role": "viewer",
    }).json()
    signed = {"token": invitation["token"]}
    accept = "/v1/invitations/accept"
    assert client.post(accept, headers=headers("uninvited"), json=signed).status_code == 404
    assert client.post(accept, headers=headers(viewer), json=signed).json()["role"] == "viewer"
    assert client.post(accept, headers=headers(viewer), json=signed).status_code == 404
    assert client.get(base + "/datasets", headers=headers(viewer)).status_code == 200
    assert client.post(base + "/uploads", headers=headers(viewer),
                       json={"filename": "test.csv", "content_length": 12}).status_code == 403
    assert client.delete(base + "/members/" + owner, headers=headers(owner)).status_code == 409


def test_durable_workflow_fences_a_stale_worker(client):
    from axiom.db import connection
    from axiom.jobs import LostLease, claim, guard
    from axiom.worker import handle

    owner = "owner-" + uuid4().hex
    auth = headers(owner)
    created = client.post("/v1/workspaces", headers=auth, json={"name": "Recovery"}).json()
    base = "/v1/workspaces/" + created["id"]
    content = b"Region,Sales\nWest,20\nNorth,35\n"
    upload = {"filename": "sales.csv", "content_length": len(content)}
    repeatable = {**auth, "Idempotency-Key": "sample-creation"}
    dataset = client.post(base + "/uploads", headers=repeatable, json=upload).json()
    assert client.post(base + "/uploads", headers=repeatable, json=upload).json()["id"] == dataset["id"]
    assert client.post(base + "/uploads", headers=repeatable, json=upload | {"filename": "other.csv"}).status_code == 409
    did = dataset["id"]
    assert client.put(base + f"/uploads/{did}/bytes", headers=auth, content=content).status_code == 200
    assert client.post(base + f"/uploads/{did}/complete", headers=auth, json={}).status_code == 202

    prior = claim(["ingest"])
    assert str(prior["subject_id"]) == did
    with connection() as conn:
        conn.execute("UPDATE jobs SET lease_until=now()-interval '1 second' WHERE id=%s", (prior["id"],))
    reclaimed = claim(["ingest"])
    assert reclaimed["id"] == prior["id"] and reclaimed["fence"] > prior["fence"]
    with pytest.raises(LostLease), connection() as conn:
        guard(conn, prior)
    handle(reclaimed)
    assert client.get(base + f"/dataset-versions/{did}", headers=auth).json()["status"] == "ready"

    thread = client.post(base + "/threads", headers=auth, json={"dataset_id": did}).json()
    run = client.post(base + f'/threads/{thread["id"]}/runs', headers=auth, json={"question": "Sum Sales by Region"}).json()
    assert client.get(base + f'/runs/{run["id"]}/result', headers=auth).status_code == 409
    work = claim(["analysis"])
    assert str(work["subject_id"]) == run["id"]
    handle(work)
    result = client.get(base + f'/runs/{run["id"]}/result', headers=auth).json()
    assert result["evidence"]["table"][0]["value"] == 35
    stream = client.get(base + f'/runs/{run["id"]}/events', headers=auth)
    event_ids = [int(line.removeprefix("id: ")) for line in stream.text.splitlines() if line.startswith("id: ")]
    assert event_ids == list(range(1, len(event_ids) + 1))
    again = client.get(base + f'/runs/{run["id"]}/events', headers={**auth, "Last-Event-ID": str(event_ids[-2])})
    assert "run.succeeded" in again.text and "run.queued" not in again.text

    new_version = client.post(base + "/uploads", headers=auth, json=upload | {"existing_dataset_id": did}).json()
    assert new_version["family_id"] == did and new_version["version_number"] == 2
    chart = client.post(base + "/dashboard/pins", headers=auth,
                        json={"run_id": run["id"], "widget_id": "summary"}).json()
    config = client.get(base + "/dashboard/settings", headers=auth).json()
    patch = {"expected_revision": config["revision"], "name": "Sales report", "pin_ids": [chart["id"]]}
    renamed = client.patch(base + "/dashboard", headers=auth, json=patch)
    assert renamed.json()["name"] == "Sales report"
    assert client.patch(base + "/dashboard", headers=auth, json=patch).status_code == 409


def test_clerk_bearer_uses_verified_subject(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    from axiom import auth

    issuer = "https://clerk.example.test"
    monkeypatch.setenv("AXIOM_CLERK_ISSUER", issuer)
    settings.cache_clear()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(auth, "jwks", lambda _: SimpleNamespace(
        get_signing_key_from_jwt=lambda _: SimpleNamespace(key=key.public_key())
    ))
    now = datetime.now(timezone.utc)
    claims = {
        "iss": issuer, "sub": "clerk-user-" + uuid4().hex, "sid": "session", "azp": settings().origins[0],
        "exp": now + timedelta(minutes=1), "nbf": now - timedelta(seconds=1),
    }

    def bearer(values):
        return {"Authorization": "Bearer " + jwt.encode(values, key, algorithm="RS256", headers={"kid": "test"})}

    created = client.post("/v1/workspaces", headers=bearer(claims), json={"name": "Clerk session"}).json()
    assert created["name"] == "Clerk session"
    assert client.get("/v1/workspaces/" + created["id"]).status_code == 404
    assert client.get("/v1/workspaces", headers=bearer(claims | {"azp": "https://foreign.example"})).status_code == 401
    assert client.get("/v1/workspaces", headers=bearer(claims | {"exp": now - timedelta(minutes=1)})).status_code == 401


def seed_workspace(client):
    auth = headers("bench-" + uuid4().hex)
    created = client.post("/v1/workspaces", headers=auth, json={"name": "Regression workspace"})
    assert created.status_code == 201
    return "/v1/workspaces/" + created.json()["id"], auth


def add_dataset(client, base, auth):
    content = b"Region,Sales\nWest,20\nEast,35\n"
    response = client.post(base + "/uploads", headers=auth,
                           json={"filename": "sales.csv", "content_length": len(content)})
    assert response.status_code == 201
    did = response.json()["id"]
    assert client.put(base + f"/uploads/{did}/bytes", headers=auth, content=content).status_code == 200
    assert client.post(base + f"/uploads/{did}/complete", headers=auth, json={}).status_code == 202
    return did


def test_expired_ingest_claims_leave_visible_failure(client):
    from axiom.db import connection
    from axiom.jobs import claim, sweep

    base, auth = seed_workspace(client)
    did = add_dataset(client, base, auth)
    for _ in range(2):
        lease = claim(["ingest"])
        assert str(lease["subject_id"]) == did
        with connection() as conn:
            conn.execute("UPDATE jobs SET lease_until=now()-interval '1 second' WHERE id=%s", (lease["id"],))
    sweep()
    dataset = client.get(base + f"/dataset-versions/{did}", headers=auth).json()
    assert dataset["status"] == "failed"
    assert "expired" in dataset["error"].lower()


def test_expired_analysis_is_not_claimed_between_sweeps(client):
    from axiom.db import connection
    from axiom.jobs import claim, sweep
    from axiom.worker import handle

    base, auth = seed_workspace(client)
    did = add_dataset(client, base, auth)
    handle(claim(["ingest"]))
    tid = client.post(base + "/threads", headers=auth, json={"dataset_id": did}).json()["id"]
    rid = client.post(base + f"/threads/{tid}/runs", headers=auth, json={"question": "Sum Sales"}).json()["id"]
    with connection() as conn:
        conn.execute("UPDATE jobs SET ready_at=now()-interval '130 seconds' WHERE subject_id=%s", (rid,))
    try:
        assert claim(["analysis"]) is None
        sweep()
        assert client.get(base + f"/runs/{rid}", headers=auth).json()["status"] == "failed"
    finally:
        client.post(base + f"/runs/{rid}/cancel", headers=auth)


def test_simultaneous_sample_requests_share_one_dataset(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from axiom import api

    base, auth = seed_workspace(client)
    barrier = Barrier(2, timeout=5)
    put = api.storage.put

    def wait_for_concurrent_copy(path, key):
        barrier.wait()
        return put(path, key)

    monkeypatch.setattr(api.storage, "put", wait_for_concurrent_copy)
    with ThreadPoolExecutor(2) as executor:
        requests = [executor.submit(client.post, base + "/demo", headers=auth) for _ in range(2)]
        responses = [request.result() for request in requests]
    try:
        assert [response.status_code for response in responses] == [202, 202]
        assert len({response.json()["id"] for response in responses}) == 1
        assert len(client.get(base + "/datasets", headers=auth).json()) == 1
    finally:
        client.delete(base, headers=auth)


def test_revoked_editor_run_is_cancelled_before_reading_the_dataset(client, monkeypatch):
    from axiom import worker
    from axiom.jobs import claim

    base, owner = seed_workspace(client)
    dataset_id = add_dataset(client, base, owner)
    worker.handle(claim(["ingest"]))
    editor_id = "editor-" + uuid4().hex
    editor = headers(editor_id)
    invite = client.post(base + "/invitations", headers=owner, json={
        "email": f"{editor_id}@example.test", "role": "editor",
    }).json()
    assert client.post("/v1/invitations/accept", headers=editor, json={"token": invite["token"]}).status_code == 200
    thread = client.post(base + "/threads", headers=editor, json={"dataset_id": dataset_id}).json()["id"]
    response = client.post(base + f"/threads/{thread}/runs", headers=editor, json={"question": "Sum Sales"})
    run_id = response.json()["id"]
    assert client.delete(base + "/members/" + editor_id, headers=owner).status_code == 204
    reads = []
    original = worker.storage.get

    def record_read(*args):
        reads.append(True)
        return original(*args)

    monkeypatch.setattr(worker.storage, "get", record_read)
    worker.handle(claim(["analysis"]))
    assert client.get(base + f"/runs/{run_id}", headers=owner).json()["status"] == "cancelled"
    assert not reads
    assert client.get(base + f"/runs/{run_id}/result", headers=editor).status_code == 404


def test_cancelled_claim_cannot_publish_and_foreign_user_cannot_cancel(client):
    from axiom.jobs import claim
    from axiom.worker import handle

    base, owner = seed_workspace(client)
    _, outsider = seed_workspace(client)
    dataset_id = add_dataset(client, base, owner)
    handle(claim(["ingest"]))
    thread_id = client.post(base + "/threads", headers=owner, json={"dataset_id": dataset_id}).json()["id"]
    run_id = client.post(base + f"/threads/{thread_id}/runs", headers=owner, json={"question": "Sum Sales"}).json()["id"]
    work = claim(["analysis"])
    path = base + f"/runs/{run_id}"
    assert client.post(path + "/cancel", headers=outsider).status_code == 404
    assert client.post(path + "/cancel", headers=owner).json()["status"] == "cancelled"
    handle(work)
    assert client.get(path + "/result", headers=owner).status_code == 409
    events = client.get(path + "/events", headers=owner).text
    assert events.count("event: run.cancelled") == 1
    assert "run.succeeded" not in events


def test_excel_upload_runs_through_the_private_parser(client):
    from io import BytesIO

    from openpyxl import Workbook

    from axiom.jobs import claim
    from axiom.worker import handle

    book = Workbook(write_only=True)
    sheet = book.create_sheet()
    sheet.append(["Market", "Sales"])
    sheet.append(["East", 40])
    sheet.append(["West", 55])
    buffer = BytesIO()
    book.save(buffer)
    content = buffer.getvalue()
    base, auth = seed_workspace(client)
    dataset = client.post(base + "/uploads", headers=auth,
                          json={"filename": "sales.xlsx", "content_length": len(content)}).json()
    identity = dataset["id"]
    assert client.put(base + f"/uploads/{identity}/bytes", headers=auth, content=content).status_code == 200
    assert client.post(base + f"/uploads/{identity}/complete", headers=auth, json={}).status_code == 202
    handle(claim(["ingest"]))
    observed = client.get(base + f"/dataset-versions/{identity}", headers=auth).json()
    assert observed["status"] == "ready"
    assert observed["profile"]["rows"] == 2
