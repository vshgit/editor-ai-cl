#!/usr/bin/env bash
# One-time per server: download the models from their official sources into $DATA_DIR/models.
#  - GigaAM-v3 (v3_rnnt, v3_e2e_rnnt + tokenizer, vad) with the official loader (it checks MD5),
#    then SHA-256 against bench/results/asr-models.json (TASK-01);
#  - meme embeddings USER-bge-m3 at a pinned revision (deploy/fetch-embed.sh).
# Needs .env (cp .env.example .env) and deploy/init-data.sh done. ~2.3 GB to download.
set -euo pipefail
cd "$(dirname "$0")/.."
DATA="${DATA_DIR:-$(grep -s '^DATA_DIR=' .env | cut -d= -f2- || true)}"
export DATA_DIR="${DATA:-/data}"
EMBED_REPO=deepvk/USER-bge-m3
EMBED_REV=0cc6cfe48e260fb0474c753087a69369e88709ae

docker compose build worker
docker compose run --rm --no-deps -T \
  -v "$DATA_DIR/models/gigaam:/models-rw" \
  -v "$PWD/bench/results/asr-models.json:/asr-models.json:ro" \
  --entrypoint python3 worker - <<'EOF'
import hashlib, json, pathlib
import gigaam
root = pathlib.Path("/models-rw")
for name in ("v3_rnnt", "v3_e2e_rnnt", "vad"):
    gigaam.load_model(name, device="cpu", download_root=str(root))
sums = json.load(open("/asr-models.json"))
for f in ("v3_rnnt.ckpt", "v3_e2e_rnnt.ckpt", "v3_e2e_rnnt_tokenizer.model", "vad.ckpt"):
    h = hashlib.sha256((root / f).read_bytes()).hexdigest()
    if h != sums[f]["sha256"]:
        raise SystemExit(f"SHA-256 mismatch: {f}")
    print("ok", f)
EOF

if [[ -f "$DATA_DIR/models/embed/USER-bge-m3/REVISION" ]]; then
  echo "ok embeddings already there: $(cat "$DATA_DIR/models/embed/USER-bge-m3/REVISION")"
elif [[ -w "$DATA_DIR/models/embed" ]]; then
  deploy/fetch-embed.sh "$EMBED_REPO" "$EMBED_REV"
else  # init-data.sh gives models/ to uid 1000 (the containers' user); the admin may be someone else
  sudo -u '#1000' env DATA_DIR="$DATA_DIR" deploy/fetch-embed.sh "$EMBED_REPO" "$EMBED_REV"
fi
