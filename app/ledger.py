"""Balance of "montage seconds": an append-only ledger.

available = sum(amount). A job reserves its duration at start (-N), the reserve turns
into a charge on success (amount 0, so it is not taken twice) or is refunded (+N) after the
last failed attempt. The unique key (job_id, kind) makes each step happen at most once,
even if a worker repeats it after a restart.
"""

from __future__ import annotations

import math

from psycopg import errors

TOPUP_PACKS = (100, 1000, 3000)


class InsufficientBalance(Exception):
    pass


def post(conn, owner_id: int, kind: str, amount: int, seconds: int, *, job_id=None,
         note: str = "") -> bool:
    """Insert a ledger row; returns False if this (job_id, kind) already exists."""
    try:
        with conn.transaction():  # savepoint: a duplicate must not abort the caller
            conn.execute(
                "INSERT INTO ledger (owner_id, job_id, kind, amount, seconds, note) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (owner_id, job_id, kind, amount, seconds, note))
        return True
    except errors.UniqueViolation:
        return False


def lock_owner(conn, owner_id: int) -> None:
    """Serialise balance changes of one user (reserve vs. top-up vs. other reserve)."""
    conn.execute("SELECT id FROM users WHERE id = %s FOR UPDATE", (owner_id,))


def available(conn, owner_id: int) -> int:
    return conn.execute("SELECT coalesce(sum(amount), 0) AS s FROM ledger WHERE owner_id = %s",
                        (owner_id,)).fetchone()["s"]


def reserved(conn, owner_id: int) -> int:
    return conn.execute(
        "SELECT coalesce(sum(r.seconds), 0) AS s FROM ledger r WHERE r.owner_id = %s "
        "AND r.kind = 'reserve' AND NOT EXISTS (SELECT 1 FROM ledger x WHERE x.job_id = r.job_id "
        "AND x.kind IN ('charge', 'refund'))", (owner_id,)).fetchone()["s"]


def cost_of(duration_s: float) -> int:
    return max(1, math.ceil(float(duration_s)))


def reserve(conn, owner_id: int, job_id, seconds: int, title: str) -> None:
    lock_owner(conn, owner_id)
    if available(conn, owner_id) < seconds:
        raise InsufficientBalance()
    post(conn, owner_id, "reserve", -seconds, seconds, job_id=job_id, note=title)


def charge(conn, owner_id: int, job_id, title: str) -> bool:
    """Turn the job's reserve into a charge. Idempotent; never after a refund."""
    lock_owner(conn, owner_id)
    rows = {r["kind"]: r for r in conn.execute(
        "SELECT kind, seconds FROM ledger WHERE job_id = %s", (job_id,))}
    if "reserve" not in rows or "refund" in rows:
        return False
    return post(conn, owner_id, "charge", 0, rows["reserve"]["seconds"], job_id=job_id, note=title)


def refund(conn, owner_id: int, job_id, title: str) -> bool:
    """Return the job's reserve. Idempotent; never after a charge."""
    lock_owner(conn, owner_id)
    rows = {r["kind"]: r for r in conn.execute(
        "SELECT kind, seconds FROM ledger WHERE job_id = %s", (job_id,))}
    if "reserve" not in rows or "charge" in rows:
        return False
    s = rows["reserve"]["seconds"]
    return post(conn, owner_id, "refund", s, s, job_id=job_id, note=title)


def topup(conn, owner_id: int, seconds: int) -> None:
    if seconds not in TOPUP_PACKS:
        raise ValueError("unknown pack")
    lock_owner(conn, owner_id)
    post(conn, owner_id, "topup", seconds, seconds, note="тестовое")


def reset(conn, owner_id: int, target: int) -> int:
    lock_owner(conn, owner_id)
    delta = target - available(conn, owner_id)
    if delta:
        post(conn, owner_id, "admin", delta, abs(delta), note="сброс баланса")
    return delta


def history(conn, owner_id: int, limit: int = 50) -> list[dict]:
    """Rows for the balance screen. A charged job shows one 'Списание' instead of its reserve."""
    rows = conn.execute(
        "SELECT l.*, j.title AS job_title FROM ledger l LEFT JOIN jobs j ON j.id = l.job_id "
        "WHERE l.owner_id = %s AND NOT (l.kind = 'reserve' AND EXISTS (SELECT 1 FROM ledger x "
        "WHERE x.job_id = l.job_id AND x.kind = 'charge')) "
        "ORDER BY l.created_at DESC, l.id DESC LIMIT %s", (owner_id, limit)).fetchall()
    out = []
    for r in rows:
        title = r["job_title"] or r["note"]
        kind, sign, positive = {
            "grant": ("Начисление", "+", True), "topup": ("Пополнение", "+", True),
            "reserve": ("Резерв", "−", False), "charge": ("Списание", "−", False),
            "refund": ("Возврат", "+", True),
            "admin": ("Корректировка", "+" if r["amount"] >= 0 else "−", r["amount"] >= 0),
        }[r["kind"]]
        what = {"grant": r["note"], "topup": "тестовое", "admin": r["note"],
                "refund": f"{title} — не получилось"}.get(r["kind"], title)
        out.append({"kind": kind, "what": what, "seconds": r["seconds"], "sign": sign,
                    "positive": positive, "at": r["created_at"]})
    return out
