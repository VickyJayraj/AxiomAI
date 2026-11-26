from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import settings

pool = None


def open_pool():
    global pool
    if pool is None:
        config = settings()
        transaction_pooler = config.db_transaction_pooler
        options = {"row_factory": dict_row, "connect_timeout": 3}
        if transaction_pooler:
            options["prepare_threshold"] = None
        pool = ConnectionPool(
            conninfo=config.database_url, min_size=0 if transaction_pooler else 1,
            max_size=2 if transaction_pooler else 12, timeout=3, kwargs=options, open=False,
        )
        pool.open(wait=True)


def close_pool():
    global pool
    if pool:
        pool.close()
        pool = None


@contextmanager
def connection():
    if pool is None:
        raise RuntimeError("Database pool is closed")
    with pool.connection() as conn:
        yield conn


def migrate():
    open_pool()
    try:
        with connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(14108601)")
            conn.execute("CREATE TABLE IF NOT EXISTS migrations (name text PRIMARY KEY, at timestamptz DEFAULT now())")
            root = Path(__file__).resolve().parents[1] / "migrations"
            for file in sorted(root.glob("*.sql")):
                if conn.execute("SELECT 1 FROM migrations WHERE name=%s", (file.name,)).fetchone() is None:
                    conn.execute(file.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO migrations(name) VALUES (%s)", (file.name,))
    finally:
        close_pool()


if __name__ == "__main__":
    migrate()
