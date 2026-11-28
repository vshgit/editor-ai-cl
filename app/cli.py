"""Server commands (run inside the app container):

  python -m app.cli create-user LOGIN [--password ...]
  python -m app.cli set-password LOGIN [--password ...]
  python -m app.cli reset-balance LOGIN [--seconds 3000]
  python -m app.cli migrate
  python -m app.cli import-memes [--dir /data/memes]
  python -m app.cli process FILE --out DIR [--no-dupes] [--no-subs] [--no-color] [--no-memes]
                                           [--no-llm] [--redo subs,render]

Without --password the password is asked twice and never echoed.
"""

import argparse
import getpass
import sys

from psycopg import errors

from . import accounts, ledger
from .db import migrate, tx
from .settings import get_settings


MIN_PASSWORD = 8


def ask_password(given: str | None) -> str:
    if given is None:
        p1 = getpass.getpass("Пароль: ")
        if getpass.getpass("Повторите пароль: ") != p1:
            sys.exit("Пароли не совпадают.")
        given = p1
    if len(given) < MIN_PASSWORD:
        sys.exit(f"Пароль короче {MIN_PASSWORD} символов.")
    return given


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user", help="create an account (e.g. the owner); role: blogger")
    c.add_argument("login")
    c.add_argument("--password")
    p = sub.add_parser("set-password")
    p.add_argument("login")
    p.add_argument("--password")
    r = sub.add_parser("reset-balance", help="set available seconds to a value")
    r.add_argument("login")
    r.add_argument("--seconds", type=int, default=None)
    sub.add_parser("migrate")
    im = sub.add_parser("import-memes", help="import /data/memes (manifest.json + clips/)")
    im.add_argument("--dir", default=None)
    pr = sub.add_parser("process", help="run the pipeline on a file, without the site")
    pr.add_argument("file")
    pr.add_argument("--out", required=True)
    for o in ("dupes", "subs", "color", "memes"):
        pr.add_argument(f"--no-{o}", action="store_true")
    pr.add_argument("--no-llm", action="store_true", help="rules only (fallback mode)")
    pr.add_argument("--redo", default="", help="stages to run again when --out has stages.json, "
                    "e.g. subs,render (the rest is taken from stages.json, like the worker does)")
    a = ap.parse_args()

    if a.cmd == "process":
        return process(a)

    migrate()
    if a.cmd == "migrate":
        print("ok")
    elif a.cmd == "import-memes":
        from pathlib import Path

        from . import memes
        try:
            r = memes.import_library(Path(a.dir) if a.dir else None)
        except memes.ImportError_ as e:
            sys.exit(f"Импорт не выполнен:\n{e}")
        print(f"imported {r['imported']}; deactivated: {', '.join(r['deactivated']) or '-'}")
    elif a.cmd == "create-user":
        roles = ["blogger"]
        login = a.login.strip().lower()
        try:
            uid = accounts.create_user(login, ask_password(a.password), roles)
        except errors.UniqueViolation:
            sys.exit(f"Логин {login} уже занят.")
        except ValueError as e:
            sys.exit(str(e))
        print(f"created {login} (id {uid})")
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


def process(a) -> None:
    """Same stages as the site, results and the edit plan in --out."""
    import json
    import logging
    import time
    from pathlib import Path

    from . import media, pipeline

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    src, out = Path(a.file).resolve(), Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    try:
        d = media.check_source(src)
    except media.MediaError as e:
        sys.exit(f"{e.title}. {e.hint}")
    opts = {o: not getattr(a, f"no_{o}") for o in ("dupes", "subs", "color", "memes")}
    if opts["memes"]:
        migrate()  # the meme library lives in the database
    job = {"id": "cli", "src_path": str(src), "options": opts, "duration_s": d["duration"]}
    ctx = pipeline.Context(job=job, dir=out, use_llm=not a.no_llm)
    stages = pipeline.plan(opts)
    saved = out / "stages.json"
    if saved.exists():  # continue like the worker: finished stages are not run again
        ctx.results = json.loads(saved.read_text())
        redo = [x for x in a.redo.split(",") if x]
        first = min((stages.index(x) for x in redo if x in stages), default=len(stages))
        for name in stages[first:]:   # a redone stage invalidates the ones after it
            ctx.results.pop(name, None)
    times = {}
    t0 = time.perf_counter()

    def on_stage(name):
        times[name] = time.perf_counter()
        print(f"→ {pipeline.BY_NAME[name].title}", flush=True)

    def on_done(name, result):
        times[name] = round(time.perf_counter() - times[name], 1)
        (out / "stages.json").write_text(json.dumps(ctx.results, ensure_ascii=False, indent=1))

    pipeline.run_all(ctx, stages, on_stage, on_done)
    summary = {"source": str(src), "options": opts, "stage_seconds": times,
               "total_seconds": round(time.perf_counter() - t0, 1),
               "outputs": [str(p) for p in (ctx.result_subs, ctx.result, ctx.srt) if p.exists()]}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    (out / "audio16k.wav").unlink(missing_ok=True)
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
