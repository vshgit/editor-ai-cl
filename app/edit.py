"""Takes and pauses: rules prepare candidates, the LLM judge picks what to keep, cuts are made
only at ASR word boundaries, in the middle of pauses (TASK-01: a word end comes ~40 ms early).

Plan (stored as the stage result):
  phrases  numbered phrases of the verbatim transcript, each with keep / reason / group
  pieces   source time ranges that stay in the result, in order
  cuts     removed ranges with the reason
  mode     llm | rules | no_speech | off
"""

from __future__ import annotations

import re

from rapidfuzz import fuzz

from . import llm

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
FILLERS = {"э", "ээ", "эээ", "эм", "мм", "ммм", "а-а", "аа", "угу", "ага", "хм", "эмм"}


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
    res = []
    for i, ws in enumerate(split):
        res.append({"id": i + 1, "start": ws[0][1], "end": ws[-1][2],
                    "text": " ".join(w[0] for w in ws), "words": ws})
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


SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "keep": {"type": "ARRAY", "items": {"type": "INTEGER"}},
        "removed": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "id": {"type": "INTEGER"}, "reason": {"type": "STRING"}}, "required": ["id", "reason"]}},
    },
    "required": ["keep", "removed"],
}


def judge_prompt(phrases: list[dict]) -> str:
    lines = []
    for p in phrases:
        hint = "оставить" if p["keep"] else f"убрать ({p['reason']})"
        grp = f" [группа {p['group']}]" if p["group"] else ""
        lines.append(f"{p['id']}. [{p['start']:.1f}–{p['end']:.1f} с]{grp} {p['text']}  → правила: {hint}")
    return (
        "Ты — монтажёр роликов блогера. Ниже дословная расшифровка сырого ролика, разбитая на "
        "пронумерованные фразы. Блогер повторяет фразы (дубли), начинает и обрывает (фальстарты), "
        "говорит служебные команды («стоп, заново», «берём первый»).\n"
        "Задача: выбрать фразы, которые остаются в ролике, чтобы получился связный рассказ без "
        "повторов. Правила:\n"
        "- из нескольких дублей одной мысли оставь один — обычно последний полный и без запинок, "
        "если блогер не сказал иначе;\n"
        "- обрывки, фальстарты, оговорки и служебные команды — убрать;\n"
        "- всё содержательное, что сказано один раз, — оставить, даже если это не дубль;\n"
        "- не переставляй фразы и не придумывай новых; отвечай только номерами.\n"
        "Подсказки правил ниже могут ошибаться — решай по смыслу.\n\n"
        + "\n".join(lines)
        + "\n\nОтветь по схеме: keep — номера фраз, которые остаются; removed — каждая убранная "
          "фраза с короткой причиной по-русски (до 8 слов)."
    )


def apply_judge(phrases: list[dict], answer: dict) -> bool:
    ids = {p["id"] for p in phrases}
    keep = {i for i in answer.get("keep", []) if i in ids}
    if not keep:
        return False
    reasons = {r.get("id"): (r.get("reason") or "").strip() for r in answer.get("removed", [])}
    for p in phrases:
        if p["id"] in keep:
            p.update(keep=True, reason="")
        else:
            p.update(keep=False, reason=reasons.get(p["id"]) or p["reason"] or "убрано судьёй")
    return True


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
    all_words = sorted([w for p in phrases for w in p["words"]] + list(extra_words or []))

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
        if loud(cut_b) and f:  # "э-э" glides into the word: keep the filler, cut before it
            lo2 = max(f[1] - 0.4, prev_end(f[1]) + 0.02)
            cut_b = _quietest(energy, min(lo2, f[1] - 0.03), f[1] - 0.03, f[1] - HEAD)
        f = filler_after(prev["end"])
        if loud(cut_a) and f:   # the phrase ends gliding into "э-э": keep it, cut after it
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


def plan(words: list, duration: float, use_dupes: bool, use_llm: bool = True,
         energy: list | None = None, extra_words: list | None = None) -> dict:
    speech = sum(w[2] - w[1] for w in words)
    if not use_dupes:
        return {"mode": "off", "pieces": [[0.0, duration]], "cuts": [], "phrases": [],
                "summary": "выкл"}
    if len(words) < MIN_WORDS or speech < MIN_SPEECH_S:
        return {"mode": "no_speech", "pieces": [[0.0, duration]], "cuts": [], "phrases": [],
                "summary": "речи нет — не трогали"}
    phrases = phrases_from(words)
    rules(phrases)
    mode, usage, error = "rules", None, None
    if use_llm:
        try:
            answer, usage = llm.judge(judge_prompt(phrases), SCHEMA, purpose="takes")
            if apply_judge(phrases, answer):
                mode = "llm"
            else:
                error = "судья не оставил ни одной фразы"
                rules(phrases)
        except llm.LLMError as e:
            error = str(e)
    pieces, cuts, shortened = pieces_from(phrases, duration, words, energy, extra_words)
    removed = [p for p in phrases if not p["keep"]]
    kept_s = sum(b - a for a, b in pieces)
    parts = []
    if removed:
        parts.append(f"−{len(removed)} {plural(len(removed), 'фраза', 'фразы', 'фраз')}")
    if shortened:
        parts.append(f"−{shortened} {plural(shortened, 'пауза', 'паузы', 'пауз')}")
    return {
        "mode": mode, "llm": usage, "llm_error": error,
        "phrases": [{k: p[k] for k in ("id", "start", "end", "text", "keep", "reason", "group")}
                    for p in phrases],
        "pieces": pieces, "cuts": cuts, "takes_removed": len(removed),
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
