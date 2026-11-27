"""End-to-end check through nginx: demo access -> login -> tus upload -> start -> done -> download.

usage: python tests/e2e/flow.py https://HOST FILE [--insecure] [--chunk-mb 5] [--options dupes,subs]
Prints a JSON summary; exits non-zero on failure. Uses only httpx.
"""
import argparse
import base64
import json
import re
import sys
import tempfile
import time
from pathlib import Path

import httpx


def b64(s: str) -> str:
    return base64.b64encode(s.encode()).decode()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("file")
    ap.add_argument("--insecure", action="store_true")
    ap.add_argument("--chunk-mb", type=float, default=5)
    ap.add_argument("--options", default="dupes,subs,color,memes")
    ap.add_argument("--stop-after-bytes", type=int, default=0, help="abort the upload midway")
    ap.add_argument("--resume", default="", help="upload URL to resume")
    ap.add_argument("--login", default="")
    ap.add_argument("--password", default="")
    ap.add_argument("--no-start", action="store_true")
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "montage-e2e-result.mp4"),
                    help="where to save the downloaded result")
    a = ap.parse_args()
    base = a.base.rstrip("/")
    c = httpx.Client(base_url=base, verify=not a.insecure, headers={"Origin": base}, timeout=60)
    out = {}

    if a.login:
        login, password = a.login, a.password
    else:
        r = c.post("/demo")
        r.raise_for_status()
        login = re.search(r"data-demo-login>([^<]+)<", r.text).group(1)
        password = re.search(r"data-demo-password>([^<]+)<", r.text).group(1)
    out["login"] = login
    r = c.post("/login", data={"login": login, "password": password, "next": "/new"})
    assert r.status_code == 303 and r.headers["location"] == "/new", (r.status_code, r.text[:300])
    me = c.get("/api/me").json()
    out["balance_before"] = me["available"]

    path = Path(a.file)
    size = path.stat().st_size
    tus = {"Tus-Resumable": "1.0.0"}
    if a.resume:
        url = a.resume
        offset = int(c.head(url, headers=tus).headers["Upload-Offset"])
        out["resumed_from"] = offset
    else:
        meta = f"filename {b64(path.name)},filetype {b64('video/mp4')}"
        r = c.post("/files/", headers={**tus, "Upload-Length": str(size), "Upload-Metadata": meta})
        assert r.status_code == 201, (r.status_code, r.text)
        url = r.headers["location"]
        offset = 0
    out["upload_url"] = url
    chunk = int(a.chunk_mb * 1024 * 1024)
    with path.open("rb") as f:
        f.seek(offset)
        while offset < size:
            data = f.read(chunk)
            r = c.patch(url, content=data, headers={**tus, "Upload-Offset": str(offset),
                                                    "Content-Type": "application/offset+octet-stream"})
            assert r.status_code == 204, (r.status_code, r.text)
            offset = int(r.headers["Upload-Offset"])
            if a.stop_after_bytes and offset >= a.stop_after_bytes:
                out.update(stopped_at=offset, password=password)
                print(json.dumps(out, ensure_ascii=False))
                return
    upload_id = url.rstrip("/").split("/")[-1]
    for _ in range(120):
        u = c.get(f"/api/uploads/{upload_id}").json()
        if u["state"] != "processing":
            break
        time.sleep(1)
    out["check"] = u
    if u["state"] != "ready":
        print(json.dumps(out, ensure_ascii=False))
        sys.exit(2)
    job = u["job_id"]
    if a.no_start:
        out.update(job=job, password=password)
        print(json.dumps(out, ensure_ascii=False))
        return
    opts = {o: True for o in a.options.split(",") if o}
    r = c.post(f"/api/jobs/{job}/start", json={"options": opts})
    assert r.status_code == 200, (r.status_code, r.text)
    out["reserved_balance"] = c.get("/api/me").json()
    seen = []
    t0 = time.time()
    for _ in range(600):
        j = c.get(f"/api/jobs/{job}").json()
        if not seen or seen[-1] != (j["status"], j["stage"]):
            seen.append((j["status"], j["stage"]))
        if j["status"] in ("done", "failed"):
            break
        time.sleep(1)
    out.update(job=job, final=j["status"], stages_seen=seen, seconds=round(time.time() - t0, 1))
    out["balance_after"] = c.get("/api/me").json()
    if j["status"] == "done":
        r = c.get(f"/api/jobs/{job}/download")
        out["download"] = {"status": r.status_code, "bytes": len(r.content),
                           "type": r.headers.get("content-type"),
                           "disposition": r.headers.get("content-disposition")}
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_bytes(r.content)
        out["download"]["saved_to"] = a.out
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
