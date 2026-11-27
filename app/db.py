"""Postgres access: one connection pool per process, plain SQL, ordered migrations."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .settings import get_settings

MIGRATIONS = Path(__file__).parent / "migrations"
_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(get_settings().dsn, min_size=1, max_size=10,
                               kwargs={"row_factory": dict_row}, open=True)
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def tx():
    """A transaction: commits on success, rolls back on error."""
    with pool().connection() as conn:
        with conn.transaction():
            yield conn


def migrate(dsn: str | None = None) -> list[str]:
    """Apply new migrations in file order; safe to run from several processes at once."""
    applied = []
    with psycopg.connect(dsn or get_settings().dsn, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(424242)")
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                         "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
            done = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
            for f in sorted(MIGRATIONS.glob("*.sql")):
                if f.name in done:
                    continue
                with conn.transaction():
                    conn.execute(f.read_text())
                    conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
                applied.append(f.name)
        finally:
            conn.execute("SELECT pg_advisory_unlock(424242)")
    return applied
