#!/usr/bin/env bash
# One-time: create the data folders with the right owners (uid 1000 = app, worker, tusd).
set -euo pipefail
DATA="${DATA_DIR:-/data}"
sudo mkdir -p "$DATA"/{uploads,jobs,postgres,letsencrypt,certbot-www}
sudo chown 1000:1000 "$DATA/uploads" "$DATA/jobs"
sudo chmod 755 "$DATA/uploads" "$DATA/jobs"
echo "ok: $DATA"
