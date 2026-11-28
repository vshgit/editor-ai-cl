"""Check a finished s03 run against the owner's reference (docs/tasks/TASK-04-edit-quality/
reference-s03.md): for each point — what stays, and where it is in the result video.

  docker compose run --rm -T -v "$PWD/bench:/srv/bench:ro" worker python3 bench/reference_s03.py /data/jobs/<dir>
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import edit, memes  # noqa: E402

d = Path(sys.argv[1])
st = json.loads((d / "stages.json").read_text())
plan = st["dupes"]
pieces, ins = memes.split_for_inserts(plan["pieces"], (st.get("memes") or {}).get("inserts") or [])
inserts = [(i["after"], i["duration"]) for i in ins]
units = plan["phrases"]
kept = [u for u in units if u["keep"]]


def rt(t):
    r = edit.map_time(t, pieces, inserts)
    return "вырезано" if r is None else f"{int(r // 60)}:{r % 60:04.1f}"


def inside(a, b):
    return any(pa - 1e-3 <= a and b <= pb + 1e-3 for pa, pb in plan["pieces"])


def kept_with(rx, lo=0, hi=1e9):
    return [u for u in kept if re.search(rx, u["text"]) and lo <= u["start"] <= hi]


def show(us):
    return "; ".join(f"{rt(u['start'])} «{u['text']}»" for u in us) or "—"


srt = (d / "result.srt").read_text()
cards = [b.split("\n", 2)[2].strip() for b in srt.strip().split("\n\n") if b.count("\n") >= 2]
dots = [c for c in cards if c.endswith(".") and not c.endswith("...")]
print(f"mode={plan['mode']} result={st['render']['duration']:.1f} s, {plan['summary']}")
print(f" 1 точки в конце карточек: {len(dots)} из {len(cards)}")
print(f" 2 субтитры: {[c for c in cards if 'апельсин' in c.lower()][:2]}; исправления: "
      f"{[(f['was'], f['now']) for f in st['subs'].get('fixes', [])]}")
tok = plan["tokens"]
e = next((t for t in tok if t[0].startswith("э") and 44 < t[1] < 46), None)
print(f" 4 «э-э» 44.9 с: {'осталось' if e and inside(e[1], e[2]) else 'вырезано'}; "
      f"«второе» → {rt(45.7)}")
print(f" 6 зрение: {show(kept_with('зрени|стоило', 100, 125))}")
print(f" 7 «неприятная штука»: {show(kept_with('неприятн'))}")
print(f" 8 композитор: {show(kept_with('мари|мори|композит'))}; номер: {show(kept_with('трет', 128, 131))}")
bylo = next(t for t in tok if t[0] == "было" and 152 < t[1] < 153)
print(f" 9 «было» 152.5 с: {'осталось' if inside(bylo[1], bylo[2]) else 'вырезано'}; "
      f"попытка перед ним 148.2 с: {rt(148.3)}")
print(f"10 дубли Кубрика: {show(kept_with('дубл', 150, 182))}; номер: {show(kept_with('четв', 150, 160))}")
da = next(t for t in tok if t[0] == "да" and 220 < t[1] < 221.5)
print(f"11 «кхм-да» 220.9 с: {'осталось' if inside(da[1], da[2]) else 'вырезано'}; "
      f"фраза: {show(kept_with('предложил', 218, 230))}")
print(f"12 «самый быстрый»: {show(kept_with('самый быстрый'))}")
print(f"13 концовка: {show([u for u in kept if u['start'] > 287.5])}")
cut_s = sum(1 for c in plan["cuts"])
print(f"склеек: {len(plan['pieces']) - 1}, мемов: {len(ins)}")
