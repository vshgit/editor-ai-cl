"""Server commands (run inside the app container):

  python -m app.cli create-user LOGIN --roles blogger,memolog [--password ...]
  python -m app.cli set-password LOGIN [--password ...]
  python -m app.cli reset-balance LOGIN [--seconds 3000]
  python -m app.cli migrate

Without --password the password is asked twice and never echoed.
"""

import argparse
import getpass
import sys

from psycopg import errors

from . import accounts, ledger
from .db import migrate, tx
from .settings import get_settings


def ask_password(given: str | None) -> str:
    if given:
        return given
    p1 = getpass.getpass("Пароль: ")
    p2 = getpass.getpass("Повторите пароль: ")
    if p1 != p2:
        sys.exit("Пароли не совпадают.")
    if len(p1) < 8:
        sys.exit("Пароль короче 8 символов.")
    return p1


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user", help="create an account (owner, memolog, blogger)")
    c.add_argument("login")
    c.add_argument("--roles", default="blogger", help="comma separated: blogger,memolog")
    c.add_argument("--password")
    p = sub.add_parser("set-password")
    p.add_argument("login")
    p.add_argument("--password")
    r = sub.add_parser("reset-balance", help="set available seconds to a value")
    r.add_argument("login")
    r.add_argument("--seconds", type=int, default=None)
    sub.add_parser("migrate")
    a = ap.parse_args()

    migrate()
    if a.cmd == "migrate":
        print("ok")
    elif a.cmd == "create-user":
        roles = [x.strip() for x in a.roles.split(",") if x.strip()]
        login = a.login.strip().lower()
        try:
            uid = accounts.create_user(login, ask_password(a.password), roles)
        except errors.UniqueViolation:
            sys.exit(f"Логин {login} уже занят.")
        except ValueError as e:
            sys.exit(str(e))
        print(f"created {login} (id {uid}, roles {','.join(roles)})")
    elif a.cmd == "set-password":
        if not accounts.set_password(a.login.strip().lower(), ask_password(a.password)):
            sys.exit("Нет такого пользователя.")
        print("ok")
    elif a.cmd == "reset-balance":
        target = a.seconds if a.seconds is not None else get_settings().signup_bonus_seconds
        with tx() as conn:
            row = conn.execute("SELECT id FROM users WHERE login = %s",
                               (a.login.strip().lower(),)).fetchone()
            if row is None:
                sys.exit("Нет такого пользователя.")
            delta = ledger.reset(conn, row["id"], target)
            now = ledger.available(conn, row["id"])
        print(f"{a.login}: available {now} s (change {delta:+d})")


if __name__ == "__main__":
    main()
