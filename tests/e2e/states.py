"""Screenshots of the states added in the design update (27.11): upload errors before the upload,
server rejection after it, a failed montage, a result with subtitles off.

usage: python tests/e2e/states.py https://HOST OUTDIR --media DIR [--insecure] [--mobile]
DIR must contain: clip.avi, long16min.mp4, badcodec.mp4 (MPEG-4 Part 2), short.mp4 (H.264, < 1 min).
A failed job is made by removing the source file on the server right after the upload, so the
script must run on the server (it reads the job's path through docker compose).
"""
import argparse
import json
import re
import subprocess
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("out")
    ap.add_argument("--media", required=True)
    ap.add_argument("--insecure", action="store_true")
    ap.add_argument("--mobile", action="store_true")
    a = ap.parse_args()
    media, out = Path(a.media), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    tag = "mobile" if a.mobile else "desktop"
    res = {"viewport": tag, "console": [], "states": {}}
    with sync_playwright() as p:
        b = p.chromium.launch()
        opts = dict(**p.devices["iPhone 13"]) if a.mobile else {"viewport": {"width": 1440, "height": 900}}
        ctx = b.new_context(**opts, ignore_https_errors=a.insecure)
        page = ctx.new_page()
        page.on("console", lambda m: res["console"].append(m.text) if m.type == "error" else None)

        def shot(name, sel=None):
            page.screenshot(path=str(out / f"{tag}-state-{name}.png"), full_page=True)
            if sel:
                res["states"][name] = page.locator(sel).inner_text().replace("\n", " | ")

        page.goto(a.base + "/login")
        page.get_by_role("button", name="Получить демо-доступ").click()
        page.get_by_role("button", name="Копировать").first.click()
        shot("demo-issued", ".login-card")
        page.get_by_role("button", name="Войти с этими данными").click()
        expect(page.get_by_role("heading", name="Новый ролик")).to_be_visible()

        def pick(name):
            page.goto(a.base + "/new")
            page.locator("[data-file]").set_input_files(str(media / name))

        pick("clip.avi")
        expect(page.locator("[data-state=error]")).to_be_visible()
        shot("error-format", "[data-state=error]")
        pick("long16min.mp4")
        expect(page.locator("[data-state=error]")).to_be_visible(timeout=15000)
        shot("error-length", "[data-state=error]")
        pick("badcodec.mp4")
        expect(page.locator("[data-error-note]")).to_have_text(re.compile("в монтаж не отправлен"), timeout=60000)
        res["states"]["rejected-wait"] = page.locator("[data-wait]").inner_text()
        shot("rejected", "[data-state=error]")

        # balance: spend the balance with a top-up of 0? -> make a long-enough clip unaffordable
        # via the API is simpler: the demo account has 3000 s; long16min is over the length limit,
        # so the balance error is shown by lowering the balance first.
        login = page.evaluate("fetch('/api/me').then(r => r.json())")["login"]
        subprocess.run(["docker", "compose", "exec", "-T", "app", "python3", "-m", "app.cli",
                        "reset-balance", login, "--seconds", "5"], check=True, capture_output=True)
        pick("short.mp4")
        expect(page.locator("[data-error-topup]")).to_be_visible(timeout=15000)
        shot("error-balance", "[data-state=error]")
        subprocess.run(["docker", "compose", "exec", "-T", "app", "python3", "-m", "app.cli",
                        "reset-balance", login], check=True, capture_output=True)

        # subtitles off -> done screen with one «Скачать MP4 · субтитры были выключены»
        page.goto(a.base + "/new")
        page.locator("[data-opt=subs]").click()
        page.locator("[data-opt=memes]").click()
        page.locator("[data-file]").set_input_files(str(media / "short.mp4"))
        page.get_by_role("button", name="Начать монтаж").click(timeout=120000)
        expect(page.locator("[data-done-link]")).to_be_visible(timeout=180000)
        shot("status-done-no-memes", "[data-clap]")
        page.locator("[data-done-link]").click()
        expect(page.get_by_text("субтитры были выключены")).to_be_visible()
        shot("done-no-subs", ".panel")
        # restore the defaults for the next runs
        page.goto(a.base + "/new")
        page.locator("[data-opt=subs]").click()
        page.locator("[data-opt=memes]").click()

        # failed montage: remove the source on the server before the worker gets it
        page.goto(a.base + "/new")
        page.locator("[data-file]").set_input_files(str(media / "short.mp4"))
        expect(page.get_by_role("button", name="Начать монтаж")).to_be_visible(timeout=120000)
        job = page.url.rstrip("/").split("/")[-1]
        src = subprocess.run(["docker", "compose", "exec", "-T", "db", "psql", "-U", "montage", "-d", "montage",
                              "-tAc", f"select src_path from jobs where id='{job}'"],
                             capture_output=True, text=True, check=True).stdout.strip()
        Path(src).unlink(missing_ok=True)
        page.get_by_role("button", name="Начать монтаж").click()
        expect(page.locator("[data-failed-extra]")).to_be_visible(timeout=300000)
        shot("failed", "[data-clap]")
        res["states"]["failed-panel"] = page.locator(".panel, .m-status").first.inner_text().replace("\n", " | ")
        page.goto(a.base + "/videos")
        shot("videos-with-failed", ".rows")
        b.close()
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
