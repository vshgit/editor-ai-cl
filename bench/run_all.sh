#!/usr/bin/env bash
# Run every TASK-01 benchmark in order. Heavy files go to $BENCH_WORK_DIR (server),
# CSV/JSON results to bench/results/ (committed).
#   SKIP_SETUP=1   do not (re)create the venv / download models
#   TAG=run2       tag for the repeated measurements (default run1)
set -euo pipefail
cd "$(dirname "$0")"
TAG="${TAG:-run1}"
export BENCH_ROOT="${BENCH_ROOT:-/data/bench}"
PY="${BENCH_PYTHON:-$BENCH_ROOT/venv/bin/python}"
SAMPLES_DIR="${SAMPLES_DIR:-/data/samples}"

if [[ "${SKIP_SETUP:-0}" != 1 ]]; then
  ./setup.sh
fi

# 1. inventory (+ synthetic HDR sample if missing)
SYN="$SAMPLES_DIR/synthetic/syn-4k60-hevc-hdr10-vfr.mp4"
if [[ ! -f "$SYN" ]]; then
  SRC="${SYN_SOURCE:?set SYN_SOURCE to a 4K 60 HEVC SDR sample to build the synthetic HDR clip}"
  ./gen_synthetic.sh "$SRC" "$SYN"
fi
python3 inventory.py --tag "$TAG"

# 2. preparation: all samples on 4 cpus (+SSIM), heavy ones on 2 cpus
python3 prepare.py --tag "$TAG" --quality
python3 prepare.py --ids s01,syn01 --cpus 0-1 --tag "$TAG-2cpu"

# 3. ASR: 10-min audio, ONNX export, speed (torch fp32 / torch int8 / onnx fp32), timestamps
"$PY" asr.py audio
[[ -f "${GIGAAM_MODELS_DIR:-$BENCH_ROOT/models}/onnx/v3_rnnt_encoder.onnx" ]] || "$PY" asr.py export
"$PY" asr.py bench --model v3_rnnt --runtimes torch,torch-int8,onnx --tag "$TAG"
"$PY" timestamps.py --tag "$TAG"

# 4. render (needs the torch transcript of the 10-min audio from step 3)
python3 render.py source
python3 render.py bench --tag "$TAG"

# 5. LLM network
python3 llm_net.py --tag "$TAG"
[[ -n "${GEMINI_CHECK:-}" ]] && python3 llm_gemini.py --tag "$TAG"   # needs GEMINI_API_KEY in .env; 2-3 paid requests
python3 capacity.py --tag "$TAG"
echo "done: results in $(pwd)/results"
