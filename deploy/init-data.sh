#!/usr/bin/env bash
# One-time: create the data folders with the right owners (uid 1000 = app, worker, tusd).
# DATA_DIR: from the environment, else from .env, else /data.
set -euo pipefail
cd "$(dirname "$0")/.."
DATA="${DATA_DIR:-$(grep -s '^DATA_DIR=' .env | cut -d= -f2- || true)}"
DATA="${DATA:-/data}"
sudo mkdir -p "$DATA"/{uploads,jobs,postgres,letsencrypt,certbot-www,models/gigaam,models/embed,memes/clips,samples}
sudo chown 1000:1000 "$DATA/uploads" "$DATA/jobs" "$DATA/samples"
sudo chown -R 1000:1000 "$DATA/models" "$DATA/memes"
sudo chmod 755 "$DATA/uploads" "$DATA/jobs"
echo "ok: $DATA"
