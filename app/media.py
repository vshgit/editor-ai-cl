"""ffprobe / ffmpeg helpers: source checks, working copy (TASK-01 rules), stub render."""

from __future__ import annotations

import json
import os
import subprocess
from fractions import Fraction
from pathlib import Path

from .settings import get_settings

SHORT_SIDE = 1080
FPS = 30
ALLOWED_VCODECS = {"h264", "hevc"}
CODEC_NAMES = {"prores": "ProRes", "mpeg4": "MPEG-4 Part 2", "vp9": "VP9", "av1": "AV1",
               "mjpeg": "MJPEG", "dnxhd": "DNxHD", "mpeg2video": "MPEG-2"}
TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
           "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")
# no source metadata (shooting date, phone model, geotags, editor data) in anything we write
NO_METADATA = ["-map_metadata", "-1", "-map_metadata:s:v", "-1", "-map_metadata:s:a", "-1",
               "-map_chapters", "-1"]


class MediaError(Exception):
    """Source is not a video we accept. title + hint are user-facing (Russian, DESIGN.md)."""

    def __init__(self, title: str, hint: str = ""):
        super().__init__(f"{title}\n{hint}" if hint else title)
        self.title, self.hint = title, hint


def ffprobe(path: Path) -> dict:
    p = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json",
                        str(path)], capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise MediaError("Не удалось прочитать видео",
                         "Похоже, это не видео или файл повреждён — нужен MP4 или MOV (H.264 или HEVC).")
    return json.loads(p.stdout)


def frame_deltas(path: Path) -> list[float]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "packet=pts_time", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, timeout=600).stdout.split()
    t = sorted(float(x) for x in out if x not in ("", "N/A"))
    return [b - a for a, b in zip(t, t[1:])]


