#!/usr/bin/env bash
# TASK-05: a ~10-minute test clip spliced from the speech samples (scenario 1 timing and economics,
# not for montage quality). Vertical sources only, normalised to 1080x1920 30 fps H.264, trimmed to 600 s.
# usage: bench/make_splice10.sh OUT.mp4 s03.mp4 s06.mp4 s05.mp4 [more ...]   (the first is repeated at the end)
set -euo pipefail
out=$1; shift
srcs=("$@" "$1")
args=(); f=""
for i in "${!srcs[@]}"; do
  args+=(-i "${srcs[$i]}")
  f+="[$i:v]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,fps=30,setsar=1,format=yuv420p[v$i];"
  f+="[$i:a]aresample=48000,aformat=channel_layouts=stereo[a$i];"
done
for i in "${!srcs[@]}"; do f+="[v$i][a$i]"; done
f+="concat=n=${#srcs[@]}:v=1:a=1[v][a]"
ffmpeg -v error -y "${args[@]}" -filter_complex "$f" -map "[v]" -map "[a]" -t 600 \
  -c:v libx264 -preset veryfast -crf 18 -maxrate 12M -bufsize 24M -c:a aac -b:a 160k \
  -map_metadata -1 -movflags +faststart "$out"
ffprobe -v error -show_entries format=duration,size -of compact "$out"
