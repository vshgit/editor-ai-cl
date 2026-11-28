"""FastAPI app: pages, JSON API, tusd hooks and the nginx auth check for uploads."""

from __future__ import annotations

import json
import logging
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import accounts, jobs, ledger, pipeline
from .edit import plural
from .markup import clean_reason
from .accounts import User
from .db import migrate, tx
from .settings import get_settings

log = logging.getLogger("web")
HERE = Path(__file__).parent
COOKIE = "sid"
ALLOWED_EXT = (".mp4", ".mov")
NBSP = " "

@asynccontextmanager
async def lifespan(_app):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    migrate()
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


# --- formatting --------------------------------------------------------------------------

def fmt_seconds(n) -> str:
    n = int(n or 0)
    return f"{n:,}".replace(",", NBSP) + f"{NBSP}с"


def fmt_tc(sec, hours: bool = False) -> str:
    if sec is None:
        return "--:--"
    s = int(round(float(sec)))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if hours or h else f"{m:02d}:{s:02d}"


def fmt_mb(b) -> str:
    return f"{round((b or 0) / 1e6):,}".replace(",", NBSP) + f"{NBSP}МБ"


def fmt_day(dt: datetime | None) -> str:
    if dt is None:
        return ""
    days = (datetime.now(timezone.utc).date() - dt.astimezone(timezone.utc).date()).days
    return {0: "сегодня", 1: "вчера"}.get(days, dt.strftime("%d.%m.%Y"))


def fmt_tc1(sec) -> str:
    """mm:ss.d — for short cuts in the edit plan (Б4)."""
    if sec is None:
        return "--:--"
    t = round(float(sec), 1)
    m, s = divmod(t, 60)
    return f"{int(m):02d}:{s:04.1f}"


templates.env.filters.update(sec=fmt_seconds, tc=fmt_tc, tc1=fmt_tc1, mb=fmt_mb, day=fmt_day)


# --- request helpers ---------------------------------------------------------------------

def client_ip(request: Request) -> str:
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "")


def current_user(request: Request) -> User | None:
    return accounts.session_user(request.cookies.get(COOKIE))


def balance_of(user_id: int) -> dict:
    with tx() as c:
        return {"available": ledger.available(c, user_id), "reserved": ledger.reserved(c, user_id)}


def page(request: Request, name: str, user: User | None, **ctx) -> HTMLResponse:
    bal = balance_of(user.id) if user else None
    return templates.TemplateResponse(request, name, {"user": user, "balance": bal, **ctx})


def login_redirect(request: Request) -> RedirectResponse:
    nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(nxt)}&expired=1", status_code=303)


def api_error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status)


