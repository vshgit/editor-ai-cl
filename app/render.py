"""Final render: one ffmpeg pass straight from the source (TASK-03 measurement: -37 % time
for phone 4K 60 HEVC, no A/V drift). Only the kept pieces are decoded (input seeking per
piece); each piece is normalised (fps 30, <=1080p, tonemap for HDR); memes are inserted as
full-frame cutaways after a phrase; a meme with another aspect ratio sits "like a sticker"
over a freeze frame of the blogger. Then colour, and two outputs when subtitles are on:
burned-in and clean (+ .srt next to them). No source metadata in any output.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .media import NO_METADATA, TONEMAP, target_size

FPS = 30
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-r", str(FPS), "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart"]
MERGE_GAP = 1.0   # pieces closer than this share one decoder (trim inside), fewer inputs
MAX_INPUTS = 24   # cap decoders opened at once
MAX_INPUTS_HEAVY = 8  # >1080p: a 4K HDR decoder is ~0.5 GB (TASK-03: 5 inputs -> 2.7 GB)


def norm_chain(d: dict) -> tuple[str, int, int]:
    w, h = target_size(d["width"], d["height"])
    if d["hdr"]:
        scale = f"zscale=w={w}:h={h}:filter=bicubic," + TONEMAP
    else:
        scale = f"scale={w}:{h}:flags=bicubic"
    return f"fps={FPS},{scale},format=yuv420p,setsar=1", w, h


def _windows(pieces: list, max_inputs: int = MAX_INPUTS) -> list[tuple[float, float, list]]:
    """Group pieces into decoding windows: one input per window, pieces cut inside it."""
    gap = MERGE_GAP
    while True:
        wins = []
        for a, b in pieces:
            if wins and a - wins[-1][1] <= gap:
                wins[-1][1] = b
                wins[-1][2].append((a, b))
            else:
                wins.append([a, b, [(a, b)]])
        if len(wins) <= max_inputs:
            return [(w[0], w[1], w[2]) for w in wins]
        gap *= 2  # too many inputs: decode a bit more, open fewer decoders


FADE = 0.010   # s of audio fade in / out at every joint: no clicks where a cut has no silence


def _fades(dur: float) -> str:
    f = min(FADE, dur / 4)
    return f",afade=t=in:d={f:.3f},afade=t=out:st={max(0.0, dur - f):.3f}:d={f:.3f}"


def render(src: Path, d: dict, pieces: list, inserts: list, color_filter: str,
           ass: Path | None, out_subs: Path | None, out_clean: Path) -> dict:
    """inserts: [{"after": piece_index, "file": path, "duration": s, "has_audio": bool,
    "width": w, "height": h}] — a meme goes right after that piece."""
    chain, W, H = norm_chain(d)
    has_audio = d.get("has_audio", True)
    inputs, parts, seq = [], [], []
    heavy = min(d["width"], d["height"]) > 1080
    windows = _windows(pieces, MAX_INPUTS_HEAVY if heavy else MAX_INPUTS)
    k = 0  # input index
    piece_no = 0
    by_after = {}
    for ins in inserts:
        by_after.setdefault(ins["after"], []).append(ins)
    for wa, wb, ps in windows:
        inputs += ["-ss", f"{wa:.3f}", "-t", f"{wb - wa:.3f}", "-i", str(src)]
        wk = k  # this window's input index (k moves on when memes add inputs)
        n = len(ps)
        vsplit = f"[{wk}:v]{chain},split={n}" + "".join(f"[w{wk}v{j}]" for j in range(n)) if n > 1 \
            else f"[{wk}:v]{chain}[w{wk}v0]"
        parts.append(vsplit)
        if has_audio:
            asplit = f"[{wk}:a]aresample=48000,aformat=channel_layouts=stereo" + (
                f",asplit={n}" + "".join(f"[w{wk}a{j}]" for j in range(n)) if n > 1 else f"[w{wk}a0]")
            parts.append(asplit)
        for j, (a, b) in enumerate(ps):
            ra, rb = a - wa, b - wa
            parts.append(f"[w{wk}v{j}]trim=start={ra:.3f}:end={rb:.3f},setpts=PTS-STARTPTS[pv{piece_no}]")
            if has_audio:
                parts.append(f"[w{wk}a{j}]atrim=start={ra:.3f}:end={rb:.3f},asetpts=PTS-STARTPTS"
                             f"{_fades(rb - ra)}[pa{piece_no}]")
            else:
                parts.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={b - a:.3f}[pa{piece_no}]")
            seq.append((f"pv{piece_no}", f"pa{piece_no}"))
            for m_no, ins in enumerate(by_after.get(piece_no, [])):
                tag = f"m{piece_no}_{m_no}"
                k += 1
                # freeze frame: the last frame of this piece
                inputs += ["-ss", f"{max(0.0, b - 1.0 / FPS):.3f}", "-t", f"{1.0 / FPS:.3f}", "-i", str(src)]
                fz = k
                k += 1
                inputs += ["-i", str(ins["file"])]
                mz = k
                dur = ins["duration"]
                parts.append(f"[{fz}:v]{chain},trim=end_frame=1,loop=loop=-1:size=1,"
                             f"trim=duration={dur:.3f},setpts=PTS-STARTPTS[{tag}bg]")
                parts.append(f"[{mz}:v]fps={FPS},scale={W}:{H}:force_original_aspect_ratio=decrease,"
                             f"setsar=1,trim=duration={dur:.3f},setpts=PTS-STARTPTS[{tag}fg]")
                parts.append(f"[{tag}bg][{tag}fg]overlay=x=(W-w)/2:y=(H-h)/2:eof_action=repeat,"
                             f"format=yuv420p,setsar=1[{tag}v]")
                if ins.get("has_audio"):
                    parts.append(f"[{mz}:a]aresample=48000,aformat=channel_layouts=stereo,"
                                 f"apad,atrim=duration={dur:.3f},asetpts=PTS-STARTPTS{_fades(dur)}[{tag}a]")
                else:
                    parts.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={dur:.3f}[{tag}a]")
                seq.append((f"{tag}v", f"{tag}a"))
            piece_no += 1
        k += 1
    n = len(seq)
    parts.append("".join(f"[{v}][{a}]" for v, a in seq) + f"concat=n={n}:v=1:a=1[vc][ac]")
    vc = "vc"
    if color_filter:
        parts.append(f"[vc]{color_filter}[vcc]")
        vc = "vcc"
    outs = []
    if out_subs and ass:
        parts.append(f"[{vc}]split=2[vx][vy];[vx]subtitles=filename='{ass}'[vs];[ac]asplit=2[as][an]")
        outs += ["-map", "[vs]", "-map", "[as]", *NO_METADATA, *X264, str(out_subs.with_suffix(".part.mp4"))]
        outs += ["-map", "[vy]", "-map", "[an]", *NO_METADATA, *X264, str(out_clean.with_suffix(".part.mp4"))]
    else:
        outs += ["-map", f"[{vc}]", "-map", "[ac]", *NO_METADATA, *X264,
                 str(out_clean.with_suffix(".part.mp4"))]
    graph = out_clean.parent / "render.graph.txt"
    graph.write_text(";\n".join(parts))
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *inputs,
           "-filter_complex_script", str(graph), *outs]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"render failed ({p.returncode}): {p.stderr[-3000:]}")
    for path in (out_subs, out_clean):
        if path and path.with_suffix(".part.mp4").exists():
            os.replace(path.with_suffix(".part.mp4"), path)
    return {"width": W, "height": H, "inputs": len([x for x in inputs if x == "-i"]),
            "windows": len(windows), "pieces": len(pieces), "inserts": len(inserts)}


def thumbnail(src: Path, d: dict, out: Path, height: int = 320) -> None:
    """One frame of the source for the lists (TASK-04): same normalization as the render
    (rotation, HDR -> SDR), scaled down; written to a temp file and renamed."""
    chain, _, h = norm_chain(d)
    t = min(1.0, max(0.0, (d.get("duration") or 0) / 10))
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part.jpg")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.2f}", "-i", str(src),
                    "-frames:v", "1", "-an", "-vf", f"{chain},scale=-2:{min(height, h)}", *NO_METADATA,
                    "-q:v", "4", str(tmp)], check=True, capture_output=True, timeout=60)
    tmp.replace(out)
