"""Memes: library import, embeddings, candidate places, LLM judge, insertion plan.

Library (v1, no UI): /data/memes/manifest.json + clips/ (RUNBOOK). A meme goes after a
finished phrase, in a pause, as a full-frame cutaway (the result gets longer by the meme;
the blogger's speech is never covered). "Better 0 than out of place": a strict similarity
threshold before the judge, and the judge may answer "nothing" for every place.
"""

from __future__ import annotations

import json
import logging
import math
import re
from pathlib import Path

from . import llm, media
from .db import tx
from .settings import get_settings

log = logging.getLogger("memes")
REQUIRED = ("id", "file", "title", "description", "emotion", "when_to_use")
MIN_S, MAX_S = 1.5, 5.0
MIN_PAUSE = 0.4           # a place for a meme: the pause after the phrase in the source
TOP_K = 3
_models: dict = {}


class ImportError_(Exception):
    pass


# --- embeddings ----------------------------------------------------------------------------

def _model():
    s = get_settings()
    name = s.embed_model
    if name not in _models:
        from sentence_transformers import SentenceTransformer  # heavy, worker only
        import torch

        torch.set_num_threads(s.asr_threads)
        _models[name] = SentenceTransformer(str(s.embed_model_dir / name), device="cpu",
                                            local_files_only=True)
    return _models[name]


def embed(texts: list[str], query: bool = False) -> list[list[float]]:
    m = _model()
    kw = {}
    if query and "Qwen3" in get_settings().embed_model:
        kw["prompt"] = ("Instruct: Find a meme clip that fits as a reaction right after this "
                        "phrase of a video\nQuery: ")
    vecs = m.encode(texts, normalize_embeddings=True, convert_to_numpy=True, **kw)
    return [v.astype(float).tolist() for v in vecs]


def meme_text(m: dict) -> str:
    tags = ", ".join(m.get("tags") or [])
    return (f"Когда: {m['when_to_use']}. Эмоция: {m['emotion']}. {m['description']}. "
            f"{m['title']}. {tags}").strip()


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))  # both normalised


# --- import --------------------------------------------------------------------------------

def import_library(root: Path | None = None) -> dict:
    """Validate manifest.json and clips, compute embeddings, upsert; re-import updates rows,
    memes missing from the manifest become inactive. Raises ImportError_ with all problems."""
    s = get_settings()
    root = root or s.memes_dir
    mpath = root / "manifest.json"
    if not mpath.exists():
        raise ImportError_(f"нет файла {mpath}")
    try:
        items = json.loads(mpath.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ImportError_(f"manifest.json — не JSON: {e}") from None
    if not isinstance(items, list):
        raise ImportError_("manifest.json должен быть массивом записей")
    problems, good, seen = [], [], set()
    for n, it in enumerate(items, 1):
        where = f"запись {n} ({it.get('id', '?') if isinstance(it, dict) else '?'})"
        if not isinstance(it, dict):
            problems.append(f"{where}: не объект")
            continue
        miss = [k for k in REQUIRED if not str(it.get(k, "")).strip()]
        if miss:
            problems.append(f"{where}: нет полей {', '.join(miss)}")
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", it["id"]):
            problems.append(f"{where}: id только латиница в нижнем регистре, цифры, - и _")
            continue
        if it["id"] in seen:
            problems.append(f"{where}: повторяется id")
            continue
        seen.add(it["id"])
        clip = (root / it["file"]).resolve()
        if not clip.is_file() or root.resolve() not in clip.parents:
            problems.append(f"{where}: нет файла {it['file']}")
            continue
        try:
            d = media.describe(clip, with_vfr=False)
        except media.MediaError as e:
            problems.append(f"{where}: {e.title}")
            continue
        if not (MIN_S - 0.05 <= d["duration"] <= MAX_S + 0.05):
            problems.append(f"{where}: длительность {d['duration']:.1f} с, нужно {MIN_S}–{MAX_S} с")
            continue
        good.append({**it, "path": str(clip), "duration": d["duration"], "has_audio": d["has_audio"],
                     "width": d["width"], "height": d["height"],
                     "tags": [str(t) for t in it.get("tags", []) if str(t).strip()]})
    if problems:
        raise ImportError_("\n".join(problems))
    vecs = embed([meme_text(m) for m in good]) if good else []
    with tx() as c:
        for m, v in zip(good, vecs):
            c.execute(
                "INSERT INTO memes (id, file, title, description, emotion, when_to_use, tags, source, "
                "duration_s, has_audio, width, height, embedding, embed_model, active, imported_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,now()) "
                "ON CONFLICT (id) DO UPDATE SET file=EXCLUDED.file, title=EXCLUDED.title, "
                "description=EXCLUDED.description, emotion=EXCLUDED.emotion, "
                "when_to_use=EXCLUDED.when_to_use, tags=EXCLUDED.tags, source=EXCLUDED.source, "
                "duration_s=EXCLUDED.duration_s, has_audio=EXCLUDED.has_audio, width=EXCLUDED.width, "
                "height=EXCLUDED.height, embedding=EXCLUDED.embedding, embed_model=EXCLUDED.embed_model, "
                "active=true, imported_at=now()",
                (m["id"], m["path"], m["title"], m["description"], m["emotion"], m["when_to_use"],
                 m["tags"], str(m.get("source", "")), round(m["duration"], 3), m["has_audio"],
                 m["width"], m["height"], v, get_settings().embed_model))
        gone = c.execute("UPDATE memes SET active = false WHERE active AND NOT (id = ANY(%s)) "
                         "RETURNING id", ([m["id"] for m in good],)).fetchall()
    return {"imported": len(good), "deactivated": [r["id"] for r in gone]}


def library() -> list[dict]:
    with tx() as c:
        return c.execute("SELECT * FROM memes WHERE active AND embed_model = %s ORDER BY id",
                         (get_settings().embed_model,)).fetchall()


# --- places and candidates -------------------------------------------------------------------

def places(phrases: list[dict], pieces: list, words: list) -> list[dict]:
    """After a kept, finished phrase with a pause after it in the source."""
    kept = [p for p in phrases if p["keep"]]
    out = []
    for i, p in enumerate(kept):
        nxt = kept[i + 1] if i + 1 < len(kept) else None
        pause = (nxt["start"] - p["end"]) if nxt else 99.0
        if pause < MIN_PAUSE or len(p["text"].split()) < 3:
            continue
        at = p["end"] + 0.15  # same tail as the cuts: never inside the last word
        if not any(a <= at <= b for a, b in pieces):
            at = next((b for a, b in pieces if a <= p["end"] <= b), None)
            if at is None:
                continue
        prev_text = kept[i - 1]["text"] if i else ""
        out.append({"slot": len(out) + 1, "phrase_id": p["id"], "at": round(at, 3),
                    "phrase": p["text"], "context": prev_text})
    return out


SCHEMA = {
    "type": "OBJECT",
    "properties": {"choices": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "slot": {"type": "INTEGER"}, "meme": {"type": "STRING"}, "confidence": {"type": "NUMBER"},
        "reason": {"type": "STRING"}},
        "required": ["slot", "meme", "confidence", "reason"]}}},
    "required": ["choices"],
}


