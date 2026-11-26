import argparse
import logging
import signal
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from uuid import uuid4

from psycopg import OperationalError
from psycopg.types.json import Jsonb
from psycopg_pool import PoolTimeout

from . import storage
from .config import MAX_CANONICAL, MAX_UPLOAD, settings
from .contracts import Plan
from .db import close_pool, connection, open_pool
from .flow import build_flow
from .jobs import LostLease, append, claim, emit, guard, guard_workspace, sweep, update_state
from .runner import invoke

logger = logging.getLogger("axiom.worker")


def heartbeat(work, done):
    while not done.wait(10):
        try:
            with connection() as conn:
                changed = conn.execute("""
                    UPDATE jobs SET lease_until=now()+interval '45 seconds'
                    WHERE id=%s AND fence=%s AND state='running' AND lease_until>now()
                    RETURNING id
                """, (work["id"], work["fence"])).fetchone()
                if changed is None:
                    return
        except Exception:
            logger.warning("Could not renew job lease", extra={"job": str(work["id"])})


def ingest(work, path):
    identity = work["subject_id"]
    with connection() as conn:
        guard_workspace(conn, work)
        guard(conn, work)
        dataset = conn.execute("""
            UPDATE datasets SET status='processing'
            WHERE id=%s AND workspace_id=%s AND status IN ('queued','processing') RETURNING *
        """, (identity, work["workspace_id"])).fetchone()
    if not dataset:
        raise LostLease()
    source, output = path / "source", path / "canonical"
    storage.get(dataset["source_key"], source, MAX_UPLOAD, dataset["source_sha"])
    profile = invoke(source, {"operation": "ingest", "filename": dataset["filename"], "sheet": dataset["sheet"]}, output)
    key = f'{work["workspace_id"]}/{identity}/canonical-{uuid4()}.parquet'
    sha = storage.digest(output)
    storage.put(output, key)
    committed = False
    try:
        with connection() as conn:
            guard_workspace(conn, work)
            guard(conn, work)
            changed = conn.execute("""
                UPDATE datasets SET status='ready',canonical_key=%s,canonical_sha=%s,profile=%s,sheet=%s,error=NULL
                WHERE id=%s AND status='processing' RETURNING id
            """, (key, sha, Jsonb(profile), profile["sheet"], identity)).fetchone()
            if not changed:
                raise LostLease()
            update_state(conn, work, "succeeded")
        committed = True
    finally:
        if not committed:
            storage.delete(key)


def check_analysis_access(conn, work):
    allowed = conn.execute("""
        SELECT 1
        FROM runs r
        JOIN datasets d ON d.id=r.dataset_id AND d.workspace_id=r.workspace_id
        JOIN memberships m ON m.workspace_id=r.workspace_id AND m.user_id=r.actor
        WHERE r.id=%s AND r.workspace_id=%s AND d.status='ready' AND m.role<>'viewer'
    """, (work["subject_id"], work["workspace_id"])).fetchone()
    if allowed:
        return True
    update_state(conn, work, "cancelled")
    append(conn, work["subject_id"], "run.cancelled", work["attempt"],
           {"message": "Workspace access changed."})
    return False


def reserve_provider(work, phase):
    workspace, run = work["workspace_id"], work["subject_id"]
    reservation = 22_000
    with connection() as conn:
        active = guard_workspace(conn, work)
        guard(conn, work)
        permitted = check_analysis_access(conn, work)
        if permitted:
            if not active["provider_consent_at"]:
                raise ValueError("Provider processing needs owner consent")
            totals = conn.execute("""
                SELECT coalesce(sum(coalesce(actual_tokens,reserved_tokens))
                    FILTER(WHERE created_at>=date_trunc('day',now(),'UTC')),0) AS cost,
                    count(*) FILTER(WHERE run_id=%s) AS calls
                FROM provider_usage WHERE workspace_id=%s
                  AND (run_id=%s OR created_at>=date_trunc('day',now(),'UTC'))
            """, (run, workspace, run)).fetchone()
            if totals["calls"] >= 4 or totals["cost"] + reservation > settings().provider_daily_tokens:
                raise ValueError("Provider budget is exhausted")
            number = totals["calls"] + 1
            conn.execute("""
                INSERT INTO provider_usage(workspace_id,run_id,call_no,phase,reserved_tokens)
                VALUES (%s,%s,%s,%s,%s)
            """, (workspace, run, number, phase, reservation))
    if not permitted:
        raise LostLease()

    def settle(actual):
        with connection() as conn:
            conn.execute("UPDATE provider_usage SET actual_tokens=%s WHERE run_id=%s AND call_no=%s",
                         (actual, run, number))
        emit(work, phase, f"Provider used {actual} tokens" if actual is not None else "Provider usage unavailable",
             event="stage.completed")
    return settle


