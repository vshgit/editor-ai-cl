"""Takes and pauses: the LLM marks up the transcript, rules are hints and the fallback; cuts are made
only at ASR word boundaries, in the middle of pauses (TASK-01: a word end comes ~40 ms early).

TASK-04: the LLM reads every numbered word and returns the edit markup (`markup.py`); the
rules below only give it hints and are the fallback when the LLM is unavailable.

Plan (stored as the stage result):
  tokens   numbered words (verbatim + fillers heard only by the clean model)
  phrases  units of the markup: runs of tokens, each with keep / reason / group / kind
  groups   takes of one thought, the active and the hidden ones; fixes  names fixed in subtitles
  pieces   source time ranges that stay in the result, in order
  cuts     removed ranges with the reason
  mode     llm | rules | no_speech | off
"""

from __future__ import annotations

import re

from rapidfuzz import fuzz

from . import llm, markup
from .settings import get_settings

PHRASE_GAP = 0.45      # a pause this long ends a phrase
LONG_PAUSE = 0.6       # pauses longer than this are shortened
TAIL = 0.15            # keep after the last word of a piece (word ends come early)
HEAD = 0.10            # keep before the first word of a piece
END_TAIL = 0.40        # keep after the very last word of the video
SIMILAR = 70           # rapidfuzz ratio for "the same phrase again"
PREFIX = 85            # partial ratio for a false start (a shorter, unfinished take)
MIN_WORDS = 5          # less speech than this -> no cuts at all (SPEC: no speech, no touch)
MIN_SPEECH_S = 3.0

COMMANDS = [
    (re.compile(r"\b(стоп|стой)\b.*\b(заново|ещ[её] раз|сначала|переснимаю|снова)\b"), "restart"),
    (re.compile(r"^(ещ[её] раз|заново|сначала|дубль( \w+)?)$"), "restart"),
    (re.compile(r"\bбер[её]м (первый|1)\b"), "take:1"),
    (re.compile(r"\bбер[её]м (второй|2)\b"), "take:2"),
    (re.compile(r"\bбер[её]м (третий|3)\b"), "take:3"),
    (re.compile(r"\bбер[её]м (последний)\b"), "take:last"),
]
FILLERS = {"э", "ээ", "эээ", "э-э", "э-э-э", "эм", "мм", "ммм", "м-м", "а-а", "аа", "угу", "ага", "хм",
           "кхм", "эмм"}


def norm(t: str) -> str:
    t = t.lower().replace("ё", "е")
    return re.sub(r"[^\w\s-]", "", t).strip()


def phrases_from(words: list) -> list[dict]:
    out, cur = [], []
    for w in words:
        if cur and w[1] - cur[-1][2] >= PHRASE_GAP:
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    # split inside a phrase where the speaker restarts: the phrase's first word (or a cut-off
    # beginning of it) comes again, e.g. "безумец стэнли ку безумец сте безу первый вариант"
    split = []
    for ws in out:
        first = norm(ws[0][0])
        start = 0
        for k in range(1, len(ws)):
            wk = norm(ws[k][0])
            if len(first) >= 3 and len(wk) >= 3 and k - start >= 1 and (
                    wk == first or (first.startswith(wk) and len(wk) < len(first))):
                split.append(ws[start:k])
                start = k
        split.append(ws[start:])
    res, k = [], 1
    for i, ws in enumerate(split):
        res.append({"id": i + 1, "start": ws[0][1], "end": ws[-1][2], "from": k, "to": k + len(ws) - 1,
                    "text": " ".join(w[0] for w in ws), "words": ws})
        k += len(ws)
    return res


def _command(text: str):
    t = norm(text)
    for rx, kind in COMMANDS:
        if rx.search(t):
            return kind
    return None