def judge_prompt(slots: list[dict]) -> str:
    blocks = []
    for s_ in slots:
        cands = "\n".join(
            f"   - {c['id']}: «{c['title']}» — когда: {c['when_to_use']}; эмоция: {c['emotion']}; "
            f"{c['description']}" for c in s_["candidates"])
        blocks.append(f"Место {s_['slot']}. Перед этим: «{s_['context']}». Фраза: «{s_['phrase']}».\n"
                      f"   Кандидаты:\n{cands}")
    return (
        "Ты — монтажёр динамичных роликов блогера. После фраз можно вставить короткий видеомем — "
        "реакцию на сказанное: шутку, иронию, неловкость, удивление, восторг, досаду, преувеличение. "
        "Мем подходит, если он передаёт эмоцию или реакцию зрителя на фразу; буквально совпадать "
        "по словам не нужно. Не подходит — если противоречит смыслу или настроению (например, "
        "радостный мем после грустного) или выглядит случайным.\n"
        "Для каждого места выбери лучшего кандидата и оцени уверенность confidence от 0 до 1: "
        "0,8–1 — явно в тему и смешно; 0,5–0,7 — уместная реакция на эмоцию фразы; 0,3–0,4 — "
        "натяжка; ниже — не к месту. Если не подходит ни один — meme «none», confidence 0.\n\n"
        + "\n\n".join(blocks)
        + "\n\nОтветь по схеме: для каждого места — slot, meme (id или none), confidence и reason — "
          "короткая причина по-русски (до 10 слов).")


