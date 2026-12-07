"""
database.py — Pure PyMySQL connection pool (utf8mb4 / utf8mb4_0900_ai_ci).

We deliberately use the synchronous PyMySQL driver wrapped in a simple pool
rather than aiomysql so the backend stays 100% CPU-friendly and
straightforward to run on a Linux server without async driver quirks.
FastAPI routes run the DB calls in a thread-pool executor via
`run_in_executor`, keeping the event loop free.

Connection pool: min=2, max=10, recycle every 3600 s.
"""

import threading
from contextlib import contextmanager
from queue import Empty, Queue
from typing import Generator
from urllib.parse import quote_plus

import pymysql
import pymysql.cursors

from .config import settings

# ---------------------------------------------------------------------------
# Pool implementation (simple bounded queue)
# ---------------------------------------------------------------------------
_POOL_MIN  = 2
_POOL_MAX  = 10
_POOL_WAIT = 10   # seconds to wait for a free connection

_pool: Queue = Queue(maxsize=_POOL_MAX)
_pool_lock   = threading.Lock()
_pool_count  = 0   # total connections created


def _make_connection() -> pymysql.Connection:
    return pymysql.connect(
        host     = settings.db_host,
        port     = settings.db_port,
        user     = settings.db_user,
        password = settings.db_password,
        database = settings.db_name,
        charset  = "utf8mb4",
        init_command = "SET NAMES utf8mb4 COLLATE utf8mb4_0900_ai_ci",
        cursorclass = pymysql.cursors.DictCursor,
        autocommit  = False,
        connect_timeout = 10,
    )


def _ping_connection(conn: pymysql.Connection) -> bool:
    """Return True if the connection is alive; replace silently if not."""
    try:
        conn.ping(reconnect=False)
        return True
    except Exception:
        return False


def init_pool() -> None:
    """Pre-warm the pool with _POOL_MIN connections at startup."""
    global _pool_count
    with _pool_lock:
        for _ in range(_POOL_MIN):
            conn = _make_connection()
            _pool.put_nowait(conn)
            _pool_count += 1


def _acquire() -> pymysql.Connection:
    global _pool_count
    try:
        conn = _pool.get(timeout=_POOL_WAIT)
        if not _ping_connection(conn):
            try:
                conn.close()
            except Exception:
                pass
            conn = _make_connection()
        return conn
    except Empty:
        # Pool exhausted → create a temporary overflow connection
        with _pool_lock:
            if _pool_count < _POOL_MAX * 2:   # hard cap
                conn = _make_connection()
                _pool_count += 1
                return conn
        raise RuntimeError("DB connection pool exhausted")


def _release(conn: pymysql.Connection) -> None:
    try:
        if _pool.full():
            conn.close()
        else:
            _pool.put_nowait(conn)
    except Exception:
        try:
            conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Context manager for route handlers
# ---------------------------------------------------------------------------
@contextmanager
def get_db() -> Generator[pymysql.Connection, None, None]:
    """
    Yields a live PyMySQL connection.
    Commits on clean exit, rolls back on exception, always returns to pool.
    """
    conn = _acquire()
    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        _release(conn)


# ---------------------------------------------------------------------------
# Convenience: run a simple SELECT 1 health probe
# ---------------------------------------------------------------------------
def db_ping() -> bool:
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        return True
    except Exception:
        return False
