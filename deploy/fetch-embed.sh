#!/usr/bin/env bash
# Usage: deploy/fetch-embed.sh <hf-repo> <revision>; safetensors + configs only (no remote code)
# fetch an embedding model from its official Hugging Face repo at a pinned revision
set -euo pipefail
repo=$1; rev=$2; dir=${DATA_DIR:-/data}/models/embed/$(basename "$repo")
mkdir -p "$dir/1_Pooling"
files=$(curl -s "https://huggingface.co/api/models/$repo/revision/$rev" | python3 -c "import json,sys;print(' '.join(s['rfilename'] for s in json.load(sys.stdin)['siblings'] if s['rfilename'].endswith(('.json','.safetensors','.txt','.model')) and not s['rfilename'].startswith(('onnx/','openvino/'))))")
for f in $files; do curl -sSL --fail -o "$dir/$f" "https://huggingface.co/$repo/resolve/$rev/$f"; done
echo "$repo@$rev" > "$dir/REVISION"
(cd "$dir" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
echo "ok $dir $(du -sh "$dir" | cut -f1)"
