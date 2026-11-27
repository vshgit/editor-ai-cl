"""Colour correction "натуральный": measure sampled frames (signalstats) after the same
normalisation as the render (tonemap for HDR), correct exposure and white balance within
limits; leave it alone when it is fine. Dark is not pulled above a limit, bright is not
pushed into clipping."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

SAMPLES = 8
# luma is limited range (16..235); values below are the 0..1 share of that range
OK_LUMA = (0.36, 0.60)
TARGET_DARK = 0.40        # lift dark footage only up to this (never "night into day")
TARGET_BRIGHT = 0.56
MAX_GAMMA_UP, MAX_GAMMA_DOWN = 1.30, 0.85
CAST_OK = 3.0             # chroma mean deviation from neutral (128), 8-bit
MAX_BALANCE = 0.06


def _stats(src: Path, t: float, norm_chain: str) -> dict | None:
    vf = f"{norm_chain},scale=270:-2,signalstats,metadata=print:file=-"
    p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(src),
                        "-frames:v", "1", "-an", "-vf", vf, "-f", "null", "-"],
                       capture_output=True, text=True, timeout=120)
    vals = dict(re.findall(r"lavfi\.signalstats\.(\w+)=([\d.]+)", p.stdout))
    if "YAVG" not in vals:
        return None
    return {k: float(vals[k]) for k in ("YAVG", "YLOW", "YHIGH", "UAVG", "VAVG") if k in vals}


def analyse(src: Path, pieces: list, norm_chain: str) -> dict:
    times = []
    total = sum(b - a for a, b in pieces)
    for k in range(SAMPLES):  # evenly over the kept material
        pos, acc = total * (k + 0.5) / SAMPLES, 0.0
        for a, b in pieces:
            if acc + (b - a) >= pos:
                times.append(a + (pos - acc))
                break
            acc += b - a
    stats = [s for s in (_stats(src, t, norm_chain) for t in times) if s]
    if not stats:
        return {"filter": "", "summary": "не удалось измерить — не трогали", "changed": False}
    avg = {k: sum(s[k] for s in stats) / len(stats) for k in stats[0]}
    luma = (avg["YAVG"] - 16) / 219
    low, high = (avg["YLOW"] - 16) / 219, (avg["YHIGH"] - 16) / 219
    parts, words = [], []
    gamma = 1.0
    if luma < OK_LUMA[0]:
        # gamma g maps mid-grey m -> m ** (1/g); aim at TARGET_DARK, capped
        import math
        g = math.log(max(luma, 0.05)) / math.log(TARGET_DARK)
        gamma = min(MAX_GAMMA_UP, max(1.0, g))
        words.append("чуть светлее")
    elif luma > OK_LUMA[1] and high > 0.92:
        import math
        g = math.log(min(luma, 0.95)) / math.log(TARGET_BRIGHT)
        gamma = max(MAX_GAMMA_DOWN, min(1.0, g))
        words.append("чуть темнее")
    contrast = 1.0
    if high - low < 0.55 and 0.25 < luma < 0.75:
        contrast = 1.06
        words.append("контрастнее")
    if gamma != 1.0 or contrast != 1.0:
        parts.append(f"eq=gamma={gamma:.3f}:contrast={contrast:.3f}")
    du, dv = avg["UAVG"] - 128, avg["VAVG"] - 128
    if abs(du) > CAST_OK or abs(dv) > CAST_OK:
        # V > 128: too red/warm -> less red; U > 128: too blue -> less blue (midtones only)
        rm = max(-MAX_BALANCE, min(MAX_BALANCE, -dv / 128 * 1.5))
        bm = max(-MAX_BALANCE, min(MAX_BALANCE, -du / 128 * 1.5))
        parts.append(f"colorbalance=rm={rm:.3f}:bm={bm:.3f}")
        words.append("теплее" if bm < 0 or rm > 0 else "холоднее")
    return {"filter": ",".join(parts), "changed": bool(parts),
            "summary": ", ".join(words) if words else "цвет в норме",
            "measured": {k: round(v, 1) for k, v in avg.items()}, "samples": len(stats),
            "luma": round(luma, 3)}
