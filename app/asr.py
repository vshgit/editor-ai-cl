"""Speech recognition: GigaAM-v3 on CPU (TASK-01).

Two passes over the same 16 kHz audio:
  verbatim  v3_rnnt      every word, false starts and fillers kept — used for cutting
  clean     v3_e2e_rnnt  punctuation, capitals, digits — used for subtitles
Long audio is split by GigaAM's own VAD (pieces <= 30 s at pauses). Models are loaded from
GIGAAM_MODELS_DIR only (official checkpoints; the loader checks MD5); no network access.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from .settings import get_settings


def _segments(result) -> list[dict]:
    return [{"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text,
             "words": [[w.text, round(w.start, 3), round(w.end, 3)] for w in (s.words or [])]}
            for s in result.segments]


def transcribe(wav: Path, model_name: str) -> dict:
    s = get_settings()
    os.environ.setdefault("OMP_NUM_THREADS", str(s.asr_threads))
    import torch  # heavy imports only in the worker

    torch.set_num_threads(s.asr_threads)
    import gigaam

    t0 = time.perf_counter()
    model = gigaam.load_model(model_name, device="cpu", download_root=str(s.gigaam_models_dir),
                              fp16_encoder=False)
    load_s = time.perf_counter() - t0
    t1 = time.perf_counter()
    res = model.transcribe_longform(str(wav), word_timestamps=True,
                                    vad_model_path=str(s.gigaam_models_dir / "vad.ckpt"))
    segs = _segments(res)
    del model
    return {"model": model_name, "segments": segs,
            "words": [w for seg in segs for w in seg["words"]],
            "load_s": round(load_s, 2), "asr_s": round(time.perf_counter() - t1, 2)}
