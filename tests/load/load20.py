"""TASK-05, scenario 2 (+3 under load): N demo accounts upload at once, all options, through nginx.

Each client: demo access -> login -> tus upload (5 MB parts) -> start with all options ->
polls /api/jobs/<id> every 2 s, records every (status, stage, position) it sees -> done/failed.
Optionally restarts the whole server (`docker compose restart`) once N jobs are processing.
Meanwhile samples CPU / RAM / disk of the host every 5 s. At the end checks the ledger: one
reserve and one charge (or one refund) per job, never charge + refund.

usage: python tests/load/load20.py https://HOST OUTDIR FILE [FILE ...] [--n 20] [--insecure]
         [--restart-after-processing 2] [--compose-dir .]
"""
import argparse
import base64
import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx


def b64(s):
    return base64.b64encode(s.encode()).decode()


def cpu_times():
    v = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    return sum(v), v[3] + v[4]


def mem_used_gb():
    m = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo")}
    return round((m["MemTotal"] - m["MemAvailable"]) / 1024 / 1024, 2)


class Client(threading.Thread):
    def __init__(self, i, base, path, insecure, t0):
        super().__init__(daemon=True)
        self.i, self.base, self.path, self.insecure, self.t0 = i, base, Path(path), insecure, t0
        self.r = {"i": i, "file": self.path.name, "seen": [], "errors": []}

    def now(self):
        return round(time.time() - self.t0, 1)

    def run(self):
        r = self.r
        try:
            c = httpx.Client(base_url=self.base, verify=not self.insecure, headers={"Origin": self.base},
                             timeout=120)
            h = c.post("/demo")
            h.raise_for_status()
            login = re.search(r"data-demo-login>([^<]+)<", h.text).group(1)
            pw = re.search(r"data-demo-password>([^<]+)<", h.text).group(1)
            assert c.post("/login", data={"login": login, "password": pw, "next": "/new"}).status_code == 303
            r["login"] = login
            size = self.path.stat().st_size
            dur = json.loads(subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(self.path)],
                capture_output=True, text=True).stdout)["format"]["duration"]
            tus = {"Tus-Resumable": "1.0.0"}
            meta = f"filename {b64(self.path.name)},filetype {b64('video/mp4')},duration {b64(dur)}"
            up = c.post("/files/", headers={**tus, "Upload-Length": str(size), "Upload-Metadata": meta})
            assert up.status_code == 201, (up.status_code, up.text[:200])
            url, off = up.headers["location"], 0
            r["upload_start"] = self.now()
            with self.path.open("rb") as f:
                while off < size:
                    data = f.read(5 * 1024 * 1024)
                    for attempt in range(30):  # survive the server restart
                        try:
                            p = c.patch(url, content=data, headers={**tus, "Upload-Offset": str(off),
                                        "Content-Type": "application/offset+octet-stream"})
                            if p.status_code == 204:
                                break
                            r["errors"].append(f"{self.now()} patch {p.status_code}")
                        except httpx.HTTPError as e:
                            r["errors"].append(f"{self.now()} patch {type(e).__name__}")
                        time.sleep(2)
                        off = int(c.head(url, headers=tus).headers.get("Upload-Offset", off))
                        f.seek(off)
                        data = f.read(5 * 1024 * 1024)
                    off = int(p.headers["Upload-Offset"])
            r["upload_done"] = self.now()
            uid = url.rstrip("/").split("/")[-1]
            for _ in range(300):
                u = self.get(c, f"/api/uploads/{uid}")
                if u and u.get("state") != "processing":
                    break
                time.sleep(1)
            assert u["state"] == "ready", u
            job = r["job"] = u["job_id"]
            s = c.post(f"/api/jobs/{job}/start",
                       json={"options": {"dupes": True, "subs": True, "color": True, "memes": True}})
            assert s.status_code == 200, (s.status_code, s.text[:200])
            r["started"] = self.now()
            while True:
                j = self.get(c, f"/api/jobs/{job}")
                if j:
                    key = (j["status"], j["stage"], j["position"])
                    if not r["seen"] or tuple(r["seen"][-1][1:]) != key:
                        r["seen"].append([self.now(), *key])
                    if j["status"] in ("done", "failed"):
                        r["final"], r["finished"] = j["status"], self.now()
                        r["error"] = j.get("error")
                        break
                time.sleep(2)
        except Exception as e:  # noqa: BLE001 — the report says what broke
            r["errors"].append(f"{self.now()} {type(e).__name__}: {e}"[:300])
            r.setdefault("final", "client-error")

    def get(self, c, path):
        try:
            x = c.get(path)
            if x.status_code == 200:
                return x.json()
            self.r["errors"].append(f"{self.now()} GET {path.split('/')[2]} {x.status_code}")
        except httpx.HTTPError as e:
            self.r["errors"].append(f"{self.now()} GET {type(e).__name__}")
        return None


