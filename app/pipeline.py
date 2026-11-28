"""Processing stages (TASK-03: real stages instead of the TASK-02 stubs).

A stage is an object with `run(ctx) -> dict`. The worker runs the planned stages in order,
stores each result in `job_stages` and never runs a finished stage again — a restart
continues from the last finished stage. Stages use only `ctx` (no database), so the same
pipeline runs from the site and from the `process` command.

Sound first: "prepare" only probes the source and extracts 16 kHz audio (no video decode);
ASR, takes and memes work on the sound; the video is decoded once, in the final render,
straight from the source and only for the kept pieces (TASK-03 measurement).
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import color, edit, media, memes, render, subs
from .settings import get_settings

OPTIONS = ("dupes", "subs", "color", "memes")
OPTION_TITLES = {"dupes": "Дубли и паузы", "subs": "Субтитры", "color": "Цветокор",
                 "memes": "Видеомемы"}
OPTION_SETTINGS = {"dupes": "Режим: автоматически", "subs": "Стиль: стандартный",
                   "color": "Стиль: натуральный", "memes": "Подбор: автоматически"}

QUEUE = {"name": "queue", "title": "В очереди", "live": "Ждём свободную монтажку"}
DONE = {"name": "done", "title": "Готово", "live": "Снято!"}


@dataclass
class Context:
    job: dict
    dir: Path
    results: dict = field(default_factory=dict)   # stage name -> stored result
    use_llm: bool = True

    def file(self, name: str) -> Path:
        return self.dir / name

    @property
    def src(self) -> Path:
        return Path(self.job["src_path"])

    @property
    def options(self) -> dict:
        return self.job.get("options") or {}

    @property
    def wav(self) -> Path:
        return self.dir / "audio16k.wav"

    @property
    def result(self) -> Path:          # clean MP4 (or the only MP4 when subtitles are off)
        return self.dir / "result.mp4"

    @property
    def result_subs(self) -> Path:
        return self.dir / "result-subs.mp4"

    @property
    def srt(self) -> Path:
        return self.dir / "result.srt"

    def words(self, kind: str = "verbatim") -> list:
        p = self.file(f"asr_{kind}.json")
        return json.loads(p.read_text())["words"] if p.exists() else []

    def source_info(self) -> dict:
        return self.results["prepare"]["source"]


class Stage:
    name = ""
    title = ""           # formal name (SPEC, left column)
    live = ""            # "cinema" line for the status card
    needs: tuple[str, ...] = ()   # options that switch the stage on; empty = always

    def enabled(self, options: dict) -> bool:
        return not self.needs or any(options.get(o) for o in self.needs)

    def run(self, ctx: Context) -> dict:
        raise NotImplementedError


class Prepare(Stage):
    name, title, live = "prepare", "Подготовка видео", "Отсматриваем материал"

    def run(self, ctx):
        src = ctx.src
        if not src.exists():
            raise RuntimeError("source file is missing")
        d = media.describe(src)
        if d["has_audio"] and not ctx.wav.exists():
            tmp = ctx.wav.with_suffix(".part.wav")
            # audio only: -vn, the video is not decoded
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
                            "-vn", "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                            str(tmp)], check=True, capture_output=True)
            tmp.replace(ctx.wav)
        chain, w, h = render.norm_chain(d)
        return {"source": d, "out_width": w, "out_height": h, "heavy": bool(media.needs_reencode(d))}


class ASR(Stage):
    name, title, live, needs = "asr", "Распознавание речи", "Расшифровываем реплики", \
        ("dupes", "subs", "memes")

    def run(self, ctx):
        from . import asr  # torch / gigaam only in the worker
        s = get_settings()
        out = {}
        if not ctx.source_info()["has_audio"]:
            for kind in ("verbatim", "clean"):
                ctx.file(f"asr_{kind}.json").write_text(json.dumps({"words": [], "segments": []}))
            return {"words": 0, "note": "в ролике нет звука"}
        todo = [("verbatim", s.asr_model)]
        if ctx.options.get("subs"):
            todo.append(("clean", s.asr_subs_model))
        for kind, model in todo:
            path = ctx.file(f"asr_{kind}.json")
            if not path.exists():
                r = asr.transcribe(ctx.wav, model)
                tmp = path.with_suffix(".part")
                tmp.write_text(json.dumps(r, ensure_ascii=False))
                tmp.replace(path)
            r = json.loads(path.read_text())
            out[kind] = {"model": r.get("model"), "words": len(r["words"]),
                         "asr_s": r.get("asr_s"), "load_s": r.get("load_s")}
        return out


class Dupes(Stage):
    name, title, live, needs = "dupes", "Дубли и паузы", "Выбираем лучший дубль", ("dupes",)

    def run(self, ctx):
        energy = edit.energy_db(ctx.wav) if ctx.wav.exists() else None
        return edit.plan(ctx.words(), ctx.source_info()["duration"], True, use_llm=ctx.use_llm,
                         energy=energy, extra_words=ctx.words("clean"))


def base_plan(ctx: Context) -> tuple[list, list]:
    """(pieces, phrases): from the takes stage, or the whole video when it is off."""
    d = ctx.results.get("dupes")
    if d and d.get("pieces"):
        return d["pieces"], d.get("phrases") or []
    phrases = edit.phrases_from(ctx.words()) if ctx.words() else []
    for p in phrases:
        p["keep"] = True
    return [[0.0, ctx.source_info()["duration"]]], phrases


def layout(ctx: Context) -> tuple[list, list]:
    """Final (pieces, inserts) after the memes are placed."""
    pieces, _ = base_plan(ctx)
    ins = (ctx.results.get("memes") or {}).get("inserts") or []
    return memes.split_for_inserts(pieces, ins)


class Memes(Stage):
    name, title, live, needs = "memes", "Подбор мемов", "Подбираем мемы", ("memes",)

    def run(self, ctx):
        pieces, phrases = base_plan(ctx)
        return memes.pick(phrases, pieces, ctx.words(), use_llm=ctx.use_llm)


class Color(Stage):
    name, title, live, needs = "color", "Цветокоррекция", "Колорист за работой", ("color",)

    def run(self, ctx):
        pieces, _ = base_plan(ctx)
        chain, _, _ = render.norm_chain(ctx.source_info())
        return color.analyse(ctx.src, pieces, chain)


class Subs(Stage):
    name, title, live, needs = "subs", "Субтитры", "Пишем субтитры", ("subs",)

    def run(self, ctx):
        pieces, inserts = layout(ctx)
        words = ctx.words("clean") or ctx.words()
        words, fixed = subs.apply_fixes(words, (ctx.results.get("dupes") or {}).get("fixes"))
        evs = subs.events(words, pieces, [(i["after"], i["duration"]) for i in inserts])
        # «Исправлено в субтитрах»: only what is in the video, each fix once, without quotes
        seen, shown = set(), []
        for f in fixed:
            if edit.map_time(f["start"], pieces) is None and edit.map_time(f["end"], pieces) is None:
                continue
            key = (f["was"].strip(" .,«»\"").lower(), f["now"].strip(" .,«»\""))
            if key not in seen:
                seen.add(key)
                shown.append({"was": key[0] and f["was"].strip(" .,«»\""), "now": key[1]})
        fixed = shown
        p = ctx.results["prepare"]
        subs.write_ass(evs, ctx.file("subs.ass"), p["out_width"], p["out_height"])
        subs.write_srt(evs, ctx.srt)
        return {"events": len(evs), "fixes": fixed,
                "summary": "готовы" if evs else "речи нет — субтитров нет"}


class Render(Stage):
    name, title, live = "render", "Рендер", "Финальная склейка"

    def run(self, ctx):
        pieces, inserts = layout(ctx)
        cf = (ctx.results.get("color") or {}).get("filter", "")
        with_subs = bool(ctx.options.get("subs")) and ctx.file("subs.ass").exists()
        info = render.render(ctx.src, ctx.source_info(), pieces, inserts, cf,
                             ctx.file("subs.ass") if with_subs else None,
                             ctx.result_subs if with_subs else None, ctx.result)
        r = media.describe(ctx.result, with_vfr=False)
        return {**info, "duration": r["duration"], "bytes": ctx.result.stat().st_size,
                "subs_file": with_subs, "fps": round(r["fps"], 3)}


STAGES: list[Stage] = [Prepare(), ASR(), Dupes(), Memes(), Color(), Subs(), Render()]
BY_NAME = {s.name: s for s in STAGES}
OPTION_STAGE = {"dupes": "dupes", "subs": "subs", "color": "color", "memes": "memes"}


def clean_options(raw: dict) -> dict:
    return {o: bool(raw.get(o)) for o in OPTIONS}


def plan(options: dict) -> list[str]:
    return [s.name for s in STAGES if s.enabled(options)]


def run_all(ctx: Context, stages: list[str], on_stage=None, on_done=None) -> dict:
    """Run planned stages, skipping finished ones; callbacks persist progress (worker)."""
    for name in stages:
        if name in ctx.results:
            continue
        if on_stage:
            on_stage(name)
        result = BY_NAME[name].run(ctx)
        ctx.results[name] = result
        if on_done:
            on_done(name, result)
    return ctx.results


def stage_view(stages: list[str], current: str | None, status: str, position: int | None):
    """Numbers and texts for the status card: 'Этап N из M' counts enabled stages only,
    plus the queue and the final 'done' step (SPEC: 9 steps when all options are on)."""
    steps = [QUEUE] + [{"name": n, "title": BY_NAME[n].title, "live": BY_NAME[n].live}
                       for n in stages] + [DONE]
    if status == "done":
        idx = len(steps) - 1
    elif status in ("queued", "uploaded") or current is None:
        idx = 0
    else:
        idx = next((i for i, s in enumerate(steps) if s["name"] == current), 0)
    step = steps[idx]
    formal = step["title"]
    if idx == 0 and position:
        formal = f"В очереди: вы {position}-й"
    return {"index": idx + 1, "total": len(steps), "live": step["live"], "formal": formal,
            "pct": round(100 * idx / (len(steps) - 1)), "steps": steps}
