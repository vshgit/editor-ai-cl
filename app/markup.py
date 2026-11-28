"""Edit markup through the LLM (TASK-04): the model reads the whole verbatim transcript word by
word and decides by meaning and context which takes stay; times always come from ASR.

Markup (stored in the `dupes` stage result, ARCHITECTURE "Монтажная разметка"):
  tokens  numbered words (verbatim + fillers only the clean model heard): [text, start, end]
  units   consecutive runs of tokens, kept or removed, in source order: id, from, to (token
          numbers, 1-based, inclusive), start, end, text, keep, reason, group, kind
  groups  takes of one thought: id, thought, takes [{n, from, to, start, end, text, active}],
          chosen (take numbers that gave kept words), assembled (kept words from 2+ takes), reason
  fixes   recognition errors in names fixed in the subtitles: from, to, start, end, wrong, right
"""

from __future__ import annotations

import re

FILLER_RX = re.compile(r"^(э+|э-э+|эм+|мм+|м-м|хм+|кхм+|а-а+|ээм|эмм)$")
# "fixes" are for names only: an ordinal or a number word is never a name ("третий" -> "Третье")
NUMBER_RX = re.compile(
    r"^((перв|втор|трет|четв[её]рт|пят|шест|седьм|восьм|девят|десят)"
    r"(ый|ой|ий|ая|ое|ье|ья|ьи|ого|ему|ьего|ому|ым|ом|ую|ые|ых|ыми|ей)?"
    r"|один|одна|одно|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|сто|тысяч[аиу]?)$")

RANGE = {"type": "OBJECT", "properties": {"from": {"type": "INTEGER"}, "to": {"type": "INTEGER"}},
         "required": ["from", "to"], "propertyOrdering": ["from", "to"]}

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "groups": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "id": {"type": "INTEGER"},
            "thought": {"type": "STRING"},
            "takes": {"type": "ARRAY", "items": RANGE},
            "reason": {"type": "STRING"}},
            "required": ["id", "thought", "takes", "reason"],
            "propertyOrdering": ["id", "thought", "takes", "reason"]}},
        "keep": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "from": {"type": "INTEGER"}, "to": {"type": "INTEGER"}, "group": {"type": "INTEGER"}},
            "required": ["from", "to", "group"], "propertyOrdering": ["from", "to", "group"]}},
        "removed": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "from": {"type": "INTEGER"}, "to": {"type": "INTEGER"}, "why": {"type": "STRING"}},
            "required": ["from", "to", "why"], "propertyOrdering": ["from", "to", "why"]}},
        "fixes": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "from": {"type": "INTEGER"}, "to": {"type": "INTEGER"}, "text": {"type": "STRING"}},
            "required": ["from", "to", "text"], "propertyOrdering": ["from", "to", "text"]}},
    },
    "required": ["groups", "keep", "removed", "fixes"],
    "propertyOrdering": ["groups", "keep", "removed", "fixes"],
}


def one_script(word: str) -> bool:
    """A real name is written in one alphabet: "Малкоcollectму" is a broken answer."""
    letters = [c for c in word if c.isalpha()]
    cyr = sum(1 for c in letters if "а" <= c.lower() <= "я" or c.lower() == "ё")
    return cyr in (0, len(letters))


WORD_NUMS = re.compile(r"\s*\(?\b(?:слов[аоу]?\s+|№\s*)?\d+\s*[–—-]\s*\d+\b\)?"
                       r"|\s*\b(?:перед|после|слово|слова)\s+\d+\b")


def clean_reason(text: str) -> str:
    """Reasons are shown on «Готово»: drop the model's word numbers ("попытка 195–204")."""
    t = WORD_NUMS.sub("", text or "")
    t = re.sub(r"\s+([,.;:!?])", r"\1", re.sub(r"\s{2,}", " ", t)).strip()
    return t


def _norm(t: str) -> str:
    t = t.lower().replace("ё", "е")
    return re.sub(r"[^\w\s-]", "", t).strip("- ")


def is_filler(text: str) -> bool:
    return bool(FILLER_RX.match(_norm(text)))


