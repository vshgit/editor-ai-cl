"""Processing stages.

A stage is a small object with `run(ctx) -> dict`. The worker runs the planned stages in
order, stores each result in `job_stages` and never runs a finished stage again — so a
restart continues from the last finished stage. TASK-03 replaces the stubs below with real
stages without touching the queue or the ledger.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import media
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

    @property
    def work(self) -> Path:
        return self.dir / "work.mp4"

    @property
    def wav(self) -> Path:
        return self.dir / "audio16k.wav"

    @property
    def result(self) -> Path:
        return self.dir / "result.mp4"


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
        src = Path(ctx.job["src_path"]) if ctx.job["src_path"] else None
        if not ctx.work.exists():
            if not src or not src.exists():
                raise RuntimeError("source file is missing")
            res = media.prepare(src, ctx.work, ctx.wav)
        else:  # crashed after ffmpeg but before the result was stored
            d = media.describe(ctx.work, with_vfr=False)
            res = {"mode": "unknown", "width": d["width"], "height": d["height"],
                   "fps": round(d["fps"], 3), "duration": d["duration"],
                   "has_audio": ctx.wav.exists()}
        return res


class Stub(Stage):
    """Placeholder: the stage passes and changes nothing (honest 'без изменений')."""

    def run(self, ctx):
        delay = get_settings().stub_stage_delay_sec
        if delay:
            time.sleep(delay)
        return {"changed": False, "summary": "без изменений", "stub": True}


class ASR(Stub):
    name, title, live, needs = "asr", "Распознавание речи", "Расшифровываем реплики", \
        ("dupes", "subs", "memes")


class Dupes(Stub):
    name, title, live, needs = "dupes", "Дубли и паузы", "Выбираем лучший дубль", ("dupes",)


class Memes(Stub):
    name, title, live, needs = "memes", "Подбор мемов", "Подбираем мемы", ("memes",)


class Color(Stub):
    name, title, live, needs = "color", "Цветокоррекция", "Колорист за работой", ("color",)


class Subs(Stub):
    name, title, live, needs = "subs", "Субтитры", "Пишем субтитры", ("subs",)


class Render(Stage):
    name, title, live = "render", "Рендер", "Финальная склейка"

    def run(self, ctx):
        delay = get_settings().stub_stage_delay_sec
        if delay:
            time.sleep(delay)
        return media.render_copy(ctx.work, ctx.result)


STAGES: list[Stage] = [Prepare(), ASR(), Dupes(), Memes(), Color(), Subs(), Render()]
BY_NAME = {s.name: s for s in STAGES}
# which stage reports what for each option on the "done" screen
OPTION_STAGE = {"dupes": "dupes", "subs": "subs", "color": "color", "memes": "memes"}


def clean_options(raw: dict) -> dict:
    return {o: bool(raw.get(o)) for o in OPTIONS}


def plan(options: dict) -> list[str]:
    return [s.name for s in STAGES if s.enabled(options)]


def after_prepare(ctx: Context) -> None:
    """ARCHITECTURE: the original is deleted after a successful preparation."""
    src = ctx.job.get("src_path")
    if src:
        for p in (Path(src), Path(src + ".info")):
            try:
                os.remove(p)
            except FileNotFoundError:
                pass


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
