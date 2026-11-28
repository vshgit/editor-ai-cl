"""Pick memes again on saved montage plans (stages.json of a job or `process` folder), without a render:
how many places get a meme with the current threshold and prompt. One LLM request per folder.
  docker compose run --rm -T -e PYTHONPATH=/srv -v "$PWD/bench:/srv/bench:ro" worker \
    python3 bench/memes_replay.py /data/jobs/<folder> [...]
"""
import json
import sys
from pathlib import Path

from app import memes

for d in sys.argv[1:]:
    st = json.loads((Path(d) / "stages.json").read_text())
    r = memes.pick(st["dupes"]["phrases"], st["dupes"]["pieces"], [])
    print(f"== {d}: {r['summary']} (мест с кандидатами: {len(r.get('slots') or [])})")
    for x in r.get("slots") or []:
        j = x.get("judge") or {}
        print(f"  {x['at']:7.1f} с  {j.get('confidence', '-'):>4}  {j.get('meme', '-'):24} «{x['phrase'][-60:]}» — {j.get('reason', '')}")
