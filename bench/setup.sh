#!/usr/bin/env bash
# One-time setup for the benchmarks: venv with CPU torch + GigaAM at a pinned commit,
# official model checkpoints (MD5 checked by the GigaAM loader). Ubuntu 24.04.
set -euo pipefail
ROOT="${BENCH_ROOT:-/data/bench}"
GIGAAM_COMMIT="e9bbf2e773eedd217c6f0d3b89b9728c41332b7d"
mkdir -p "$ROOT/src" "$ROOT/models" "$ROOT/work"

command -v ffmpeg >/dev/null || sudo apt-get install -y ffmpeg
[[ -x /usr/bin/time ]] || sudo apt-get install -y time      # /usr/bin/time -f (GNU time)
command -v taskset >/dev/null || sudo apt-get install -y util-linux
python3 -c "import ensurepip" 2>/dev/null || sudo apt-get install -y python3.12-venv

if [[ ! -d "$ROOT/src/GigaAM" ]]; then
  git clone https://github.com/salute-developers/GigaAM.git "$ROOT/src/GigaAM"
fi
git -C "$ROOT/src/GigaAM" fetch -q origin
git -C "$ROOT/src/GigaAM" checkout -q "$GIGAAM_COMMIT"

if [[ ! -x "$ROOT/venv/bin/python" ]]; then
  python3 -m venv "$ROOT/venv"
  "$ROOT/venv/bin/pip" install -q --upgrade pip
  # versions measured in TASK-01 (27.11.2026)
  "$ROOT/venv/bin/pip" install -q "torch==2.15.0" "torchaudio==2.11.1" \
    --index-url https://download.pytorch.org/whl/cpu
  "$ROOT/venv/bin/pip" install -q "numpy==2.5.5" "onnx==1.19.1" "onnxruntime==1.23.2" \
    -e "$ROOT/src/GigaAM"
fi

"$ROOT/venv/bin/python" - "$ROOT/models" <<'EOF'
import sys, gigaam
for name in ["v3_rnnt", "v3_ctc", "v3_e2e_rnnt", "vad"]:
    gigaam.load_model(name, device="cpu", download_root=sys.argv[1])
    print("model ok:", name)
EOF
"$ROOT/venv/bin/pip" freeze | grep -iE "^(torch|torchaudio|onnxruntime|onnx|numpy)==" || true
