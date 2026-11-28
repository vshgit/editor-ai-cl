"""TASK-05, 2a: «Эту загрузку продолжает другая вкладка» only when it is true.

Slow network (CDP throttling), several tabs of one browser (shared localStorage):
1  tab A uploads; tabs B and C open «Новый ролик» -> a clean screen (no hint about an upload
   that is going on), A keeps uploading, never «другая вкладка» (before: their HEAD interrupted A)
2  a stray request to the same upload (like a hung request of a slow connection: HEAD
   from this session, nothing written after it) -> A says «Загрузка не продолжилась»,
   retries by itself and continues; no «другая вкладка»
3  tab B picks the same file -> B: «Этот файл сейчас загружается в другой вкладке», A goes on
4  tab A is closed -> a new tab shows «Загрузка … остановлена»; B sees the upload stopped
   growing, continues by itself, finishes; one upload id, no new POST /files/

usage: python tests/e2e/other_tab.py https://HOST FILE OUTDIR [--mbps 4] [--insecure]
"""
import argparse
import json
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

OTHER = "Эту загрузку продолжает другая вкладка"
STALLED = "Загрузка не продолжилась"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("file")
    ap.add_argument("out")
    ap.add_argument("--mbps", type=float, default=4)
    ap.add_argument("--insecure", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    res = {"console": [], "posts": 0, "ok": {}}
    fp = None

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1440, "height": 900}, ignore_https_errors=a.insecure)
        ctx.on("request", lambda r: res.__setitem__("posts", res["posts"] + 1)
               if r.method == "POST" and r.url.rstrip("/").endswith("/files") else None)

        def tab(throttled=True):
            pg = ctx.new_page()
            pg.on("console", lambda m: res["console"].append(m.text) if m.type == "error" else None)
            cdp = ctx.new_cdp_session(pg)
            cdp.send("Network.enable")
            if throttled:
                cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 40,
                         "downloadThroughput": -1, "uploadThroughput": a.mbps * 1e6 / 8})
            pg._cdp = cdp
            return pg

        def unthrottle(pg):
            pg._cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0,
                         "downloadThroughput": -1, "uploadThroughput": -1})

        def pct(pg):
            return float(pg.locator("[data-pct]").inner_text().rstrip("%") or 0)

        def lookup():
            r = ctx.request.get(a.base + "/api/uploads-lookup?fp=" + fp)
            return r.json()

        def saw(pg, text, secs):
            """True if `text` shows up on the page within `secs` seconds."""
            end = time.time() + secs
            while time.time() < end:
                if text in pg.locator("main").inner_text():
                    return True
                time.sleep(0.5)
            return False

        A = tab()
        A.goto(a.base + "/login")
        A.get_by_role("button", name="Получить демо-доступ").click()
        A.get_by_role("button", name="Войти с этими данными").click()
        expect(A.get_by_role("heading", name="Новый ролик")).to_be_visible()
        A.wait_for_load_state("networkidle")  # new.js must be wired before a file is chosen

        A.locator("[data-file]").set_input_files(a.file)
        expect(A.locator("[data-uploading]")).to_contain_text("Не закрывайте вкладку")
        end = time.time() + 120
        while pct(A) < 1:
            if time.time() > end:
                raise SystemExit("the upload did not start in 2 min")
            time.sleep(0.5)
        print("uploading", flush=True)
        name = Path(a.file).name
        size = Path(a.file).stat().st_size
        lm = A.evaluate("() => document.querySelector('[data-file]').files[0].lastModified")
        import urllib.parse
        fp = urllib.parse.quote(f"{name}|{size}|{lm}")
        up = lookup()
        res["upload_id"] = up.get("upload_id")

        # 1: new tabs while A is uploading: a clean screen, no hint, A is not disturbed
        p0 = pct(A)
        B = tab()
        B.goto(a.base + "/new")
        C = tab()
        C.goto(a.base + "/new")
        time.sleep(10)
        res["1_hint_shown"] = B.locator("[data-resume-hint]").is_visible() or C.locator("[data-resume-hint]").is_visible()
        other1 = saw(A, OTHER, 5) or saw(A, STALLED, 0.1)
        res["1_pct"] = [p0, pct(A)]
        res["ok"]["1_new_tabs_clean_and_harmless"] = not res["1_hint_shown"] and not other1 and pct(A) > p0
        B.screenshot(path=str(out / "1-B-clean.png"))
        C.close()

        print("1 done", res["ok"], flush=True)
        # 2: a stray request on the same upload, nothing written after it
        off0 = lookup()["offset"]
        ctx.request.fetch(a.base + "/files/" + res["upload_id"], method="HEAD",
                          headers={"Tus-Resumable": "1.0.0"})
        res["2_stalled_shown"] = saw(A, STALLED, 15)
        A.screenshot(path=str(out / "2-A-stalled.png"))
        res["2_other_shown"] = OTHER in A.locator("main").inner_text()
        end = time.time() + 60
        while time.time() < end and lookup()["offset"] <= off0 + 200_000:
            time.sleep(1)
        res["2_offsets"] = [off0, lookup()["offset"]]
        res["ok"]["2_stray_request_honest_and_continues"] = (res["2_stalled_shown"] and not res["2_other_shown"]
                                                             and res["2_offsets"][1] > off0 + 200_000)

        print("2 done", res["ok"], flush=True)
        # 3: B picks the same file while A uploads -> B says so and does not take it over
        end = time.time() + 90  # A must really be uploading again (not in a pause before a retry)
        while time.time() < end:
            o1 = lookup()["offset"]
            time.sleep(3)
            if lookup()["offset"] > o1 and "загружаем" in A.locator("[data-transfer-label]").inner_text():
                break
        B.locator("[data-file]").set_input_files(a.file)
        picked = "Этот файл сейчас загружается в другой вкладке"
        res["3_B_says_other_tab"] = saw(B, picked, 45)
        B.screenshot(path=str(out / "3-B-picked.png"))
        p3 = pct(A)
        res["3_A_disturbed"] = saw(A, OTHER, 10) or saw(A, STALLED, 0.1)
        res["ok"]["3_pick_does_not_take_over"] = (res["3_B_says_other_tab"] and not res["3_A_disturbed"]
                                                  and pct(A) > p3)

        print("3 done", res["ok"], flush=True)
        # 4: A is closed -> the upload stands still: a new tab shows the hint; B continues by itself
        A.close()
        D = tab()
        D.goto(a.base + "/new")
        try:
            expect(D.locator("[data-resume-hint]")).to_be_visible(timeout=20000)
            res["4_hint"] = D.locator("[data-resume-hint]").inner_text()
        except Exception:
            res["4_hint"] = None
        D.screenshot(path=str(out / "4-D-hint.png"))
        D.close()
        end = time.time() + 90
        while time.time() < end and B.locator("[data-state=transfer]").is_hidden():
            time.sleep(1)
        res["4_B_took_over"] = B.locator("[data-state=transfer]").is_visible()
        unthrottle(B)
        try:
            expect(B.get_by_role("button", name="Начать монтаж")).to_be_visible(timeout=600000)
            res["4_finished"] = True
        except Exception:
            res["4_finished"] = False
        B.screenshot(path=str(out / "4-B-done.png"))
        res["ok"]["4_stalled_hint_and_takeover_one_upload"] = (bool(res["4_hint"]) and res["4_B_took_over"]
                                                              and res["4_finished"] and res["posts"] == 1)
        b.close()

    res["ok_all"] = all(res["ok"].values())
    print(json.dumps(res, ensure_ascii=False, indent=1))
    raise SystemExit(0 if res["ok_all"] else 1)


if __name__ == "__main__":
    main()
