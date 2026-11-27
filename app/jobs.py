"""Job lifecycle and the Postgres queue.

uploaded --start (reserve)--> queued --worker claims--> processing --> done (charge)
                                  ^                          |
                                  +--- retry (attempt < N) --+--> failed (refund)
A worker that dies leaves a stale heartbeat; another worker takes the job over and
continues from the last finished stage.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from psycopg.types.json import Jsonb

from . import ledger, media, pipeline
from .db import tx
from .settings import get_settings


class NotFound(Exception):
    pass


class BadState(Exception):
    pass


def job_dir(job_id) -> Path:
    return get_settings().jobs_dir / str(job_id)


def title_from_filename(name: str) -> str:
    stem = Path(name).stem.strip() or "Ролик"
    return stem[:120]


# --- uploads ---------------------------------------------------------------------------

def register_upload(upload_id: str, owner_id: int, filename: str, size: int,
                    duration: float | None) -> None:
    with tx() as c:
        c.execute("INSERT INTO uploads (id, owner_id, filename, declared_size, declared_duration) "
                  "VALUES (%s, %s, %s, %s, %s)", (upload_id, owner_id, filename, size, duration))


def upload_owner(upload_id: str) -> int | None:
    with tx() as c:
        r = c.execute("SELECT owner_id FROM uploads WHERE id = %s AND status = 'uploading'",
                      (upload_id,)).fetchone()
    return r["owner_id"] if r else None


def finish_upload(upload_id: str, path: str, size: int) -> None:
    """post-finish hook: create the job once (idempotent), check the file with ffprobe."""
    with tx() as c:
        up = c.execute("SELECT * FROM uploads WHERE id = %s FOR UPDATE", (upload_id,)).fetchone()
        if up is None:
            return
        c.execute("UPDATE uploads SET status = 'finished', finished_at = coalesce(finished_at, now()) "
                  "WHERE id = %s AND status = 'uploading'", (upload_id,))
        c.execute(
            "INSERT INTO jobs (owner_id, upload_id, title, filename, size_bytes, src_path, status) "
            "VALUES (%s, %s, %s, %s, %s, %s, 'uploaded') ON CONFLICT (upload_id) DO NOTHING",
            (up["owner_id"], upload_id, title_from_filename(up["filename"]), up["filename"],
             size, path))
        job = c.execute("SELECT * FROM jobs WHERE upload_id = %s", (upload_id,)).fetchone()
    if job["duration_s"] is not None or job["status"] != "uploaded":
        return  # already checked
    try:
        d = media.check_source(Path(path))
    except media.MediaError as e:
        with tx() as c:
            c.execute("UPDATE jobs SET status = 'rejected', reject_reason = %s, src_path = NULL "
                      "WHERE id = %s AND status = 'uploaded'", (str(e), job["id"]))
        remove_source(path)
        return
    with tx() as c:
        c.execute("UPDATE jobs SET duration_s = %s, width = %s, height = %s, vcodec = %s "
                  "WHERE id = %s", (round(d["duration"], 3), d["width"], d["height"], d["vcodec"],
                                    job["id"]))


def recover_finished(upload_id: str, owner_id: int) -> bool:
    """The post-finish hook may be lost (app restarted right after it was acknowledged).
    If tusd's .info says the upload is complete, finish it now. Returns True if done."""
    with tx() as c:
        up = c.execute("SELECT * FROM uploads WHERE id = %s AND owner_id = %s",
                       (upload_id, owner_id)).fetchone()
    if up is None or up["status"] not in ("uploading", "finished"):
        return False
    info_path = get_settings().uploads_dir / f"{upload_id}.info"
    try:
        info = json.loads(info_path.read_text())
    except (FileNotFoundError, ValueError):
        return False
    if info.get("Size") is None or info.get("Offset") != info.get("Size"):
        return False
    path = (info.get("Storage") or {}).get("Path") or str(get_settings().uploads_dir / upload_id)
    finish_upload(upload_id, path, int(info["Size"]))
    return True


def cancel_upload(upload_id: str) -> None:
    with tx() as c:
        c.execute("UPDATE uploads SET status = 'cancelled' WHERE id = %s AND status = 'uploading'",
                  (upload_id,))


def remove_source(path: str | None) -> None:
    if not path:
        return
    for p in (Path(path), Path(path + ".info")):
        p.unlink(missing_ok=True)


def job_for_upload(upload_id: str, owner_id: int) -> dict | None:
    with tx() as c:
        return c.execute("SELECT * FROM jobs WHERE upload_id = %s AND owner_id = %s",
                         (upload_id, owner_id)).fetchone()


# --- user actions ----------------------------------------------------------------------

def get(job_id, owner_id: int) -> dict:
    """The only way pages and APIs read a job: always filtered by owner."""
    with tx() as c:
        j = c.execute("SELECT * FROM jobs WHERE id = %s AND owner_id = %s",
                      (str(job_id), owner_id)).fetchone()
    if j is None:
        raise NotFound()
    return j


def start(job_id, owner_id: int, options: dict) -> dict:
    opts = pipeline.clean_options(options)
    with tx() as c:
        j = c.execute("SELECT * FROM jobs WHERE id = %s AND owner_id = %s FOR UPDATE",
                      (str(job_id), owner_id)).fetchone()
        if j is None:
            raise NotFound()
        if j["status"] != "uploaded" or j["duration_s"] is None:
            raise BadState(j["status"])
        ledger.reserve(c, owner_id, j["id"], ledger.cost_of(j["duration_s"]), j["title"])
        return c.execute(
            "UPDATE jobs SET status = 'queued', options = %s, stages = %s, queued_at = now(), "
            "next_try_at = now() WHERE id = %s RETURNING *",
            (Jsonb(opts), pipeline.plan(opts), j["id"])).fetchone()


