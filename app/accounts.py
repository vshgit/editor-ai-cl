"""Users, passwords, sessions, login throttling and demo access."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from . import ledger
from .db import tx
from .settings import get_settings

_ph = PasswordHasher()

ROLES = ("blogger",)  # v1: one role; the owner account is a blogger too (DECISIONS.md)
DIRECTORS = ("tarantino", "fincher", "kubrick", "nolan", "balabanov", "tarkovsky", "lynch",
             "scorsese", "kurosawa", "hitchcock", "bergman", "fellini", "spielberg", "villeneuve",
             "gaidai", "ryazanov", "danelia", "wong", "almodovar", "anderson")
# Readable passwords like the mockup: kadr-4815-mz (film word, 4 digits, 2 letters).
_WORDS = ("kadr", "dubl", "plan", "svet", "zvuk", "kino", "rakurs", "montazh", "scena", "titr",
          "fokus", "kran", "pult", "grim", "rekvizit", "hlopushka", "kamera", "obektiv", "zum", "fon")
_LETTERS = "abcdefghjkmnpqrstuvwxyz"  # no i, l, o


class LoginThrottled(Exception):
    pass


class DemoLimit(Exception):
    pass


@dataclass
class User:
    id: int
    login: str
    roles: list[str]
    is_demo: bool

    @property
    def initials(self) -> str:
        return self.login[:2].upper()


def hash_password(password: str) -> str:
    return _ph.hash(password)


def readable_password() -> str:
    tail = "".join(secrets.choice(_LETTERS) for _ in range(2))
    return f"{secrets.choice(_WORDS)}-{secrets.randbelow(9000) + 1000}-{tail}"


def create_user(login: str, password: str, roles: list[str], *, is_demo: bool = False,
                ip: str | None = None, conn=None) -> int:
    bad = [r for r in roles if r not in ROLES]
    if bad or not roles:
        raise ValueError(f"unknown roles: {bad or roles}")
    s = get_settings()

    def run(c):
        uid = c.execute(
            "INSERT INTO users (login, password_hash, roles, is_demo, created_ip) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (login, hash_password(password), roles, is_demo, ip)).fetchone()["id"]
        ledger.post(c, uid, "grant", s.signup_bonus_seconds, s.signup_bonus_seconds,
                    note="при регистрации")
        return uid

    if conn is not None:
        return run(conn)
    with tx() as c:
        return run(c)


def create_demo_user(ip: str) -> tuple[str, str]:
    """Create a demo blogger; returns (login, password). Raises DemoLimit."""
    s = get_settings()
    with tx() as c:
        # serialise demo sign-ups so the limits cannot be raced
        c.execute("SELECT pg_advisory_xact_lock(31337)")
        total = c.execute("SELECT count(*) AS n FROM users WHERE is_demo").fetchone()["n"]
        if total >= s.demo_accounts_max:
            raise DemoLimit("total")
        recent = c.execute(
            "SELECT count(*) AS n FROM users WHERE is_demo AND created_ip = %s "
            "AND created_at > now() - interval '1 hour'", (ip,)).fetchone()["n"]
        if recent >= s.demo_signups_per_hour_per_ip:
            raise DemoLimit("ip")
        taken = {r["login"] for r in c.execute("SELECT login FROM users")}
        login = None
        for width in (2, 3):
            free = [f"{d}-{n:0{width}d}" for d in DIRECTORS for n in range(1, 10 ** width)
                    if f"{d}-{n:0{width}d}" not in taken]
            if free:
                login = secrets.choice(free)
                break
        if login is None:
            raise DemoLimit("names")
        password = readable_password()
        create_user(login, password, ["blogger"], is_demo=True, ip=ip, conn=c)
    return login, password


def authenticate(login: str, password: str, ip: str | None) -> User | None:
    s = get_settings()
    login = login.strip().lower()
    with tx() as c:
        by_ip = c.execute("SELECT count(*) AS n FROM login_failures WHERE ip = %s "
                          "AND at > now() - interval '15 minutes'", (ip,)).fetchone()["n"]
        by_login = c.execute("SELECT count(*) AS n FROM login_failures WHERE login = %s "
                             "AND at > now() - interval '15 minutes'", (login,)).fetchone()["n"]
        if by_ip >= s.login_max_fails_per_ip or by_login >= s.login_max_fails_per_login:
            raise LoginThrottled()
        row = c.execute("SELECT * FROM users WHERE login = %s", (login,)).fetchone()
        ok = False
        if row:
            try:
                ok = _ph.verify(row["password_hash"], password)
            except (VerificationError, InvalidHashError):
                ok = False
        else:
            _ph.hash(password)  # same work for unknown logins
        if not ok:
            c.execute("INSERT INTO login_failures (ip, login) VALUES (%s, %s)", (ip, login))
            return None
        if _ph.check_needs_rehash(row["password_hash"]):
            c.execute("UPDATE users SET password_hash = %s WHERE id = %s",
                      (hash_password(password), row["id"]))
        c.execute("DELETE FROM login_failures WHERE login = %s", (login,))
        return User(row["id"], row["login"], list(row["roles"]), row["is_demo"])


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def new_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    ttl = timedelta(days=get_settings().session_ttl_days)
    with tx() as c:
        c.execute("INSERT INTO sessions (token_hash, user_id, expires_at) "
                  "VALUES (%s, %s, now() + %s)", (_token_hash(token), user_id, ttl))
    return token


def session_user(token: str | None) -> User | None:
    if not token:
        return None
    with tx() as c:
        row = c.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = %s AND s.expires_at > now()", (_token_hash(token),)).fetchone()
    return User(row["id"], row["login"], list(row["roles"]), row["is_demo"]) if row else None


def end_session(token: str | None) -> None:
    if token:
        with tx() as c:
            c.execute("DELETE FROM sessions WHERE token_hash = %s", (_token_hash(token),))


def set_password(login: str, password: str) -> bool:
    with tx() as c:
        cur = c.execute("UPDATE users SET password_hash = %s WHERE login = %s",
                        (hash_password(password), login))
        return cur.rowcount == 1
