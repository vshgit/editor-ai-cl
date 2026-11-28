"""Run only the takes markup (stage `dupes`) on saved ASR of a video and print what stays.

  docker compose run --rm -v "$PWD/app:/srv/app:ro" -v "$PWD/bench:/srv/bench:ro" worker \
      python3 bench/takes_eval.py /data/jobs/<dir> --src /data/samples/<file> --tag run1 [--no-llm]

<dir> needs asr_verbatim.json and asr_clean.json (from `app.cli process`); the 16 kHz WAV is
extracted from --src when missing. Writes <dir>/takes-<tag>.json (the stage result) and prints
kept units with result times, groups and fixes. Compare two runs: --diff <tagA> <tagB>; --replay <tag> re-derives the
markup from the answer stored in takes-<tag>.json without an API call.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import edit  # noqa: E402


def tc(t):
    return f"{int(t // 60)}:{t % 60:04.1f}"


def show(plan):
    print(f"mode={plan['mode']} error={plan.get('llm_error')} llm={plan.get('llm')}")
    print(f"result {plan['kept_s']:.1f} s; {plan['summary']}")
    pieces = plan["pieces"]
    for u in plan["phrases"]:
        rt = edit.map_time(u["start"], pieces)
        mark = "KEEP" if u["keep"] else "  - "
        where = f"→{tc(rt)}" if rt is not None and u["keep"] else "      "
        g = f" g{u['group']}" if u["group"] else ""
        print(f"{mark} {tc(u['start'])} {where}{g} [{u['from']}-{u['to']}] {u['text']}"
              + ("" if u["keep"] else f"   | {u['reason']}"))
    print("\ngroups:")
    for g in plan.get("groups", []):
        takes = "; ".join(f"{t['n']}{'*' if t['active'] else ''}[{t['from']}-{t['to']}]"
                          for t in g["takes"])
        print(f"  g{g['id']} {g['thought']}: {takes}  {'СОБРАНО ' if g['assembled'] else ''}— {g['reason']}")
    print("\nfixes:", [(f["wrong"], f["right"]) for f in plan.get("fixes", [])])


def kept_set(plan):
    return {(u["from"], u["to"]) for u in plan["phrases"] if u["keep"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--src")
    ap.add_argument("--tag", default="eval")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--diff", nargs=2)
    ap.add_argument("--replay", help="reuse the LLM answer stored in takes-<tag>.json (no API call)")
    a = ap.parse_args()
    d = Path(a.dir)
    if a.diff:
        p1, p2 = (json.loads((d / f"takes-{t}.json").read_text()) for t in a.diff)
        w1 = {k for u in p1["phrases"] if u["keep"] for k in range(u["from"], u["to"] + 1)}
        w2 = {k for u in p2["phrases"] if u["keep"] for k in range(u["from"], u["to"] + 1)}
        toks = p1["tokens"]
        for name, s in (("only " + a.diff[0], w1 - w2), ("only " + a.diff[1], w2 - w1)):
            runs, cur = [], []
            for k in sorted(s):
                if cur and k != cur[-1] + 1:
                    runs.append(cur)
                    cur = []
                cur.append(k)
            if cur:
                runs.append(cur)
            print(f"{name}: {len(s)} words in {len(runs)} places")
            for r in runs:
                print(f"   {tc(toks[r[0] - 1][1])} [{r[0]}-{r[-1]}] " + " ".join(toks[k - 1][0] for k in r))
        return
    words = json.loads((d / "asr_verbatim.json").read_text())["words"]
    clean = json.loads((d / "asr_clean.json").read_text())["words"] if (d / "asr_clean.json").exists() else []
    wav = d / "audio16k.wav"
    if not wav.exists() and a.src:
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", a.src, "-vn",
                        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)], check=True)
    energy = edit.energy_db(wav) if wav.exists() else None
    dur = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                     "-of", "json", a.src], capture_output=True, text=True, check=True)
                     .stdout)["format"]["duration"] if a.src else max(w[2] for w in words) + 1
    if a.replay:
        from app import llm
        stored = json.loads((d / f"takes-{a.replay}.json").read_text())
        llm.judge = lambda *x, **k: (stored["llm_answer"], stored["llm"])
    plan = edit.plan(words, float(dur), True, use_llm=not a.no_llm, energy=energy, extra_words=clean)
    (d / f"takes-{a.tag}.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1))
    show(plan)


if __name__ == "__main__":
    main()
