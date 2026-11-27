"""Step 3: GigaAM-v3 on CPU (run with the bench venv python).

Subcommands:
  audio                 build the 10-min test audio from sample WAVs (concatenation)
  export                export v3 models + VAD to ONNX (official to_onnx), record SHA-256
  run  --runtime torch|onnx --model v3_rnnt --threads 4 --wav PATH --out PATH
                        one transcription; prints JSON with load/transcribe time
  bench                 drive `run` under /usr/bin/time for 4 and 2 threads
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import MODELS_DIR, VENV_PY, WORK_DIR, run_timed, stamp, write_csv, write_json  # noqa: E402

ONNX_DIR = Path(os.environ.get("GIGAAM_ONNX_DIR", MODELS_DIR / "onnx"))
AUDIO_10M = WORK_DIR / "asr-10min.wav"
# Concatenation order for the 10-minute audio (sample ids); trimmed to 600 s.
AUDIO_PARTS = ["s03", "s01", "s02", "s03"]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_audio(_a) -> None:
    lst = WORK_DIR / "asr-10min.txt"
    lst.write_text("".join(f"file '{WORK_DIR / (p + '.16k.wav')}'\n" for p in AUDIO_PARTS))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-t", "600", "-c", "pcm_s16le", str(AUDIO_10M)], check=True)
    with wave.open(str(AUDIO_10M)) as w:
        print(AUDIO_10M, round(w.getnframes() / w.getframerate(), 1), "s")


def cmd_export(_a) -> None:
    import gigaam
    import torch

    ONNX_DIR.mkdir(parents=True, exist_ok=True)
    for name in ["v3_rnnt", "v3_ctc", "vad"]:
        m = gigaam.load_model(name, device="cpu", download_root=str(MODELS_DIR), fp16_encoder=False)
        if name == "vad":
            m.to_onnx(str(ONNX_DIR), dtype=torch.float32)
        else:
            m.to_onnx(str(ONNX_DIR))
    files = {p.name: {"sha256": sha256(p), "bytes": p.stat().st_size}
             for p in sorted(MODELS_DIR.glob("*")) if p.is_file()}
    files |= {f"onnx/{p.name}": {"sha256": sha256(p), "bytes": p.stat().st_size}
              for p in sorted(ONNX_DIR.glob("*")) if p.is_file()}
    write_json("asr-models.json", files)
    print(json.dumps(files, indent=1))


def cmd_run(a) -> None:
    os.environ["OMP_NUM_THREADS"] = str(a.threads)
    import torch

    torch.set_num_threads(a.threads)
    torch.set_num_interop_threads(1)
    import gigaam

    t0 = time.perf_counter()
    if a.runtime.startswith("torch"):
        model = gigaam.load_model(a.model, device="cpu", download_root=str(MODELS_DIR),
                                  fp16_encoder=False)
        vad = gigaam.load_model("vad", device="cpu", download_root=str(MODELS_DIR))
        if a.runtime == "torch-int8":
            # Dynamic int8 for Linear layers of the encoder; decoding and timestamps unchanged.
            model.encoder = torch.ao.quantization.quantize_dynamic(
                model.encoder, {torch.nn.Linear}, dtype=torch.qint8)
    else:
        from gigaam.onnx_utils import load_onnx

        sessions, cfg = load_onnx(str(ONNX_DIR), a.model, num_threads=a.threads)
        vad = load_onnx(str(ONNX_DIR), "vad", num_threads=a.threads)
    load_s = time.perf_counter() - t0

    t1 = time.perf_counter()
    if a.runtime.startswith("torch"):
        res = model.transcribe_longform(a.wav, word_timestamps=True, vad=None,
                                        vad_model_path=str(MODELS_DIR / "vad.ckpt"))
        segs = [{"start": s.start, "end": s.end, "text": s.text,
                 "words": [[w.text, w.start, w.end] for w in (s.words or [])]}
                for s in res.segments]
        text = " ".join(s["text"] for s in segs)
    else:
        from gigaam.onnx_utils import infer_onnx

        text = infer_onnx(a.wav, cfg, sessions, vad=vad, progress=False)[0]
        segs = None
    asr_s = time.perf_counter() - t1
    del vad
    with wave.open(a.wav) as w:
        audio_s = w.getnframes() / w.getframerate()
    Path(a.out).write_text(json.dumps({"text": text, "segments": segs}, ensure_ascii=False))
    print(json.dumps({"load_s": round(load_s, 2), "asr_s": round(asr_s, 2),
                      "audio_s": round(audio_s, 1), "words": len(text.split())}))


def cmd_bench(a) -> None:
    rows = []
    for runtime in a.runtimes.split(","):
        for threads in (4, 2):
            out = WORK_DIR / f"asr-{runtime}-{a.model}-{threads}t.json"
            cmd = [VENV_PY, __file__, "run", "--runtime", runtime, "--model", a.model,
                   "--threads", str(threads), "--wav", str(a.wav), "--out", str(out)]
            m = run_timed(cmd, cpus=f"0-{threads - 1}")
            r = json.loads(m["stdout"].strip().splitlines()[-1])
            row = {"date": stamp(), "tag": a.tag, "runtime": runtime, "model": a.model,
                   "threads": threads, "audio_s": r["audio_s"], "load_s": r["load_s"],
                   "asr_s": r["asr_s"], "x_realtime": round(r["audio_s"] / r["asr_s"], 1),
                   "wall_s": m["wall_s"], "cpu_s": m["cpu_s"],
                   "core_s_per_audio_s": round(m["cpu_s"] / r["audio_s"], 3),
                   "peak_rss_mb": m["peak_rss_mb"], "words": r["words"]}
            print(row, flush=True)
            rows.append(row)
    write_csv(f"asr-{a.tag}.csv", rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("audio")
    sub.add_parser("export")
    r = sub.add_parser("run")
    r.add_argument("--runtime", choices=["torch", "torch-int8", "onnx"], default="torch")
    r.add_argument("--model", default="v3_rnnt")
    r.add_argument("--threads", type=int, default=4)
    r.add_argument("--wav", required=True)
    r.add_argument("--out", required=True)
    b = sub.add_parser("bench")
    b.add_argument("--model", default="v3_rnnt")
    b.add_argument("--runtimes", default="torch,onnx")
    b.add_argument("--wav", default=str(AUDIO_10M))
    b.add_argument("--tag", default="run1")
    a = ap.parse_args()
    {"audio": cmd_audio, "export": cmd_export, "run": cmd_run, "bench": cmd_bench}[a.cmd](a)


if __name__ == "__main__":
    main()