def queue_position(job: dict) -> int | None:
    if job["status"] != "queued":
        return None
    with tx() as c:
        return c.execute("SELECT count(*) AS n FROM jobs WHERE status = 'queued' AND queued_at <= %s",
                         (job["queued_at"],)).fetchone()["n"]


def list_for(owner_id: int, limit: int = 100) -> list[dict]:
    with tx() as c:
        return c.execute("SELECT * FROM jobs WHERE owner_id = %s AND status <> 'rejected' "
                         "ORDER BY created_at DESC LIMIT %s", (owner_id, limit)).fetchall()


def stage_results(job_id) -> dict:
    with tx() as c:
        return {r["stage"]: r["result"] for r in c.execute(
            "SELECT stage, result FROM job_stages WHERE job_id = %s", (str(job_id),))}


# --- worker side -----------------------------------------------------------------------

def claim(worker_id: str) -> dict | None:
    s = get_settings()
    with tx() as c:
        return c.execute(
            "UPDATE jobs SET status = 'processing', locked_by = %s, heartbeat_at = now(), "
            "attempts = attempts + 1, started_at = coalesce(started_at, now()) "
            "WHERE id = (SELECT id FROM jobs WHERE (status = 'queued' AND next_try_at <= now()) "
            "   OR (status = 'processing' AND heartbeat_at < now() - make_interval(secs => %s) "
            "       AND attempts < %s) "
            "   ORDER BY queued_at FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *",
            (worker_id, s.job_stale_after_sec, s.job_max_attempts)).fetchone()


def heartbeat(job_id, worker_id: str) -> bool:
    with tx() as c:
        return c.execute("UPDATE jobs SET heartbeat_at = now() WHERE id = %s AND locked_by = %s "
                         "AND status = 'processing'", (str(job_id), worker_id)).rowcount == 1


def set_stage(job_id, stage: str) -> None:
    with tx() as c:
        c.execute("UPDATE jobs SET stage = %s WHERE id = %s", (stage, str(job_id)))


def save_stage(job_id, stage: str, result: dict) -> None:
    with tx() as c:
        c.execute("INSERT INTO job_stages (job_id, stage, result) VALUES (%s, %s, %s) "
                  "ON CONFLICT (job_id, stage) DO NOTHING", (str(job_id), stage, Jsonb(result)))


def mark_prepared(job_id) -> None:
    with tx() as c:
        c.execute("UPDATE jobs SET src_path = NULL WHERE id = %s", (str(job_id),))


def complete(job: dict, worker_id: str, result: dict) -> bool:
    s = get_settings()
    with tx() as c:
        j = c.execute("SELECT * FROM jobs WHERE id = %s FOR UPDATE", (job["id"],)).fetchone()
        if j["status"] != "processing" or j["locked_by"] != worker_id:
            return False  # someone else took it over
        ledger.charge(c, j["owner_id"], j["id"], j["title"])
        c.execute(
            "UPDATE jobs SET status = 'done', stage = 'done', finished_at = now(), "
            "expires_at = now() + make_interval(days => %s), result_path = %s, result_bytes = %s, "
            "result_duration = %s, locked_by = NULL, error = NULL WHERE id = %s",
            (s.result_ttl_days, str(job_dir(j["id"]) / "result.mp4"), result.get("bytes"),
             result.get("duration"), j["id"]))
    return True


def fail_attempt(job: dict, worker_id: str, user_error: str) -> str:
    """After an error: retry later, or give up and refund after the last attempt."""
    s = get_settings()
    with tx() as c:
        j = c.execute("SELECT * FROM jobs WHERE id = %s FOR UPDATE", (job["id"],)).fetchone()
        if j["status"] != "processing" or j["locked_by"] != worker_id:
            return "lost"
        if j["attempts"] < s.job_max_attempts:
            c.execute("UPDATE jobs SET status = 'queued', locked_by = NULL, error = %s, "
                      "next_try_at = now() + make_interval(secs => %s) WHERE id = %s",
                      (user_error, s.job_retry_delay_sec * j["attempts"], j["id"]))
            return "retry"
        ledger.refund(c, j["owner_id"], j["id"], j["title"])
        c.execute("UPDATE jobs SET status = 'failed', locked_by = NULL, error = %s, "
                  "finished_at = now() WHERE id = %s", (user_error, j["id"]))
    remove_source(j["src_path"])
    shutil.rmtree(job_dir(j["id"]), ignore_errors=True)
    return "failed"


def give_up_stale_exhausted() -> int:
    """A job whose worker died on its last allowed attempt: fail it and refund."""
    s = get_settings()
    n = 0
    with tx() as c:
        rows = c.execute(
            "SELECT * FROM jobs WHERE status = 'processing' AND attempts >= %s "
            "AND heartbeat_at < now() - make_interval(secs => %s) FOR UPDATE SKIP LOCKED",
            (s.job_max_attempts, s.job_stale_after_sec)).fetchall()
        for j in rows:
            ledger.refund(c, j["owner_id"], j["id"], j["title"])
            c.execute("UPDATE jobs SET status = 'failed', locked_by = NULL, finished_at = now(), "
                      "error = coalesce(error, %s) WHERE id = %s",
                      ("Обработка несколько раз прерывалась.", j["id"]))
            n += 1
    return n
