import time
from uuid import uuid4

from psycopg.types.json import Jsonb

from .db import connection

ACTIVE = ("queued", "retry_wait", "running")
TERMINAL = ("succeeded", "failed", "cancelled")


class LostLease(Exception):
    pass


def enqueue(conn, workspace, kind, subject):
    conn.execute(
        "INSERT INTO jobs(id,workspace_id,kind,subject_id) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
        (uuid4(), workspace, kind, subject),
    )


def append(conn, run, event, attempt, payload):
    conn.execute("SELECT id FROM runs WHERE id=%s FOR UPDATE", (run,))
    conn.execute(
        """INSERT INTO run_events(run_id,seq,event,attempt,payload)
           SELECT %s,coalesce(max(seq),0)+1,%s,%s,%s FROM run_events WHERE run_id=%s""",
        (run, event, attempt, Jsonb(payload), run),
    )


def claim(kinds):
    with connection() as conn:
        return conn.execute(
            """WITH pick AS (
              SELECT id FROM jobs
              WHERE kind=ANY(%s) AND attempt<2 AND
               ((state IN ('queued','retry_wait') AND ready_at<=now())
                OR (state='running' AND lease_until<=now()))
              AND NOT (kind='analysis' AND state='queued' AND ready_at<=now()-interval '120 seconds')
              ORDER BY ready_at,id LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            UPDATE jobs AS j SET state='running',attempt=j.attempt+1,fence=j.fence+1,
              lease_until=now()+interval '45 seconds',started_at=coalesce(j.started_at,now())
            FROM pick WHERE j.id=pick.id RETURNING j.*""", (kinds,),
        ).fetchone()


def guard(conn, work):
    job = conn.execute("SELECT *, lease_until>now() AS lease_valid FROM jobs WHERE id=%s FOR UPDATE",
                       (work["id"],)).fetchone()
    if (not job or job["fence"] != work["fence"] or job["state"] != "running"
            or not job["lease_valid"]):
        raise LostLease()
    return job


def update_state(conn, work, state, error=None):
    conn.execute(
        """UPDATE jobs SET state=%s,error=%s,lease_until=NULL,
           finished_at=CASE WHEN %s IN ('succeeded','failed','cancelled') THEN now() ELSE NULL END,
           ready_at=now()+interval '3 seconds' WHERE id=%s""", (state, error, state, work["id"]),
    )


def guard_workspace(conn, work):
    workspace = conn.execute(
        "SELECT * FROM workspaces WHERE id=%s FOR UPDATE", (work["workspace_id"],),
    ).fetchone()
    if not workspace or (workspace["deleted_at"] and work["kind"] != "delete"):
        raise LostLease()
    return workspace


def emit(work, stage, message, event="stage.started"):
    with connection() as conn:
        guard_workspace(conn, work)
        guard(conn, work)
        append(conn, work["subject_id"], event, work["attempt"], {
            "stage": stage, "message": message, "elapsed_ms": max(
                0, int((time.time() - work["started_at"].timestamp()) * 1000)
            ),
        })


def sweep():
    with connection() as conn:
        candidates = conn.execute("""
            SELECT workspace_id,id FROM datasets WHERE status IN ('awaiting_upload','uploaded')
              AND upload_expires_at<now() ORDER BY upload_expires_at LIMIT 20
        """).fetchall()
        for row in candidates:
            conn.execute("SELECT id FROM workspaces WHERE id=%s FOR UPDATE", (row["workspace_id"],))
            changed = conn.execute(
                """UPDATE datasets SET status='deleting' WHERE id=%s
                   AND status IN ('awaiting_upload','uploaded') RETURNING id""", (row["id"],),
            ).fetchone()
            if changed:
                enqueue(conn, row["workspace_id"], "delete", row["id"])
        conn.execute("DELETE FROM idempotency WHERE created_at < now()-interval '1 day'")
        conn.execute("DELETE FROM audit WHERE at < now()-interval '90 days'")
        conn.execute("DELETE FROM run_events WHERE at < now()-interval '30 days'")
    with connection() as conn:
        stale = conn.execute("""
            SELECT * FROM jobs WHERE (state='running' AND lease_until<=now() AND attempt>=2)
              OR (state='queued' AND ready_at<=now()-interval '120 seconds' AND kind='analysis')
            LIMIT 30
        """).fetchall()
        for work in stale:
            conn.execute("SELECT id FROM workspaces WHERE id=%s FOR UPDATE", (work["workspace_id"],))
            current = conn.execute("SELECT *, lease_until>now() AS lease_valid FROM jobs WHERE id=%s FOR UPDATE",
                                   (work["id"],)).fetchone()
            if not current or current["state"] != work["state"] or current["fence"] != work["fence"]:
                continue
            if current["state"] == "running" and current["lease_valid"]:
                continue
            update_state(conn, work, "failed", "Worker lease or queue deadline expired")
            if work["kind"] == "analysis":
                append(conn, work["subject_id"], "run.failed", work["attempt"], {"message": "The run expired."})
            elif work["kind"] == "ingest":
                conn.execute(
                    "UPDATE datasets SET status='failed',error=%s WHERE id=%s AND status IN ('queued','processing')",
                    ("File processing expired", work["subject_id"]),
                )
