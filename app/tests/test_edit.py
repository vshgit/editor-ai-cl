"""Takes and pauses without the LLM: rules, voice commands, no speech, cuts never inside a word."""

from app import edit, llm


def W(text, start, step=0.3, gap=0.05):
    """Words of a phrase starting at `start`."""
    out, t = [], start
    for w in text.split():
        out.append([w, round(t, 3), round(t + step, 3)])
        t += step + gap
    return out


def plan_of(words, duration, energy=None):
    return edit.plan(words, duration, True, use_llm=False, energy=energy)


def kept_text(p):
    return [x["text"] for x in p["phrases"] if x["keep"]]


def test_last_complete_take_stays_and_false_start_goes():
    words = (W("топ пять фактов о новом фильме", 0.5)
             + W("топ пять фак", 4.0)
             + W("топ пять фактов о новом фильме другая мамочка", 6.0))
    p = plan_of(words, 12.0)
    assert kept_text(p) == ["топ пять фактов о новом фильме другая мамочка"]
    assert p["mode"] == "rules"
    edit.assert_safe(p["pieces"], [dict(x, words=[w for w in words if x["start"] <= w[1] <= x["end"]])
                                   for x in p["phrases"]])


def test_voice_commands():
    words = (W("первый вариант этой мысли", 0.5) + W("второй вариант этой мысли", 3.0)
             + W("берём первый", 6.0) + W("и дальше идёт рассказ", 8.0)
             + W("стоп заново", 10.5) + W("и дальше идёт рассказ про кино", 12.0))
    p = plan_of(words, 15.0)
    kept = kept_text(p)
    assert "берём первый" not in kept and "стоп заново" not in kept
    assert "и дальше идёт рассказ про кино" in kept


def test_no_speech_no_cuts():
    p = plan_of(W("ага", 3.0), 30.0)
    assert p["mode"] == "no_speech" and p["pieces"] == [[0.0, 30.0]] and p["cuts"] == []


def test_dupes_off_keeps_everything():
    p = edit.plan(W("раз два три четыре пять шесть", 0.5), 10.0, False)
    assert p["mode"] == "off" and p["pieces"] == [[0.0, 10.0]]


def test_cuts_land_in_pauses_never_inside_a_word():
    words = W("начало рассказа про кино", 0.5) + W("начало рассказа про кино и съёмки", 4.0) \
        + W("финал истории", 9.0)
    p = plan_of(words, 12.0)
    for a, b in p["pieces"]:
        for w in words:
            assert not (w[1] < a < w[2]) and not (w[1] < b < w[2]), (a, b, w)
    # long pauses are shortened: total air between kept phrases ~ HEAD + TAIL
    assert p["pauses_shortened"] >= 1


def test_cut_snaps_to_the_quietest_spot():
    words = W("сначала поговорим про съёмки", 0.5, step=0.45) + W("потом обсудим музыку фильма", 4.0, step=0.45)
    first_end = words[3][2]
    energy = [70.0] * 800  # loud everywhere ...
    quiet = int((first_end + 0.25) / edit.FRAME)
    for k in range(quiet - 2, quiet + 3):
        energy[k] = 10.0  # ... except one spot 0.25 s after the first phrase
    p = plan_of(words, 8.0, energy)
    assert abs(p["pieces"][0][1] - (first_end + 0.25)) < 0.03


def test_llm_failure_falls_back_to_rules(monkeypatch):
    def boom(*a, **k):
        raise llm.LLMError("HTTP 400")
    monkeypatch.setattr(llm, "judge", boom)
    words = W("топ пять фак", 0.5) + W("топ пять фактов о кино и его съёмках", 2.5)
    p = edit.plan(words, 8.0, True, use_llm=True)
    assert p["mode"] == "rules" and p["llm_error"] == "HTTP 400"
    assert kept_text(p) == ["топ пять фактов о кино и его съёмках"]


def test_head_and_tail_cuts_keep_the_reasons():  # Б2
    words = (W("топ пять фак", 0.5) + W("топ пять фактов о кино", 3.0)
             + W("топ пять фактов о новом кино и съёмках", 6.0) + W("ставь лайк", 10.0)
             + W("ставь лайк и подпишись на канал", 12.0))
    p = plan_of(words, 16.0)
    head = p["cuts"][0]
    assert head["a"] == 0.0 and head["why"] != "тишина в начале" and head["phrases"]
    tail_or_inner = [c for c in p["cuts"] if c.get("phrases")]
    assert all(c["why"] for c in tail_or_inner)


def test_out_point_stops_before_the_next_word_in_time():  # TASK-04: words were sorted by text
    keep = W("ставь лайк и подпишись", 0.5, step=0.4)
    # the next word in time ("так") sorts after a later one ("а") by text
    rest = [["так", keep[-1][2] + 0.08, keep[-1][2] + 0.24], ["а", keep[-1][2] + 0.34, keep[-1][2] + 0.4],
            ["вот", keep[-1][2] + 0.45, keep[-1][2] + 0.76]]
    units = [{"id": 1, "keep": True, "words": keep, "start": keep[0][1], "end": keep[-1][2], "reason": ""},
             {"id": 2, "keep": False, "words": rest, "start": rest[0][1], "end": rest[-1][2], "reason": "дубль"},
             {"id": 3, "keep": True, "words": W("финал ролика", 6.0), "start": 6.0, "end": 6.65, "reason": ""}]
    pieces, _, _ = edit.pieces_from(units, 8.0, keep + rest)
    assert pieces[0][1] < rest[0][1]   # the cut never runs into "так"


def test_every_piece_gets_short_audio_fades():  # TASK-04: no clicks at joints without silence
    from app import render
    f = render._fades(2.0)
    assert "afade=t=in:d=0.010" in f and "afade=t=out:st=1.990:d=0.010" in f
    assert "d=0.005" in render._fades(0.02)   # a tiny piece: fades never overlap
