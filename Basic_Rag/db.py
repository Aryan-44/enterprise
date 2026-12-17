import logging
import os
from contextlib import contextmanager
from threading import Lock

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import config
from .errors import ApiError

logger = logging.getLogger(__name__)
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")
DATABASE_UNAVAILABLE = "The database is not reachable right now. Please try again in a moment."

_pool = None
_pool_lock = Lock()


def _connection_kwargs():
    return {
        "row_factory": dict_row,
        "connect_timeout": 10,
        # Connection poolers in transaction mode do not support prepared statements.
        "prepare_threshold": None,
    }


def _configure(connection):
    register_vector(connection)
    connection.execute("SET statement_timeout = '30s'")
    connection.commit()


def _apply_schema(database_url):
    with psycopg.connect(database_url, **_connection_kwargs()) as connection:
        with open(SCHEMA_PATH, encoding="utf-8") as schema_file:
            connection.execute(schema_file.read())


def _create_pool(database_url):
    _apply_schema(database_url)
    pool = ConnectionPool(
        database_url,
        min_size=1,
        max_size=config.DATABASE_POOL_SIZE,
        kwargs=_connection_kwargs(),
        configure=_configure,
        # Validate connections before use: the database or pooler may drop idle
        # connections while this service is asleep.
        check=ConnectionPool.check_connection,
        max_idle=300,
        timeout=15,
        open=False,
    )
    pool.open(wait=True, timeout=30)
    return pool


def get_pool():
    """Return the pool, creating it (and the schema) on first use or after a failed start."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                if not config.DATABASE_URL:
                    raise ApiError(503, "database_not_configured", "The database is not configured on the server.")
                try:
                    _pool = _create_pool(config.DATABASE_URL)
                    logger.info("database connected")
                except Exception as error:
                    logger.exception("database connection failed")
                    raise ApiError(503, "database_unavailable", DATABASE_UNAVAILABLE) from error
    return _pool


@contextmanager
def connection():
    """A pooled connection inside a transaction, committed when the block succeeds."""
    try:
        with get_pool().connection() as conn:
            yield conn
    except (psycopg.OperationalError, psycopg.errors.QueryCanceled) as error:
        logger.exception("database query failed")
        raise ApiError(503, "database_unavailable", DATABASE_UNAVAILABLE) from error


def close():
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def check():
    try:
        with connection() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "ok"}
    except ApiError as error:
        return {"status": "error", "error": error.message}