def tokens_from(words: list, clean: list | None) -> list:
    """Verbatim words plus fillers that only the clean model heard ("Э-э," between two words of
    the verbatim transcript): the model can then cut them, and cuts stay in silence."""
    out = [[w[0], w[1], w[2]] for w in words]
    for text, a, b in clean or []:
        if not is_filler(text):
            continue
        mid = (a + b) / 2
        if any(w[1] - 0.02 <= mid <= w[2] + 0.02 or (a < w[2] and w[1] < b) for w in words):
            continue
        out.append([_norm(text) or text.lower(), a, b])
    out.sort(key=lambda w: (w[1], w[2]))
    return out


# --- prompt --------------------------------------------------------------------------------

GUIDE = """Ты — опытный монтажёр роликов блогера. Ниже — дословная расшифровка сырого ролика: \
каждое слово с номером, строки разбиты по паузам, в начале строки — время и пауза перед ней. \
Распознавание дословное: оговорки, обрывки слов, паразиты и повторы сохранены; в именах и \
названиях бывают ошибки распознавания.

Блогер снимает себя сам: повторяет мысль несколько раз (дубли), начинает и обрывает, \
комментирует вслух, отмечает удачные и неудачные попытки. Твоя задача — решить, какие слова \
остаются в ролике, чтобы получился связный рассказ: каждая мысль ровно один раз, лучшей попыткой, \
без служебных реплик.

Решай по смыслу и контексту, а не по отдельным словам. Ориентиры (это примеры, а не правила):

1. Дубли. Попытки одной мысли — это и дословные повторы, и перефразированные, и неполные \
(оборванные, короче остальных), и повтор, начатый заново прямо посреди строки без паузы \
(«он предложил ма он предложил Петрову спеть»: «он предложил ма» — обрывок, остаётся вторая \
попытка). Все попытки одной мысли — одна группа. Остаётся одна попытка: обычно последняя \
полная и чистая; но если более ранняя лучше (полнее, без запинок) или блогер её отметил — она.
2. Отметки удачного дубля. «Было», «есть», «во, отлично», «было, идём дальше» сразу после \
попытки обычно значат «вот эта попытка удалась». Отметка относится к попытке прямо перед ней: \
оставить именно её, даже если раньше или позже есть другие попытки той же мысли (вариант, \
отмеченный блогером, важнее последнего); сама отметка вырезается. Но «было» бывает и обычным \
словом рассказа («в детстве у меня было три собаки», «если было интересно») — тогда это содержание.
3. Отметки неудачной попытки. «Ещё раз», «так, заново», «стоп», «не то», вздох, ругань после \
запинки — обычно значат, что попытка перед ними не удалась; отметка вырезается. Тоже по \
контексту: «я ещё раз убедился» — обычные слова.
4. Голосовые команды. «Берём первый», «оставь второй вариант» — выбрать названную попытку, \
команду вырезать.
5. Оценки и реакции («жуткая история», «вот это поворот», «неприятная штука») — это \
содержание, их оставляют. Если реакция сказана дважды подряд разными словами — это дубли, \
остаётся одна, обычно первая, если она цельная.
6. Служебные реплики — к себе или к тому, кто за кадром («так, где я», «правильно?», «как это \
сказать», «ну да», «выключай», жалобы на дубли) — вырезаются.
7. Паразиты. Отдельные «э», «эээ», «кхм», «мм», «ну», «да»-разгон между фразами или в начале \
фразы обычно вырезаются. Внутри фразы паразит вырезай, только если вокруг него есть пауза.
Не выкусывай слова из середины фразы, если без них ломается предложение: оставленный кусок \
должен начинаться как предложение (с подлежащим: «он предложил…», а не «предложил…») и читаться \
связно; мелкая оговорка внутри фразы лучше, чем рваный кусок.
8. Сборка. Лучше брать попытку целиком. Если хорошей целой нет — можно собрать фразу из частей \
разных попыток: начало из одной, конец из другой (части идут в порядке времени — часть более \
ранней попытки, затем часть более поздней), стык — на границе слов, и получается одно связное \
грамматически верное предложение без повторов на стыке. Пример: «съёмки шли три года и \
обошлись в» (обрыв) … «обошлись студии в двадцать миллионов» → «съёмки шли три года и» + \
«обошлись студии в двадцать миллионов».
9. Структура рассказа. Номера пунктов и переходы («второе», «третий факт», «далее», «и \
напоследок») — содержание, а не паразиты: в ролике каждый пункт начинается со своего номера. \
Если номер сказан отдельно или только в одной попытке, а выбрана другая — оставь номер \
(одно слово или фразу) перед выбранной попыткой.
10. Концовка. Прощаний и призывов (лайк, подписка, финальная шутка) бывает несколько — это \
дубли: оставь одно прощание, связное и не обрубленное на середине мысли. Если в разных попытках \
есть разные удачные части (в одной — призыв, в другой — шутка или отсылка к рассказу), собери \
одно прощание из лучших частей, вырезав служебные вставки и оговорки. Отсылка к рассказу \
(цифра, факт, шутка из ролика) — самая ценная часть прощания, её сохраняй. Попытка с \
нелогичным условием («подпишись, если не поставил лайк») — неудачная; короткий обрывок вместо \
полного прощания — ошибка.
11. Всё содержательное, сказанное один раз, остаётся. Не переставляй слова и строки, не \
придумывай новых слов. Паузы не твоя забота — их укоротят отдельно.
12. Проверка перед ответом: прочитай подряд только оставленное. Ни одна мысль не звучит дважды — \
даже другими словами, в разных строках или как отдельная реплика после попытки, где она уже \
сказана («…это самый длинный фильм режиссёра» и следом «прикиньте, это самый длинный его \
фильм» — одна мысль, остаётся один вариант). Каждое оставленное предложение законченное.

Подсказки правил в конце строк («подсказка: …») находят похожие строки и обрывки, но часто \
ошибаются и не видят перефразированных дублей — решай сам.

Ответ по схеме:
- groups — группы дублей (только мысли, у которых 2+ попытки): id (1, 2, …), thought — о чём \
мысль (3–6 слов), takes — попытки по порядку как диапазоны номеров слов from–to, reason — \
какая попытка выбрана и почему (до 15 слов; если собрано — из каких попыток).
- keep — что остаётся в ролике: диапазоны номеров слов по возрастанию, без пересечений; \
соседние оставленные слова — одним диапазоном, даже через несколько строк; group — id группы \
дублей, к которой относится диапазон, или 0.
- removed — всё вырезанное, что не является невыбранной попыткой группы (паразиты, отметки, \
служебные реплики): диапазон и why — причина до 6 слов; для отметки удачной попытки why — \
ровно «отметка удачного дубля».
- fixes — явные ошибки распознавания в именах и названиях (люди, фильмы, песни, места, бренды), \
если по контексту ясно, как правильно: диапазон слов и text — правильное написание этих слов \
(с заглавными, как пишут в субтитрах). Только имена собственные и названия; обычные слова \
(числительные, окончания, грамматика) не трогай; не уверен — не исправляй. Пусто, если \
исправлять нечего.
"""


