"""TASK-05: a review package for the owner and the technical checks of one site job.

Run inside the worker image (needs the database and /data):
  docker compose run --rm -T -v "$PWD/bench:/srv/bench:ro" worker \
    python3 bench/review_pack.py <JOB_ID> <SAMPLE_ID> <SOURCE.mp4> /data/jobs/review-<tag>
Writes into the output folder: stages.json (stage results from the database), links to the
results, splices/ (±1.5 s around each joint, from bench/splice_check.py), check.json
(technical checks) and review.md (the package: plan, memes, joints, subtitle fixes, colour).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from app.db import tx

job_id, sid, src, out = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])
out.mkdir(parents=True, exist_ok=True)

with tx() as c:
    job = c.execute("SELECT * FROM jobs WHERE id = %s", (job_id,)).fetchone()
    st = {r["stage"]: r["result"] for r in c.execute(
        "SELECT stage, result FROM job_stages WHERE job_id = %s", (job_id,)).fetchall()}
    led = [dict(r) for r in c.execute("SELECT kind, amount FROM ledger WHERE job_id = %s ORDER BY id",
                                      (job_id,)).fetchall()]
(out / "stages.json").write_text(json.dumps(st, ensure_ascii=False, indent=1))
jd = Path("/data/jobs") / job_id
for n in ("result.mp4", "result-subs.mp4", "result.srt"):
    if (jd / n).exists() and not (out / n).exists():
        os.symlink(jd / n, out / n)

p = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "splice_check.py"), str(out)],
                   capture_output=True, text=True)
try:
    splice = json.loads(p.stdout)
except ValueError:
    splice = {"error": (p.stderr or p.stdout)[-800:]}


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries",
                        "format=duration:stream=codec_type,width,height,r_frame_rate,avg_frame_rate,"
                        "nb_read_frames,start_time", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def sigstats(path, start=0.0):
    """Mean YAVG / YLOW / YHIGH and the share of frames with highlights over 235 (1 frame a second)."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(start), "-i", str(path), "-vf",
                        "fps=1,scale=-2:540,signalstats,metadata=print:file=-", "-an", "-f", "null", "-"],
                       capture_output=True, text=True)
    vals = {"YAVG": [], "YLOW": [], "YHIGH": [], "YMAX": []}
    for line in r.stdout.splitlines():
        for k in vals:
            if f"signalstats.{k}=" in line:
                vals[k].append(float(line.split("=")[1]))
    n = len(vals["YAVG"]) or 1
    return {"frames": len(vals["YAVG"]), **{k: round(sum(v) / n, 1) for k, v in vals.items() if k != "YMAX"},
            "frames_clipped_pct": round(100 * sum(1 for y in vals["YHIGH"] if y >= 235) / n)}


src_p = probe(src)
res = {}
for n in ("result.mp4", "result-subs.mp4"):
    if (out / n).exists():
        res[n] = probe(out / n)
v_src = next(s for s in src_p["streams"] if s["codec_type"] == "video")
checks = {"job": job_id, "sample": sid, "status": job["status"], "attempts": job["attempts"],
          "ledger": led, "source": {"w": v_src["width"], "h": v_src["height"],
                                     "duration": float(src_p["format"]["duration"])}}
for n, pr in res.items():
    v = next(s for s in pr["streams"] if s["codec_type"] == "video")
    a = [s for s in pr["streams"] if s["codec_type"] == "audio"]
    dur = float(pr["format"]["duration"])
    checks[n] = {"w": v["width"], "h": v["height"], "fps": v["r_frame_rate"], "avg_fps": v["avg_frame_rate"],
                 "frames": int(v["nb_read_frames"]), "duration": round(dur, 3), "audio": bool(a),
                 "orientation_kept": (v["width"] > v["height"]) == (v_src["width"] > v_src["height"]),
                 "le_1080p": min(v["width"], v["height"]) <= 1080,
                 "fps30": v["r_frame_rate"] == "30/1" and v["avg_frame_rate"] == "30/1",
                 "frames_match": abs(int(v["nb_read_frames"]) - round(dur * 30)) <= 2}
checks["sync"] = splice.get("sync") or splice.get("outputs")
checks["splice_check"] = {k: splice.get(k) for k in ("pieces", "inserts", "loud_joints", "srt", "metadata")
                          if k in splice}
