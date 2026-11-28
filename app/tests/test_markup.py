"""TASK-04: the LLM edit markup — validation, assembly from takes, fallback, subtitle fixes."""

import pytest

from app import edit, llm, markup, subs
from app.tests.test_edit import W


def words_of(*phrases):
    """[(text, start), ...] -> words, and the 1-based number of each phrase's first word."""
    out, firsts = [], []
    for text, start in phrases:
        firsts.append(len(out) + 1)
        out += W(text, start)
    return out, firsts


def fake(answer):
    def judge(prompt, schema, *, purpose, thinking=None, timeout=None):
        judge.prompt = prompt
        return answer, {"purpose": purpose, "prompt_tokens": 1, "output_tokens": 1}
    return judge


def kept_words(p):
    toks = p["tokens"]
    return " ".join(toks[k - 1][0] for u in p["phrases"] if u["keep"]
                    for k in range(u["from"], u["to"] + 1))


def test_prompt_numbers_every_word_and_passes_rule_hints(monkeypatch):
    words, _ = words_of(("топ пять фак", 0.5), ("топ пять фактов о новом кино и его съёмках", 2.5))
    j = fake({"groups": [], "keep": [{"from": 4, "to": 12, "group": 0}], "removed": [], "fixes": []})
    monkeypatch.setattr(llm, "judge", j)
    edit.plan(words, 6.0, True)
    assert "1:топ 2:пять 3:фак" in j.prompt and "9:кино" in j.prompt
    assert "подсказка:" in j.prompt   # rules hint, not a limit


def test_take_before_marker_and_assembly_from_two_takes(monkeypatch):
    # take 1 is cut off, take 2 has the ending: the answer assembles 1..4 + 9..12
    words, f = words_of(("съёмки шли три года и обошлись в", 0.5),
                        ("обошлись студии в двадцать миллионов", 4.0),
                        ("было", 7.0), ("дальше рассказ", 8.5))
    ans = {"groups": [{"id": 1, "thought": "бюджет", "takes": [{"from": 1, "to": 7}, {"from": 8, "to": 12}],
                       "reason": "собрано из 1 и 2"}],
           "keep": [{"from": 1, "to": 5, "group": 1}, {"from": 8, "to": 12, "group": 1},
                    {"from": 14, "to": 15, "group": 0}],
           "removed": [{"from": 13, "to": 13, "why": "отметка удачного дубля"}], "fixes": []}
    monkeypatch.setattr(llm, "judge", fake(ans))
    p = edit.plan(words, 11.0, True)
    assert p["mode"] == "llm"
    assert kept_words(p) == "съёмки шли три года и обошлись студии в двадцать миллионов дальше рассказ"
    g = p["groups"][0]
    assert g["assembled"] and g["chosen"] == [1, 2]
    marker = next(u for u in p["phrases"] if u["text"] == "было")
    assert not marker["keep"] and marker["reason"] == "отметка удачного дубля"
    # every kept word is inside a piece, no cut through a word
    edit.assert_safe(p["pieces"], [dict(u, words=p["tokens"][u["from"] - 1:u["to"]]) for u in p["phrases"]])


@pytest.mark.parametrize("keep", [
    [{"from": 5, "to": 12, "group": 0}, {"from": 1, "to": 3, "group": 0}],  # out of order
    [{"from": 1, "to": 5, "group": 0}, {"from": 4, "to": 12, "group": 0}],  # overlap
    [{"from": 1, "to": 99, "group": 0}],                                    # outside
    [],                                                                     # nothing kept
])
def test_bad_answer_falls_back_to_rules(monkeypatch, keep):
    words, _ = words_of(("топ пять фак", 0.5), ("топ пять фактов о новом кино и его съёмках", 2.5))
    monkeypatch.setattr(llm, "judge", fake({"groups": [], "keep": keep, "removed": [], "fixes": []}))
    p = edit.plan(words, 6.0, True)
    assert p["mode"] == "rules" and p["llm_error"].startswith("ответ не по схеме")
    assert kept_words(p) == "топ пять фактов о новом кино и его съёмках"


def test_llm_unavailable_falls_back(monkeypatch):
    def boom(*a, **k):
        raise llm.LLMError("network: TimeoutError")
    monkeypatch.setattr(llm, "judge", boom)
    words, _ = words_of(("топ пять фак", 0.5), ("топ пять фактов о новом кино и его съёмках", 2.5))
    p = edit.plan(words, 6.0, True)
    assert p["mode"] == "rules" and "Timeout" in p["llm_error"] and p["groups"]


