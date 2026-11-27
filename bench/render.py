"""Step 4: render a realistic edit plan from a working copy.

Plan: ~6 min result from a 10-min 1080x1920 30 fps working copy, 30 kept segments,
ASS subtitles of 2-4 words from the ASR word timestamps, colour correction (eq),
3 placeholder overlays of 2 s with audio (generated clips; no memes yet).

Modes:
  single  one ffmpeg pass, two outputs (burned-in subtitles + clean)
  double  two ffmpeg passes, one output each
Scenarios (subcommand `bench`): 1 worker x 4 cpus vs 2 workers x 2 cpus in parallel.

Usage: render.py source | bench [--tag run1]
"""

import argparse
import json
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import WORK_DIR, describe, run_timed, sample_ids, stamp, write_csv, write_json  # noqa: E402

SOURCE = WORK_DIR / "render-src-10min.work.mp4"
SOURCE_PARTS = ["s03", "s01", "s02", "s03"]  # same order as asr.AUDIO_PARTS; trimmed to 600 s
ASR_JSON = WORK_DIR / "asr-torch-v3_rnnt-4t.json"   # words of asr-10min.wav (same timeline)
SEGMENTS = 30
WINDOW = 20.0        # each 20 s of source keeps 12 s -> 360 s of result
KEEP = 12.0
OVERLAYS = [(55.0, "testsrc2"), (170.0, "smptehdbars"), (290.0, "mandelbrot")]
OVERLAY_S = 2.0
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-r", "30", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"]


def cmd_source(_a) -> None:
    """Build the 10-min working copy (1080x1920, 30 fps CFR, CRF 18) from samples."""
    ids = sample_ids()
    assert ids  # writes the id map
    inputs, chains = [], []
    for i, sid in enumerate(SOURCE_PARTS):
        inputs += ["-i", str(WORK_DIR / f"{sid}.work.mp4")]
        chains.append(f"[{i}:v]fps=30,scale=1080:1920,setsar=1,format=yuv420p[v{i}];"
                      f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo[a{i}]")
    n = len(SOURCE_PARTS)
    fc = ";".join(chains) + ";" + "".join(f"[v{i}][a{i}]" for i in range(n)) + \
        f"concat=n={n}:v=1:a=1[v][a]"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *inputs,
                    "-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-t", "600",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(SOURCE)],
                   check=True)
    for name, src in OVERLAYS:
        out = WORK_DIR / f"overlay-{src}.mp4"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", f"{src}=size=720x720:rate=30",
                        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000",
                        "-t", str(OVERLAY_S), "-c:v", "libx264", "-preset", "veryfast",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", str(out)], check=True)
    print(SOURCE, describe(SOURCE)["duration_s"], "s")


def plan() -> list[tuple[float, float]]:
    return [(i * WINDOW + 4.0, i * WINDOW + 4.0 + KEEP) for i in range(SEGMENTS)]


def ass_time(t: float) -> str:
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def write_ass(segs: list[tuple[float, float]], path: Path) -> int:
    """Map source word timestamps onto the result timeline; 2-4 words per event."""
    words = [w for s in json.loads(ASR_JSON.read_text())["segments"] for w in s["words"]]
    out_words, offset = [], 0.0
    for a, b in segs:
        for text, st, en in words:
            if st >= a and en <= b:
                out_words.append((text, st - a + offset, en - a + offset))
        offset += b - a
    events, i = [], 0
    while i < len(out_words):
        group = [out_words[i]]
        while (len(group) < 4 and i + len(group) < len(out_words)
               and out_words[i + len(group)][1] - group[-1][2] < 0.5):
            group.append(out_words[i + len(group)])
        start, end = group[0][1], max(group[-1][2], group[0][1] + 0.6)
        events.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Main,,0,0,0,,"
                      + " ".join(w[0] for w in group).upper())
        i += len(group)
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,DejaVu Sans,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,5,2,2,90,90,480,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    path.write_text(header + "\n".join(events) + "\n")
    return len(events)


