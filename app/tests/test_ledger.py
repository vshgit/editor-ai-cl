"""Balance: reserve at start -> exactly one charge on success, one refund after the last failure."""

import pytest

from app import jobs, ledger, pipeline, worker
from app.db import tx

from .helpers import ledger_rows, make_uploaded_job, make_user


def available(uid):
    with tx() as c:
        return ledger.available(c, uid), ledger.reserved(c, uid)


def test_reserve_then_single_charge():
    uid, _ = make_user()
    job_id = make_uploaded_job(uid, duration=59.2)
    jobs.start(job_id, uid, {"dupes": True})
    assert available(uid) == (3000 - 60, 60)
    job = jobs.claim("w1")
    assert str(job["id"]) == job_id
    assert jobs.complete(job, "w1", {"bytes": 1, "duration": 59.2})
    # a repeated completion (e.g. after a restart) must not charge again
    assert not jobs.complete(job, "w1", {"bytes": 1, "duration": 59.2})
    with tx() as c:
        assert not ledger.charge(c, uid, job["id"], "x")
        assert not ledger.refund(c, uid, job["id"], "x")  # no refund after a charge
    assert ledger_rows(job_id) == ["reserve", "charge"]
    assert available(uid) == (2940, 0)


def test_refund_once_after_last_attempt():
    uid, _ = make_user()
    job_id = make_uploaded_job(uid, duration=100)
    jobs.start(job_id, uid, {})
    job = jobs.claim("w1")
    assert jobs.fail_attempt(job, "w1", "oops") == "retry"      # attempt 1 of 2
    assert ledger_rows(job_id) == ["reserve"]
    job = jobs.claim("w1")
    assert job["attempts"] == 2
    assert jobs.fail_attempt(job, "w1", "oops") == "failed"     # last attempt
    with tx() as c:
        assert not ledger.refund(c, uid, job["id"], "x")          # second refund impossible
        assert not ledger.charge(c, uid, job["id"], "x")          # and no charge after refund
    assert ledger_rows(job_id) == ["reserve", "refund"]
    assert available(uid) == (3000, 0)


def test_cannot_start_twice_or_without_balance():
    uid, _ = make_user()
    job_id = make_uploaded_job(uid, duration=10)
    jobs.start(job_id, uid, {})
    with pytest.raises(jobs.BadState):
        jobs.start(job_id, uid, {})
    assert ledger_rows(job_id) == ["reserve"]
    big = make_uploaded_job(uid, duration=5000, title="Длинный")
    with pytest.raises(ledger.InsufficientBalance):
        jobs.start(big, uid, {})
    assert ledger_rows(big) == []


def test_restart_continues_from_last_finished_stage(monkeypatch):
    """Scenario 3a: a crash mid-pipeline -> another worker resumes, finished stages are not
    repeated, and the job is charged exactly once."""
    uid, _ = make_user()
    job_id = make_uploaded_job(uid, duration=30)
    jobs.start(job_id, uid, {"dupes": True, "subs": True})
    calls = []

    class Fake(pipeline.Stage):
        def __init__(self, name, crash=False):
            self.name, self.crash = name, crash

        def run(self, ctx):
            calls.append(self.name)
            if self.crash:
                self.crash = False
                raise RuntimeError("worker killed")
            return {"ok": self.name}

    fakes = {n: Fake(n, crash=(n == "dupes")) for n in pipeline.plan({"dupes": True, "subs": True})}
    monkeypatch.setattr(pipeline, "BY_NAME", fakes)
    monkeypatch.setattr(pipeline, "after_prepare", lambda ctx: None)

    job = jobs.claim("w1")
    with pytest.raises(RuntimeError):
        worker.run_job(job, "w1")
    # the worker "died": its lock goes stale; a new worker takes over
    with tx() as c:
        c.execute("UPDATE jobs SET heartbeat_at = now() - interval '1 hour' WHERE id = %s", (job_id,))
    job2 = jobs.claim("w2")
    assert str(job2["id"]) == job_id and job2["attempts"] == 2
    worker.run_job(job2, "w2")
    assert calls == ["prepare", "asr", "dupes", "dupes", "subs", "render"]
    assert jobs.get(job_id, uid)["status"] == "done"
    assert ledger_rows(job_id) == ["reserve", "charge"]


def test_dead_worker_on_last_attempt_is_refunded():
    uid, _ = make_user()
    job_id = make_uploaded_job(uid, duration=30)
    jobs.start(job_id, uid, {})
    jobs.claim("w1")
    with tx() as c:
        c.execute("UPDATE jobs SET attempts = 2, heartbeat_at = now() - interval '1 hour' "
                  "WHERE id = %s", (job_id,))
    assert jobs.claim("w2") is None          # no more attempts
    assert jobs.give_up_stale_exhausted() == 1
    assert jobs.get(job_id, uid)["status"] == "failed"
    assert ledger_rows(job_id) == ["reserve", "refund"]


def test_history_shows_one_line_per_charged_job():
    uid, _ = make_user()
    a = make_uploaded_job(uid, duration=10, title="A")
    jobs.start(a, uid, {})
    jobs.complete(jobs.claim("w"), "w", {})
    with tx() as c:
        ledger.topup(c, uid, 100)
        kinds = [h["kind"] for h in ledger.history(c, uid)]
    assert kinds == ["Пополнение", "Списание", "Начисление"]
