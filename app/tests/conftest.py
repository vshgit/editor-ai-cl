"""Tests run against a throwaway database `<db>_test` on the same Postgres server.

    docker compose --profile test run --rm tests
"""

import os
import tempfile

import psycopg
import pytest

from app import db, settings


def _admin_dsn() -> str:
    return settings.Settings().dsn


@pytest.fixture(scope="session", autouse=True)
def test_database():
    base = _admin_dsn()
    name = settings.Settings().postgres_db + "_test"
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{name}"')
    dsn = base.rsplit("/", 1)[0] + "/" + name
    data = tempfile.mkdtemp(prefix="montage-test-")
    os.environ.update(DATABASE_URL=dsn, DATA_DIR=data, PUBLIC_HOST="testserver",
                      DEMO_SIGNUPS_PER_HOUR_PER_IP="2", DEMO_ACCOUNTS_MAX="3",
                      LOGIN_MAX_FAILS_PER_LOGIN="3", JOB_MAX_ATTEMPTS="2", JOB_RETRY_DELAY_SEC="0")
    settings.get_settings.cache_clear()
    db.close_pool()
    db.migrate(dsn)
    yield dsn
    db.close_pool()
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(autouse=True)
def clean(test_database):
    with db.tx() as c:
        c.execute("TRUNCATE ledger, job_stages, jobs, uploads, sessions, login_failures, users "
                  "RESTART IDENTITY CASCADE")
    yield