def describe(path: Path, with_vfr: bool = True) -> dict:
    info = ffprobe(path)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    if v is None:
        raise MediaError("Не удалось прочитать видео", "В файле нет видеодорожки.")
    a = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
    rotation = 0
    for sd in v.get("side_data_list", []):
        if "rotation" in sd:
            rotation = int(sd["rotation"])
    w, h = int(v["width"]), int(v["height"])
    if abs(rotation) in (90, 270):
        w, h = h, w
    r_fps = float(Fraction(v.get("r_frame_rate", "0/1"))) or 30.0
    avg = v.get("avg_frame_rate", "0/0")
    avg_fps = float(Fraction(avg)) if avg not in ("0/0", "") else r_fps
    vfr = False
    if with_vfr:
        deltas = frame_deltas(path)
        if deltas:
            med = sorted(deltas)[len(deltas) // 2]
            jitter = sum(abs(d - med) > 0.02 * med for d in deltas) / len(deltas)
            vfr = abs(avg_fps - r_fps) / r_fps > 0.001 or jitter > 0.001
    fmt = info["format"]
    duration = float(fmt.get("duration") or v.get("duration") or 0)
    transfer = v.get("color_transfer", "unknown")
    return {
        "format": fmt.get("format_name", ""), "duration": duration, "width": w, "height": h,
        "vcodec": v.get("codec_name", ""), "pix_fmt": v.get("pix_fmt", ""), "fps": avg_fps,
        "vfr": vfr, "hdr": transfer in ("smpte2084", "arib-std-b67"),
        "acodec": a.get("codec_name", "") if a else "", "has_audio": a is not None,
    }


def check_source(path: Path) -> dict:
    """Server-side check after upload (SPEC: real duration, codec, video track)."""
    s = get_settings()
    d = describe(path, with_vfr=False)
    if not any(x in d["format"].split(",") for x in ("mov", "mp4")):
        name = d["format"].split(",")[0].upper() or "файла"
        raise MediaError(f"Формат {name} не поддерживается",
                         "Загрузите MP4 или MOV (H.264 или HEVC) — подойдёт обычная запись камеры телефона.")
    if d["vcodec"] not in ALLOWED_VCODECS:
        codec = CODEC_NAMES.get(d["vcodec"], d["vcodec"].upper() or "видео")
        raise MediaError("Не удалось прочитать видео",
                         f"Кодек {codec} не поддерживается — нужен H.264 или HEVC.")
    if d["duration"] <= 0:
        raise MediaError("Не удалось прочитать видео", "Не удалось определить длительность ролика.")
    if d["duration"] > s.upload_max_seconds + 0.5:
        m, sec = divmod(int(round(d["duration"])), 60)
        raise MediaError(f"Ролик {m}:{sec:02d} — максимум {s.upload_max_seconds // 60} минут",
                         "Обрежьте ролик или разделите его на части.")
    return d


def target_size(w: int, h: int) -> tuple[int, int]:
    short = min(w, h)
    if short <= SHORT_SIDE:
        return w - w % 2, h - h % 2
    k = SHORT_SIDE / short
    return round(w * k / 2) * 2, round(h * k / 2) * 2


def needs_reencode(d: dict) -> list[str]:
    r = []
    if min(d["width"], d["height"]) > SHORT_SIDE:
        r.append(">1080p")
    if d["vcodec"] != "h264":
        r.append(d["vcodec"])
    if d["vfr"]:
        r.append("VFR")
    if d["hdr"]:
        r.append("HDR")
    if d["pix_fmt"] not in ("yuv420p", "yuvj420p"):
        r.append(d["pix_fmt"])
    return r


def _video_chain(d: dict) -> str:
    w, h = target_size(d["width"], d["height"])
    chain = [f"fps={FPS}"]
    if d["hdr"]:
        chain.append(f"zscale=w={w}:h={h}:filter=bicubic," + TONEMAP)
    else:
        chain.append(f"scale={w}:{h}:flags=bicubic")
    chain.append("format=yuv420p")
    return ",".join(chain)


def _run(cmd: list[str]) -> None:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({p.returncode}): {p.stderr[-2000:]}")


def _threads() -> list[str]:
    return ["-threads", str(get_settings().worker_threads)]


def prepare(src: Path, work: Path, wav: Path) -> dict:
    """Working copy (remux or one re-encode) + 16 kHz mono WAV, both from one ffmpeg run.
    Writes to temporary names and renames, so a crash never leaves a half file in place."""
    d = describe(src)
    reasons = needs_reencode(d)
    tmp_work, tmp_wav = work.with_suffix(".part.mp4"), wav.with_suffix(".part.wav")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *_threads(), "-i", str(src),
           *NO_METADATA, "-map", "0:v:0"]
    if d["has_audio"]:
        cmd += ["-map", "0:a:0"]
    if reasons:
        cmd += ["-vf", _video_chain(d), "-fps_mode", "cfr", "-c:v", "libx264",
                "-preset", "veryfast", "-crf", "18", "-color_primaries", "bt709",
                "-color_trc", "bt709", "-colorspace", "bt709"]
    else:
        cmd += ["-c:v", "copy"]
    if d["has_audio"]:
        copy_audio = not reasons and d["acodec"] == "aac"
        cmd += ["-c:a", "copy"] if copy_audio else ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", str(tmp_work)]
    if d["has_audio"]:
        cmd += ["-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(tmp_wav)]
    _run(cmd)
    os.replace(tmp_work, work)
    if d["has_audio"]:
        os.replace(tmp_wav, wav)
    out = describe(work, with_vfr=False)
    return {"mode": "reencode" if reasons else "remux", "reasons": reasons,
            "width": out["width"], "height": out["height"], "fps": round(out["fps"], 3),
            "duration": out["duration"], "has_audio": d["has_audio"]}


def render_copy(work: Path, out: Path) -> dict:
    """Stub render: the result is the working copy, <=1080p 30 fps, no source metadata."""
    d = describe(work, with_vfr=False)
    tmp = out.with_suffix(".part.mp4")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *_threads(), "-i", str(work),
           *NO_METADATA, "-map", "0:v:0", "-map", "0:a:0?"]
    if abs(d["fps"] - FPS) < 0.01 and min(d["width"], d["height"]) <= SHORT_SIDE:
        cmd += ["-c", "copy"]
    else:  # a remuxed 60 fps source: the output must be 30 fps
        cmd += ["-vf", f"fps={FPS}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-c:a", "copy"]
    cmd += ["-movflags", "+faststart", str(tmp)]
    _run(cmd)
    os.replace(tmp, out)
    r = describe(out, with_vfr=False)
    return {"duration": r["duration"], "width": r["width"], "height": r["height"],
            "fps": round(r["fps"], 3), "bytes": out.stat().st_size}