def safe_json_numbers(value):
    if isinstance(value, dict):
        return {key: safe_json_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [safe_json_numbers(item) for item in value]
    if isinstance(value, int) and abs(value) > 2**53 - 1:
        return str(value)
    return value


def analyze(work, path):
    wid, rid = work["workspace_id"], work["subject_id"]
    with connection() as conn:
        guard_workspace(conn, work)
        guard(conn, work)
        run = conn.execute("""
            SELECT r.*,d.canonical_key,d.canonical_sha,d.profile,m.mapping
            FROM runs r JOIN datasets d ON d.id=r.dataset_id AND d.workspace_id=r.workspace_id
            LEFT JOIN metric_profiles m ON m.id=r.metric_profile_id
            WHERE r.id=%s AND r.workspace_id=%s AND d.status='ready'
        """, (rid, wid)).fetchone()
        if not run:
            raise LostLease()
        if not check_analysis_access(conn, work):
            return
        previous = conn.execute("""
            SELECT plan FROM runs WHERE thread_id=%s AND workspace_id=%s AND id<>%s AND result IS NOT NULL
            ORDER BY created_at DESC LIMIT 1
        """, (run["thread_id"], wid, rid)).fetchone()
        append(conn, rid, "run.started", work["attempt"], {"message": "Analysis started"})
    source = path / "source"
    deadline = work["started_at"].timestamp() + 180
    storage.get(run["canonical_key"], source, MAX_CANONICAL, run["canonical_sha"])
    profile = {key: value for key, value in run["profile"].items() if key != "preview"}

    def progress(*args, **kwargs):
        if time.time() > deadline:
            raise ValueError("Analysis time limit exceeded")
        emit(work, *args, **kwargs)

    def execute_plan(plan):
        return invoke(source, {"operation": "analyze", "plan": plan.model_dump(mode="json"),
                               "profile": profile, "mapping": run["mapping"]})

    graph = build_flow(
        profile, execute_plan, progress, lambda phase: reserve_provider(work, phase),
        previous=Plan.model_validate(previous["plan"]) if previous and previous["plan"] else None,
        mapping=run["mapping"],
    )
    result = graph.invoke({"question": run["question"]}, config={"recursion_limit": 16})
    with connection() as conn:
        guard_workspace(conn, work)
        guard(conn, work)
        if not check_analysis_access(conn, work):
            return
        conn.execute("UPDATE runs SET result=%s,plan=%s WHERE id=%s AND workspace_id=%s",
                     (Jsonb(safe_json_numbers(result["report"])), Jsonb(result["plan"].model_dump(mode="json")), rid, wid))
        update_state(conn, work, "succeeded")
        append(conn, rid, "run.succeeded", work["attempt"], {"message": "Analysis complete",
                                                            "outcome": result["report"]["outcome"]})


def delete_dataset(work, _):
    with connection() as conn:
        guard_workspace(conn, work)
        guard(conn, work)
        dataset = conn.execute("SELECT * FROM datasets WHERE id=%s AND workspace_id=%s",
                               (work["subject_id"], work["workspace_id"])).fetchone()
    storage.delete(dataset["source_key"])
    storage.delete(dataset["canonical_key"])
    with connection() as conn:
        guard_workspace(conn, work)
        guard(conn, work)
        conn.execute("DELETE FROM jobs WHERE kind='analysis' AND subject_id IN (SELECT id FROM runs WHERE dataset_id=%s)",
                     (dataset["id"],))
        conn.execute("DELETE FROM runs WHERE dataset_id=%s", (dataset["id"],))
        conn.execute("DELETE FROM threads WHERE dataset_id=%s", (dataset["id"],))
        conn.execute("DELETE FROM metric_profiles WHERE dataset_id=%s", (dataset["id"],))
        conn.execute("""
            UPDATE datasets SET status='deleted',source_key=NULL,canonical_key=NULL,profile=NULL,
              source_sha=NULL,canonical_sha=NULL,sheet=NULL WHERE id=%s AND status='deleting'
        """, (dataset["id"],))
        update_state(conn, work, "succeeded")


def handle(work):
    done = Event()
    thread = Thread(target=heartbeat, args=(work, done), daemon=True)
    thread.start()
    try:
        with TemporaryDirectory(prefix="axiom-job-") as directory:
            handlers = {"analysis": analyze, "ingest": ingest, "delete": delete_dataset}
            handlers[work["kind"]](work, Path(directory))
    except LostLease:
        return
    except Exception as error:
        permanent = isinstance(error, ValueError)
        message = str(error)[:200] if permanent else "A dependency could not complete the operation"
        try:
            with connection() as conn:
                guard_workspace(conn, work)
                guard(conn, work)
                status = "failed" if permanent or work["attempt"] >= 2 else "retry_wait"
                update_state(conn, work, status, message)
                if status == "failed" and work["kind"] == "ingest":
                    conn.execute("UPDATE datasets SET status='failed',error=%s WHERE id=%s AND status='processing'",
                                 (message, work["subject_id"]))
                if work["kind"] == "analysis":
                    append(conn, work["subject_id"], "run." + ("failed" if status == "failed" else "retry_scheduled"),
                           work["attempt"], {"message": message})
        except LostLease:
            return
        if not permanent:
            logger.error("Job dependency error (%s)", type(error).__name__, extra={"job": str(work["id"])})
    finally:
        done.set()
        thread.join()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kind", choices=["all", "ingest", "analysis", "delete"], default="all")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    stop = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    kinds = ["ingest", "analysis", "delete"] if args.kind == "all" else [args.kind]
    open_pool()
    next_sweep = 0
    try:
        while not stop.is_set():
            try:
                if time.monotonic() >= next_sweep:
                    sweep()
                    next_sweep = time.monotonic() + 45
                work = claim(kinds)
                if work:
                    handle(work)
                else:
                    stop.wait(0.4)
            except (OperationalError, PoolTimeout):
                logger.warning("Database unavailable for background jobs. Retrying shortly.")
                stop.wait(1)
    finally:
        close_pool()


if __name__ == "__main__":
    main()
