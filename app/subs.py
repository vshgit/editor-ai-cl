"""Subtitles from the clean transcript (v3_e2e_rnnt) on the final timeline (after cuts and
inserted memes): 2-4 words on screen, large, inside the safe zone of a vertical video.
Writes an ASS layer for the burned-in render and an .srt next to the result."""

from __future__ import annotations

import re
from pathlib import Path

from .edit import FILLERS, map_time, norm

MAX_WORDS = 4
MAX_CHARS = 22
GAP_BREAK = 0.5


def clean_words(words: list) -> list:
    out = []
    for text, a, b in words:
        if norm(text).strip("-") in FILLERS or not norm(text):
            continue
        if out and re.fullmatch(r"\d{3}\W*", text) and re.search(r"\d$", out[-1][0]) \
                and a - out[-1][2] < 0.3:      # "$10 000": one number, one card
            out[-1] = [out[-1][0] + " " + text, out[-1][1], b]
            continue
        out.append([text, a, b])
    return out


def _piece_end(t: float, pieces: list) -> float | None:
    return next((b for a, b in pieces if a - 1e-6 <= t <= b + 1e-6), None)


def apply_fixes(words: list, fixes: list | None) -> tuple[list, list]:
    """Names the LLM fixed by context (a misheard film or person name): only the text
    of the subtitles changes, the times (and so the cuts) stay. Returns (words, applied)."""
    words = [list(w) for w in words]
    applied = []
    for f in fixes or []:
        idx = [i for i, (_, a, b) in enumerate(words)
               if f["start"] - 0.05 <= (a + b) / 2 <= f["end"] + 0.05]
        if not idx:
            continue
        old = [words[i] for i in idx]
        new = f["right"].split()
        tail = re.search(r"[.,!?…:;»\"]*$", old[-1][0]).group(0)
        if old[0][0][:1].isupper() and new[0][:1].islower():
            new[0] = new[0][:1].upper() + new[0][1:]
        a, b = old[0][1], old[-1][2]
        if len(new) == len(old):
            repl = [[t, w[1], w[2]] for t, w in zip(new, old)]
        else:   # spread the new words over the same time
            step = (b - a) / len(new)
            repl = [[t, round(a + k * step, 3), round(a + (k + 1) * step, 3)] for k, t in enumerate(new)]
        repl[-1][0] = repl[-1][0].rstrip(".,!?…:;") + tail
        words[idx[0]:idx[-1] + 1] = repl
        if [w[0] for w in old] == [w[0] for w in repl]:
            continue  # the text was right already: nothing to show on «Готово»
        applied.append({"was": " ".join(w[0] for w in old), "now": " ".join(w[0] for w in repl),
                        "start": a, "end": b})
    return words, applied


def events(words: list, pieces: list, inserts: list) -> list[dict]:
    """Map words to the result timeline; drop words that were cut; group 2-4 words."""
    mapped, prev, prev_piece = [], None, None
    for text, a, b in clean_words(words):
        ma, mb = map_time(a, pieces, inserts), map_time(b, pieces, inserts)
        if ma is None and mb is not None:
            # ASR word starts come early ("Ставь" 288.48, the piece starts at 288.515): the word
            # is in the video, start it at the cut
            ps = next((pa for pa, pb in pieces if pa - 1e-6 <= b <= pb + 1e-6), None)
            if ps is not None and ps - a < 0.12:
                ma = map_time(ps, pieces, inserts)
        if ma is not None and mb is None:
            # the clean model's word end runs a little past the cut ("Rain." 227.56-228.2):
            # the word is still in the video, end it at the cut
            pe = _piece_end(a, pieces)
            if pe is not None and b - pe < 0.35:
                mb = map_time(pe, pieces, inserts)
        if ma is None or mb is None or mb - ma > 3 or mb < ma:
            continue  # the word (or part of it) was cut
        if (prev is None or re.search(r"[.!?…]$", prev)) and text[:1].islower():
            text = text[:1].upper() + text[1:]   # a cut removed the capitalized word before it
        piece = _piece_end(a, pieces) or _piece_end(b, pieces)
        if mapped and piece != prev_piece and text[:1].isupper() and not re.search(r"[.!?…]$", prev):
            # a joint of two takes: the next one starts a sentence ("подпишись, Не жди" -> ". Не")
            mapped[-1][0] = re.sub(r"[,;:]?$", ".", mapped[-1][0], count=1)
        mapped.append([text, ma, mb])
        prev, prev_piece = text, piece
    evs, cur = [], []

    def flush():
        if cur:
            evs.append({"start": cur[0][1], "end": cur[-1][2], "text": " ".join(w[0] for w in cur)})
            cur.clear()

    for w in mapped:
        if cur and (len(cur) >= MAX_WORDS or w[1] - cur[-1][2] > GAP_BREAK
                    or len(" ".join(x[0] for x in cur + [w])) > MAX_CHARS):
            flush()
        cur.append(w)
        if re.search(r"[.!?…]$", w[0]) or (re.search(r"[,:;]$", w[0]) and len(cur) >= 2):
            flush()
    flush()
    # readable timing: at least 0.7 s on screen, never overlapping the next event
    for i, e in enumerate(evs):
        nxt = evs[i + 1]["start"] if i + 1 < len(evs) else e["end"] + 1.0
        e["end"] = min(max(e["end"] + 0.15, e["start"] + 0.7), nxt - 0.02)
        # no period at the end of a card (a period between sentences inside it stays, "..." too)
        e["text"] = re.sub(r"(?<!\.)\.$|[,;:]$", "", e["text"])
    return [e for e in evs if e["end"] > e["start"]]


def _ass_time(t: float) -> str:
    h, rem = divmod(max(0.0, t), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_ass(evs: list[dict], path: Path, w: int, h: int) -> None:
    vertical = h > w
    size = round((0.067 if vertical else 0.06) * min(w, h))     # 72 px at 1080 wide
    margin_v = round(h * (0.25 if vertical else 0.09))          # above the platform UI
    margin_lr = round(w * 0.08)
    outline = max(3, round(size / 14))
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,DejaVu Sans,{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,{outline},2,2,{margin_lr},{margin_lr},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [f"Dialogue: 0,{_ass_time(e['start'])},{_ass_time(e['end'])},Main,,0,0,0,,"
             + e["text"].replace("{", "(").replace("}", ")").replace("\n", " ") for e in evs]
    path.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")


def write_srt(evs: list[dict], path: Path) -> None:
    blocks = [f"{i}\n{_srt_time(e['start'])} --> {_srt_time(e['end'])}\n{e['text']}\n"
              for i, e in enumerate(evs, 1)]
    path.write_text("\n".join(blocks), encoding="utf-8")