def pick(phrases: list[dict], pieces: list, words: list, *, use_llm: bool = True) -> dict:
    s = get_settings()
    lib = library()
    if not lib:
        return {"mode": "empty_library", "inserts": [], "summary": "библиотека мемов пуста"}
    if len(lib) <= s.meme_whole_library_max:  # small library: the judge sees everything
        return pick_whole(phrases, pieces, lib, use_llm)
    slots = places(phrases, pieces, words)
    if not slots:
        return {"mode": "no_places", "inserts": [], "summary": "не нашли подходящих"}
    qv = embed([f"{x['context']} {x['phrase']}".strip() for x in slots], query=True)
    by_id = {m["id"]: m for m in lib}
    for x, v in zip(slots, qv):
        scored = sorted(((cosine(v, m["embedding"]), m) for m in lib), key=lambda t: -t[0])
        x["candidates"] = [{"id": m["id"], "title": m["title"], "when_to_use": m["when_to_use"],
                            "emotion": m["emotion"], "description": m["description"],
                            "score": round(sc, 3)}
                           for sc, m in scored[:TOP_K] if sc >= s.meme_min_similarity]
    slots = [x for x in slots if x["candidates"]]
    if not slots:
        return {"mode": "below_threshold", "inserts": [], "summary": "не нашли подходящих"}
    if not use_llm or not s.gemini_api_key:
        return {"mode": "rules", "inserts": [], "slots": slots,
                "summary": "не нашли подходящих (без проверки ИИ мемы не ставим)"}
    try:
        answer, usage = llm.judge(judge_prompt(slots), SCHEMA, purpose="memes")
    except llm.LLMError as e:
        return {"mode": "fallback", "inserts": [], "llm_error": str(e), "slots": slots,
                "summary": "не нашли подходящих (ИИ-проверка недоступна)"}
    chosen = []
    by_slot = {x["slot"]: x for x in slots}
    for ch in answer.get("choices", []):
        x = by_slot.get(ch.get("slot"))
        mid = (ch.get("meme") or "").strip()
        conf = float(ch.get("confidence") or 0)
        if x:  # every answer is kept in the plan: why a place got no meme
            x["judge"] = {"meme": mid, "confidence": round(conf, 2), "reason": (ch.get("reason") or "").strip()}
        if not x or mid.lower() in ("", "none", "ничего") or mid not in {c["id"] for c in x["candidates"]}:
            continue
        if conf < s.meme_min_confidence:  # the threshold is ours, not the model's (owner, TASK-05)
            continue
        m = by_id[mid]
        chosen.append({"slot": x["slot"], "at": x["at"], "phrase": x["phrase"], "meme": mid,
                       "title": m["title"], "file": m["file"], "duration": float(m["duration_s"]),
                       "has_audio": m["has_audio"], "width": m["width"], "height": m["height"],
                       "score": next(c["score"] for c in x["candidates"] if c["id"] == mid),
                       "confidence": round(conf, 2), "reason": (ch.get("reason") or "").strip()})
    n = len(chosen)
    word = "мем" if n % 10 == 1 and n % 100 != 11 else ("мема" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "мемов")
    return {"mode": "llm", "llm": usage, "slots": slots, "inserts": chosen,
            "summary": f"{n} {word} после шуток" if n else "не нашли подходящих"}



# --- whole video: the judge sees all kept phrases and the whole library (TASK-05) ---------------

WHOLE_SCHEMA = {
    "type": "OBJECT",
    "properties": {"proposals": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "phrase": {"type": "INTEGER"}, "meme": {"type": "STRING"}, "confidence": {"type": "NUMBER"},
        "reason": {"type": "STRING"}},
        "required": ["phrase", "meme", "confidence", "reason"]}}},
    "required": ["proposals"],
}


def whole_places(phrases: list[dict], pieces: list) -> list[dict]:
    """Every kept phrase end where a meme can go without cutting a word: our time, not the model's."""
    from .edit import map_time
    kept = [p for p in phrases if p["keep"] and p["text"].strip()]
    out = []
    for i, p in enumerate(kept):
        nxt = kept[i + 1] if i + 1 < len(kept) else None
        gap = (nxt["start"] - p["end"]) if nxt else 99.0
        at = p["end"] + min(0.15, gap / 2)
        if not any(a <= at <= b for a, b in pieces):  # a cut right after the phrase: the joint
            at = next((b for a, b in pieces if a <= p["end"] <= b), None)
            if at is None:
                continue
        elif gap < 0.08:  # speech runs on: a meme would cut into the next word
            continue
        rt = map_time(at, pieces) or 0.0
        out.append({"n": len(out) + 1, "phrase_id": p["id"], "at": round(at, 3), "result_t": round(rt, 1),
                    "pause": round(min(gap, 9.9), 1), "phrase": p["text"]})
    return out