def psql(compose_dir, sql):
    return subprocess.run(["docker", "compose", "exec", "-T", "db", "psql", "-U", "montage", "-d", "montage",
                           "-At", "-F", "|", "-c", sql], cwd=compose_dir, capture_output=True, text=True).stdout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("out")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--insecure", action="store_true")
    ap.add_argument("--restart-after-processing", type=int, default=0,
                    help="restart the server once this many jobs are processing (0 = no restart)")
    ap.add_argument("--restart-after-done", type=int, default=0,
                    help="restart the server once this many jobs are done and some are processing")
    ap.add_argument("--compose-dir", default=".")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    clients = [Client(i, a.base.rstrip("/"), a.files[i % len(a.files)], a.insecure, t0) for i in range(a.n)]
    for c in clients:
        c.start()

    samples, restart = [], None
    prev = cpu_times()
    while any(c.is_alive() for c in clients):
        time.sleep(5)
        cur = cpu_times()
        busy = 1 - (cur[1] - prev[1]) / max(1, cur[0] - prev[0])
        prev = cur
        du = shutil.disk_usage("/data")
        samples.append({"t": round(time.time() - t0), "cpu": round(busy * 100), "ram_gb": mem_used_gb(),
                        "disk_used_gb": round(du.used / 1e9, 1)})
        if (a.restart_after_processing or a.restart_after_done) and restart is None:
            n = sum(1 for c in clients if c.r["seen"] and c.r["seen"][-1][1] == "processing")
            d = sum(1 for c in clients if c.r.get("final") == "done")
            if n and (a.restart_after_processing and n >= a.restart_after_processing
                      or a.restart_after_done and d >= a.restart_after_done):
                restart = {"at": round(time.time() - t0), "processing": n, "done": d,
                           "stages": [c.r["seen"][-1][2] for c in clients
                                      if c.r["seen"] and c.r["seen"][-1][1] == "processing"]}
                p = subprocess.run(["docker", "compose", "restart"], cwd=a.compose_dir,
                                   capture_output=True, text=True)
                restart["rc"], restart["took"] = p.returncode, round(time.time() - t0) - restart["at"]
        if time.time() - t0 > 4 * 3600:
            break

    rs = [c.r for c in clients]
    jobs = [r["job"] for r in rs if r.get("job")]
    ids = ",".join(f"'{j}'" for j in jobs) or "NULL"
    led = psql(a.compose_dir, f"select job_id, kind, count(*) from ledger where job_id in ({ids}) group by 1,2")
    per = {}
    for line in led.split():
        j, k, n = line.split("|")
        per.setdefault(j, {})[k] = int(n)
    att = psql(a.compose_dir, f"select id, attempts, extract(epoch from finished_at - queued_at), "
                              f"extract(epoch from finished_at - started_at) from jobs where id in ({ids})")
    for line in att.split():
        j, n, q, w = line.split("|")
        for r in rs:
            if r.get("job") == j:
                r.update(attempts=int(n), queued_to_done=float(q or 0), started_to_done=float(w or 0))
    bad_ledger = [j for j in jobs if per.get(j, {}).get("reserve") != 1 or
                  (per[j].get("charge", 0) + per[j].get("refund", 0)) != 1 or
                  any(v > 1 for v in per[j].values())]
    summary = {
        "n": a.n, "files": a.files, "done": sum(r.get("final") == "done" for r in rs),
        "failed": [r["i"] for r in rs if r.get("final") != "done"],
        "last_done_s": max((r.get("finished", 0) for r in rs), default=0),
        "every_client_saw_queue_position": all(any(s[3] for s in r["seen"]) or r["seen"][0][1] != "queued"
                                               for r in rs if r["seen"]),
        "every_client_saw_stages": all(len({s[2] for s in r["seen"] if s[1] == "processing"}) >= 3 for r in rs),
        "max_position_seen": max((s[3] or 0 for r in rs for s in r["seen"]), default=0),
        "ledger_ok": not bad_ledger, "ledger_bad": bad_ledger,
        "restart": restart,
        "cpu_avg": round(sum(s["cpu"] for s in samples) / max(1, len(samples))),
        "ram_max_gb": max((s["ram_gb"] for s in samples), default=0),
        "disk_used_gb": [samples[0]["disk_used_gb"], max(s["disk_used_gb"] for s in samples)] if samples else [],
        "client_errors": sum(len(r["errors"]) for r in rs),
    }
    (out / "clients.json").write_text(json.dumps(rs, ensure_ascii=False, indent=1))
    (out / "samples.json").write_text(json.dumps(samples))
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