def rules(phrases: list[dict]) -> None:
    """Mark keep/reason/group on each phrase: the last complete take of a repeated phrase stays."""
    for p in phrases:
        p.update(keep=True, reason="", group=None, command=None)
        tokens = [norm(w[0]) for w in p["words"]]
        if tokens and all(t in FILLERS for t in tokens):
            p.update(keep=False, reason="междометие")
    group = 0
    for i, p in enumerate(phrases):
        kind = _command(p["text"])
        if kind:
            p.update(keep=False, reason="голосовая команда", command=kind)
    for i, p in enumerate(phrases):
        if not p["keep"]:
            continue
        a = norm(p["text"])
        if not a:
            continue
        for j in range(i + 1, min(i + 5, len(phrases))):
            q = phrases[j]
            if q.get("command") and q["command"].startswith("take:"):
                continue
            b = norm(q["text"])
            if not b:
                continue
            # the same thought again: similar text, and the later take is not a short fragment
            same = (fuzz.ratio(a, b) >= SIMILAR or fuzz.token_set_ratio(a, b) >= 85
                    and min(len(a), len(b)) > 12) and len(b) >= 0.6 * len(a)
            false_start = len(a) < len(b) and fuzz.partial_ratio(a, b[:len(a) + 8]) >= PREFIX
            if same or false_start:
                if p["group"] is None:
                    group += 1
                    p["group"] = group
                q["group"] = p["group"]
                p.update(keep=False, reason="фальстарт" if false_start and not same else
                         f"дубль, лучше фраза {q['id']}")
                break
    # a short fragment (<= 4 words) that repeats the beginning of a longer neighbour (before
    # or after) is a false start: "безумец стэнли ку", "безумец сте"
    for i, p in enumerate(phrases):
        if not p["keep"] or len(p["words"]) > 4:
            continue
        a = norm(p["text"])
        if len(a) < 4:
            continue
        for j in range(max(0, i - 3), min(len(phrases), i + 4)):
            if j == i:
                continue
            b = norm(phrases[j]["text"])
            if len(b) > len(a) + 3 and fuzz.ratio(a, b[:len(a)]) >= PREFIX:
                p.update(keep=False, reason=f"фальстарт фразы {phrases[j]['id']}")
                break
    # "берём первый/второй": the preferred take of the group right before the command
    for i, p in enumerate(phrases):
        c = p.get("command") or ""
        if not c.startswith("take:"):
            continue
        prev = next((q["group"] for q in reversed(phrases[:i]) if q["group"]), None)
        if prev is None:
            continue
        takes = [q for q in phrases[:i] if q["group"] == prev]
        n = len(takes) if c == "take:last" else int(c.split(":")[1])
        if 1 <= n <= len(takes):
            for k, q in enumerate(takes, 1):
                q.update(keep=(k == n), reason="" if k == n else f"голосовая команда: берём {n}-й")


FRAME = 0.01        # energy frame, s