def whole_prompt(places_: list[dict], lib: list[dict]) -> str:
    def tc(t):
        return f"{int(t // 60)}:{t % 60:04.1f}"
    text = "\n".join(f"[{x['n']}] {tc(x['result_t'])} {x['phrase']}"
                     + (f"  (пауза {x['pause']} с)" if x["pause"] >= 0.3 else "") for x in places_)
    memes_ = "\n".join(f"- {m['id']}: «{m['title']}» — когда: {m['when_to_use']}; эмоция: {m['emotion']}; "
                       f"{m['description']}" for m in lib)
    return (
        "Ты — монтажёр динамичных роликов блогера. Ниже весь текст смонтированного ролика по "
        "фразам (номер, время, дословная расшифровка — без знаков препинания, возможны ошибки "
        "распознавания) и библиотека видеомемов. Мем вставляется сразу после фразы как короткая "
        "перебивка — реакция на сказанное: шутку, иронию, неловкость, удивление, восторг, досаду, "
        "преувеличение. Мем подходит, если передаёт эмоцию или реакцию зрителя на эту фразу в "
        "контексте ролика; буквально совпадать по словам не нужно. Не подходит — если противоречит "
        "смыслу или настроению, обрывает мысль на середине или выглядит случайным.\n"
        "Предложи все места, где мем мог бы подойти, даже сомнительные: номер фразы, id мема, "
        "вероятность confidence от 0 до 1, что мем там уместен (0,8–1 — явно в тему и смешно; "
        "0,5–0,7 — уместная реакция; 0,3–0,4 — возможно, но натяжка; ниже 0,3 не предлагай), и "
        "короткую причину по-русски (до 10 слов). Оценивай честно: решение, вставлять ли, примут "
        "по вероятности потом. Одно место — один мем. Если подходящих мест нет — пустой список.\n\n"
        f"Текст ролика:\n{text}\n\nБиблиотека мемов:\n{memes_}")


def pick_whole(phrases: list[dict], pieces: list, lib: list[dict], use_llm: bool) -> dict:
    s = get_settings()
    pl = whole_places(phrases, pieces)
    if not pl:
        return {"mode": "no_places", "inserts": [], "summary": "не нашли подходящих"}
    if not use_llm or not s.gemini_api_key:
        return {"mode": "rules", "inserts": [], "summary": "не нашли подходящих (без проверки ИИ мемы не ставим)"}
    try:
        answer, usage = llm.judge(whole_prompt(pl, lib), WHOLE_SCHEMA, purpose="memes")
    except llm.LLMError as e:
        return {"mode": "fallback", "inserts": [], "llm_error": str(e),
                "summary": "не нашли подходящих (ИИ-проверка недоступна)"}
    by_n, by_id = {x["n"]: x for x in pl}, {m["id"]: m for m in lib}
    proposals = []
    for pr in answer.get("proposals", []):
        x, m = by_n.get(pr.get("phrase")), by_id.get((pr.get("meme") or "").strip())
        if not x or not m:
            continue  # a phrase or meme that does not exist: dropped one by one
        proposals.append({"n": x["n"], "at": x["at"], "result_t": x["result_t"], "phrase": x["phrase"],
                          "meme": m["id"], "title": m["title"], "confidence": round(float(pr.get("confidence") or 0), 2),
                          "reason": (pr.get("reason") or "").strip()})
    # our threshold; one meme per place and each meme once — the more confident wins
    chosen, used_n, used_m = [], set(), set()
    for pr in sorted(proposals, key=lambda p: -p["confidence"]):
        ok = pr["confidence"] >= s.meme_min_confidence and pr["n"] not in used_n and pr["meme"] not in used_m
        pr["taken"] = ok
        if not ok:
            continue
        used_n.add(pr["n"]); used_m.add(pr["meme"])
        m = by_id[pr["meme"]]
        chosen.append({"slot": pr["n"], "at": pr["at"], "phrase": pr["phrase"], "meme": m["id"],
                       "title": m["title"], "file": m["file"], "duration": float(m["duration_s"]),
                       "has_audio": m["has_audio"], "width": m["width"], "height": m["height"],
                       "confidence": pr["confidence"], "reason": pr["reason"]})
    chosen.sort(key=lambda c: c["at"])
    proposals.sort(key=lambda p: p["at"])
    n = len(chosen)
    word = "мем" if n % 10 == 1 and n % 100 != 11 else ("мема" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "мемов")
    return {"mode": "llm_whole", "llm": usage, "places": len(pl), "proposals": proposals, "inserts": chosen,
            "summary": f"{n} {word} после шуток" if n else "не нашли подходящих"}

def split_for_inserts(pieces: list, inserts: list) -> tuple[list, list]:
    """Split pieces at the insert times; return (pieces, [{after: index, ...}])."""
    pieces = [list(p) for p in pieces]
    out = []
    for ins in sorted(inserts, key=lambda x: x["at"]):
        t = ins["at"]
        for i, (a, b) in enumerate(pieces):
            if a < t < b - 1e-3:
                pieces[i:i + 1] = [[a, t], [t, b]]
                break
        idx = next((i for i, (a, b) in enumerate(pieces) if math.isclose(b, t, abs_tol=2e-3)), None)
        if idx is not None:
            out.append({**ins, "after": idx})
    # indexes shift when later splits happen before them: recompute by time
    for ins in out:
        ins["after"] = next(i for i, (a, b) in enumerate(pieces) if math.isclose(b, ins["at"], abs_tol=2e-3))
    return pieces, out