def test_filler_heard_only_by_clean_model_becomes_a_word():
    v = W("её сожгли", 0.5) + W("второе", 2.5)
    clean = [["её", 0.5, 0.8], ["сожгли.", 0.85, 1.15], ["Э-э,", 1.8, 2.1], ["второе.", 2.5, 2.8]]
    toks = markup.tokens_from(v, clean)
    assert [t[0] for t in toks] == ["её", "сожгли", "э-э", "второе"]


def test_fillers_at_range_edges_are_trimmed():
    toks = [["э-э", 0, .2], ["второе", .5, .9], ["мм", 1.0, 1.1], ["кхм", 1.5, 1.6]]
    assert markup.tidy_keep([(1, 3, 0), (4, 4, 0)], toks) == [(2, 2, 0)]


def test_fixes_names_only_and_every_occurrence(monkeypatch):
    words, _ = words_of(("золотной апельсин кубрика снят быстро", 0.5), ("третий факт", 3.0),
                        ("снова золотной апельсин", 5.0))
    ans = {"groups": [], "keep": [{"from": 1, "to": 10, "group": 0}], "removed": [],
           "fixes": [{"from": 1, "to": 2, "text": "Заводной апельсин"},
                     {"from": 6, "to": 6, "text": "Третье"},
                     {"from": 3, "to": 3, "text": "Кубcollectрика"}]}
    monkeypatch.setattr(llm, "judge", fake(ans))
    p = edit.plan(words, 8.0, True)
    assert [(f["from"], f["to"], f["right"]) for f in p["fixes"]] == [
        (1, 2, "Заводной апельсин"), (9, 10, "Заводной апельсин")]


def test_subtitle_fix_keeps_times_and_cards_have_no_final_period():
    w = [["и", 1.0, 1.2], ["Золотой", 1.3, 1.7], ["Апельсин.", 1.8, 2.3],
         ["Топ-5", 2.6, 2.9], ["фактов.", 3.0, 3.4], ["Ну.", 4.0, 4.2], ["Да.", 4.3, 4.5]]
    w2, applied = subs.apply_fixes(w, [{"start": 1.3, "end": 2.3, "right": "Заводной апельсин"}])
    assert [x[1:] for x in w2] == [x[1:] for x in w]
    assert applied == [{"was": "Золотой Апельсин.", "now": "Заводной апельсин.", "start": 1.3, "end": 2.3}]
    texts = [e["text"] for e in subs.events(w2, [[0, 10]], [])]
    assert texts[:2] == ["И Заводной апельсин", "Топ-5 фактов"]   # first word of the video
    assert not any(t.endswith(".") and not t.endswith("...") for t in texts)
    # the text is right already (the model "fixed" a correct word): nothing to show
    _, applied = subs.apply_fixes(w, [{"start": 2.6, "end": 3.4, "right": "Топ-5 фактов"}])
    assert applied == []


def test_near_identical_takes_keep_the_last_unless_marked():
    toks = [[w, i, i + 0.5] for i, w in enumerate(
        "кубрик снял много дублей да кубрик снял много дублей было дальше".split())]
    groups = [{"id": 1, "takes": [(1, 4), (6, 9)]}]
    # the model kept the first of two identical takes: the rule takes the last one
    assert markup.prefer_last_equal([(1, 4, 1), (11, 11, 0)], groups, [], toks) == [(6, 9, 1), (11, 11, 0)]
    # ... but not when the kept take is marked as the good one right after it
    assert markup.prefer_last_equal([(1, 4, 1)], groups, [(5, 5, "отметка удачного дубля")], toks) == [(1, 4, 1)]
    # different words: the model's choice stands
    toks[7][0] = "очень"
    toks[8][0] = "упорно"
    assert markup.prefer_last_equal([(1, 4, 1)], groups, [], toks) == [(1, 4, 1)]


def test_short_repeat_of_kept_line_goes_and_unpaused_gap_stays():
    words = W("пятый факт съёмки шли полгода это самый быстрый фильм кубрика", 0.5) \
        + W("прикиньте это самый быстрый фильм кубрика", 6.0)
    toks = [list(w) for w in words]
    assert markup.tidy_keep([(1, 10, 0), (11, 16, 0)], toks) == [(1, 10, 0)]
    run = [["и", 0.0, 0.2], ["е", 0.22, 0.3], ["оказалась", 0.32, 0.8]]
    assert markup.tidy_keep([(1, 1, 0), (3, 3, 0)], run) == [(1, 3, 0)]


