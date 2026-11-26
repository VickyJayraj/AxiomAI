import asyncio
import csv
import hashlib
import io
import json
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from psycopg import OperationalError
from psycopg.types.json import Jsonb
from psycopg_pool import PoolTimeout
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from . import storage
from .auth import Actor, authenticate, verified_emails
from .config import MAX_UPLOAD, settings
from .contracts import RETAIL_COLUMNS, MetricMapping, Strict
from .db import close_pool, connection, open_pool
from .jobs import ACTIVE, TERMINAL, append, enqueue

cfg = settings()
User = Annotated[Actor, Depends(authenticate)]
Key = Annotated[str | None, Header(alias="Idempotency-Key", min_length=8, max_length=96)]
Limit = Annotated[int, Query(ge=1, le=100)]
BASE = "/v1/workspaces/{wid}"


@asynccontextmanager
async def lifespan(_):
    await run_in_threadpool(open_pool)
    try:
        yield
    finally:
        await run_in_threadpool(close_pool)


app = FastAPI(title="Axiom AI", version="1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=cfg.origins, allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "Last-Event-ID", "X-Dev-User"],
    expose_headers=["X-Request-ID", "Retry-After"],
)


@app.middleware("http")
async def response_headers(request, call_next):
    request.state.request_id = str(uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    if request.url.path.startswith("/v1/"):
        response.headers["Cache-Control"] = "private, no-store"
    elif response.status_code < 400 and request.url.path.startswith("/_next/static/"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        response.headers["Vercel-CDN-Cache-Control"] = "public, s-maxage=31536000"
    elif response.headers.get("Content-Type", "").startswith("text/html"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(HTTPException)
async def http_error(request, error):
    return JSONResponse(
        {"code": f"http_{error.status_code}", "message": str(error.detail), "request_id": request.state.request_id},
        status_code=error.status_code, headers=error.headers,
    )


@app.exception_handler(RequestValidationError)
async def validation_error(request, _):
    return JSONResponse(
        {"code": "invalid_request", "message": "Check the request fields", "request_id": request.state.request_id},
        status_code=422,
    )


@app.exception_handler(OperationalError)
@app.exception_handler(PoolTimeout)
async def database_unavailable(request, _):
    return JSONResponse(
        {"code": "database_unavailable", "message": "Database temporarily unavailable",
         "request_id": request.state.request_id},
        status_code=503, headers={"Retry-After": "3"},
    )


class Name(Strict):
    name: str = Field(min_length=1, max_length=120)

    def clean(self):
        value = self.name.strip()
        if not value:
            raise HTTPException(422, "Enter a name")
        return value


class Upload(Strict):
    filename: str = Field(min_length=1, max_length=180)
    content_length: int = Field(ge=1, le=MAX_UPLOAD)
    existing_dataset_id: UUID | None = None


class Complete(Strict):
    sheet: str | None = Field(default=None, max_length=31)


class NewThread(Strict):
    dataset_id: UUID
    title: str = Field(default="Untitled analysis", min_length=1, max_length=120)


class Question(Strict):
    question: str = Field(min_length=1, max_length=2000)


class Invite(Strict):
    email: str = Field(min_length=3, max_length=254)
    role: Literal["editor", "viewer"]


class AcceptInvite(Strict):
    token: str = Field(min_length=32, max_length=120)


class Role(Strict):
    role: Literal["owner", "editor", "viewer"]


class DashboardUpdate(Strict):
    expected_revision: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    pin_ids: list[UUID] | None = Field(default=None, max_length=100)


class Pin(Strict):
    run_id: UUID
    widget_id: str = Field(min_length=1, max_length=64)


def fail(status, detail):
    raise HTTPException(status, detail, headers={"Retry-After": "5"} if status == 429 else None)


def ensure_user(conn, actor):
    conn.execute("INSERT INTO users(id) VALUES (%s) ON CONFLICT DO NOTHING", (actor.id,))


def membership(conn, wid, actor, allowed=None, *, lock=False):
    if lock:
        conn.execute("SELECT id FROM workspaces WHERE id=%s FOR UPDATE", (wid,))
    row = conn.execute("""
        SELECT w.id,w.name,w.provider_consent_at,m.role
        FROM workspaces w JOIN memberships m ON m.workspace_id=w.id
        WHERE w.id=%s AND m.user_id=%s AND w.deleted_at IS NULL
    """, (wid, actor.id)).fetchone()
    if not row:
        fail(404, "Workspace not found")
    if allowed and row["role"] not in allowed:
        fail(403, "Your workspace role cannot change this resource")
    return {**row, "provider": "groq" if cfg.groq_key.get_secret_value() else None}


def audit(conn, wid, actor, action, rid):
    conn.execute("INSERT INTO audit(workspace_id,actor,action,resource_id) VALUES (%s,%s,%s,%s)",
                 (wid, actor.id, action, rid))


def idempotent(conn, wid, actor, key, operation, body, action):
    fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    if key:
        existing = conn.execute("""
            SELECT fingerprint,response FROM idempotency
            WHERE workspace_id=%s AND actor=%s AND operation=%s AND key=%s
        """, (wid, actor.id, operation, key)).fetchone()
        if existing:
            if existing["fingerprint"] != fingerprint:
                fail(409, "This idempotency key already belongs to a different request")
            return existing["response"]
    result = action()
    if key:
        conn.execute("""
            INSERT INTO idempotency(workspace_id,actor,operation,key,fingerprint,response)
            VALUES (%s,%s,%s,%s,%s,%s)
        """, (wid, actor.id, operation, key, fingerprint, Jsonb(jsonable_encoder(result))))
    return result


def data_row(conn, wid, did):
    item = conn.execute("""
        SELECT * FROM datasets WHERE id=%s AND workspace_id=%s AND status NOT IN ('deleted','deleting')
    """, (did, wid)).fetchone()
    if not item:
        fail(404, "Dataset not found")
    return item


def run_row(conn, wid, rid):
    item = conn.execute("""
        SELECT r.*,j.state AS status,j.error,j.attempt,j.started_at,j.finished_at,d.name AS dataset_name
        FROM runs r JOIN jobs j ON j.subject_id=r.id AND j.workspace_id=r.workspace_id AND j.kind='analysis'
        JOIN datasets d ON d.id=r.dataset_id AND d.workspace_id=r.workspace_id
        WHERE r.id=%s AND r.workspace_id=%s AND d.status='ready'
    """, (rid, wid)).fetchone()
    if not item:
        fail(404, "Analysis not found")
    return item


def safe_dataset(row, *, profile=True):
    keys = ["id", "name", "filename", "status", "size_bytes", "sheet", "error", "created_at", "family_id", "version_number"]
    if profile:
        keys.append("profile")
    return {key: row[key] for key in keys}


def safe_run(row):
    return {key: row[key] for key in (
        "id", "thread_id", "dataset_id", "question", "status", "error", "attempt",
        "created_at", "started_at", "finished_at", "dataset_name",
    )}


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    try:
        with connection() as conn:
            conn.execute("SELECT 1 FROM migrations LIMIT 1")
    except Exception:
        fail(503, "Database or schema unavailable")
    return {"status": "ready"}


@app.get("/app-config")
def app_config(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {
        "clerk_publishable_key": cfg.clerk_publishable_key,
        "upload_mib": cfg.upload_mib,
        "demo_auth": cfg.dev_auth and cfg.env != "production",
    }


@app.get("/v1/workspaces")
def workspaces(actor: User):
    with connection() as conn:
        items = conn.execute("""
            SELECT w.id,w.name,m.role,w.provider_consent_at
            FROM workspaces w JOIN memberships m ON m.workspace_id=w.id
            WHERE m.user_id=%s AND w.deleted_at IS NULL ORDER BY w.created_at,w.id LIMIT 100
        """, (actor.id,)).fetchall()
        provider = "groq" if cfg.groq_key.get_secret_value() else None
        return [{**item, "provider": provider} for item in items]


@app.post("/v1/workspaces", status_code=201)
def create_workspace(body: Name, actor: User):
    wid = uuid4()
    name = body.clean()
    with connection() as conn:
        ensure_user(conn, actor)
        conn.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (actor.id,))
        count = conn.execute("""
            SELECT count(*) AS n FROM workspaces WHERE creator=%s AND deleted_at IS NULL
        """, (actor.id,)).fetchone()["n"]
        if count >= 20:
            fail(429, "Workspace limit reached")
        conn.execute("INSERT INTO workspaces(id,name,creator) VALUES (%s,%s,%s)", (wid, name, actor.id))
        conn.execute("INSERT INTO memberships VALUES (%s,%s,'owner')", (wid, actor.id))
        audit(conn, wid, actor, "workspace.created", wid)
    return {"id": wid, "name": name, "role": "owner", "provider_consent_at": None,
            "provider": "groq" if cfg.groq_key.get_secret_value() else None}


@app.get(BASE)
def workspace(wid: UUID, actor: User):
    with connection() as conn:
        return membership(conn, wid, actor)


@app.patch(BASE)
def rename_workspace(wid: UUID, body: Name, actor: User):
    with connection() as conn:
        row = membership(conn, wid, actor, {"owner"}, lock=True)
        row["name"] = body.clean()
        conn.execute("UPDATE workspaces SET name=%s WHERE id=%s", (row["name"], wid))
        audit(conn, wid, actor, "workspace.renamed", wid)
        return row


@app.post(BASE + "/provider-consent")
def consent(wid: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor, {"owner"}, lock=True)
        conn.execute("UPDATE workspaces SET provider_consent_at=coalesce(provider_consent_at,now()) WHERE id=%s", (wid,))
        audit(conn, wid, actor, "provider.consented", wid)
        return membership(conn, wid, actor)


@app.get(BASE + "/members")
def members(wid: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor, {"owner"})
        return conn.execute(
            "SELECT user_id,role FROM memberships WHERE workspace_id=%s ORDER BY role,user_id LIMIT 100", (wid,),
        ).fetchall()


@app.post(BASE + "/invitations", status_code=201)
def invite(wid: UUID, body: Invite, actor: User):
    email = body.email.casefold().strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        fail(422, "Enter a valid email address")
    token = secrets.token_urlsafe(32)
    iid = uuid4()
    with connection() as conn:
        membership(conn, wid, actor, {"owner"}, lock=True)
        row = conn.execute("""
            INSERT INTO invitations(id,workspace_id,recipient,token_hash,role)
            VALUES (%s,%s,%s,%s,%s) RETURNING id,expires_at
        """, (iid, wid, email, hashlib.sha256(token.encode()).hexdigest(), body.role)).fetchone()
        audit(conn, wid, actor, "invitation.created", iid)
    return {**row, "token": token}


@app.post("/v1/invitations/accept")
def accept_invite(body: AcceptInvite, actor: User):
    emails = verified_emails(actor)
    token_hash = hashlib.sha256(body.token.encode()).hexdigest()
    with connection() as conn:
        invite_row = conn.execute(
            "SELECT workspace_id FROM invitations WHERE token_hash=%s", (token_hash,),
        ).fetchone()
        if not invite_row:
            fail(404, "This invitation is unavailable")
        wid = invite_row["workspace_id"]
        workspace_row = conn.execute(
            "SELECT id,name FROM workspaces WHERE id=%s AND deleted_at IS NULL FOR UPDATE", (wid,),
        ).fetchone()
        row = conn.execute("""
            SELECT * FROM invitations WHERE token_hash=%s AND used_at IS NULL AND expires_at>now() FOR UPDATE
        """, (token_hash,)).fetchone()
        if not workspace_row or not row or row["recipient"] not in emails:
            fail(404, "This invitation is unavailable for your account")
        ensure_user(conn, actor)
        conn.execute("INSERT INTO memberships VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (wid, actor.id, row["role"]))
        conn.execute("UPDATE invitations SET used_at=now() WHERE id=%s", (row["id"],))
        audit(conn, wid, actor, "invitation.accepted", row["id"])
        return membership(conn, wid, actor)


@app.delete(BASE + "/invitations/{iid}", status_code=204)
def revoke_invite(wid: UUID, iid: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor, {"owner"}, lock=True)
        conn.execute("DELETE FROM invitations WHERE id=%s AND workspace_id=%s AND used_at IS NULL", (iid, wid))
        audit(conn, wid, actor, "invitation.revoked", iid)
    return Response(status_code=204)


def change_member(wid, user_id, role, actor):
    with connection() as conn:
        membership(conn, wid, actor, {"owner"}, lock=True)
        current = conn.execute("SELECT role FROM memberships WHERE workspace_id=%s AND user_id=%s",
                               (wid, user_id)).fetchone()
        if not current:
            fail(404, "Member not found")
        if current["role"] == "owner" and role != "owner":
            count = conn.execute("""
                SELECT count(*) AS n FROM memberships WHERE workspace_id=%s AND role='owner'
            """, (wid,)).fetchone()["n"]
            if count == 1:
                fail(409, "A workspace must retain an owner")
        if role is None:
            conn.execute("DELETE FROM memberships WHERE workspace_id=%s AND user_id=%s", (wid, user_id))
        else:
            conn.execute("UPDATE memberships SET role=%s WHERE workspace_id=%s AND user_id=%s", (role, wid, user_id))
        audit(conn, wid, actor, "membership.changed", wid)


@app.patch(BASE + "/members/{user_id}")
def patch_member(wid: UUID, user_id: str, body: Role, actor: User):
    change_member(wid, user_id, body.role, actor)
    return {"user_id": user_id, "role": body.role}


@app.delete(BASE + "/members/{user_id}", status_code=204)
def remove_member(wid: UUID, user_id: str, actor: User):
    change_member(wid, user_id, None, actor)
    return Response(status_code=204)


@app.get(BASE + "/datasets")
def datasets(wid: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor)
        rows = conn.execute("""
            SELECT id,name,filename,status,size_bytes,sheet,error,created_at,family_id,version_number
            FROM datasets WHERE workspace_id=%s AND status NOT IN ('deleted','deleting')
            ORDER BY created_at DESC,id DESC LIMIT 100
        """, (wid,)).fetchall()
    return [safe_dataset(row, profile=False) for row in rows]


@app.get(BASE + "/dataset-versions/{did}")
def dataset(wid: UUID, did: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor)
        return safe_dataset(data_row(conn, wid, did))


def create_upload(conn, wid, actor, body, *, identity=None):
    if body.content_length > cfg.upload_limit:
        fail(413, f"Uploads are limited to {cfg.upload_mib} MiB")
    filename = Path(body.filename.replace("\\", "/")).name
    if Path(filename).suffix.lower() not in {".csv", ".xlsx"} or "\x00" in filename:
        fail(415, "Choose a CSV or XLSX file")
    usage = conn.execute("""
        SELECT count(*) AS n,coalesce(sum(size_bytes),0) AS bytes FROM datasets
        WHERE workspace_id=%s AND status NOT IN ('deleted','deleting')
    """, (wid,)).fetchone()
    if usage["n"] >= 20 or usage["bytes"] + body.content_length > 1024**3:
        fail(429, "Workspace dataset storage limit reached")
    identity = identity or uuid4()
    family, version, name = identity, 1, Path(filename).stem
    if body.existing_dataset_id:
        prior = data_row(conn, wid, body.existing_dataset_id)
        if prior["status"] != "ready":
            fail(409, "Choose a ready dataset to create a new version")
        family, name = prior["family_id"], prior["name"]
        version = conn.execute("""
            SELECT max(version_number)+1 AS version FROM datasets WHERE family_id=%s AND workspace_id=%s
        """, (family, wid)).fetchone()["version"]
    item = conn.execute("""
        INSERT INTO datasets(id,workspace_id,creator,name,filename,size_bytes,status,family_id,version_number)
        VALUES(%s,%s,%s,%s,%s,%s,'awaiting_upload',%s,%s) RETURNING *
    """, (identity, wid, actor.id, name, filename, body.content_length, family, version)).fetchone()
    audit(conn, wid, actor, "dataset.upload_opened", item["id"])
    return safe_dataset(item)


@app.post(BASE + "/uploads", status_code=201)
def uploads(wid: UUID, body: Upload, actor: User, key: Key = None):
    with connection() as conn:
        membership(conn, wid, actor, {"owner", "editor"}, lock=True)
        return idempotent(conn, wid, actor, key, "upload", body.model_dump(mode="json"),
                          lambda: create_upload(conn, wid, actor, body))


def upload_check(wid, did, actor):
    with connection() as conn:
        role = membership(conn, wid, actor, {"owner", "editor"})["role"]
        item = data_row(conn, wid, did)
        if role != "owner" and item["creator"] != actor.id:
            fail(403, "Only the uploader can change this upload")
        if item["status"] not in {"awaiting_upload", "uploaded"} or item["upload_expires_at"].timestamp() < time.time():
            fail(409, "This upload is closed")
        return item


def commit_upload(wid, did, actor, path):
    key = f"{wid}/{did}/source-{uuid4()}"
    sha = storage.digest(path)
    if path.stat().st_size < 1:
        fail(422, "The file is empty")
    saved = False
    with connection() as conn:
        member = membership(conn, wid, actor, {"owner", "editor"}, lock=True)
        row = data_row(conn, wid, did)
        if member["role"] != "owner" and row["creator"] != actor.id:
            fail(403, "Only the uploader can change this upload")
        if row["status"] == "uploaded":
            if row["source_sha"] == sha:
                return {"id": did, "status": "uploaded"}
            fail(409, "Another file was already committed to this session")
        if row["status"] != "awaiting_upload" or row["upload_expires_at"].timestamp() < time.time():
            fail(409, "This upload is closed")
    try:
        storage.put(path, key)
        with connection() as conn:
            membership(conn, wid, actor, {"owner", "editor"}, lock=True)
            row = data_row(conn, wid, did)
            if row["status"] == "uploaded" and row["source_sha"] == sha:
                return {"id": did, "status": "uploaded"}
            change = conn.execute("""
                UPDATE datasets SET status='uploaded',source_key=%s,source_sha=%s
                WHERE id=%s AND workspace_id=%s AND status='awaiting_upload' AND upload_expires_at>now()
                RETURNING id
            """, (key, sha, did, wid)).fetchone()
            if not change:
                fail(409, "A concurrent request closed this upload")
        saved = True
    finally:
        if not saved:
            storage.delete(key)
    return {"id": did, "status": "uploaded"}


@app.put(BASE + "/uploads/{did}/bytes")
async def upload_bytes(wid: UUID, did: UUID, actor: User, request: Request):
    row = await run_in_threadpool(upload_check, wid, did, actor)
    declared = request.headers.get("content-length", "")
    if not declared.isdecimal() or int(declared) != row["size_bytes"]:
        fail(400, "Content-Length must match the upload session")
    with TemporaryDirectory(prefix="axiom-upload-") as temp:
        file = Path(temp) / "source"
        count = 0
        with file.open("wb") as output:
            async for chunk in request.stream():
                count += len(chunk)
                if count > row["size_bytes"] or count > cfg.upload_limit:
                    fail(413, "File is larger than the declared limit")
                output.write(chunk)
        if count != row["size_bytes"]:
            fail(400, "Upload ended before the complete file arrived")
        with file.open("rb") as source:
            signature = source.read(4)
        if row["filename"].lower().endswith(".xlsx") != (signature == b"PK\x03\x04"):
            fail(415, "File contents do not match the selected format")
        return await run_in_threadpool(commit_upload, wid, did, actor, file)


def seal_upload(conn, wid, did, actor, sheet, role):
    row = data_row(conn, wid, did)
    if row["creator"] != actor.id and role != "owner":
        fail(403, "Only the uploader can complete this upload")
    if row["status"] not in {"uploaded", "queued", "processing", "ready"}:
        fail(409, "Upload bytes before completing the session")
    if row["status"] == "uploaded":
        if row["upload_expires_at"].timestamp() < time.time():
            fail(409, "This upload has expired")
        conn.execute("UPDATE datasets SET status='queued',sheet=%s WHERE id=%s", (sheet, did))
        enqueue(conn, wid, "ingest", did)
    return {"id": did, "status": "queued" if row["status"] == "uploaded" else row["status"]}


@app.post(BASE + "/uploads/{did}/complete", status_code=202)
def complete(wid: UUID, did: UUID, body: Complete, actor: User, key: Key = None):
    with connection() as conn:
        role = membership(conn, wid, actor, {"owner", "editor"}, lock=True)["role"]
        return idempotent(conn, wid, actor, key, f"complete:{did}", body.model_dump(),
                          lambda: seal_upload(conn, wid, did, actor, body.sheet, role))


def existing_demo(conn, wid, sha):
    return conn.execute("""
        SELECT id,status FROM datasets WHERE workspace_id=%s AND source_sha=%s
        AND status IN ('queued','processing','ready') ORDER BY created_at DESC LIMIT 1
    """, (wid, sha)).fetchone()


@app.post(BASE + "/demo", status_code=202)
def demo(wid: UUID, actor: User):
    path = cfg.demo_file
    if not path.is_file():
        fail(503, "The sample is unavailable")
    sha = storage.digest(path)
    roles = {"owner", "editor"}
    with connection() as conn:
        membership(conn, wid, actor, roles)
        existing = existing_demo(conn, wid, sha)
        if existing:
            return existing

    did = uuid4()
    key = f"{wid}/{did}/source-{uuid4()}"
    committed = False
    try:
        storage.put(path, key)
        with connection() as conn:
            membership(conn, wid, actor, roles, lock=True)
            existing = existing_demo(conn, wid, sha)
            if existing:
                return existing
            create_upload(conn, wid, actor, Upload(
                filename="Retail sales sample.csv", content_length=path.stat().st_size,
            ), identity=did)
            conn.execute("""
                UPDATE datasets SET status='queued',source_key=%s,source_sha=%s WHERE id=%s AND workspace_id=%s
            """, (key, sha, did, wid))
            enqueue(conn, wid, "ingest", did)
        committed = True
    finally:
        if not committed:
            storage.delete(key)
    return {"id": did, "status": "queued"}


def cancel_locked(conn, rid):
    changed = conn.execute("""
        UPDATE jobs SET state='cancelled',lease_until=NULL,finished_at=now(),fence=fence+1
        WHERE subject_id=%s AND kind='analysis' AND state=ANY(%s) RETURNING attempt
    """, (rid, list(ACTIVE))).fetchone()
    if changed:
        conn.execute("UPDATE runs SET cancelled_at=now() WHERE id=%s", (rid,))
        append(conn, rid, "run.cancelled", changed["attempt"], {"message": "Analysis cancelled"})


def tombstone(conn, wid, did):
    conn.execute("UPDATE datasets SET status='deleting' WHERE id=%s AND workspace_id=%s", (did, wid))
    conn.execute("UPDATE workspaces SET dashboard_revision=dashboard_revision+1 WHERE id=%s", (wid,))
    conn.execute("""
      UPDATE jobs SET state='cancelled',lease_until=NULL,finished_at=now(),fence=fence+1
      WHERE workspace_id=%s AND kind='ingest' AND subject_id=%s AND state=ANY(%s)
    """, (wid, did, list(ACTIVE)))
    for item in conn.execute("SELECT id FROM runs WHERE dataset_id=%s AND workspace_id=%s", (did, wid)).fetchall():
        cancel_locked(conn, item["id"])
    enqueue(conn, wid, "delete", did)


@app.delete(BASE + "/dataset-versions/{did}", status_code=202)
def remove_dataset(wid: UUID, did: UUID, actor: User):
    with connection() as conn:
        role = membership(conn, wid, actor, {"owner", "editor"}, lock=True)["role"]
        item = data_row(conn, wid, did)
        if role != "owner" and (item["creator"] != actor.id or conn.execute(
            "SELECT 1 FROM threads WHERE dataset_id=%s LIMIT 1", (did,),
        ).fetchone()):
            fail(403, "Only an owner can remove a referenced dataset")
        tombstone(conn, wid, did)
        audit(conn, wid, actor, "dataset.deleted", did)
    return {"id": did, "status": "deleting"}


@app.delete(BASE, status_code=202)
def remove_workspace(wid: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor, {"owner"}, lock=True)
        for item in conn.execute("""
            SELECT id FROM datasets WHERE workspace_id=%s AND status NOT IN ('deleting','deleted')
        """, (wid,)).fetchall():
            tombstone(conn, wid, item["id"])
        conn.execute("UPDATE workspaces SET deleted_at=now() WHERE id=%s", (wid,))
        conn.execute("DELETE FROM invitations WHERE workspace_id=%s", (wid,))
        audit(conn, wid, actor, "workspace.deleted", wid)
    return {"id": wid, "status": "deleting"}


@app.get(BASE + "/threads")
def threads(wid: UUID, actor: User, limit: Limit = 50):
    with connection() as conn:
        membership(conn, wid, actor)
        return conn.execute("""
            SELECT t.id,t.dataset_id,t.title,t.created_at FROM threads t JOIN datasets d ON d.id=t.dataset_id
            WHERE t.workspace_id=%s AND d.status='ready' ORDER BY t.created_at DESC,t.id DESC LIMIT %s
        """, (wid, limit)).fetchall()


@app.post(BASE + "/threads", status_code=201)
def create_thread(wid: UUID, body: NewThread, actor: User, key: Key = None):
    def create():
        if data_row(conn, wid, body.dataset_id)["status"] != "ready":
            fail(409, "The dataset is still processing")
        return conn.execute("""
            INSERT INTO threads(id,workspace_id,dataset_id,creator,title) VALUES (%s,%s,%s,%s,%s)
            RETURNING id,dataset_id,title,created_at
        """, (uuid4(), wid, body.dataset_id, actor.id, body.title.strip() or "Untitled analysis")).fetchone()
    with connection() as conn:
        membership(conn, wid, actor, {"owner", "editor"}, lock=True)
        return idempotent(conn, wid, actor, key, "thread", body.model_dump(mode="json"), create)


@app.get(BASE + "/threads/{tid}/runs")
def thread_runs(wid: UUID, tid: UUID, actor: User, limit: Limit = 50):
    with connection() as conn:
        membership(conn, wid, actor)
        rows = conn.execute("""
            SELECT r.id,r.thread_id,r.dataset_id,r.question,r.created_at,
                   j.state AS status,j.error,j.attempt,j.started_at,j.finished_at,d.name AS dataset_name
            FROM runs r JOIN jobs j ON j.subject_id=r.id AND j.kind='analysis' AND j.workspace_id=r.workspace_id
            JOIN datasets d ON d.id=r.dataset_id AND d.workspace_id=r.workspace_id
            WHERE r.workspace_id=%s AND r.thread_id=%s AND d.status='ready'
            ORDER BY r.created_at DESC,r.id DESC LIMIT %s
        """, (wid, tid, limit)).fetchall()
    return [safe_run(row) for row in rows]


@app.post(BASE + "/threads/{tid}/runs", status_code=202)
def create_run(wid: UUID, tid: UUID, body: Question, actor: User, key: Key = None):
    question = body.question.strip()
    if not question:
        fail(422, "Enter a question")
    def start():
        thread = conn.execute("SELECT * FROM threads WHERE id=%s AND workspace_id=%s", (tid, wid)).fetchone()
        if not thread:
            fail(404, "Analysis thread not found")
        item = data_row(conn, wid, thread["dataset_id"])
        if item["status"] != "ready":
            fail(409, "The dataset is still processing")
        active = conn.execute("""
            SELECT count(*) AS n,count(*) FILTER(WHERE r.thread_id=%s) AS in_thread
            FROM jobs j JOIN runs r ON r.id=j.subject_id
            WHERE j.workspace_id=%s AND j.kind='analysis' AND j.state=ANY(%s)
        """, (tid, wid, list(ACTIVE))).fetchone()
        if active["in_thread"]:
            fail(409, "This thread already has a running analysis")
        if active["n"] >= 2:
            fail(429, "This workspace already has two active analyses")
        profile = conn.execute("""
            SELECT id FROM metric_profiles WHERE dataset_id=%s AND workspace_id=%s ORDER BY revision DESC LIMIT 1
        """, (item["id"], wid)).fetchone()
        rid = uuid4()
        conn.execute("""
            INSERT INTO runs(id,workspace_id,dataset_id,thread_id,actor,question,metric_profile_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
        """, (rid, wid, item["id"], tid, actor.id, question, profile["id"] if profile else None))
        if thread["title"] == "Untitled analysis":
            conn.execute("UPDATE threads SET title=%s WHERE id=%s", (question[:80], tid))
        enqueue(conn, wid, "analysis", rid)
        append(conn, rid, "run.queued", 0, {"message": "Waiting for an analysis worker"})
        return safe_run(run_row(conn, wid, rid))
    with connection() as conn:
        membership(conn, wid, actor, {"owner", "editor"}, lock=True)
        return idempotent(conn, wid, actor, key, f"run:{tid}", {"question": question}, start)


@app.get(BASE + "/runs/{rid}")
def run(wid: UUID, rid: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor)
        return safe_run(run_row(conn, wid, rid))


@app.post(BASE + "/runs/{rid}/cancel")
def cancel(wid: UUID, rid: UUID, actor: User):
    with connection() as conn:
        member = membership(conn, wid, actor, {"owner", "editor"}, lock=True)
        item = run_row(conn, wid, rid)
        if member["role"] != "owner" and item["actor"] != actor.id:
            fail(403, "You can cancel only your own analysis")
        cancel_locked(conn, rid)
        return safe_run(run_row(conn, wid, rid))


@app.get(BASE + "/runs/{rid}/result")
def result(wid: UUID, rid: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor)
        item = run_row(conn, wid, rid)
        if item["result"] is None:
            fail(409, f"No published report is available for a {item['status']} run")
        return item["result"]


def event_batch(wid, rid, actor, cursor):
    with connection() as conn:
        membership(conn, wid, actor)
        item = run_row(conn, wid, rid)
        events = conn.execute("""
            SELECT seq,event,attempt,payload,at FROM run_events
            WHERE run_id=%s AND seq>%s ORDER BY seq LIMIT 100
        """, (rid, cursor)).fetchall()
        return events, item["status"]


@app.get(BASE + "/runs/{rid}/events")
async def events(wid: UUID, rid: UUID, actor: User, request: Request, last_event_id: str = Header("0")):
    if not last_event_id.isdecimal() or len(last_event_id) > 8:
        fail(400, "Invalid event cursor")
    cursor = int(last_event_id)
    initial, status = await run_in_threadpool(event_batch, wid, rid, actor, cursor)

    async def stream():
        nonlocal cursor
        batch, current = initial, status
        last_sent = time.monotonic()
        while time.time() < actor.expires_at and not await request.is_disconnected():
            for event in batch:
                cursor = event["seq"]
                envelope = {"v": 1, "run_id": str(rid), **jsonable_encoder(event)}
                yield f"id: {cursor}\nevent: {event['event']}\ndata: {json.dumps(envelope)}\n\n"
                last_sent = time.monotonic()
            if current in TERMINAL and len(batch) < 100:
                return
            if time.monotonic() - last_sent >= 10:
                yield ": heartbeat\n\n"
                last_sent = time.monotonic()
            await asyncio.sleep(0.5)
            try:
                batch, current = await run_in_threadpool(event_batch, wid, rid, actor, cursor)
            except (HTTPException, OperationalError, PoolTimeout):
                return
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


def widget_from(item, key):
    result = item["result"] or {}
    found = next((widget for widget in result.get("widgets", []) if widget["id"] == key), None)
    if not found:
        fail(404, "Result component not found")
    return found


@app.get(BASE + "/runs/{rid}/evidence/{widget_id}")
def evidence(wid: UUID, rid: UUID, widget_id: str, actor: User, format: Literal["json", "csv"] = "json"):
    with connection() as conn:
        membership(conn, wid, actor)
        item = run_row(conn, wid, rid)
        widget = widget_from(item, widget_id)
    facts = item["result"]["evidence"]
    if format == "json":
        return {"widget": widget, "dataset": item["dataset_name"], "query": facts.get("query"),
                "plan": item["plan"], "validated": True}
    rows = widget.get("rows") or widget.get("cards") or []
    fields = list(dict.fromkeys(key for row in rows for key in row))
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writerow({key: escape_cell(key) for key in fields})
    for row in rows:
        writer.writerow({key: escape_cell(value) for key, value in row.items()})
    return Response(output.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="axiom-evidence.csv"'})


def escape_cell(value):
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))):
        if not re.fullmatch(r"-?\d+\.\d+", value):
            return "'" + value
    return value


@app.get(BASE + "/dashboard")
def dashboard(wid: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor)
        items = conn.execute("""
            SELECT p.id,p.run_id,p.widget_id,p.created_at,r.result,d.name AS dataset_name
            FROM pins p JOIN runs r ON r.id=p.run_id AND r.workspace_id=p.workspace_id
            JOIN datasets d ON d.id=r.dataset_id AND d.workspace_id=r.workspace_id
            WHERE p.workspace_id=%s AND d.status='ready' ORDER BY p.position,p.created_at DESC,p.id LIMIT 100
        """, (wid,)).fetchall()
        return [{key: row[key] for key in ("id", "run_id", "dataset_name", "created_at")} |
                {"widget": widget_from(row, row["widget_id"])} for row in items]


@app.post(BASE + "/dashboard/pins", status_code=201)
def pin(wid: UUID, body: Pin, actor: User):
    with connection() as conn:
        membership(conn, wid, actor, {"owner", "editor"}, lock=True)
        widget_from(run_row(conn, wid, body.run_id), body.widget_id)
        current = conn.execute("SELECT id FROM pins WHERE workspace_id=%s AND run_id=%s AND widget_id=%s",
                               (wid, body.run_id, body.widget_id)).fetchone()
        if current:
            return current
        if conn.execute("SELECT count(*) AS n FROM pins WHERE workspace_id=%s", (wid,)).fetchone()["n"] >= 100:
            fail(429, "Dashboard pin limit reached")
        result = conn.execute("""
            INSERT INTO pins(id,workspace_id,run_id,widget_id,position)
            SELECT %s,%s,%s,%s,coalesce(max(position),-1)+1 FROM pins WHERE workspace_id=%s
            RETURNING id
        """, (uuid4(), wid, body.run_id, body.widget_id, wid)).fetchone()
        conn.execute("UPDATE workspaces SET dashboard_revision=dashboard_revision+1 WHERE id=%s", (wid,))
        audit(conn, wid, actor, "dashboard.pinned", result["id"])
        return result


@app.delete(BASE + "/dashboard/pins/{pid}", status_code=204)
def unpin(wid: UUID, pid: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor, {"owner", "editor"}, lock=True)
        deleted = conn.execute("DELETE FROM pins WHERE id=%s AND workspace_id=%s RETURNING id", (pid, wid)).fetchone()
        if deleted:
            conn.execute("UPDATE workspaces SET dashboard_revision=dashboard_revision+1 WHERE id=%s", (wid,))
            audit(conn, wid, actor, "dashboard.unpinned", pid)
    return Response(status_code=204)


@app.get(BASE + "/dataset-versions/{did}/metric-profiles")
def metric_profiles(wid: UUID, did: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor)
        data_row(conn, wid, did)
        return conn.execute('''
            SELECT id,revision,mapping,created_at FROM metric_profiles
            WHERE dataset_id=%s AND workspace_id=%s ORDER BY revision DESC LIMIT 100
        ''', (did, wid)).fetchall()


@app.post(BASE + "/dataset-versions/{did}/metric-profiles", status_code=201)
def create_metric_profile(wid: UUID, did: UUID, body: MetricMapping, actor: User, key: Key = None):
    with connection() as conn:
        membership(conn, wid, actor, {"owner", "editor"}, lock=True)

        def create():
            dataset = data_row(conn, wid, did)
            if dataset["status"] != "ready":
                fail(409, "The dataset is still processing")
            cols = {item["key"]: item["type"] for item in dataset["profile"]["columns"]}
            mapping = body.mapping
            if set(mapping) != RETAIL_COLUMNS or len(set(mapping.values())) != len(mapping):
                fail(422, "Map every retail field to a distinct dataset column")
            text_fields = {"order_line_id", "region", "category", "channel", "currency"}
            for role, key in mapping.items():
                wanted = "date" if role == "order_date" else "text" if role in text_fields else "integer"
                actual = cols.get(key)
                if actual != wanted and not (role == "order_line_id" and actual == "integer"):
                    fail(422, f"{role} requires a {wanted} column")
            revision = conn.execute(
                "SELECT coalesce(max(revision),0)+1 AS revision FROM metric_profiles WHERE dataset_id=%s", (did,),
            ).fetchone()["revision"]
            row = conn.execute('''
                INSERT INTO metric_profiles(id,workspace_id,dataset_id,revision,mapping,creator)
                VALUES(%s,%s,%s,%s,%s,%s) RETURNING id,revision,mapping,created_at
            ''', (uuid4(), wid, did, revision, Jsonb(mapping), actor.id)).fetchone()
            audit(conn, wid, actor, "profile.created", row["id"])
            return row
        return idempotent(conn, wid, actor, key, f"profile:{did}", body.model_dump(), create)


def dashboard_metadata(conn, wid):
    return conn.execute(
        "SELECT dashboard_title AS name,dashboard_revision AS revision FROM workspaces WHERE id=%s", (wid,),
    ).fetchone()


@app.get(BASE + "/dashboard/settings")
def dashboard_settings(wid: UUID, actor: User):
    with connection() as conn:
        membership(conn, wid, actor)
        return dashboard_metadata(conn, wid)


@app.patch(BASE + "/dashboard")
def update_dashboard(wid: UUID, body: DashboardUpdate, actor: User):
    with connection() as conn:
        membership(conn, wid, actor, {"owner", "editor"}, lock=True)
        current = dashboard_metadata(conn, wid)
        if current["revision"] != body.expected_revision:
            fail(409, "The dashboard changed. Reload it and try again.")
        title = current["name"] if body.name is None else body.name.strip()
        if not title:
            fail(422, "Enter a dashboard name")
        if body.pin_ids is not None:
            ids = {row["id"] for row in conn.execute('''
                SELECT p.id FROM pins p JOIN runs r ON r.id=p.run_id AND r.workspace_id=p.workspace_id
                JOIN datasets d ON d.id=r.dataset_id AND d.workspace_id=r.workspace_id
                WHERE p.workspace_id=%s AND d.status='ready'
            ''', (wid,)).fetchall()}
            if ids != set(body.pin_ids) or len(ids) != len(body.pin_ids):
                fail(409, "The submitted order must include each available pin once")
            for position, pin_id in enumerate(body.pin_ids):
                conn.execute("UPDATE pins SET position=%s WHERE id=%s AND workspace_id=%s",
                             (position, pin_id, wid))
        conn.execute('''
            UPDATE workspaces SET dashboard_title=%s,dashboard_revision=dashboard_revision+1 WHERE id=%s
        ''', (title, wid))
        audit(conn, wid, actor, "dashboard.updated", wid)
        return dashboard_metadata(conn, wid)


if (cfg.web_dir / "index.html").is_file():
    app.frontend("/", directory=cfg.web_dir)