def energy_db(wav) -> list[float]:
    """RMS in dB per 10 ms of a 16 kHz mono WAV (for snapping cuts to the quietest spot)."""
    import wave

    import numpy as np
    with wave.open(str(wav)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        n = int(w.getframerate() * FRAME)
    x = x[: len(x) // n * n].reshape(-1, n)
    return (10 * np.log10((x ** 2).mean(axis=1) + 1e-3)).round(1).tolist()


def _quietest(energy: list | None, lo: float, hi: float, prefer: float) -> float:
    """The quietest 30 ms inside [lo, hi] (a pause between two words); prefer `prefer` on ties."""
    if hi - lo < 0.04:
        return (lo + hi) / 2
    if not energy:
        return min(max(prefer, lo), hi)
    a, b = int(lo / FRAME), int(hi / FRAME)
    best, best_k = None, None
    for k in range(a, max(a + 1, b - 2)):
        seg = energy[k:k + 3]
        if not seg:
            break
        e = sum(seg) / len(seg) + abs((k + 1.5) * FRAME - prefer) * 2  # ~2 dB per second of distance
        if best is None or e < best:
            best, best_k = e, k
    return round((best_k + 1.5) * FRAME, 3) if best_k is not None else (lo + hi) / 2


def pieces_from(phrases: list[dict], duration: float, words: list,
                energy: list | None = None, extra_words: list | None = None) -> tuple[list, list, int]:
    """Kept phrases -> source ranges. Cuts only in pauses between words (any words, kept or
    removed), at the quietest spot; long pauses shortened to about HEAD+TAIL of air."""
    # words from both transcripts: the clean model hears some fillers ("э-э") the verbatim misses
    # by time (a plain sorted() of [text, start, end] orders by text: TASK-04 bug, "если" missed)
    all_words = sorted([w for p in phrases for w in p["words"]] + list(extra_words or []),
                       key=lambda w: (w[1], w[2]))

    def next_start(t):  # start of the first word after t
        return next((w[1] for w in all_words if w[1] > t + 1e-3), duration)

    def prev_end(t):  # end of the last word before t
        return max((w[2] for w in all_words if w[2] < t - 1e-3), default=0.0)

    quiet_db = (sorted(energy)[int(len(energy) * 0.8)] - 15) if energy else None

    def loud(t):
        if not energy:
            return False
        k = int(t / FRAME)
        seg = energy[max(0, k - 2):k + 3]
        return bool(seg) and sum(seg) / len(seg) > quiet_db

    def dip(lo, hi):  # the quietest 30 ms in [lo, hi] if it is real silence, else None
        if not energy or hi - lo < 0.03:
            return None
        best = None
        for k in range(max(0, int(lo / FRAME)), int(hi / FRAME) - 2):
            seg = energy[k:k + 3]
            m = sum(seg) / len(seg) if seg else 999
            if m < quiet_db and (best is None or m < best[0]):
                best = (m, k)
        return round((best[1] + 1.5) * FRAME, 3) if best else None

    def filler_before(t):  # a filler word ("э-э") that ends right before t
        w = next((w for w in reversed(all_words) if w[2] <= t + 0.05 and w[2] > t - 0.4), None)
        return w if w and norm(w[0]).replace("-", "") in {f.replace("-", "") for f in FILLERS} else None

    def filler_after(t):
        w = next((w for w in all_words if w[1] >= t - 0.05 and w[1] < t + 0.4), None)
        return w if w and norm(w[0]).replace("-", "") in {f.replace("-", "") for f in FILLERS} else None

    kept = [p for p in phrases if p["keep"]]
    if not kept:
        return [[0.0, duration]], [], 0
    pieces, cuts, shortened = [], [], 0
    a = max(0.0, kept[0]["start"] - HEAD)
    before = [q for q in phrases if q["id"] < kept[0]["id"]]
    if a > 0:
        cuts.append({"a": 0.0, "b": a, "phrases": [q["id"] for q in before],
                     "why": "; ".join(f"{q['id']}: {q['reason']}" for q in before) or "тишина в начале"})
    prev = kept[0]
    for p in kept[1:]:
        between = [q for q in phrases if prev["id"] < q["id"] < p["id"]]
        gap = p["start"] - prev["end"]
        if not between and gap <= LONG_PAUSE:
            prev = p
            continue
        # out-point: in the pause after the kept phrase, before whatever word comes next
        hi_a = min(prev["end"] + 0.4, next_start(prev["end"]) - 0.02)
        cut_a = _quietest(energy, prev["end"] + 0.03, max(prev["end"] + 0.03, hi_a), prev["end"] + TAIL)
        # in-point: in the pause before the next kept phrase, after whatever word came before
        lo_b = max(p["start"] - 0.4, prev_end(p["start"]) + 0.02)
        cut_b = _quietest(energy, min(lo_b, p["start"] - 0.03), p["start"] - 0.03, p["start"] - HEAD)
        f = filler_before(p["start"])
        if loud(cut_b) and f:  # "э-э" glides into the word
            # ASR word starts come early: a real silence dip up to 0.12 s after the start is
            # the true border (TASK-04, s03 "э-э второе"); the word then starts at the dip
            t = dip(f[2] - 0.05, p["start"] + 0.12)
            if t is not None and t > f[1] + 0.05:
                cut_b = t
                if t > p["start"]:
                    p["words"] = [[p["words"][0][0], t, max(t + 0.02, p["words"][0][2])]] + p["words"][1:]
                    p["start"] = t
            else:              # no dip: keep the filler, cut before it
                lo2 = max(f[1] - 0.4, prev_end(f[1]) + 0.02)
                cut_b = _quietest(energy, min(lo2, f[1] - 0.03), f[1] - 0.03, f[1] - HEAD)
        f = filler_after(prev["end"])
        if loud(cut_a) and f:   # the phrase ends gliding into "э-э"
            t = dip(prev["end"], f[1] + 0.12)
            if t is not None and t < f[2] - 0.05:
                cut_a = t
            else:              # no dip: keep it, cut after it
                hi2 = min(f[2] + 0.4, next_start(f[2]) - 0.02)
                cut_a = _quietest(energy, f[2] + 0.03, max(f[2] + 0.03, hi2), f[2] + TAIL)
        if cut_b - cut_a < 0.05:
            prev = p
            continue
        pieces.append([round(a, 3), round(cut_a, 3)])
        if between:
            why = "; ".join(f"{q['id']}: {q['reason']}" for q in between)
        else:
            why = f"пауза {gap:.1f} с"
            shortened += 1
        cuts.append({"a": round(cut_a, 3), "b": round(cut_b, 3), "why": why,
                     "phrases": [q["id"] for q in between]})
        a = cut_b
        prev = p
    end = min(duration, prev["end"] + END_TAIL)
    after = [q for q in phrases if q["id"] > prev["id"]]
    if after:  # the cut after the last kept phrase must not run into a removed word's start
        end = min(end, _quietest(energy, prev["end"] + 0.03,
                                 max(prev["end"] + 0.03, min(prev["end"] + END_TAIL, after[0]["start"] - 0.02)),
                                 prev["end"] + TAIL))
    pieces.append([round(a, 3), round(end, 3)])
    if duration - end > 0.05:
        cuts.append({"a": round(end, 3), "b": round(duration, 3), "phrases": [q["id"] for q in after],
                     "why": "; ".join(f"{q['id']}: {q['reason']}" for q in after) or "тишина в конце"})
    assert_safe(pieces, phrases)
    return pieces, cuts, shortened


def assert_safe(pieces: list, phrases: list[dict]) -> None:
    """Every word of a kept phrase must lie fully inside one piece (no cut through a word)."""
    for p in phrases:
        if not p["keep"]:
            continue
        for w in p["words"]:
            if not any(a - 1e-6 <= w[1] and w[2] <= b + 1e-6 for a, b in pieces):
                raise AssertionError(f"cut through word {w}")


def hints(phrases: list[dict]) -> list[dict]:
    """Rule hints for the LLM, one per line of the transcript (hints, not limits)."""
    by_group = {}
    for p in phrases:
        if p["group"]:
            by_group.setdefault(p["group"], []).append(p["id"])
    out = []
    for p in phrases:
        h = []
        if p["group"]:
            others = [i for i in by_group[p["group"]] if i != p["id"]]
            if others:
                h.append("похожа на строки " + ", ".join(str(i) for i in others))
        if not p["keep"] and p["reason"] and not p["reason"].startswith("дубль"):
            h.append(p["reason"])
        out.append({"from": p["from"], "to": p["to"], "hint": "; ".join(h)})
    return out


def plan(words: list, duration: float, use_dupes: bool, use_llm: bool = True,
         energy: list | None = None, extra_words: list | None = None) -> dict:
    """The edit markup (ARCHITECTURE "Монтажная разметка") and the pieces of the result.
    The LLM reads all numbered words and decides; rules are its hints and the fallback."""
    speech = sum(w[2] - w[1] for w in words)
    if not use_dupes:
        return {"mode": "off", "pieces": [[0.0, duration]], "cuts": [], "phrases": [],
                "summary": "выкл"}
    if len(words) < MIN_WORDS or speech < MIN_SPEECH_S:
        return {"mode": "no_speech", "pieces": [[0.0, duration]], "cuts": [], "phrases": [],
                "summary": "речи нет — не трогали"}
    tokens = markup.tokens_from(words, extra_words)
    phrases = phrases_from(tokens)
    rules(phrases)
    mode, usage, error, mk, raw = "rules", None, None, None, None
    if use_llm:
        try:
            answer, usage = llm.judge(markup.prompt(tokens, hints(phrases)), markup.SCHEMA,
                                      purpose="takes", thinking=get_settings().llm_thinking_takes or None,
                                      timeout=get_settings().llm_timeout_takes_sec)
            raw = answer
            v = markup.validate(answer, len(tokens))
            keep = markup.tidy_keep(markup.prefer_last_equal(v["keep"], v["groups"], v["removed"],
                                                             tokens), tokens)
            if not keep:
                raise markup.BadAnswer("nothing kept")
            mk = markup.build(tokens, keep, v["groups"], v["removed"], v["fixes"])
            mode = "llm"
        except llm.LLMError as e:
            error = str(e)
        except markup.BadAnswer as e:
            error = f"ответ не по схеме: {e}"
    if mk is None:
        mk = markup.from_rules(tokens, phrases)
    units = mk["units"]
    pieces, cuts, shortened = pieces_from(units, duration, tokens, energy, extra_words)
    hidden = sum(len(g["takes"]) - len(g["chosen"]) for g in mk["groups"])
    other = sum(1 for u in units if not u["keep"] and u["kind"] != "take")
    kept_s = sum(b - a for a, b in pieces)
    parts = []
    if hidden:
        parts.append(f"−{hidden} {plural(hidden, 'дубль', 'дубля', 'дублей')}")
    if other:
        parts.append(f"−{other} {plural(other, 'оговорка', 'оговорки', 'оговорок')}")
    if shortened:
        parts.append(f"−{shortened} {plural(shortened, 'пауза', 'паузы', 'пауз')}")
    return {
        "mode": mode, "llm": usage, "llm_error": error, "llm_answer": raw,
        "tokens": tokens,
        "phrases": [{k: u[k] for k in ("id", "from", "to", "start", "end", "text", "keep", "reason",
                                       "group", "kind")} for u in units],
        "groups": mk["groups"], "fixes": mk["fixes"],
        "pieces": pieces, "cuts": cuts, "takes_removed": hidden, "removed_other": other,
        "pauses_shortened": shortened, "kept_s": round(kept_s, 2),
        "summary": ", ".join(parts) or "без изменений",
    }


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def map_time(t: float, pieces: list, inserts: list | None = None) -> float | None:
    """Source time -> result time (None if cut). inserts: [(after_piece_index, duration)]."""
    off = 0.0
    extra = {}
    for i, d in inserts or []:
        extra[i] = extra.get(i, 0.0) + d
    for i, (a, b) in enumerate(pieces):
        if a - 1e-6 <= t <= b + 1e-6:
            return off + (t - a)
        off += b - a + extra.get(i, 0.0)
    return None
