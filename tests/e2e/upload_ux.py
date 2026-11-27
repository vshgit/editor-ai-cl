"""TASK-03, section 7 in a real browser.

A  leave the page mid-upload -> «Мои ролики» shows «Загружается/Загрузка остановлена · N %»
   -> «Продолжить» -> pick the same file -> the SAME upload continues (no new POST /files/)
B  the same file again after it is uploaded -> the draft opens with «Этот ролик уже загружен»
C  «Заменить файл» -> confirm dialog -> «Сбросить и заменить» -> the draft is gone, the same
   file uploads again and is ready (Б8)
D  no option selected -> «Выберите хотя бы одну опцию»
E  after the montage, the same file -> a new upload is allowed
F  upload a file, then «Заменить файл» -> «Сбросить и заменить» WITHOUT a reload -> an empty
   «Новый ролик» that stays empty; the old draft address -> «Ролик не найден» (Б7)

usage: python tests/e2e/upload_ux.py https://HOST BIG_FILE SMALL_FILE OUTDIR [--mobile]
         [--fresh FILE]   # a short clip not uploaded before by this account (scenario F)
"""
import argparse
import json
import re
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("big")
    ap.add_argument("small")
    ap.add_argument("out")
    ap.add_argument("--mobile", action="store_true")
    ap.add_argument("--mbps", type=float, default=40)
    ap.add_argument("--fresh", default=None)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    tag = "mobile" if a.mobile else "desktop"
    res = {"viewport": tag, "console": [], "posts": 0}
    with sync_playwright() as p:
        b = p.chromium.launch()
        opts = dict(**p.devices["iPhone 13"]) if a.mobile else {"viewport": {"width": 1440, "height": 900}}
        ctx = b.new_context(**opts)
        page = ctx.new_page()
        page.on("console", lambda m: res["console"].append(m.text) if m.type == "error" else None)
        page.on("request", lambda r: res.__setitem__("posts", res["posts"] + 1)
                if r.method == "POST" and "/files/" in r.url else None)
        cdp = ctx.new_cdp_session(page)
        cdp.send("Network.enable")

        def throttle(on):
            cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 10,
                     "downloadThroughput": -1, "uploadThroughput": a.mbps * 1e6 / 8 if on else -1})

        def shot(n):
            page.screenshot(path=str(out / f"{tag}-ux-{n}.png"), full_page=True)

        page.goto(a.base + "/login")
        page.get_by_role("button", name="Получить демо-доступ").click()
        page.get_by_role("button", name="Войти с этими данными").click()
        expect(page.get_by_role("heading", name="Новый ролик")).to_be_visible()

        # A: leave mid-upload and come back
        throttle(True)
        page.locator("[data-file]").set_input_files(a.big)
        expect(page.locator("[data-uploading]")).to_contain_text("Не закрывайте вкладку")
        pct = page.locator("[data-pct]")
        while int(pct.inner_text().rstrip("%") or 0) < 10:
            time.sleep(0.5)
        posts_before = res["posts"]
        page.goto(a.base + "/videos")
        row = page.locator(".row").filter(has_text=re.compile("Загружается|Загрузка остановлена")).first
        expect(row).to_be_visible()
        res["A_row"] = row.locator(".st-name").inner_text() if not a.mobile else row.locator(".row-sub-m").inner_text()
        shot("A-videos")
        row.get_by_role("link", name="Продолжить").click()
        expect(page.locator("[data-resume-server]")).to_be_visible()
        res["A_hint"] = page.locator("[data-resume-server]").inner_text()
        shot("A-resume-hint")
        throttle(False)
        page.locator("[data-file]").set_input_files(a.big)
        expect(page.get_by_role("button", name="Начать монтаж")).to_be_visible(timeout=300000)
        res["A_new_posts_after_return"] = res["posts"] - posts_before
        res["A_resumed"] = res["A_new_posts_after_return"] == 0

        # D: no options -> the reason on the button
        for o in ("dupes", "subs", "color", "memes"):
            btn = page.locator(f"[data-opt={o}]")
            if btn.get_attribute("aria-pressed") == "true":
                btn.click()
        res["D_wait"] = page.locator("[data-wait]").inner_text()
        shot("D-no-options")
        for o in ("dupes", "subs", "color", "memes"):
            page.locator(f"[data-opt={o}]").click()

        # B: small file uploaded -> the same file again opens the draft
        page.goto(a.base + "/new")
        page.locator("[data-file]").set_input_files(a.small)
        expect(page.get_by_role("button", name="Начать монтаж")).to_be_visible(timeout=120000)
        draft_url = page.url
        page.goto(a.base + "/new")
        page.locator("[data-file]").set_input_files(a.small)
        expect(page.locator("[data-flash]")).to_have_text(re.compile("уже загружен"), timeout=30000)
        res["B_same_url"] = page.url.split("?")[0] == draft_url.split("?")[0]
        shot("B-already")

        # C: replace with confirm -> draft discarded -> upload again works
        posts_before = res["posts"]
        page.get_by_role("button", name="Заменить файл").click()
        dlg = page.locator("dialog[data-confirm]")
        expect(dlg).to_be_visible()
        res["C_dialog"] = dlg.inner_text().replace("\n", " | ")
        shot("C-confirm")
        dlg.get_by_role("button", name="Сбросить и заменить").click()
        expect(page.locator("[data-state=empty]:visible").first).to_be_visible()
        page.locator("[data-file]").set_input_files(a.small)
        expect(page.get_by_role("button", name="Начать монтаж")).to_be_visible(timeout=120000)
        res["C_reupload_posts"] = res["posts"] - posts_before
        res["C_ok"] = res["C_reupload_posts"] == 1 and page.url.split("?")[0] != draft_url.split("?")[0]

        # E: after the montage the same file uploads anew
        page.get_by_role("button", name="Начать монтаж").click()
        expect(page.locator("[data-done-link]")).to_be_visible(timeout=300000)
        posts_before = res["posts"]
        page.goto(a.base + "/new")
        page.locator("[data-file]").set_input_files(a.small)
        expect(page.get_by_role("button", name="Начать монтаж")).to_be_visible(timeout=120000)
        res["E_new_upload"] = res["posts"] - posts_before == 1
        page.goto(a.base + "/videos")
        res["E_videos"] = [r.inner_text().replace("\n", " | ")[:160] for r in page.locator(".row").all()][:4]
        shot("E-videos")

        # F: replace right after the upload, in the same page (Б7)
        if a.fresh:
            page.goto(a.base + "/new")
            page.locator("[data-file]").set_input_files(a.fresh)
            page.wait_for_url(re.compile(r"/videos/[0-9a-f-]+$"), timeout=120000)
            expect(page.get_by_role("button", name="Начать монтаж")).to_be_visible()
            f_draft = page.url
            page.get_by_role("button", name="Заменить файл").click()
            page.locator("dialog[data-confirm]").get_by_role("button", name="Сбросить и заменить").click()
            page.wait_for_timeout(3000)  # the bug: a reload brought the draft back
            res["F_url"] = page.url.replace(a.base, "")
            res["F_empty"] = page.locator("[data-state=empty]:visible").count() > 0 and \
                not page.get_by_role("button", name="Начать монтаж").is_visible()
            shot("F-after-replace")
            r = page.goto(f_draft)
            res["F_old_draft"] = r.status
            res["F_ok"] = res["F_empty"] and res["F_url"] == "/new" and r.status == 404
        b.close()
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
