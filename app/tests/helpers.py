import secrets

from app import accounts, jobs
from app.db import tx


def make_user(login="tester", password="secret-pass-1"):
    uid = accounts.create_user(login, password, ["blogger"])
    return uid, password


def make_uploaded_job(owner_id: int, duration: float = 60.0, title="Ролик") -> str:
    """A job as if tusd finished the upload and ffprobe accepted the file."""
    upload_id = secrets.token_hex(16)
    jobs.register_upload(upload_id, owner_id, f"{title}.mp4", 1000, duration)
    with tx() as c:
        c.execute("UPDATE uploads SET status = 'finished' WHERE id = %s", (upload_id,))
        row = c.execute(
            "INSERT INTO jobs (owner_id, upload_id, title, filename, size_bytes, status, duration_s, "
            "width, height, vcodec) VALUES (%s, %s, %s, %s, 1000, 'uploaded', %s, 1080, 1920, 'h264') "
            "RETURNING id", (owner_id, upload_id, title, f"{title}.mp4", duration)).fetchone()
    return str(row["id"])


def ledger_rows(job_id):
    with tx() as c:
        return [r["kind"] for r in c.execute(
            "SELECT kind FROM ledger WHERE job_id = %s ORDER BY id", (job_id,))]
