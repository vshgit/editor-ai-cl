"""Browser path: demo access -> login -> upload -> options -> queue -> stages -> done -> download,
plus the videos and balance screens. Desktop (1440x900) and phone (390x844) viewports.

usage: python tests/e2e/browser.py https://HOST FILE OUTDIR [--insecure] [--mobile]
Needs: pip install playwright && python -m playwright install chromium
Writes screenshots to OUTDIR and prints a JSON summary (console errors included).
"""
import argparse
import json
import re
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("file")
    ap.add_argument("out")
    ap.add_argument("--insecure", action="store_true")
    ap.add_argument("--mobile", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    tag = "mobile" if a.mobile else "desktop"
    summary = {"viewport": tag, "console": [], "steps": []}

    with sync_playwright() as p:
        browser = p.chromium.launch()
        if a.mobile:
            ctx = browser.new_context(**p.devices["iPhone 13"], ignore_https_errors=a.insecure,
                                      accept_downloads=True)
        else:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900},
                                      ignore_https_errors=a.insecure, accept_downloads=True)
        page = ctx.new_page()
        page.on("console", lambda m: summary["console"].append(f"{m.type}: {m.text}")
                if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: summary["console"].append(f"pageerror: {e}"))

        def shot(name):
            page.screenshot(path=str(out / f"{tag}-{name}.png"), full_page=True)
            summary["steps"].append(name)

        page.goto(a.base + "/")
        expect(page.get_by_role("heading", name="Вход в монтажку")).to_be_visible()
        shot("01-login")
        page.get_by_role("button", name="Получить демо-доступ").click()
        expect(page.get_by_role("heading", name="Ваш демо-доступ")).to_be_visible()
        summary["login"] = page.locator("[data-demo-login]").inner_text()
        shot("02-demo")
        page.get_by_role("button", name="Войти с этими данными").click()
        expect(page.get_by_role("heading", name="Новый ролик")).to_be_visible()
        shot("03-new-empty")

        # options: switch off the memes, keep the rest
        memes = page.locator("[data-opt=memes]")
        memes.click()
        expect(memes).to_have_attribute("aria-pressed", "false")
        page.locator("[data-file]").set_input_files(a.file)
        expect(page.locator("[data-state=transfer]")).to_be_visible(timeout=15000)
        shot("04-uploading")
        start = page.get_by_role("button", name="Начать монтаж")
        expect(start).to_be_visible(timeout=120000)
        summary["cost"] = page.locator("[data-cost]").inner_text()
        shot("05-uploaded")
        start.click()
        expect(page.locator("[data-clap]")).to_be_visible()
        time.sleep(1.5)
        shot("06-status")
        seen = set()
        t0 = time.time()
        while time.time() - t0 < 180:
            seen.add(page.locator("[data-live]").inner_text())
            if page.locator("[data-done-link]").is_visible():
                break
            time.sleep(0.7)
        summary["live_lines"] = sorted(seen)
        shot("07-status-done")
        page.locator("[data-done-link]").click()
        expect(page.get_by_role("heading", name="Снято!")).to_be_visible()
        what = page.locator(".did").inner_text()
        summary["what_done"] = what
        shot("08-done")
        with page.expect_download() as dl:
            page.get_by_text("Скачать MP4").click()
        d = dl.value
        target = out / f"{tag}-result.mp4"
        d.save_as(target)
        summary["download"] = {"name": d.suggested_filename, "bytes": target.stat().st_size}

        if a.mobile:
            page.get_by_role("link", name="Мои ролики").last.click()
        else:
            page.get_by_role("navigation", name="Разделы").first.get_by_role("link", name="Мои ролики").click()
        expect(page.get_by_role("heading", name="Мои ролики")).to_be_visible()
        shot("09-videos")
        page.goto(a.base + "/balance")
        before = page.locator(".bal-big").inner_text()
        page.locator("[data-pack='100']").click()
        page.get_by_role("button", name=re.compile("Зачислить")).click()
        expect(page.locator(".bal-big")).not_to_have_text(before)
        summary["balance"] = {"before": before, "after": page.locator(".bal-big").inner_text(),
                              "history": page.locator(".hist").inner_text().split("\n")[:12]}
        shot("10-balance")
        # session expiry -> back to login with a message, then to the same screen
        ctx.clear_cookies()
        page.goto(a.base + "/videos")
        expect(page.get_by_text("Сессия закончилась")).to_be_visible()
        shot("11-expired")
        browser.close()
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
