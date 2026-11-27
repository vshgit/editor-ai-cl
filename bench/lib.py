"""Shared helpers for the TASK-01 benchmarks.

All paths come from environment variables with server defaults, read here only.
Owner file names never leave this module: results use neutral sample ids.
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
import tempfile
import time
from fractions import Fraction
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
RESULTS_DIR = Path(os.environ.get("BENCH_RESULTS_DIR", BENCH_DIR / "results"))
SAMPLES_DIR = Path(os.environ.get("SAMPLES_DIR", "/data/samples"))
BENCH_ROOT = Path(os.environ.get("BENCH_ROOT", "/data/bench"))  # venv, models, work by default
WORK_DIR = Path(os.environ.get("BENCH_WORK_DIR", BENCH_ROOT / "work"))
MODELS_DIR = Path(os.environ.get("GIGAAM_MODELS_DIR", BENCH_ROOT / "models"))
VENV_PY = os.environ.get("BENCH_PYTHON", str(BENCH_ROOT / "venv" / "bin" / "python"))
IDS_FILE = WORK_DIR / "sample_ids.json"  # id -> file name; stays on the server

VIDEO_EXT = {".mp4", ".mov", ".m4v"}


def sample_ids() -> dict[str, Path]:
    """Stable neutral ids: s01.. for owner files (sorted by name), syn01.. for synthetic."""
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    owner = sorted(p for p in SAMPLES_DIR.iterdir() if p.suffix.lower() in VIDEO_EXT)
    synth_dir = SAMPLES_DIR / "synthetic"
    synth = sorted(
        p for p in synth_dir.iterdir() if p.suffix.lower() in VIDEO_EXT
    ) if synth_dir.is_dir() else []
    ids = {f"s{i:02d}": p for i, p in enumerate(owner, 1)}
    ids |= {f"syn{i:02d}": p for i, p in enumerate(synth, 1)}
    IDS_FILE.write_text(
        json.dumps({k: str(v) for k, v in ids.items()}, ensure_ascii=False, indent=1)
    )
    return ids


def run_timed(cmd: list[str], env: dict | None = None, cpus: str | None = None) -> dict:
    """Run a command under /usr/bin/time; return wall, user, sys (s) and peak RSS (MB)."""
    with tempfile.NamedTemporaryFile("r", suffix=".time") as tf:
        full = ["/usr/bin/time", "-f", "%e %U %S %M", "-o", tf.name]
        if cpus:
            full += ["taskset", "-c", cpus]
        full += cmd
        proc = subprocess.run(
            full, capture_output=True, text=True, env={**os.environ, **(env or {})}
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-3000:]}"
            )
        wall, user, sys_, rss = tf.read().split()[-4:]
    return {
        "wall_s": float(wall),
        "user_s": float(user),
        "sys_s": float(sys_),
        "cpu_s": round(float(user) + float(sys_), 2),
        "peak_rss_mb": round(int(rss) / 1024, 1),
        "stdout": proc.stdout,
    }


def ffprobe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    return json.loads(out)


def frame_deltas(path: Path) -> list[float]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "packet=pts_time", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    t = sorted(float(x) for x in out if x not in ("", "N/A"))
    return [b - a for a, b in zip(t, t[1:])]


def describe(path: Path) -> dict:
    """Facts the preparation rule and the sample table need."""
    info = ffprobe(path)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    rotation = 0
    for sd in v.get("side_data_list", []):
        if "rotation" in sd:
            rotation = int(sd["rotation"])
    w, h = v["width"], v["height"]
    if abs(rotation) in (90, 270):
        w, h = h, w
    r_fps = float(Fraction(v["r_frame_rate"]))
    avg_fps = float(Fraction(v["avg_frame_rate"])) if v["avg_frame_rate"] != "0/0" else r_fps
    deltas = frame_deltas(path)
    med = sorted(deltas)[len(deltas) // 2]
    jitter = sum(abs(d - med) > 0.02 * med for d in deltas) / len(deltas)
    # VFR: mean rate differs from nominal by >0.1 % or >0.1 % of intervals are off by >2 %.
    vfr = abs(avg_fps - r_fps) / r_fps > 0.001 or jitter > 0.001
    transfer = v.get("color_transfer", "unknown")
    hdr = transfer in ("smpte2084", "arib-std-b67")
    duration = float(info["format"]["duration"])
    tags = {**info["format"].get("tags", {}), **v.get("tags", {})}
    return {
        "duration_s": round(duration, 2),
        "width": w,
        "height": h,
        "coded": f"{v['width']}x{v['height']}",
        "rotation": rotation,
        "vcodec": v["codec_name"],
        "profile": v.get("profile", ""),
        "pix_fmt": v.get("pix_fmt", ""),
        "nominal_fps": round(r_fps, 3),
        "avg_fps": round(avg_fps, 3),
        "vfr": vfr,
        "transfer": transfer,
        "primaries": v.get("color_primaries", "unknown"),
        "hdr": hdr,
        "bitrate_mbps": round(int(info["format"]["bit_rate"]) / 1e6, 1),
        "size_mb": round(int(info["format"]["size"]) / 1e6, 1),
        "acodec": a["codec_name"] if a else "",
        "audio_hz": int(a["sample_rate"]) if a else 0,
        "audio_ch": a["channels"] if a else 0,
        "metadata_keys": sorted(
            k for k in tags
            if k.lower() not in {"major_brand", "minor_version", "compatible_brands",
                                 "handler_name", "vendor_id", "language", "encoder"}
        ),
    }


def write_csv(name: str, rows: list[dict]) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / name
    keys: list[str] = []
    for r in rows:
        keys += [k for k in r if k not in keys]
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    return path


def write_json(name: str, data) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    return path


def stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M")
