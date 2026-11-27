"""Step 2: working copy per ARCHITECTURE.md ("Приём файла", п. 2) + timing + quality.

Rule: remux when the source is already <=1080p (short side), H.264, CFR, SDR;
otherwise one re-encode to 1080p (short side) 30 fps CFR SDR (tonemap for HDR),
libx264 CRF 18 veryfast, AAC. A 16 kHz mono WAV is written by the same ffmpeg run.

Usage: prepare.py [--ids s01,syn01] [--cpus 0-1] [--tag name] [--quality]
"""

import argparse
import re
import subprocess

from lib import WORK_DIR, describe, run_timed, sample_ids, stamp, write_csv

SHORT_SIDE = 1080
FPS = 30
TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
           "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")


def target_size(w: int, h: int) -> tuple[int, int]:
    short = min(w, h)
    if short <= SHORT_SIDE:
        return w - w % 2, h - h % 2
    k = SHORT_SIDE / short
    return (round(w * k / 2) * 2, round(h * k / 2) * 2)


def needs_reencode(d: dict) -> list[str]:
    reasons = []
    if min(d["width"], d["height"]) > SHORT_SIDE:
        reasons.append(">1080p")
    if d["vcodec"] != "h264":
        reasons.append(d["vcodec"])
    if d["vfr"]:
        reasons.append("VFR")
    if d["hdr"]:
        reasons.append("HDR")
    if d["pix_fmt"] not in ("yuv420p", "yuvj420p"):
        reasons.append(d["pix_fmt"])
    return reasons


def video_chain(d: dict) -> str:
    w, h = target_size(d["width"], d["height"])
    chain = [f"fps={FPS}"]
    if d["hdr"]:
        # Resize together with linearisation: tonemap runs on 1080p, not 4K.
        chain.append(f"zscale=w={w}:h={h}:filter=bicubic," + TONEMAP)
    else:
        chain.append(f"scale={w}:{h}:flags=bicubic")
    chain.append("format=yuv420p")
    return ",".join(chain)


def prepare(sid: str, src, cpus: str | None, tag: str) -> dict:
    d = describe(src)
    out = WORK_DIR / f"{sid}.work.mp4"
    wav = WORK_DIR / f"{sid}.16k.wav"
    reasons = needs_reencode(d)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
           "-map_metadata", "-1", "-map", "0:v:0", "-map", "0:a:0"]
    if reasons:
        cmd += ["-vf", video_chain(d), "-fps_mode", "cfr",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
    else:
        cmd += ["-c:v", "copy"]
    cmd += ["-c:a", "copy" if (not reasons and d["acodec"] == "aac") else "aac"]
    if reasons or d["acodec"] != "aac":
        cmd += ["-b:a", "192k"]
    cmd += ["-movflags", "+faststart", str(out),
            "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)]
    m = run_timed(cmd, cpus=cpus)
    o = describe(out)
    return {
        "date": stamp(), "tag": tag, "id": sid, "cpus": cpus or "all",
        "mode": "reencode" if reasons else "remux", "reasons": "+".join(reasons),
        "src_duration_s": d["duration_s"], "src_mb": d["size_mb"],
        "wall_s": m["wall_s"], "cpu_s": m["cpu_s"], "peak_rss_mb": m["peak_rss_mb"],
        "x_realtime": round(d["duration_s"] / m["wall_s"], 2),
        "core_s_per_src_s": round(m["cpu_s"] / d["duration_s"], 3),
        "out_mb": o["size_mb"], "out_mbps": o["bitrate_mbps"],
        "out_size": f"{o['width']}x{o['height']}", "out_fps": o["avg_fps"],
        "out_vfr": o["vfr"], "out_transfer": o["transfer"],
        "out_duration_s": o["duration_s"],
        "wav_mb": round(wav.stat().st_size / 1e6, 1),
    }


def ssim(sid: str, src) -> dict:
    """SSIM of the working copy vs the source passed through the same chain (no encode)."""
    d = describe(src)
    out = WORK_DIR / f"{sid}.work.mp4"
    lavfi = f"[1:v]{video_chain(d)}[ref];[0:v][ref]ssim"
    p = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(out), "-i", str(src),
                        "-lavfi", lavfi, "-f", "null", "-"],
                       capture_output=True, text=True, check=True)
    line = [ln for ln in p.stderr.splitlines() if "SSIM Y:" in ln][-1]
    vals = dict(re.findall(r"(\w+):([\d.]+)", line))
    return {"id": sid, "ssim_y": float(vals["Y"]), "ssim_all": float(vals["All"]),
            "reference": "source through the same fps/scale/tonemap chain, no encode"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", default="")
    ap.add_argument("--cpus", default=None, help="taskset cpu list, e.g. 0-1")
    ap.add_argument("--tag", default="run1")
    ap.add_argument("--quality", action="store_true")
    a = ap.parse_args()
    ids = sample_ids()
    pick = a.ids.split(",") if a.ids else list(ids)
    rows = []
    for sid in pick:
        r = prepare(sid, ids[sid], a.cpus, a.tag)
        print(r, flush=True)
        rows.append(r)
    write_csv(f"prepare-{a.tag}.csv", rows)
    if a.quality:
        q = [ssim(sid, ids[sid]) for sid in pick if next(
            r for r in rows if r["id"] == sid)["mode"] == "reencode"]
        print(q)
        write_csv(f"prepare-quality-{a.tag}.csv", q)


if __name__ == "__main__":
    main()
