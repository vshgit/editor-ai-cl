"""Worker processes: take jobs from the Postgres queue and run the stages.

`python -m app.worker` starts WORKERS processes. Each one claims a job with
FOR UPDATE SKIP LOCKED, keeps a heartbeat while it works, and stores every stage result.
Process 0 also runs the janitor (unfinished uploads, expired results, sessions).
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import os
import shutil
import signal
import socket
import threading
import time
import traceback
from pathlib import Path

from . import jobs, pipeline
from .db import close_pool, migrate, tx
from .settings import get_settings

log = logging.getLogger("worker")
_stop = threading.Event()

USER_ERROR = "Не получилось обработать ролик: ошибка на сервере. Секунды вернули на баланс."


def run_job(job: dict, worker_id: str) -> None:
    ctx = pipeline.Context(job=job, dir=jobs.job_dir(job["id"]))
    ctx.dir.mkdir(parents=True, exist_ok=True)
    ctx.results = jobs.stage_results(job["id"])
    beat_stop = threading.Event()

    def beat():
        while not beat_stop.wait(10):
            if not jobs.heartbeat(job["id"], worker_id):
                log.warning("job %s: lost the lock", job["id"])
                return

    t = threading.Thread(target=beat, daemon=True)
    t.start()
    try:
        for name in job["stages"]:
            if name in ctx.results:
                continue  # finished before a restart
            jobs.set_stage(job["id"], name)
            log.info("job %s: stage %s", job["id"], name)
            result = pipeline.BY_NAME[name].run(ctx)
            jobs.save_stage(job["id"], name, result)
            ctx.results[name] = result
            if name == "prepare":
                pipeline.after_prepare(ctx)
                jobs.mark_prepared(job["id"])
        if jobs.complete(job, worker_id, ctx.results.get("render", {})):
            log.info("job %s: done", job["id"])
    finally:
        beat_stop.set()


def janitor() -> None:
    """Housekeeping; one process at a time (advisory lock)."""
    s = get_settings()
    with tx() as c:
        if not c.execute("SELECT pg_try_advisory_xact_lock(777) AS ok").fetchone()["ok"]:
            return
        jobs.give_up_stale_exhausted()
        # unfinished uploads older than the TTL: tusd keeps them forever otherwise
        stale = c.execute(
            "UPDATE uploads SET status = 'expired' WHERE status = 'uploading' "
            "AND created_at < now() - make_interval(hours => %s) RETURNING id",
            (s.unfinished_upload_ttl_hours,)).fetchall()
        # uploaded but never started
        idle = c.execute(
            "UPDATE jobs SET status = 'expired', src_path = NULL WHERE status = 'uploaded' "
            "AND created_at < now() - make_interval(hours => %s) RETURNING src_path",
            (s.unfinished_upload_ttl_hours,)).fetchall()
        # results past RESULT_TTL_DAYS
        expired = c.execute(
            "UPDATE jobs SET status = 'expired', result_path = NULL WHERE status = 'done' "
            "AND expires_at < now() RETURNING id").fetchall()
        c.execute("DELETE FROM sessions WHERE expires_at < now()")
        c.execute("DELETE FROM login_failures WHERE at < now() - interval '1 day'")
    for r in stale:
        jobs.remove_source(str(s.uploads_dir / r["id"]))
    for r in idle:
        jobs.remove_source(r["src_path"])
    for r in expired:
        shutil.rmtree(jobs.job_dir(r["id"]), ignore_errors=True)
    # files tusd left without a database row (e.g. pre-create passed, insert failed)
    cutoff = time.time() - s.unfinished_upload_ttl_hours * 3600
    with tx() as c:
        known = {r["id"] for r in c.execute("SELECT id FROM uploads WHERE status IN "
                                            "('uploading', 'finished')")}
    if s.uploads_dir.is_dir():
        for p in s.uploads_dir.iterdir():
            uid = p.name.removesuffix(".info")
            if uid not in known and p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
    if stale or idle or expired:
        log.info("janitor: %d unfinished uploads, %d idle, %d expired results",
                 len(stale), len(idle), len(expired))


def loop(n: int) -> None:
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s worker-{n} %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, lambda *_: _stop.set())
    worker_id = f"{socket.gethostname()}-{os.getpid()}-{n}"
    last_janitor = 0.0
    while not _stop.is_set():
        try:
            if n == 0 and time.time() - last_janitor > 600:
                janitor()
                last_janitor = time.time()
            job = jobs.claim(worker_id)
            if job is None:
                _stop.wait(2)
                continue
            log.info("job %s: claimed (attempt %d)", job["id"], job["attempts"])
            try:
                run_job(job, worker_id)
            except Exception:
                log.error("job %s failed:\n%s", job["id"], traceback.format_exc())
                outcome = jobs.fail_attempt(job, worker_id, USER_ERROR)
                log.info("job %s: %s", job["id"], outcome)
        except Exception:
            log.error("worker loop error:\n%s", traceback.format_exc())
            _stop.wait(5)
    close_pool()


def main() -> None:
    s = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s worker %(levelname)s %(message)s")
    migrate()
    for d in (s.uploads_dir, s.jobs_dir):
        Path(d).mkdir(parents=True, exist_ok=True)
    # jobs this container was running before a restart: take them over at once
    with tx() as c:
        n = c.execute("UPDATE jobs SET heartbeat_at = now() - interval '1 day' "
                      "WHERE status = 'processing' AND locked_by LIKE %s",
                      (socket.gethostname() + "-%",)).rowcount
    if n:
        logging.info("resuming %d job(s) interrupted by a restart", n)
    close_pool()  # each process opens its own pool
    logging.info("starting %d worker process(es), %d ffmpeg threads each", s.workers, s.worker_threads)
    procs = [mp.Process(target=loop, args=(i,), daemon=False) for i in range(s.workers)]
    for p in procs:
        p.start()

    def stop(*_):
        for p in procs:
            if p.is_alive():
                p.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    for p in procs:
        p.join()


if __name__ == "__main__":
    main()