checks["color_before"] = sigstats(src)
checks["color_after"] = sigstats(out / "result.mp4") if (out / "result.mp4").exists() else None
dupes, memes, color, subs = st.get("dupes", {}), st.get("memes", {}), st.get("color", {}), st.get("subs", {})
checks["no_speech_untouched"] = (dupes.get("mode") != "no_speech") or (len(dupes.get("pieces") or [[0, 0]]) == 1)
checks["memes"] = len(memes.get("inserts") or [])
(out / "check.json").write_text(json.dumps({"checks": checks, "splice": splice}, ensure_ascii=False, indent=1))


def tc(s):
    s = float(s)
    return f"{int(s // 60)}:{s % 60:04.1f}"


# result-time of a source time (inside kept pieces, memes after their phrase)
pieces = dupes.get("pieces") or [[0, checks["source"]["duration"]]]
ins = sorted(memes.get("inserts") or [], key=lambda x: x["at"])


def to_result(t):
    acc = 0.0
    for a, b in pieces:
        if t < a:
            return acc
        if t <= b:
            r = acc + (t - a)
            return r + sum(x["duration"] for x in ins if x["at"] <= t - 1e-3)
        acc += b - a
    return acc + sum(x["duration"] for x in ins)


L = [f"# {sid}: пакет на просмотр", ""]
L += [f"- Длительность: исходник {tc(checks['source']['duration'])} → результат "
      f"{tc(checks.get('result.mp4', {}).get('duration', 0))}",
      f"- Дубли и паузы: режим `{dupes.get('mode')}` — {dupes.get('summary', '')}",
      f"- Мемы: {memes.get('summary', '—')}",
      f"- Цветокор: {color.get('summary', '—')} (`{color.get('filter', '')}`)",
      f"- Субтитры: {subs.get('summary', '—')}, карточек {subs.get('events', '—')}", ""]
L += ["## План монтажа (время исходника)", "", "| Исходник | Что | Причина |", "|---|---|---|"]
for ph in dupes.get("phrases") or []:
    L.append(f"| {tc(ph['start'])}–{tc(ph['end'])} | {'оставлено' if ph['keep'] else '**вырезано**'}: "
             f"{ph['text'][:110]} | {ph.get('reason') or ''} |")
if not dupes.get("phrases"):
    L.append("| — | речи нет / разметки нет — ничего не вырезано | |")
if dupes.get("groups"):
    L += ["", "## Группы дублей", ""]
    for g in dupes["groups"]:
        L.append(f"- **{g.get('thought', '')}** — выбрано {g.get('chosen')}: {g.get('reason', '')}")
        for t in g.get("takes", []):
            L.append(f"  - {t['n']}. {tc(t['start'])}: {t['text'][:120]}{' ✓' if t.get('active') else ''}")
L += ["", "## Мемы", ""]
if ins:
    for x in ins:
        L.append(f"- {tc(to_result(x['at']))} в результате (исходник {tc(x['at'])}) — «{x['title']}» "
                 f"({x['duration']:.1f} с) после «{x['phrase'][-80:]}». Почему: {x.get('reason', '')}")
else:
    L.append(f"- 0 мемов ({memes.get('mode', '—')}). Мест-кандидатов: {len(memes.get('slots') or [])}")
L += ["", "## Склейки (время результата) — фрагменты ±1,5 с в `splices/`", ""]
for j in (splice.get("joints") or [])[:80]:
    L.append(f"- {tc(j['at'])} {j.get('kind', '')}" + (" — **громко, проверить**" if j.get("loud") else "")
             + (f" — `{j['clip']}`" if j.get("clip") else ""))
if not splice.get("joints"):
    L.append("- склеек нет")
L += ["", "## Исправления в субтитрах", ""]
fx = [f for f in subs.get("fixes") or [] if f.get("was") != f.get("now")]
L += [f"- «{f['was']}» → «{f['now']}»" for f in fx] or ["- нет"]
cb, ca = checks["color_before"], checks["color_after"] or {}
L += ["", "## Цвет (signalstats, 1 кадр в секунду)", "",
      "| | YAVG | YLOW | YHIGH | кадров с YHIGH ≥ 235 |", "|---|---|---|---|---|",
      f"| исходник | {cb['YAVG']} | {cb['YLOW']} | {cb['YHIGH']} | {cb['frames_clipped_pct']} % |",
      f"| результат | {ca.get('YAVG')} | {ca.get('YLOW')} | {ca.get('YHIGH')} | {ca.get('frames_clipped_pct')} % |"]
(out / "review.md").write_text("\n".join(L) + "\n")
print(json.dumps(checks, ensure_ascii=False))