def test_reordered_take_does_not_replace_one_with_more_content():
    toks = [[w, i, i + 0.5] for i, w in enumerate(
        ("пятый факт съемки длились всего шесть месяцев это самый быстрый фильм "
         "а съемки длились всего шесть месяцев и это самый быстрый фильм").split())]
    groups = [{"id": 1, "takes": [(1, 11), (12, 22)]}]
    assert markup.prefer_last_equal([(1, 11, 1)], groups, [], toks) == [(1, 11, 1)]


def test_last_equal_take_with_number_in_first_take_and_filler_tail():
    toks = [[w, i, i + 0.5] for i, w in enumerate(
        "четвёртое кубрик снял много дублей кубрик снял много дублей да да кубрик снял много дублей".split())]
    groups = [{"id": 1, "takes": [(1, 5), (6, 11), (12, 15)]}]
    # the number from take 1 stays, the take kept without its "да да" tail is swapped for the last
    assert markup.prefer_last_equal([(1, 1, 0), (6, 9, 1)], groups, [], toks) == [(1, 1, 0), (12, 15, 1)]


def test_sentence_start_after_a_joint_ends_the_previous_card():
    w = [["и", 0.0, 0.2], ["подпишись,", 0.3, 0.7], ["Камон.", 1.0, 1.4], ["Не", 2.0, 2.1], ["жди", 2.2, 2.4]]
    texts = [e["text"] for e in subs.events(w, [[0, 0.8], [1.9, 2.6]], [])]
    assert texts == ["И подпишись", "Не жди"]


def test_word_starting_just_before_the_cut_stays_in_subtitles():  # qa Б1
    w = [["Ставь", 288.48, 288.78], ["лайк,", 288.80, 289.1], ["если", 289.16, 289.3]]
    assert subs.events(w, [[288.515, 290.0]], [])[0]["text"].startswith("Ставь")


def test_reasons_have_no_word_numbers():  # qa Б2
    assert markup.clean_reason("Выбрана последняя полная попытка 35–45.") == "Выбрана последняя полная попытка."
    assert markup.clean_reason("Отметка 'было' перед 300 относится к попытке (293-299)") == \
        "Отметка 'было' относится к попытке"


def test_whole_video_memes_our_threshold_times_and_no_repeats(monkeypatch):
    from app import llm, memes
    phrases = [
        {"id": 1, "keep": True, "start": 0.0, "end": 2.0, "text": "раз два три"},
        {"id": 2, "keep": True, "start": 2.05, "end": 4.0, "text": "сплошная речь дальше"},   # gap 0.05: no place
        {"id": 3, "keep": False, "start": 4.5, "end": 6.0, "text": "вырезано"},
        {"id": 4, "keep": True, "start": 6.5, "end": 8.0, "text": "после вырезки"},
        {"id": 5, "keep": True, "start": 9.0, "end": 10.0, "text": "конец"},
    ]
    pieces = [[0.0, 4.2], [6.4, 10.2]]
    pl = memes.whole_places(phrases, pieces)
    assert [x["phrase_id"] for x in pl] == [2, 4, 5]
    assert pl[0]["at"] == 4.15           # end of the last word + 0.15 s, before the joint at 4.2
    assert pl[2]["at"] == 10.15          # the last phrase
    lib = [{"id": i, "title": i, "when_to_use": "", "emotion": "", "description": "", "file": f"{i}.mp4",
            "duration_s": 2.0, "has_audio": True, "width": 1080, "height": 1920} for i in ("a", "b")]
    answer = {"proposals": [
        {"phrase": 1, "meme": "a", "confidence": 0.9, "reason": "x"},
        {"phrase": 2, "meme": "a", "confidence": 0.7, "reason": "same meme again"},
        {"phrase": 3, "meme": "b", "confidence": 0.4, "reason": "below the threshold"},
        {"phrase": 9, "meme": "b", "confidence": 0.9, "reason": "no such phrase"},
        {"phrase": 2, "meme": "zzz", "confidence": 0.9, "reason": "no such meme"}]}
    monkeypatch.setattr(llm, "judge", lambda *a, **k: (answer, {"ms": 1}))
    monkeypatch.setattr(memes, "get_settings", lambda: type("S", (), {
        "gemini_api_key": "k", "meme_min_confidence": 0.5})())
    r = memes.pick_whole(phrases, pieces, lib, True)
    assert [(i["slot"], i["meme"]) for i in r["inserts"]] == [(1, "a")]
    assert len(r["proposals"]) == 3 and sum(p["taken"] for p in r["proposals"]) == 1
