"""Thin psycopg2 access layer. Replaces SQLAlchemy, the ORM models and Alembic.

Hand-written SQL sits next to each route. The schema is ``db/schema.sql``,
applied idempotently on container start by ``bin/entrypoint.sh``; there is no
migration tool — schema changes are made directly in ``db/schema.sql``.
"""
from contextlib import contextmanager
import threading

import psycopg2
import psycopg2.extras
import psycopg2.pool

from app import settings

# .env may still carry the SQLAlchemy-style scheme; psycopg2 wants plain.
_DSN = settings.DATABASE_URL.replace("postgresql+psycopg2://", "postgresql://")
_POOL = None
_POOL_LOCK = threading.Lock()
_CONNECT_TIMEOUT_SECONDS = 10
# OperationalError subclasses raised by the server mid-statement; the connection itself is fine.
_HEALTHY_CONN_ERRORS = (
    psycopg2.extensions.QueryCanceledError,
    psycopg2.extensions.TransactionRollbackError,
)


def _get_pool():
    global _POOL
    if _POOL is None:
        with _POOL_LOCK:
            if _POOL is None:
                _POOL = psycopg2.pool.ThreadedConnectionPool(
                    1, 10, dsn=_DSN, connect_timeout=_CONNECT_TIMEOUT_SECONDS
                )
    return _POOL


@contextmanager
def _cursor(commit):
    pool = _get_pool()
    conn = pool.getconn()
    broken = False
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur
        conn.commit() if commit else conn.rollback()
    except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
        broken = not isinstance(exc, _HEALTHY_CONN_ERRORS)
        if not getattr(conn, "closed", True):
            try:
                conn.rollback()
            except psycopg2.Error:
                broken = True
        raise
    except Exception:
        if not getattr(conn, "closed", True):
            conn.rollback()
        raise
    finally:
        pool.putconn(conn, close=bool(getattr(conn, "closed", False)) or broken)


def query_all(sql, params=None):
    with _cursor(commit=False) as cur:
        cur.execute(sql, params or {})
        return cur.fetchall()


def query_one(sql, params=None):
    with _cursor(commit=False) as cur:
        cur.execute(sql, params or {})
        return cur.fetchone()


def execute(sql, params=None):
    """Run an INSERT/UPDATE/DELETE; return the affected row count."""
    with _cursor(commit=True) as cur:
        cur.execute(sql, params or {})
        return cur.rowcount


def execute_returning(sql, params=None):
    """Run a write with a RETURNING clause; commit and return the one row."""
    with _cursor(commit=True) as cur:
        cur.execute(sql, params or {})
        return cur.fetchone()
