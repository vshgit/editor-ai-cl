"""TASK-03, section 1: "working copy + render" (A) vs "one render from the source" (B).

Same edit plan for both: 5 kept pieces (~41 s of 61 s), eq, ASS subtitles, two outputs
(with burned-in subtitles and clean). B decodes only the kept pieces of the source
(input seeking per piece) and does scale / fps 30 / tonemap per piece.
Checks: wall and CPU time, A/V sync at the end of each output, SSIM of B vs A.

Usage: single_pass.py [--ids syn01,s03cut] [--cpus 0-1] [--tag run1]
  s03cut = the first 61 s of s03 (stream copy), as a short 1080p H.264 source.
"""

import argparse
import json
import re
import subprocess
from pathlib import Path

from lib import WORK_DIR, describe, run_timed, sample_ids, stamp, write_csv, write_json
from prepare import needs_reencode, prepare, target_size, TONEMAP

PIECES = [(2.0, 9.0), (12.0, 20.0), (24.0, 31.0), (35.0, 44.0), (48.0, 58.0)]
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"]
EQ = "eq=contrast=1.06:brightness=0.02:saturation=1.12"


def ass_file(path: Path, total: float) -> Path:
    events, t = [], 0.0
    while t < total - 0.5:
        events.append(f"Dialogue: 0,0:00:{t:05.2f},0:00:{min(t + 1.4, total):05.2f},Main,,0,0,0,,"
                      f"ПРОВЕРКА СУБТИТРОВ {int(t)}")
        t += 1.5
    path.write_text("""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,DejaVu Sans,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,5,2,2,90,90,480,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""" + "\n".join(events) + "\n")
    return path


def piece_chain(d: dict | None) -> str:
    """Per-piece normalisation. None = the piece already comes from a working copy."""
    if d is None:  # working copy: already <=1080p SDR CFR, but a remux may be 60 fps
        return "setpts=PTS-STARTPTS,fps=30,setsar=1"
    w, h = target_size(d["width"], d["height"])
    if d["hdr"]:
        scale = f"zscale=w={w}:h={h}:filter=bicubic," + TONEMAP
    else:
        scale = f"scale={w}:{h}:flags=bicubic"
    return f"setpts=PTS-STARTPTS,fps=30,{scale},format=yuv420p,setsar=1"


def render(src: Path, d: dict | None, out_prefix: Path, cpus: str | None, ass: Path) -> dict:
    inputs, parts = [], []
    for i, (a, b) in enumerate(PIECES):
        inputs += ["-ss", f"{a}", "-t", f"{b - a}", "-i", str(src)]
        parts.append(f"[{i}:v]{piece_chain(d)}[v{i}];[{i}:a]asetpts=PTS-STARTPTS,"
                     f"aresample=48000,aformat=channel_layouts=stereo[a{i}]")
    n = len(PIECES)
    fc = ";".join(parts) + ";" + "".join(f"[v{i}][a{i}]" for i in range(n)) + \
        f"concat=n={n}:v=1:a=1[vc][ac];[vc]{EQ},split=2[vx][vy];[vx]subtitles=filename='{ass}'[vs];" \
        f"[ac]asplit=2[as][an]"
    subs, clean = Path(f"{out_prefix}-subs.mp4"), Path(f"{out_prefix}-clean.mp4")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex", fc,
           "-map", "[vs]", "-map", "[as]", *X264, str(subs),
           "-map", "[vy]", "-map", "[an]", *X264, str(clean)]
    return run_timed(cmd, cpus=cpus) | {"subs": subs, "clean": clean}


def av_sync(path: Path) -> dict:
    """End-of-file A/V check: last video frame end vs last audio sample end."""
    def last_end(sel):
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", sel, "-show_entries",
                              "packet=pts_time,duration_time", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, check=True).stdout.split()
        ends = [float(p.split(",")[0]) + float(p.split(",")[1]) for p in out if "," in p
                and "N/A" not in p]
        return max(ends)
    v, a = last_end("v:0"), last_end("a:0")
    return {"video_end": round(v, 3), "audio_end": round(a, 3), "diff_ms": round((a - v) * 1000, 1)}


def ssim(a: Path, b: Path) -> float:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(b), "-i", str(a), "-lavfi", "ssim",
                        "-f", "null", "-"], capture_output=True, text=True, check=True)
    line = [ln for ln in p.stderr.splitlines() if "SSIM Y:" in ln][-1]
    return float(re.search(r"Y:([\d.]+)", line).group(1))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", default="s01,syn01,s03cut")
    ap.add_argument("--cpus", default=None)
    ap.add_argument("--tag", default="run1")
    a = ap.parse_args()
    ids = sample_ids()
    cut = WORK_DIR / "s03cut.mp4"
    if not cut.exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(ids["s03"]), "-t", "61", "-c", "copy",
                        "-map_metadata", "-1", str(cut)], check=True)
    ids["s03cut"] = cut
    total = sum(b - a for a, b in PIECES)
    ass = ass_file(WORK_DIR / "single-pass.ass", total)
    rows = []
    cpu_tag = (a.cpus or "all").replace("-", "_")
    for sid in a.ids.split(","):
        src = ids[sid]
        d = describe(src)
        heavy = bool(needs_reencode(d))
        # A: working copy (remux or re-encode, TASK-01 rules) + render from it
        prep = prepare(f"{sid}-sp", src, a.cpus, a.tag)
        work = WORK_DIR / f"{sid}-sp.work.mp4"
        ra = render(work, None, WORK_DIR / f"sp-{sid}-A-{cpu_tag}", a.cpus, ass)
        # B: one render from the source
        rb = render(src, d, WORK_DIR / f"sp-{sid}-B-{cpu_tag}", a.cpus, ass)
        a_wall, a_cpu = prep["wall_s"] + ra["wall_s"], prep["cpu_s"] + ra["cpu_s"]
        row = {"date": stamp(), "tag": a.tag, "id": sid, "cpus": a.cpus or "all", "heavy": heavy,
               "src_s": d["duration_s"], "out_s": total,
               "A_prepare_wall_s": prep["wall_s"], "A_render_wall_s": ra["wall_s"],
               "A_wall_s": round(a_wall, 2), "A_cpu_s": round(a_cpu, 2),
               "B_wall_s": rb["wall_s"], "B_cpu_s": rb["cpu_s"],
               "B_faster_pct": round(100 * (1 - rb["wall_s"] / a_wall), 1),
               "B_cpu_saving_pct": round(100 * (1 - rb["cpu_s"] / a_cpu), 1),
               "A_peak_rss_mb": max(prep["peak_rss_mb"], ra["peak_rss_mb"]),
               "B_peak_rss_mb": rb["peak_rss_mb"]}
        for label, r in (("A", ra), ("B", rb)):
            for kind in ("subs", "clean"):
                s = av_sync(r[kind])
                o = describe(r[kind])
                row[f"{label}_{kind}_av_diff_ms"] = s["diff_ms"]
                row[f"{label}_{kind}_duration_s"] = o["duration_s"]
                row[f"{label}_{kind}_size"] = f"{o['width']}x{o['height']}"
                row[f"{label}_{kind}_fps"] = o["avg_fps"]
        row["ssim_B_vs_A_clean"] = round(ssim(ra["clean"], rb["clean"]), 4)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        rows.append(row)
    write_csv(f"single-pass-{a.tag}.csv", rows)


if __name__ == "__main__":
    main()
