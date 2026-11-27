"""Step 3b: word timestamps of GigaAM-v3 (run with the bench venv python).

1. Transcribe speech samples with word timestamps (torch, official transcribe_longform).
2. Estimate boundary error against the signal energy: for words next to a pause,
   find the nearest energy onset/offset and compare with the ASR boundary.
   This is an estimate (background noise and music shift it), not ground truth.
3. Cut 10 short fragments exactly at word boundaries for listening
   (results/asr-cuts/, server only) and 2-3 verbatim examples for the report.
"""

import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import MODELS_DIR, RESULTS_DIR, WORK_DIR, stamp, write_json  # noqa: E402

SPEECH_IDS = ["s02", "s03"]
MODELS = ["v3_rnnt", "v3_e2e_rnnt"]
CUTS_DIR = RESULTS_DIR / "asr-cuts"
FRAME = 0.01     # energy frame, s
GAP = 0.25       # a word counts as "next to a pause" if the ASR gap is at least this
SEARCH = 0.4     # search window around the boundary, s
THRESHOLD_MS = 150


def transcribe(model_name: str, wav: Path) -> list[dict]:
    import gigaam

    model = gigaam.load_model(model_name, device="cpu", download_root=str(MODELS_DIR),
                              fp16_encoder=False)
    res = model.transcribe_longform(str(wav), word_timestamps=True,
                                    vad_model_path=str(MODELS_DIR / "vad.ckpt"))
    return [{"start": s.start, "end": s.end, "text": s.text,
             "words": [[w.text, w.start, w.end] for w in (s.words or [])]}
            for s in res.segments]


def energy_db(wav: Path) -> np.ndarray:
    with wave.open(str(wav)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        sr = w.getframerate()
    n = int(sr * FRAME)
    x = x[: len(x) // n * n].reshape(-1, n)
    return 10 * np.log10((x ** 2).mean(axis=1) + 1e-3)


def boundary_errors(words: list, e: np.ndarray) -> dict:
    floor = np.percentile(e, 10)
    speech = np.percentile(e, 70)
    thr = floor + 0.35 * (speech - floor)   # between noise floor and speech level
    loud = e > thr
    on_err, off_err = [], []
    for i, (_, st, en) in enumerate(words):
        prev_end = words[i - 1][2] if i else -1.0
        next_start = words[i + 1][1] if i + 1 < len(words) else 1e9
        if st - prev_end >= GAP:
            a, b = int(max(0, st - SEARCH) / FRAME), int((st + SEARCH) / FRAME)
            # onsets: quiet -> loud transitions inside the window; take the nearest
            idx = [k for k in range(max(a, 1), min(b, len(loud))) if loud[k] and not loud[k - 1]]
            if idx:
                k = min(idx, key=lambda k: abs(k * FRAME - st))
                on_err.append(k * FRAME - st)
        if next_start - en >= GAP:
            a, b = int(max(0, en - SEARCH) / FRAME), int((en + SEARCH) / FRAME)
            idx = [k for k in range(max(a, 1), min(b, len(loud))) if loud[k - 1] and not loud[k]]
            if idx:
                k = min(idx, key=lambda k: abs(k * FRAME - en))
                off_err.append(k * FRAME - en)

    def stats(v):
        if not v:
            return {}
        a = np.abs(np.array(v)) * 1000
        return {"n": len(v), "median_signed_ms": round(float(np.median(v) * 1000)),
                "median_abs_ms": round(float(np.median(a))),
                "p90_abs_ms": round(float(np.percentile(a, 90))),
                "within_150ms": round(float((a <= THRESHOLD_MS).mean()), 3)}

    return {"start": stats(on_err), "end": stats(off_err)}


def cut(wav: Path, start: float, end: float, out: Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-to", f"{end:.3f}",
                    "-i", str(wav), "-c:a", "pcm_s16le", str(out)], check=True)


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="run1")
    tag = ap.parse_args().tag
    report = {"tag": tag, "date": stamp(), "frame_shift_ms": 40, "models": {}}
    transcripts = {}
    for m in MODELS:
        report["models"][m] = {}
        for sid in SPEECH_IDS:
            wav = WORK_DIR / f"{sid}.16k.wav"
            segs = transcribe(m, wav)
            transcripts[(m, sid)] = segs
            (WORK_DIR / f"{sid}.{m}.words.json").write_text(json.dumps(segs, ensure_ascii=False))
            words = [w for s in segs for w in s["words"]]
            report["models"][m][sid] = {"segments": len(segs), "words": len(words),
                                        "max_segment_s": round(max(s["end"] - s["start"] for s in segs), 1),
                                        **boundary_errors(words, energy_db(wav))}
            print(m, sid, report["models"][m][sid], flush=True)

    # 10 listening cuts from the verbatim model: phrases of 2-4 words, cut exactly at
    # the ASR start of the first word and the ASR end of the last word, no padding.
    CUTS_DIR.mkdir(parents=True, exist_ok=True)
    cuts = []
    for sid, picks in (("s03", 7), ("s02", 3)):
        words = [w for s in transcripts[("v3_rnnt", sid)] for w in s["words"]]
        step = max(1, len(words) // (picks + 1))
        for n in range(picks):
            i = step * (n + 1)
            k = 2 + n % 3
            ws = words[i:i + k]
            name = f"cut{len(cuts) + 1:02d}-{sid}.wav"
            cut(WORK_DIR / f"{sid}.16k.wav", ws[0][1], ws[-1][2], CUTS_DIR / name)
            cuts.append({"file": name, "sample": sid, "start": ws[0][1], "end": ws[-1][2],
                         "text": " ".join(w[0] for w in ws)})
    (CUTS_DIR / "index.json").write_text(json.dumps(cuts, ensure_ascii=False, indent=1))
    report["cuts"] = cuts

    # verbatim examples: first segments of s03 with repeated starts, both models side by side
    ex = []
    for seg in transcripts[("v3_rnnt", "s03")][:8]:
        e2e = [s["text"] for s in transcripts[("v3_e2e_rnnt", "s03")]
               if abs(s["start"] - seg["start"]) < 0.5]
        if len(seg["text"].split()) >= 6:
            ex.append({"start": seg["start"], "end": seg["end"], "v3_rnnt": seg["text"],
                       "v3_e2e_rnnt": e2e[0] if e2e else ""})
    report["verbatim_examples"] = ex[:3]
    write_json(f"asr-timestamps-{tag}.json", report)


if __name__ == "__main__":
    main()
