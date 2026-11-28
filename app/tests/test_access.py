"""Isolation by owner_id (scenario 6), demo access limits, login throttling, CSRF guard."""

import re

import pytest
from fastapi.testclient import TestClient

from app import jobs
from app.db import tx
from app.web import app

from .helpers import make_uploaded_job, make_user

BASE = "https://testserver"


def client(ip="10.0.0.1") -> TestClient:
    return TestClient(app, base_url=BASE, headers={"Origin": BASE, "X-Real-IP": ip})


def login(c: TestClient, login_: str, password: str):
    r = c.post("/login", data={"login": login_, "password": password, "next": "/new"},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/new"
    return c


def done_job(uid, title="Чужой"):
    job_id = make_uploaded_job(uid, title=title)
    jobs.start(job_id, uid, {})
    jobs.complete(jobs.claim("w"), "w", {"bytes": 1, "duration": 60})
    return job_id


def test_foreign_job_and_file_are_not_reachable():
    a, pa = make_user("alice", "alice-pass-1")
    b, pb = make_user("bob", "bob-pass-12")
    job_a = done_job(a)
    with tx() as c:
        upload_a = c.execute("SELECT upload_id FROM jobs WHERE id = %s", (job_a,)).fetchone()["upload_id"]
        c.execute("UPDATE uploads SET status = 'uploading' WHERE id = %s", (upload_a,))
    with client() as ca, client() as cb:
        login(ca, "alice", pa)
        login(cb, "bob", pb)
        assert ca.get(f"/api/jobs/{job_a}").status_code == 200
        # bob: by direct links — status, file, page, start, upload
        assert cb.get(f"/api/jobs/{job_a}").status_code == 404
        assert cb.get(f"/api/jobs/{job_a}/download").status_code == 404
        assert cb.get(f"/api/jobs/{job_a}/media").status_code == 404
        assert cb.get(f"/videos/{job_a}").status_code == 404
        assert cb.post(f"/api/jobs/{job_a}/start", json={"options": {}}).status_code == 404
        assert cb.get(f"/api/uploads/{upload_a}").json() == {"state": "processing"}
        r = cb.get("/internal/tus-auth", headers={"X-Original-URI": f"/files/{upload_a}"})
        assert r.status_code == 403
        assert ca.get("/internal/tus-auth", headers={"X-Original-URI": f"/files/{upload_a}"}).status_code == 200
        assert job_a not in cb.get("/videos").text
    with client() as anon:
        assert anon.get(f"/api/jobs/{job_a}/download").status_code == 401
        assert anon.get("/internal/tus-auth", headers={"X-Original-URI": "/files/"}).status_code == 401
        r = anon.get(f"/videos/{job_a}", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")


def test_download_goes_through_x_accel_for_the_owner(tmp_path):
    a, pa = make_user("alice", "alice-pass-1")
    job_a = done_job(a)
    path = jobs.job_dir(job_a) / "result.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    with client() as ca:
        login(ca, "alice", pa)
        r = ca.get(f"/api/jobs/{job_a}/download")
        assert r.status_code == 200
        assert r.headers["x-accel-redirect"] == f"/_protected/{job_a}/result.mp4"
        assert r.headers["content-disposition"].startswith("attachment;")


def demo(c):
    r = c.post("/demo")
    m = re.search(r"data-demo-login>([^<]+)<", r.text)
    return m.group(1) if m else None, r.text


def test_demo_limits_per_ip_and_total():
    # conftest: 2 per hour per IP, 3 in total
    with client("10.0.0.1") as c1, client("10.0.0.2") as c2:
        l1, _ = demo(c1)
        l2, _ = demo(c1)
        l3, page = demo(c1)
        assert l1 and l2 and l1 != l2
        assert l3 is None and "Демо-доступы сейчас закончились" in page
        l4, _ = demo(c2)
        assert re.fullmatch(r"[a-z]+-\d{2}", l4)
        l5, page = demo(c2)                     # total limit 3 reached
        assert l5 is None and "закончились" in page
    with tx() as c:
        assert c.execute("SELECT count(*) AS n FROM users WHERE is_demo").fetchone()["n"] == 3
        assert c.execute("SELECT min(amount) AS m FROM ledger WHERE kind = 'grant'").fetchone()["m"] == 3000


def test_demo_password_logs_in():
    with client() as c:
        r = c.post("/demo")
        login_ = re.search(r"data-demo-login>([^<]+)<", r.text).group(1)
        password = re.search(r"data-demo-password>([^<]+)<", r.text).group(1)
        login(c, login_, password)
        assert c.get("/api/me").json()["available"] == 3000
    with tx() as c:
        h = c.execute("SELECT password_hash FROM users WHERE login = %s", (login_,)).fetchone()
        assert h["password_hash"].startswith("$argon2") and password not in h["password_hash"]


def test_login_is_throttled_after_failures():
    make_user("carol", "carol-pass-1")
    with client() as c:
        for _ in range(3):  # conftest: 3 per login
            r = c.post("/login", data={"login": "carol", "password": "wrong"})
            assert "Неверный логин или пароль" in r.text
        r = c.post("/login", data={"login": "carol", "password": "carol-pass-1"})
        assert "Слишком много неудачных попыток" in r.text


def test_cross_site_post_is_rejected():
    uid, pw = make_user("dave", "dave-pass-12")
    with client() as c:
        login(c, "dave", pw)
        r = c.post("/api/balance/topup", json={"seconds": 100}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        r = c.post("/api/balance/topup", json={"seconds": 100})
        assert r.status_code == 200 and r.json()["available"] == 3100


@pytest.mark.parametrize("seconds", [0, 50, 99999, "x"])
def test_topup_accepts_only_packs(seconds):
    uid, pw = make_user("erin", "erin-pass-12")
    with client() as c:
        login(c, "erin", pw)
        assert c.post("/api/balance/topup", json={"seconds": seconds}).status_code == 400


def test_discarded_draft_page_is_not_found():  # Б1
    a, pa = make_user("frank", "frank-pass-1")
    job_id = make_uploaded_job(a)
    assert jobs.discard(a, job_id=job_id)
    with client() as c:
        login(c, "frank", pa)
        r = c.get(f"/videos/{job_id}")
        assert r.status_code == 404 and "Ролик не найден" in r.text
        assert c.get(f"/api/jobs/{job_id}").status_code == 200  # status for the API is honest
        assert job_id not in c.get("/videos").text


def test_thumbnail_only_for_the_owner():  # TASK-04: miniature in «Мои ролики»
    a, pa = make_user("alice", "alice-pass-1")
    b, pb = make_user("bob", "bob-pass-12")
    job_a = make_uploaded_job(a)
    p = jobs.thumb_path(job_a)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\xff\xd8jpeg")
    with client() as ca, client() as cb:
        login(ca, "alice", pa)
        login(cb, "bob", pb)
        r = ca.get(f"/api/jobs/{job_a}/thumb")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        assert f"/api/jobs/{job_a}/thumb" in ca.get("/videos").text
        assert cb.get(f"/api/jobs/{job_a}/thumb").status_code == 404
    with client() as anon:
        assert anon.get(f"/api/jobs/{job_a}/thumb").status_code == 401
