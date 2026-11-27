#!/usr/bin/env bash
# Build the heaviest preparation case: 4K 60 HEVC HDR10 (PQ, BT.2020), ~42 Mbit/s, VFR.
# Source: a 4K 60 HEVC SDR VFR sample; SDR is mapped into a PQ/BT.2020 container
# and the original (variable) timestamps are kept.
set -euo pipefail
SRC="${1:?usage: gen_synthetic.sh <4k-sdr-source> [out]}"
OUT="${2:-${SAMPLES_DIR:-/data/samples}/synthetic/syn-4k60-hevc-hdr10-vfr.mp4}"
mkdir -p "$(dirname "$OUT")"
ffmpeg -hide_banner -y -i "$SRC" -map 0:v:0 -map 0:a:0 -map_metadata -1 \
  -vf "zscale=tin=bt709:min=bt709:pin=bt709:t=linear:npl=100,format=gbrpf32le,zscale=p=bt2020:t=smpte2084:m=bt2020nc:r=tv,format=yuv420p10le" \
  -fps_mode passthrough \
  -c:v libx265 -preset superfast -b:v 45M -maxrate 60M -bufsize 90M -tag:v hvc1 \
  -x265-params "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:hdr10=1:repeat-headers=1:master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400:log-level=error" \
  -c:a copy "$OUT"