def prompt(tokens: list, lines: list[dict]) -> str:
    """lines: phrases of the rules (consecutive token ranges) with their hints."""
    out = []
    prev_end = 0.0
    for ln in lines:
        a, b = ln["from"], ln["to"]
        pause = tokens[a - 1][1] - prev_end
        words = []
        for k in range(a, b + 1):
            if k > a and tokens[k - 1][1] - tokens[k - 2][2] >= 0.3:
                words.append(f"(пауза {tokens[k - 1][1] - tokens[k - 2][2]:.1f})")
            words.append(f"{k}:{tokens[k - 1][0]}")
        hint = f"  ← подсказка: {ln['hint']}" if ln.get("hint") else ""
        out.append(f"[{tokens[a - 1][1]:.1f} с, пауза {pause:.1f}] " + " ".join(words) + hint)
        prev_end = tokens[b - 1][2]
    return GUIDE + "\nРасшифровка:\n" + "\n".join(out) + "\n"


# --- answer -> markup -----------------------------------------------------------------------

class BadAnswer(ValueError):
    pass


def _ranges(items, n: int, what: str) -> list[tuple[int, int, dict]]:
    out = []
    for it in items or []:
        try:
            a, b = int(it["from"]), int(it["to"])
        except (KeyError, TypeError, ValueError):
            raise BadAnswer(f"{what}: range without numbers") from None
        if not (1 <= a <= b <= n):
            raise BadAnswer(f"{what}: range {a}-{b} outside 1-{n}")
        out.append((a, b, it))
    return out