@app.middleware("http")
async def same_origin_writes(request: Request, call_next):
    """CSRF guard: state-changing requests from the browser must come from our own pages."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and \
            not request.url.path.startswith("/internal/"):
        src = request.headers.get("origin") or request.headers.get("referer")
        host = request.headers.get("host", "")
        if not src or urlparse(src).netloc != host:
            return JSONResponse({"error": "forbidden", "message": "Запрос отклонён."},
                                status_code=403)
    return await call_next(request)


@app.get("/healthz")
def healthz():
    with tx() as c:
        c.execute("SELECT 1")
    return {"ok": True}


# --- auth pages --------------------------------------------------------------------------

def safe_next(nxt: str | None) -> str:
    return nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") else "/new"


@app.get("/", include_in_schema=False)
def root(request: Request):
    return RedirectResponse("/new" if current_user(request) else "/login", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str | None = None, expired: int = 0):
    if current_user(request):
        return RedirectResponse(safe_next(next), status_code=303)
    return page(request, "login.html", None, next=safe_next(next),
                notice="Сессия закончилась — войдите снова." if expired else None)


@app.post("/login")
def login_submit(request: Request, login: str = Form(""), password: str = Form(""),
                 next: str = Form("/new")):
    try:
        user = accounts.authenticate(login, password, client_ip(request))
    except accounts.LoginThrottled:
        return page(request, "login.html", None, next=safe_next(next), login=login,
                    error="Слишком много неудачных попыток. Подождите 15 минут и попробуйте снова.")
    if user is None:
        return page(request, "login.html", None, next=safe_next(next), login=login,
                    error="Неверный логин или пароль.")
    resp = RedirectResponse(safe_next(next), status_code=303)
    resp.set_cookie(COOKIE, accounts.new_session(user.id), httponly=True, secure=True,
                    samesite="lax", max_age=get_settings().session_ttl_days * 86400)
    return resp


@app.post("/demo", response_class=HTMLResponse)
def demo_access(request: Request):
    try:
        login, password = accounts.create_demo_user(client_ip(request))
    except accounts.DemoLimit:
        return page(request, "login.html", None, next="/new",
                    demo_error="Демо-доступы сейчас закончились. Попробуйте позже.")
    return page(request, "login.html", None, next="/new", demo={"login": login,
                                                                 "password": password})


@app.post("/logout")
def logout(request: Request):
    accounts.end_session(request.cookies.get(COOKIE))
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


# --- view models -------------------------------------------------------------------------

def option_rows(options: dict) -> list[dict]:
    return [{"key": o, "title": pipeline.OPTION_TITLES[o], "setting": pipeline.OPTION_SETTINGS[o],
             "on": bool(options.get(o))} for o in pipeline.OPTIONS]


def job_view(job: dict) -> dict:
    status = job["status"]
    position = jobs.queue_position(job)
    stages = list(job["stages"] or [])
    sv = pipeline.stage_view(stages, job["stage"], status, position)
    results = jobs.stage_results(job["id"]) if status == "done" else {}
    done_rows = []
    for o in pipeline.OPTIONS:
        if job["options"].get(o):
            r = results.get(pipeline.OPTION_STAGE[o], {})
            done_rows.append({"title": pipeline.OPTION_TITLES[o], "on": True,
                              "summary": r.get("summary", "без изменений")})
        else:  # DESIGN: an option that was off is listed as «выкл»
            done_rows.append({"title": pipeline.OPTION_TITLES[o], "on": False, "summary": "выкл"})
    cost = ledger.cost_of(job["duration_s"]) if job["duration_s"] is not None else None
    if status == "failed":
        stopped = pipeline.BY_NAME.get(job["stage"] or "prepare", pipeline.BY_NAME["prepare"]).title
        live = "Не получилось смонтировать"
        formal = f"Остановились на этапе «{stopped}» · {fmt_seconds(cost)} вернули на баланс"
    else:
        live, formal = sv["live"], f"Этап {sv['index']} из {sv['total']} · {sv['formal']}"
    return {
        "id": str(job["id"]), "title": job["title"], "filename": job["filename"],
        "status": status, "stage": job["stage"], "position": position,
        "live": live, "formal": formal, "pct": 100 if status == "done" else sv["pct"],
        "list_status": list_status(status, sv, position),
        "step": {"uploaded": 1, "rejected": 1, "discarded": 1, "queued": 2, "processing": 2,
                 "failed": 2, "done": 3, "expired": 3}.get(status, 1),
        "stage_index": sv["index"], "stage_total": sv["total"],
        "duration": float(job["duration_s"]) if job["duration_s"] is not None else None,
        "size": job["size_bytes"], "width": job["width"], "height": job["height"],
        "cost": cost, "options": option_rows(job["options"] or {}),
        "enabled": [pipeline.OPTION_TITLES[o] for o in pipeline.OPTIONS if job["options"].get(o)],
        "reject_reason": job["reject_reason"], "error": job["error"],
        "result_duration": float(job["result_duration"]) if job["result_duration"] else None,
        "done_rows": done_rows, "created_at": job["created_at"],
        "thumb": jobs.thumb_path(job["id"]).exists(),
        "subs_on": bool((job["options"] or {}).get("subs")),
        "started_at": job["started_at"], "finished_at": job["finished_at"],
        "expires_at": job["expires_at"],
        "elapsed": ((job["finished_at"] or datetime.now(timezone.utc)) - job["started_at"])
        .total_seconds() if job["started_at"] else None,
    }


def plan_view(job: dict) -> dict:
    """The edit plan for the "done" screen: two tracks + what was cut / inserted and why."""
    r = jobs.stage_results(job["id"])
    duration = float(job["duration_s"] or 0) or 1.0
    d = r.get("dupes") or {}
    pieces = d.get("pieces") or [[0.0, duration]]
    inserts = (r.get("memes") or {}).get("inserts") or []
    src_track, t = [], 0.0
    for a, b in pieces:
        if a - t > 0.05:
            src_track.append({"w": a - t, "kind": "cut"})
        src_track.append({"w": b - a, "kind": "keep"})
        t = b
    if duration - t > 0.05:
        src_track.append({"w": duration - t, "kind": "cut"})
    out_track, ins_by_at = [], sorted(inserts, key=lambda x: x["at"])
    for a, b in pieces:
        inner = [i for i in ins_by_at if a < i["at"] <= b + 1e-3]
        cur = a
        for i in inner:
            out_track.append({"w": i["at"] - cur, "kind": "keep"})
            out_track.append({"w": i["duration"], "kind": "meme", "label": "мем", "title": f"мем «{i['title']}»"})
            cur = i["at"]
        if b - cur > 1e-3:
            out_track.append({"w": b - cur, "kind": "keep"})
    total_out = sum(x["w"] for x in out_track) or 1.0
    scale = max(duration, total_out)
    for x in src_track + out_track:
        x["pct"] = round(100 * x["w"] / scale, 3)
        if x.get("label") and x["pct"] < 4:   # too narrow for the text (Б5): tooltip only
            x["label"] = ""
    rest = round(100 * (scale - total_out) / scale, 3)
    by_id = {ph["id"]: ph for ph in d.get("phrases", [])}

    def why(c):
        ids = c.get("phrases") or []
        if not ids:
            return c["why"]
        parts = []
        for i in ids:
            ph = by_id.get(i)
            if ph:
                t = ph["text"] if len(ph["text"]) <= 60 else ph["text"][:57] + "…"
                parts.append(f"«{t}» — {clean_reason(ph.get('reason') or '') or 'убрано'}")
        return "; ".join(parts) or c["why"]

    cuts = [{"a": c["a"], "b": c["b"], "why": why(c)} for c in d.get("cuts", [])]
    memes = [{"at": i["at"], "title": i["title"], "phrase": i["phrase"], "reason": i["reason"]}
             for i in inserts]
    groups = []
    for g in d.get("groups") or []:
        n = len(g["takes"])
        if g.get("assembled"):
            took = "собрано из дублей " + " и ".join(str(c) for c in g["chosen"])
        elif g.get("chosen"):
            took = f"оставлен {g['chosen'][0]}-й"
        else:
            took = "все убраны"
        first = next((t for t in g["takes"] if t["active"]), g["takes"][0])
        groups.append({"at": first["start"], "thought": clean_reason(g.get("thought") or "") or first["text"][:40],
                       "takes": f"{n} {plural(n, 'попытка', 'попытки', 'попыток')}", "took": took,
                       "reason": clean_reason(g.get("reason") or "")})
    fixes = [f for f in ((r.get("subs") or {}).get("fixes") or []) if f.get("was") != f.get("now")]
    mode = {"llm": "ИИ", "rules": "правила (ИИ-проверка недоступна)",
            "no_speech": "речи нет — не резали", "off": "выключено"}.get(d.get("mode"), "")
    return {"src": src_track, "out": out_track, "rest": rest, "cuts": cuts, "memes": memes,
            "groups": groups, "fixes": fixes,
            "mode": mode, "memes_mode": (r.get("memes") or {}).get("summary", "")}


def list_status(status: str, sv: dict, position) -> dict:
    """«Мои ролики»: the formal name (DESIGN, screen 5)."""
    if status == "processing":
        return {"name": sv["formal"], "sub": f"этап {sv['index']} из {sv['total']}"}
    if status == "queued":
        return {"name": "В очереди", "sub": f"вы {position}-й в очереди" if position else "в очереди"}
    return {"name": {"done": "Готово", "failed": "Ошибка монтажа", "uploaded": "Загружен · не начат",
                     "expired": "Срок хранения истёк", "rejected": "Файл не подошёл",
                     "discarded": "Файл заменён"}.get(status, status), "sub": ""}


def api_job(v: dict) -> dict:
    out = {k: v[k] for k in ("id", "title", "status", "stage", "position", "live", "formal", "pct",
                             "step", "stage_index", "stage_total", "duration", "cost",
                             "reject_reason", "error", "elapsed")}
    return out


# --- app pages ---------------------------------------------------------------------------

@app.get("/new", response_class=HTMLResponse)
def new_page(request: Request, resume: str = ""):
    user = current_user(request)
    if not user:
        return login_redirect(request)
    s = get_settings()
    resume_up = next((u for u in jobs.unfinished_uploads(user.id) if u["id"] == resume), None)
    return page(request, "new.html", user, nav="new", options=option_rows(
        {o: True for o in pipeline.OPTIONS}), limits={"bytes": s.upload_max_bytes,
                                                      "seconds": s.upload_max_seconds},
        resume=resume_up)


@app.get("/videos", response_class=HTMLResponse)
def videos_page(request: Request):
    user = current_user(request)
    if not user:
        return login_redirect(request)
    rows = [job_view(j) for j in jobs.list_for(user.id)]
    in_work = sum(1 for r in rows if r["status"] in ("queued", "processing"))
    uploads = jobs.unfinished_uploads(user.id)
    return page(request, "videos.html", user, nav="videos", rows=rows, in_work=in_work,
                uploads=uploads, poll_uploads=any(u["active"] for u in uploads))


@app.get("/videos/{job_id}", response_class=HTMLResponse)
def video_page(request: Request, job_id: str):
    user = current_user(request)
    if not user:
        return login_redirect(request)
    try:
        job = jobs.get(job_id, user.id)
        if job["status"] == "discarded":  # replaced by «Заменить файл»: gone for the user
            raise jobs.NotFound()
    except (jobs.NotFound, ValueError):
        resp = page(request, "notfound.html", user, nav="videos")
        resp.status_code = 404
        return resp
    v = job_view(job)
    if v["status"] in ("uploaded", "rejected"):
        s = get_settings()
        return page(request, "new.html", user, nav="new", job=v, options=v["options"] if
                    any(o["on"] for o in v["options"]) else option_rows(
                        {o: True for o in pipeline.OPTIONS}),
                    limits={"bytes": s.upload_max_bytes, "seconds": s.upload_max_seconds})
    if v["status"] in ("done", "expired"):
        with tx() as c:
            charged = c.execute("SELECT seconds FROM ledger WHERE job_id = %s AND kind = 'charge'",
                                (job["id"],)).fetchone()
        return page(request, "done.html", user, nav="videos", job=v,
                    charged=charged["seconds"] if charged else None,
                    plan=plan_view(job), files={"subs": bool(job.get("result_subs_path")),
                                                "srt": bool(job.get("result_srt_path"))})
    return page(request, "status.html", user, nav="videos", job=v)


@app.get("/balance", response_class=HTMLResponse)
def balance_page(request: Request):
    user = current_user(request)
    if not user:
        return login_redirect(request)
    with tx() as c:
        hist = ledger.history(c, user.id)
    return page(request, "balance.html", user, nav="balance", history=hist,
                packs=[{"v": 100, "hint": "короткий рилс"},
                       {"v": 1000, "hint": "около 17 минут исходника"},
                       {"v": 3000, "hint": "ровно 50 минут исходника"}])


# --- JSON API ----------------------------------------------------------------------------

def api_user(request: Request):
    user = current_user(request)
    return user, (None if user else api_error(401, "auth", "Сессия закончилась — войдите снова."))


@app.get("/api/me")
def api_me(request: Request):
    user, err = api_user(request)
    if err:
        return err
    return {"login": user.login, "roles": user.roles, **balance_of(user.id)}


@app.get("/api/uploads/{upload_id}")
def api_upload(request: Request, upload_id: str):
    """After tus finished: has the server checked the file yet?"""
    user, err = api_user(request)
    if err:
        return err
    job = jobs.job_for_upload(upload_id, user.id)
    if job is None and jobs.recover_finished(upload_id, user.id):
        job = jobs.job_for_upload(upload_id, user.id)
    if job is None:
        return {"state": "processing"}
    if job["status"] == "rejected":
        title, _, hint = (job["reject_reason"] or "").partition("\n")
        return {"state": "rejected", "job_id": str(job["id"]), "title": title, "hint": hint}
    if job["duration_s"] is None:
        return {"state": "processing", "job_id": str(job["id"])}
    return {"state": "ready", "job_id": str(job["id"]), "duration": float(job["duration_s"]),
            "cost": ledger.cost_of(job["duration_s"]), "width": job["width"],
            "height": job["height"], "size": job["size_bytes"], **balance_of(user.id)}


@app.get("/api/uploads-lookup")
def api_upload_lookup(request: Request, fp: str = ""):
    """«Тот же файл ещё раз»: resume, open the draft, or start a new upload."""
    user, err = api_user(request)
    if err:
        return err
    if not fp:
        return {"state": "none"}
    return jobs.lookup(user.id, fp[:400])


@app.post("/api/uploads/{upload_id}/discard")
def api_discard_upload(request: Request, upload_id: str):
    user, err = api_user(request)
    if err:
        return err
    ok = jobs.discard(user.id, upload_id=upload_id)
    log.info("upload=%s discarded by user=%s ok=%s", upload_id, user.id, ok)
    return {"ok": ok}


@app.post("/api/jobs/{job_id}/discard")
def api_discard_job(request: Request, job_id: str):
    user, err = api_user(request)
    if err:
        return err
    try:
        ok = jobs.discard(user.id, job_id=job_id)
    except ValueError:
        ok = False
    log.info("job=%s draft discarded by user=%s ok=%s", job_id, user.id, ok)
    return {"ok": ok} if ok else api_error(409, "state", "Этот ролик уже в монтаже — его нельзя заменить.")


@app.post("/api/client-log")
async def api_client_log(request: Request):
    """Upload errors seen by the browser, so they can be found in the logs (RUNBOOK)."""
    user, err = api_user(request)
    if err:
        return err
    try:
        b = await request.json()
    except json.JSONDecodeError:
        b = {}
    log.warning("upload=%s client user=%s event=%s status=%s message=%s",
                str(b.get("upload_id") or "-")[:64], user.id, str(b.get("event") or "-")[:40],
                str(b.get("status") or "-")[:8], str(b.get("message") or "")[:300])
    return {"ok": True}


@app.get("/api/jobs/{job_id}")
def api_job_status(request: Request, job_id: str):
    user, err = api_user(request)
    if err:
        return err
    try:
        job = jobs.get(job_id, user.id)
    except (jobs.NotFound, ValueError):
        return api_error(404, "not_found", "Ролик не найден.")
    return {**api_job(job_view(job)), "balance": balance_of(user.id)}


@app.post("/api/jobs/{job_id}/start")
async def api_start(request: Request, job_id: str):
    user, err = api_user(request)
    if err:
        return err
    try:
        body = await request.json()
    except json.JSONDecodeError:
        body = {}
    try:
        job = jobs.start(job_id, user.id, body.get("options") or {})
    except (jobs.NotFound, ValueError):
        return api_error(404, "not_found", "Ролик не найден.")
    except jobs.BadState as e:
        if str(e) in ("rejected", "expired"):
            return api_error(409, str(e), "Этот файл не подошёл для монтажа. Выберите другой файл.")
        return api_error(409, "state", "Монтаж этого ролика уже запущен.")
    except ledger.InsufficientBalance:
        return api_error(402, "balance", "На балансе меньше секунд, чем длится ролик. Пополните баланс.")
    return {"id": str(job["id"]), "status": job["status"]}


@app.post("/api/balance/topup")
async def api_topup(request: Request):
    user, err = api_user(request)
    if err:
        return err
    try:
        seconds = int((await request.json()).get("seconds"))
        with tx() as c:
            ledger.topup(c, user.id, seconds)
    except (ValueError, TypeError, json.JSONDecodeError):
        return api_error(400, "pack", "Выберите пакет: 100, 1000 или 3000 секунд.")
    return balance_of(user.id)


FILE_KINDS = {  # kind -> (column, suffix of the download name, content type)
    "clean": ("result_path", "монтаж.mp4", "video/mp4"),
    "subs": ("result_subs_path", "монтаж с субтитрами.mp4", "video/mp4"),
    "srt": ("result_srt_path", "субтитры.srt", "application/x-subrip; charset=utf-8"),
}


def _file_response(job: dict, inline: bool, kind: str = "clean") -> Response:
    if kind not in FILE_KINDS:
        return api_error(404, "not_found", "Файл не найден.")
    col, suffix, ctype = FILE_KINDS[kind]
    path = job.get(col)
    if job["status"] != "done" or not path or not Path(path).exists():
        return api_error(404, "not_found", "Файл не найден или срок хранения истёк.")
    rel = Path(path).relative_to(get_settings().jobs_dir)
    name = f"{job['title']} — {suffix}"
    disp = "inline" if inline else "attachment"
    return Response(status_code=200, headers={
        "X-Accel-Redirect": f"/_protected/{quote(str(rel))}",
        "Content-Type": ctype,
        "Content-Disposition": f"{disp}; filename=\"{Path(path).name}\"; filename*=UTF-8''{quote(name)}",
        "Cache-Control": "private, no-store"})


@app.get("/api/jobs/{job_id}/download")
def api_download(request: Request, job_id: str, kind: str = "clean"):
    user, err = api_user(request)
    if err:
        return err
    try:
        job = jobs.get(job_id, user.id)
    except (jobs.NotFound, ValueError):
        return api_error(404, "not_found", "Ролик не найден.")
    return _file_response(job, inline=False, kind=kind)


@app.get("/api/jobs/{job_id}/thumb")
def api_thumb(request: Request, job_id: str):
    user, err = api_user(request)
    if err:
        return err
    try:
        job = jobs.get(job_id, user.id)
    except (jobs.NotFound, ValueError):
        return api_error(404, "not_found", "Ролик не найден.")
    p = jobs.thumb_path(job["id"])
    if not p.exists():
        return api_error(404, "not_found", "Миниатюры нет.")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/jobs/{job_id}/media")
def api_media(request: Request, job_id: str):
    user, err = api_user(request)
    if err:
        return err
    try:
        job = jobs.get(job_id, user.id)
    except (jobs.NotFound, ValueError):
        return api_error(404, "not_found", "Ролик не найден.")
    # the preview shows the version with subtitles when there is one
    return _file_response(job, inline=True, kind="subs" if job.get("result_subs_path") else "clean")


# --- internal: nginx auth_request and tusd hooks (not reachable through nginx) -----------

@app.get("/internal/tus-auth")
def tus_auth(request: Request):
    user = current_user(request)
    if user is None:
        return Response(status_code=401)
    uri = request.headers.get("x-original-uri", "")
    path = urlparse(uri).path
    rest = path.removeprefix("/files").strip("/")
    if rest:  # HEAD / PATCH / DELETE of an existing upload: only its owner
        if jobs.upload_owner(rest) != user.id:
            return Response(status_code=403)
    return Response(status_code=200, headers={"X-User-Id": str(user.id)})


def _reject(status: int, title: str, hint: str = "", code: str = "") -> dict:
    log.info("upload pre-create rejected status=%s code=%s: %s %s", status, code or "-", title, hint)
    body = {"title": title, "hint": hint, "message": f"{title}. {hint}".strip(), "code": code}
    return {"RejectUpload": True, "HTTPResponse": {
        "StatusCode": status, "Body": json.dumps(body, ensure_ascii=False),
        "Header": {"Content-Type": "application/json; charset=utf-8"}}}


def _hdr(headers: dict, name: str) -> str:
    for k, v in (headers or {}).items():
        if k.lower() == name.lower():
            return v[0] if isinstance(v, list) and v else (v or "")
    return ""


def pre_create(event: dict) -> dict:
    s = get_settings()
    up = event.get("Upload", {})
    uid = _hdr(event.get("HTTPRequest", {}).get("Header", {}), "X-User-Id")
    if not uid.isdigit():
        return _reject(401, "Сессия закончилась", "Войдите снова.", "auth")
    user_id = int(uid)
    meta = up.get("MetaData") or {}
    filename = (meta.get("filename") or "").strip()[:255] or "video.mp4"
    size = int(up.get("Size") or 0)
    if up.get("SizeIsDeferred") or size <= 0:
        return _reject(400, "Не удалось определить размер файла", "Выберите файл ещё раз.")
    if not filename.lower().endswith(ALLOWED_EXT):
        ext = filename.rsplit(".", 1)[-1].upper() if "." in filename else "файла"
        return _reject(415, f"Формат {ext} не поддерживается",
                       "Загрузите MP4 или MOV (H.264 или HEVC) — подойдёт обычная запись камеры телефона.")
    if size > s.upload_max_bytes:
        gb = str(round(size / 1024 ** 3, 1)).replace(".", ",")
        return _reject(413, f"Файл {gb} ГБ — максимум {s.upload_max_bytes // 1024 ** 3} ГБ",
                       "Снимите в 1080p или сожмите файл.")
    try:
        duration = float(meta.get("duration") or 0) or None
    except ValueError:
        duration = None
    if duration and duration > s.upload_max_seconds + 0.5:
        m, sec = divmod(int(round(duration)), 60)
        return _reject(413, f"Ролик {m}:{sec:02d} — максимум {s.upload_max_seconds // 60} минут",
                       "Обрежьте ролик или разделите его на части.")
    if duration:
        with tx() as c:
            have = ledger.available(c, user_id)
            need = ledger.cost_of(duration)
            if have < need:
                m, sec = divmod(int(round(duration)), 60)
                return _reject(402, "Не хватает секунд монтажа",
                               f"Ролик {m}:{sec:02d} — нужно {fmt_seconds(need)}, на балансе {fmt_seconds(have)}.",
                               "balance")
    upload_id = secrets.token_hex(16)
    fp = (meta.get("fp") or "").strip()[:400] or None
    jobs.register_upload(upload_id, user_id, filename, size, duration, fp)
    log.info("upload=%s pre-create ok user=%s size=%s duration=%s", upload_id, user_id, size, duration)
    return {"ChangeFileInfo": {"ID": upload_id, "MetaData": {
        "filename": filename, "filetype": meta.get("filetype", ""), "owner": str(user_id)}}}


@app.post("/internal/tusd-hooks")
async def tusd_hooks(request: Request):
    body = await request.json()
    kind = body.get("Type")
    event = body.get("Event", {})
    up = event.get("Upload", {})
    if kind == "pre-create":
        return pre_create(event)
    if kind == "post-finish":
        log.info("upload=%s post-finish size=%s", up.get("ID"), up.get("Size"))
        path = (up.get("Storage") or {}).get("Path") or str(get_settings().uploads_dir / up["ID"])
        # ffprobe can take a few seconds; do not hold the hook
        threading.Thread(target=_finish_safe, args=(up["ID"], path, int(up.get("Size") or 0)),
                         daemon=True).start()
        return {}
    if kind == "post-terminate":
        log.info("upload=%s post-terminate (cancelled by the user)", up.get("ID"))
        jobs.cancel_upload(up.get("ID", ""))
        return {}
    return {}


def _finish_safe(upload_id: str, path: str, size: int) -> None:
    try:
        jobs.finish_upload(upload_id, path, size)
        log.info("upload=%s checked", upload_id)
    except Exception:
        log.exception("upload=%s post-finish failed", upload_id)
