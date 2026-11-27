"""Housekeeping: unfinished uploads older than 24 h, never-started uploads, expired results."""

import os
import time

from app import jobs, worker
from app.db import tx
from app.settings import get_settings

from .helpers import make_uploaded_job, make_user


def test_janitor_removes_stale_uploads_and_expired_results():
    s = get_settings()
    s.uploads_dir.mkdir(parents=True, exist_ok=True)
    uid, _ = make_user()
    # an unfinished tus upload from yesterday
    jobs.register_upload("deadbeef" * 4, uid, "old.mp4", 100, 10)
    part = s.uploads_dir / ("deadbeef" * 4)
    part.write_bytes(b"x")
    (s.uploads_dir / ("deadbeef" * 4 + ".info")).write_text("{}")
    # an orphan file without a row, older than 24 h
    orphan = s.uploads_dir / "orphan"
    orphan.write_bytes(b"x")
    old = time.time() - 25 * 3600
    os.utime(orphan, (old, old))
    # a finished job whose result expired
    done = make_uploaded_job(uid, title="Готовый")
    jobs.start(done, uid, {})
    jobs.complete(jobs.claim("w"), "w", {})
    result_dir = jobs.job_dir(done)
    result_dir.mkdir(parents=True, exist_ok=True)
    (result_dir / "result.mp4").write_bytes(b"x")
    with tx() as c:
        c.execute("UPDATE uploads SET created_at = now() - interval '25 hours' WHERE id = %s",
                  ("deadbeef" * 4,))
        c.execute("UPDATE jobs SET expires_at = now() - interval '1 minute' WHERE id = %s", (done,))
    worker.janitor()
    assert not part.exists() and not orphan.exists()
    assert not result_dir.exists()
    assert jobs.get(done, uid)["status"] == "expired"
    with tx() as c:
        assert c.execute("SELECT status FROM uploads WHERE id = %s", ("deadbeef" * 4,)).fetchone()["status"] == "expired"