def validate(answer: dict, n: int) -> dict:
    """Check the answer: ranges inside the transcript, keep in order and without overlaps.
    Groups, reasons and fixes that do not fit are dropped; a bad `keep` rejects the answer."""
    if not isinstance(answer, dict):
        raise BadAnswer("not an object")
    keep = _ranges(answer.get("keep"), n, "keep")
    if not keep:
        raise BadAnswer("nothing kept")
    for (a1, b1, _), (a2, b2, _) in zip(keep, keep[1:]):
        if a2 <= b1:
            raise BadAnswer(f"keep: {a2}-{b2} overlaps or goes before {a1}-{b1}")
    groups = []
    for g in answer.get("groups") or []:
        try:
            takes = _ranges(g.get("takes"), n, "takes")
        except BadAnswer:
            continue
        takes.sort()
        if len(takes) < 2 or any(t2[0] <= t1[1] for t1, t2 in zip(takes, takes[1:])):
            continue
        groups.append({"id": int(g.get("id") or len(groups) + 1),
                       "thought": clean_reason(str(g.get("thought") or ""))[:80],
                       "takes": [(a, b) for a, b, _ in takes],
                       "reason": clean_reason(str(g.get("reason") or ""))[:160]})
    removed = []
    for it in answer.get("removed") or []:
        try:
            a, b = int(it["from"]), int(it["to"])
        except (KeyError, TypeError, ValueError):
            continue
        if 1 <= a <= b <= n:
            removed.append((a, b, clean_reason(str(it.get("why") or ""))[:60]))
    fixes = []
    for it in answer.get("fixes") or []:
        try:
            a, b = int(it["from"]), int(it["to"])
        except (KeyError, TypeError, ValueError):
            continue
        text = re.sub(r"\s+", " ", str(it.get("text") or "")).strip()
        if 1 <= a <= b <= n and b - a < 6 and 0 < len(text) <= 60 and not all(
                NUMBER_RX.match(_norm(w)) for w in text.split()) and all(
                one_script(w) for w in text.split()):
            fixes.append((a, b, text))
    gids = {g["id"] for g in groups}
    return {"keep": [(a, b, int(it.get("group") or 0) if int(it.get("group") or 0) in gids else 0)
                     for a, b, it in keep],
            "groups": groups, "removed": removed, "fixes": fixes}


def prefer_last_equal(keep: list, groups: list, removed: list, tokens: list) -> list:
    """Borderline by rule: when the model keeps one whole take and a later take of the same group
    says the same words (near-identical text), keep the last one ("последний полный дубль") —
    unless the kept take is marked as the good one («было» right after it)."""
    from rapidfuzz import fuzz
    marked = {a for a, b, why in removed if "удачн" in why.lower()}
    out = list(keep)
    for g in groups:
        takes = g["takes"]
        # kept ranges of 3+ words are the chosen takes; a lone item number ("четвёртое") is not
        inside = [i for i, r in enumerate(out) if r[1] - r[0] >= 2
                  and any(t[0] <= r[0] and r[1] <= t[1] for t in takes)]
        if len(inside) != 1:
            continue                       # assembled from several takes: the model's choice stands
        i = inside[0]
        a, b, gid = out[i]
        own = next(t for t in takes if t[0] <= a and b <= t[1])
        rest = [k for k in range(own[0], own[1] + 1) if not a <= k <= b]
        if len(rest) > 2:
            continue                       # only a part of the take was kept: a deliberate choice
        if any(m in range(b + 1, b + 4) for m in marked):
            continue
        text = _norm(_text(tokens, a, b))

        def same(t):
            o = _norm(_text(tokens, *t))
            if not 0.9 * len(text) <= len(o) <= 1.25 * len(text):
                return False   # a longer take may carry one more thought
            if fuzz.ratio(text, o) >= 92:
                return True
            # the same words in another order, said cleanly (no filler, no stutter like
            # "стенли стэнли"), and nothing of the kept take lost (e.g. "пятый факт")
            ws = [_norm(tokens[k - 1][0]) for k in range(t[0], t[1] + 1)]
            clean = not any(is_filler(w) for w in ws) and all(
                fuzz.ratio(x, y) < 80 for x, y in zip(ws, ws[1:]))
            mine = {w[:4] for w in text.split() if len(w) >= 4}
            covered = mine <= {w[:4] for w in ws if len(w) >= 4}
            return clean and covered and fuzz.token_set_ratio(text, o) >= 85 and len(ws) >= 5
        later = [t for t in takes if t[0] > own[1] and same(t)]
        if not later:
            continue
        na, nb = later[-1]
        nxt = out[i + 1][0] if i + 1 < len(out) else len(tokens) + 1
        if nb < nxt and not any(r[0] <= nb and na <= r[1] for j, r in enumerate(out) if j != i):
            out[i] = (na, nb, gid)
    out.sort()
    return out