def graph(segs, ass: Path, outputs: str) -> tuple[list[str], str]:
    """filter_complex for the plan; outputs: 'both' | 'subs' | 'clean'."""
    inputs = ["-i", str(SOURCE)]
    for _, src in OVERLAYS:
        inputs += ["-i", str(WORK_DIR / f"overlay-{src}.mp4")]
    n = len(segs)
    parts = [f"[0:v]split={n}" + "".join(f"[vs{i}]" for i in range(n)),
             f"[0:a]asplit={n}" + "".join(f"[as{i}]" for i in range(n))]
    for i, (a, b) in enumerate(segs):
        parts.append(f"[vs{i}]trim=start={a}:end={b},setpts=PTS-STARTPTS[v{i}]")
        parts.append(f"[as{i}]atrim=start={a}:end={b},asetpts=PTS-STARTPTS[a{i}]")
    parts.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vc][ac]")
    parts.append("[vc]eq=contrast=1.06:brightness=0.02:saturation=1.12[v0c]")
    cur = "v0c"
    amix = ["[ac]"]
    for k, (t, _) in enumerate(OVERLAYS, 1):
        parts.append(f"[{k}:v]setpts=PTS-STARTPTS+{t}/TB[ov{k}]")
        parts.append(f"[{cur}][ov{k}]overlay=x=(W-w)/2:y=(H-h)/2-200:eof_action=pass:"
                     f"enable='between(t,{t},{t + OVERLAY_S})'[vo{k}]")
        cur = f"vo{k}"
        ms = int(t * 1000)
        parts.append(f"[{k}:a]volume=0.5,adelay={ms}|{ms}[oa{k}]")
        amix.append(f"[oa{k}]")
    parts.append("".join(amix) + f"amix=inputs={len(amix)}:duration=first:normalize=0[am]")
    sub = f"subtitles=filename='{ass}'"
    if outputs == "both":
        parts.append(f"[{cur}]split=2[vx][vy];[vx]{sub}[vsub];[vy]null[vclean]")
        parts.append("[am]asplit=2[asub][aclean]")
    elif outputs == "subs":
        parts.append(f"[{cur}]{sub}[vsub];[am]anull[asub]")
    else:
        parts.append(f"[{cur}]null[vclean];[am]anull[aclean]")
    return inputs, ";".join(parts)


def render(tag: str, mode: str, cpus: str | None) -> dict:
    segs = plan()
    ass = WORK_DIR / "render.ass"
    n_events = write_ass(segs, ass)
    suffix = f"{tag}-{mode}-{(cpus or 'all').replace('-', '_')}"
    out_sub = WORK_DIR / f"render-{suffix}-subs.mp4"
    out_clean = WORK_DIR / f"render-{suffix}-clean.mp4"
    base = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    runs = []
    if mode == "single":
        inputs, fc = graph(segs, ass, "both")
        runs.append(base + inputs + ["-filter_complex", fc,
                                     "-map", "[vsub]", "-map", "[asub]", *X264, str(out_sub),
                                     "-map", "[vclean]", "-map", "[aclean]", *X264, str(out_clean)])
    else:
        for which, out in (("subs", out_sub), ("clean", out_clean)):
            inputs, fc = graph(segs, ass, which)
            v, a = ("[vsub]", "[asub]") if which == "subs" else ("[vclean]", "[aclean]")
            runs.append(base + inputs + ["-filter_complex", fc, "-map", v, "-map", a,
                                         *X264, str(out)])
    wall = cpu = rss = 0.0
    for cmd in runs:
        m = run_timed(cmd, cpus=cpus)
        wall += m["wall_s"]
        cpu += m["cpu_s"]
        rss = max(rss, m["peak_rss_mb"])
    plan_s = sum(b - a for a, b in segs)
    row = {"date": stamp(), "tag": tag, "mode": mode, "cpus": cpus or "all",
           "segments": len(segs), "subtitle_events": n_events, "overlays": len(OVERLAYS),
           "plan_s": plan_s, "wall_s": round(wall, 2), "cpu_s": round(cpu, 2),
           "peak_rss_mb": rss, "x_realtime": round(plan_s / wall, 2),
           "core_s_per_out_s": round(cpu / plan_s, 3)}
    for label, out in (("subs", out_sub), ("clean", out_clean)):
        d = describe(out)
        row |= {f"{label}_size": f"{d['width']}x{d['height']}", f"{label}_fps": d["avg_fps"],
                f"{label}_vfr": d["vfr"], f"{label}_duration_s": d["duration_s"],
                f"{label}_audio": d["acodec"], f"{label}_mb": d["size_mb"],
                f"{label}_mbps": d["bitrate_mbps"]}
    return row


def cmd_bench(a) -> None:
    rows = [render(a.tag, "single", None), render(a.tag, "double", None)]
    for r in rows:
        print(r, flush=True)
    # 2 workers x 2 cpus at the same time, single-pass mode
    par: list[dict] = []
    threads = [threading.Thread(target=lambda c=c: par.append(render(f"{a.tag}-w{c[0]}", "single", c)))
               for c in ("0-1", "2-3")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for r in par:
        r["scenario"] = "2 workers x 2 cpus, parallel"
        print(r, flush=True)
    rows += sorted(par, key=lambda r: r["cpus"])
    rows[0]["scenario"] = rows[1]["scenario"] = "1 worker x 4 cpus"
    write_csv(f"render-{a.tag}.csv", rows)
    one = rows[0]["wall_s"]
    two = max(r["wall_s"] for r in par)
    summary = {"date": stamp(), "tag": a.tag,
               "renders_per_hour_1x4": round(3600 / one, 1),
               "renders_per_hour_2x2": round(2 * 3600 / two, 1),
               "single_vs_double_cpu": round(rows[0]["cpu_s"] / rows[1]["cpu_s"], 3)}
    print(summary)
    write_json(f"render-summary-{a.tag}.json", summary)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("source")
    b = sub.add_parser("bench")
    b.add_argument("--tag", default="run1")
    a = ap.parse_args()
    {"source": cmd_source, "bench": cmd_bench}[a.cmd](a)


if __name__ == "__main__":
    main()
