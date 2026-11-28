"""TASK-03: check a processed result (output folder of `python -m app.cli process`).

- every splice (cut) on the result timeline; loudness around it vs the speech level
  (a loud joint may mean a cut through a word) and listening clips ±1.5 s around each splice;
- A/V sync at the end of each MP4 (last video frame vs last audio sample);
- .srt parses (ffmpeg reads it), events inside the video duration;
- no source metadata (format and stream tags).
Run inside the worker image: python3 bench/splice_check.py /data/jobs/<out> > report.json
"""
import json
import math
import subprocess
import sys
import wave
from pathlib import Path

out = Path(sys.argv[1])
st = json.loads((out / "stages.json").read_text())
pieces = st.get("dupes", {}).get("pieces") or [[0, st["prepare"]["source"]["duration"]]]
inserts = sorted((st.get("memes") or {}).get("inserts") or [], key=lambda x: x["at"])
res = {"pieces": len(pieces), "inserts": len(inserts)}


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


# result timeline of every joint between pieces (and around inserted memes)
joints, t = [], 0.0
for i, (a, b) in enumerate(pieces):
    t += b - a
    for ins in inserts:
        if abs(ins["at"] - b) < 2e-3:
            joints.append({"at": round(t, 3), "kind": "перед мемом", "src": b})
            t += ins["duration"]
            joints.append({"at": round(t, 3), "kind": "после мема", "src": b})
    if i + 1 < len(pieces):
        joints.append({"at": round(t, 3), "kind": "склейка", "src_from": b, "src_to": pieces[i + 1][0]})

clean = out / "result.mp4"
wav = out / "check.wav"
run(["ffmpeg", "-v", "error", "-y", "-i", str(clean), "-ac", "1", "-ar", "16000", str(wav)])
with wave.open(str(wav)) as w:
    import array
    x = array.array("h", w.readframes(w.getnframes()))
    sr = w.getframerate()


def rms_db(a, b):
    s = x[max(0, int(a * sr)):max(0, int(b * sr))]
    if not s:
        return -99.0
    return 10 * math.log10(sum(v * v for v in s) / len(s) + 1e-9)


frames = [rms_db(k * 0.05, k * 0.05 + 0.05) for k in range(int(len(x) / sr / 0.05))]
speech = sorted(frames)[int(len(frames) * 0.8)]   # loud speech level
clips = out / "splices"
clips.mkdir(exist_ok=True)
for n, j in enumerate(joints, 1):
    j["joint_db"] = round(rms_db(j["at"] - 0.03, j["at"] + 0.03), 1)
    j["below_speech_db"] = round(speech - j["joint_db"], 1)
    j["loud"] = j["below_speech_db"] < 10  # within 10 dB of speech: listen carefully
    name = f"{n:02d}-{j['at']:07.2f}s.wav"
    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0, j['at'] - 1.5):.3f}", "-t", "3", "-i", str(clean),
         "-ac", "1", str(clips / name)])
    j["clip"] = name
res["speech_db"] = round(speech, 1)
res["joints"] = joints
res["loud_joints"] = sum(j["loud"] for j in joints)


def av(path):
    def last(sel):
        o = run(["ffprobe", "-v", "error", "-select_streams", sel, "-show_entries",
                 "packet=pts_time,duration_time", "-of", "csv=p=0", str(path)]).split()
        return max(float(p.split(",")[0]) + float(p.split(",")[1]) for p in o if "," in p and "N/A" not in p)
    v, a = last("v:0"), last("a:0")
    info = json.loads(run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]))
    vs = next(s for s in info["streams"] if s["codec_type"] == "video")
    tags = {**info["format"].get("tags", {}), **{k: v for s in info["streams"] for k, v in s.get("tags", {}).items()}}
    return {"av_diff_ms": round((a - v) * 1000, 1), "duration": round(float(info["format"]["duration"]), 3),
            "size": f"{vs['width']}x{vs['height']}", "fps": vs["avg_frame_rate"],
            "tags": sorted(tags)}


res["outputs"] = {p.name: av(p) for p in (out / "result-subs.mp4", clean) if p.exists()}
srt = out / "result.srt"
if srt.exists() and not srt.read_text(encoding="utf-8").strip():
    res["srt"] = {"events": 0, "parses": True, "first": []}  # no speech: an empty .srt
elif srt.exists():
    run(["ffmpeg", "-v", "error", "-i", str(srt), "-f", "srt", "-"])  # raises if it does not parse
    blocks = [b for b in srt.read_text(encoding="utf-8").split("\n\n") if b.strip()]
    res["srt"] = {"events": len(blocks), "parses": True, "first": blocks[0].splitlines()[1:]}
wav.unlink()
print(json.dumps(res, ensure_ascii=False, indent=1))
