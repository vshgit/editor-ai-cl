"""Capacity of one F2 for a typical video, computed only from bench/results.

Typical video (ECONOMICS.md, assumption): 10 min source -> ~6 min result, all options.
Assumptions (marked as such in ECONOMICS.md):
  REENCODE_SHARE  share of sources that need re-encoding (worst measured case: phone 4K 60 HEVC)
  OTHER_CORE_S    colour analysis, embeddings, ffprobe per video
  USEFUL_CPU      share of CPU left for processing (system, I/O, Postgres take the rest)
Usage: capacity.py [--tag run1]  -> results/capacity-<tag>.json
"""

import argparse
import csv

from lib import RESULTS_DIR, write_json

SRC_S = 600.0
OUT_S = 360.0
REENCODE_SHARE = 0.5
OTHER_CORE_S = 60.0
USEFUL_CPU = 0.8
CORES = 4


def rows(name: str) -> list[dict]:
    with (RESULTS_DIR / name).open() as f:
        return list(csv.DictReader(f))


def pick(rs, **kw) -> dict:
    return next(r for r in rs if all(r[k] == v for k, v in kw.items()))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="run1")
    t = ap.parse_args().tag

    prep4 = rows(f"prepare-{t}.csv")
    prep2 = rows(f"prepare-{t}-2cpu.csv")
    asr = rows(f"asr-{t}.csv")
    ren = rows(f"render-{t}.csv")

    phone4k_4 = pick(prep4, id="s01")
    phone4k_2 = pick(prep2, id="s01")
    remux = pick(prep4, id="s03")
    asr4 = pick(asr, runtime="torch", threads="4")
    asr2 = pick(asr, runtime="torch", threads="2")
    single = pick(ren, mode="single", cpus="all")
    double = pick(ren, mode="double", cpus="all")
    par = [r for r in ren if r["cpus"] in ("0-1", "2-3")]

    f = float
    prep_core = SRC_S * (REENCODE_SHARE * f(phone4k_2["core_s_per_src_s"])
                         + (1 - REENCODE_SHARE) * f(remux["core_s_per_src_s"]))
    asr_core = SRC_S * f(asr2["core_s_per_audio_s"])
    render_core_2x2 = OUT_S * sum(f(r["core_s_per_out_s"]) for r in par) / len(par)
    render_core_1x4 = OUT_S * f(single["core_s_per_out_s"])
    total_core = prep_core + asr_core + render_core_2x2 + OTHER_CORE_S

    # wall time of one video without a queue
    def wall(prep_x, asr_x, render_wall):
        reenc = SRC_S / prep_x
        remux_wall = SRC_S / f(remux["x_realtime"])
        prep = REENCODE_SHARE * reenc + (1 - REENCODE_SHARE) * remux_wall
        return {"prep_reencode_s": round(reenc), "prep_avg_s": round(prep),
                "asr_s": round(SRC_S / asr_x), "render_s": round(render_wall),
                "total_avg_s": round(prep + SRC_S / asr_x + render_wall + OTHER_CORE_S / 2),
                "total_reencode_s": round(reenc + SRC_S / asr_x + render_wall + OTHER_CORE_S / 2)}

    w1 = wall(f(phone4k_4["x_realtime"]), f(asr4["x_realtime"]), f(single["wall_s"]))
    w2 = wall(f(phone4k_2["x_realtime"]), f(asr2["x_realtime"]),
              max(f(r["wall_s"]) for r in par))
    per_hour_cpu = CORES * 3600 * USEFUL_CPU / total_core
    per_hour_1x4 = 3600 / w1["total_avg_s"]
    per_hour_2x2 = 2 * 3600 / w2["total_avg_s"]

    res = {
        "tag": t,
        "assumptions": {"src_s": SRC_S, "out_s": OUT_S, "reencode_share": REENCODE_SHARE,
                        "other_core_s": OTHER_CORE_S, "useful_cpu": USEFUL_CPU},
        "core_s_per_video": {
            "prepare": round(prep_core), "asr": round(asr_core),
            "render_two_outputs_2x2": round(render_core_2x2),
            "render_two_outputs_1x4": round(render_core_1x4),
            "render_one_output_1x4": round(OUT_S * f(double["core_s_per_out_s"]) / 2),
            "other": OTHER_CORE_S, "total": round(total_core),
            "per_src_min": round(total_core / (SRC_S / 60), 1),
        },
        "wall_one_video_1x4": w1,
        "wall_one_video_2x2": w2,
        "videos_per_hour": {"cpu_bound_80pct": round(per_hour_cpu, 1),
                            "1_worker_x_4": round(per_hour_1x4, 1),
                            "2_workers_x_2": round(per_hour_2x2, 1)},
        "src_minutes_per_hour_2x2": round(per_hour_2x2 * SRC_S / 60),
        "videos_per_day_peak15": round(min(per_hour_cpu, per_hour_2x2) / 0.15),
        "render_single_vs_double_cpu": round(f(single["cpu_s"]) / f(double["cpu_s"]), 3),
    }
    import json
    print(json.dumps(res, indent=1))
    write_json(f"capacity-{t}.json", res)


if __name__ == "__main__":
    main()