def tidy_keep(keep: list, tokens: list) -> list:
    """Borderline decisions by rule, not by chance of the model: a filler at the edge of a kept
    range never stays, a range of only fillers is dropped; a 1-2 word gap inside running speech
    (no pause to cut in) stays; a short kept line that repeats what was kept just before goes."""
    from rapidfuzz import fuzz
    out = []
    for a, b, g in keep:
        while a <= b and is_filler(tokens[a - 1][0]):
            a += 1
        while b >= a and is_filler(tokens[b - 1][0]):
            b -= 1
        if a <= b:
            out.append((a, b, g))
    merged = []
    for a, b, g in out:
        if merged:
            pa, pb, pg = merged[-1]
            gap = range(pb + 1, a)
            if 0 < len(gap) <= 2 and not any(is_filler(tokens[k - 1][0]) for k in gap) and all(
                    tokens[k][1] - tokens[k - 1][2] < 0.25 for k in range(pb, a)):
                merged[-1] = (pa, b, pg or g)
                continue
        merged.append((a, b, g))
    res = []
    for a, b, g in merged:
        dup = any(tokens[a - 1][1] - tokens[pb - 1][2] < 60 and repeats(tokens, (a, b), (pa, pb))
                  for pa, pb, _ in res[-3:])
        if not dup:
            res.append((a, b, g))
    return res


def _stems(tokens, a, b):
    return [_norm(tokens[k - 1][0])[:5] for k in range(a, b + 1) if not is_filler(tokens[k - 1][0])]


def repeats(tokens, short: tuple, earlier: tuple) -> bool:
    """A short kept line (up to 8 words) that says again what a longer kept line just said:
    most of its word stems, in the same order ("…это самый быстрый фильм Кубрика" and then
    "прикиньте, это самый быстрый проект Стэнли Кубрика")."""
    s, e = _stems(tokens, *short), _stems(tokens, *earlier)
    if not s or len(s) > 8 or len(e) <= len(s):
        return False
    # longest common subsequence of stems
    dp = [[0] * (len(e) + 1) for _ in range(len(s) + 1)]
    for i in range(len(s)):
        for j in range(len(e)):
            dp[i + 1][j + 1] = dp[i][j] + 1 if s[i] == e[j] else max(dp[i][j + 1], dp[i + 1][j])
    common = dp[-1][-1]
    content = len({x for x in s if len(x) >= 4} & {x for x in e if len(x) >= 4})
    return common >= 0.55 * len(s) and content >= 3


def _text(tokens, a, b):
    return " ".join(tokens[k - 1][0] for k in range(a, b + 1))


