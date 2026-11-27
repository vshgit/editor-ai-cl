"""Scenario 3b in a real browser: restart the server in the middle of an upload; the browser
must continue the SAME upload (one POST /files/), not start from zero.

usage: python tests/e2e/resume_browser.py https://HOST BIG_FILE [--insecure] [--mbps 40]
         [--services "tusd app"]   # what to restart (docker compose restart ...)
Run on the server (it calls docker compose). Upload speed is throttled through CDP so the
restart lands mid-upload.
"""
import argparse
import json
import subprocess
import time

from playwright.sync_api import expect, sync_playwright


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("file")
    ap.add_argument("--insecure", action="store_true")
    ap.add_argument("--mbps", type=float, default=40, help="upload throttle, megabit/s")
    ap.add_argument("--services", default="tusd app")
    ap.add_argument("--at-pct", type=float, default=20)
    a = ap.parse_args()
    res = {"creates": 0, "patches": 0, "head_status": [], "console": []}
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1440, "height": 900}, ignore_https_errors=a.insecure)
        page = ctx.new_page()
        page.on("console", lambda m: res["console"].append(m.text) if m.type == "error" else None)

        def on_response(r):
            if "/files/" not in r.url:
                return
            m = r.request.method
            if m == "POST":
                res["creates"] += 1
            elif m == "PATCH":
                res["patches"] += 1
            elif m == "HEAD":
                res["head_status"].append(r.status)
        page.on("response", on_response)
        cdp = ctx.new_cdp_session(page)
        cdp.send("Network.enable")
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 20, "downloadThroughput": -1,
            "uploadThroughput": a.mbps * 1e6 / 8})

        page.goto(a.base + "/login")
        page.get_by_role("button", name="Получить демо-доступ").click()
        page.get_by_role("button", name="Войти с этими данными").click()
        expect(page.get_by_role("heading", name="Новый ролик")).to_be_visible()
        page.locator("[data-file]").set_input_files(a.file)
        pct = page.locator("[data-pct]")
        t0 = time.time()
        while float(pct.inner_text().rstrip("%") or 0) < a.at_pct:
            if time.time() - t0 > 600:
                raise SystemExit("upload too slow")
            time.sleep(0.5)
        res["pct_at_restart"] = pct.inner_text()
        subprocess.run(["docker", "compose", "restart", *a.services.split()], check=True,
                       capture_output=True)
        res["restarted"] = a.services
        time.sleep(2)
        res["ui_during_restart"] = page.locator("[data-transfer-label]").inner_text()
        lowest = 100.0
        start = page.get_by_role("button", name="Начать монтаж")
        while not start.is_visible():
            try:
                lowest = min(lowest, float(pct.inner_text().rstrip("%") or 0))
            except ValueError:
                pass
            if time.time() - t0 > 1200:
                raise SystemExit("upload did not finish")
            time.sleep(0.5)
        res["lowest_pct_after_restart"] = lowest
        res["seconds"] = round(time.time() - t0)
        b.close()
    res["resumed"] = res["creates"] == 1
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