def build(tokens: list, keep: list, groups: list, removed: list, fixes: list,
          prefer_why: bool = False, split_gap: float = 0.6) -> dict:
    """Markup from kept ranges: units (all tokens, in order), groups with active / hidden takes."""
    n = len(tokens)
    kept_by = [0] * (n + 1)          # token -> index of its keep range (1-based), 0 = removed
    for i, (a, b, _) in enumerate(keep, 1):
        for k in range(a, b + 1):
            kept_by[k] = i
    take_of = {}                     # token -> (group id, take number)
    for g in groups:
        for t, (a, b) in enumerate(g["takes"], 1):
            for k in range(a, b + 1):
                take_of.setdefault(k, (g["id"], t))
    why_of = {}
    for a, b, why in removed:
        for k in range(a, b + 1):
            why_of.setdefault(k, why)
    gby = {g["id"]: g for g in groups}

    def removal_reason(k):
        if prefer_why and why_of.get(k):   # rules: their own reason per phrase
            return why_of[k], take_of.get(k, (None,))[0], "take" if k in take_of else "other"
        if k in take_of:
            gid, t = take_of[k]
            g = gby[gid]
            return f"дубль {t} из {len(g['takes'])}: {g['thought']}".strip(": "), gid, "take"
        if is_filler(tokens[k - 1][0]):
            return why_of.get(k) or "паразит", None, "filler"
        return why_of.get(k) or "лишнее по решению ИИ", None, "other"

    units = []
    k = 1
    while k <= n:
        if kept_by[k]:
            r = kept_by[k]
            a = k
            # a long pause inside a kept range ends the unit: the cutter shortens it
            while k + 1 <= n and kept_by[k + 1] == r and tokens[k][1] - tokens[k - 1][2] <= split_gap:
                k += 1
            gid = keep[r - 1][2] or (take_of.get(a, (None,))[0])
            units.append({"from": a, "to": k, "keep": True, "reason": "", "group": gid or None,
                          "kind": "keep"})
        else:
            reason, gid, kind = removal_reason(k)
            a = k
            while k + 1 <= n and not kept_by[k + 1] and removal_reason(k + 1) == (reason, gid, kind):
                k += 1
            units.append({"from": a, "to": k, "keep": False, "reason": reason, "group": gid,
                          "kind": kind})
        k += 1
    for i, u in enumerate(units, 1):
        u.update(id=i, start=tokens[u["from"] - 1][1], end=tokens[u["to"] - 1][2],
                 text=_text(tokens, u["from"], u["to"]),
                 words=[tokens[j - 1] for j in range(u["from"], u["to"] + 1)])
    out_groups = []
    for g in groups:
        takes, chosen = [], []
        for t, (a, b) in enumerate(g["takes"], 1):
            active = any(kept_by[j] for j in range(a, b + 1))
            if active:
                chosen.append(t)
            takes.append({"n": t, "from": a, "to": b, "start": tokens[a - 1][1],
                          "end": tokens[b - 1][2], "text": _text(tokens, a, b), "active": active})
        out_groups.append({"id": g["id"], "thought": g["thought"], "reason": g["reason"],
                           "takes": takes, "chosen": chosen, "assembled": len(chosen) > 1})
    # the same misrecognition elsewhere gets the same fix (the model may name one occurrence)
    spans = {}
    for a, b, text in fixes:
        wrong = [_norm(tokens[k - 1][0]) for k in range(a, b + 1)]
        if _norm(" ".join(wrong)) == _norm(text):
            continue
        m = len(wrong)
        for s_ in range(1, n - m + 2):
            if [_norm(tokens[k - 1][0]) for k in range(s_, s_ + m)] == wrong:
                spans.setdefault((s_, s_ + m - 1), text)
    out_fixes = [{"from": a, "to": b, "start": tokens[a - 1][1], "end": tokens[b - 1][2],
                  "wrong": _text(tokens, a, b), "right": text}
                 for (a, b), text in sorted(spans.items())
                 if not any(a2 <= a and b <= b2 and (a2, b2) != (a, b) for a2, b2 in spans)]
    return {"units": units, "groups": out_groups, "fixes": out_fixes}


def from_rules(tokens: list, phrases: list[dict]) -> dict:
    """The same markup from the rules' phrases (fallback mode)."""
    keep, groups_t = [], {}
    for p in phrases:
        if p["keep"]:
            keep.append((p["from"], p["to"], 0))
        if p.get("group"):
            groups_t.setdefault(p["group"], []).append((p["from"], p["to"]))
    groups = [{"id": gid, "thought": "", "takes": sorted(t), "reason": "правила: последний полный дубль"}
              for gid, t in sorted(groups_t.items()) if len(t) > 1]
    # merge touching kept phrases into one range, like the LLM answer
    merged = []
    for a, b, g in keep:
        if merged and merged[-1][1] + 1 == a:
            merged[-1] = (merged[-1][0], b, 0)
        else:
            merged.append((a, b, g))
    removed = [(p["from"], p["to"], p["reason"]) for p in phrases if not p["keep"]]
    return build(tokens, merged, groups, removed, [], prefer_why=True)
