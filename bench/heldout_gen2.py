"""Adversarial held-out generator v2 (includes overlapping natural pauses, 2/3/4+ topics, slow+fast, 0.3-0.9s).

Usage: heldout_gen2.py <out_dir> [mcap_every]
1. Builds and writes the ground-truth manifest FIRST.
2. Generates each bag (sqlite3 always, MCAP every `mcap_every`-th case) and runs the detector.
"""
from __future__ import annotations

import csv
import json
import math
import random
import shutil
import sys
import time
from pathlib import Path

from rosbags.rosbag2 import StoragePlugin

from bag_gap_doctor.cli import build_json_report
from bag_gap_doctor.detector import analyze_bag
import heldout_gen as hg

OUT = Path(sys.argv[1]).resolve()
MCAP_EVERY = int(sys.argv[2]) if len(sys.argv) > 2 else 6
BASE_SEED = 20261224


def make_topics_n(rng: random.Random, n: int, slow_and_fast: bool = False) -> list[dict]:
    topics = []
    for i in range(n):
        if slow_and_fast and i == 0:
            rate = round(rng.uniform(0.5, 1.2), 3)
        elif slow_and_fast and i == 1:
            rate = round(rng.uniform(40.0, 120.0), 3)
        else:
            rate = float(math.exp(rng.uniform(math.log(2.0), math.log(150.0))))
        topics.append(
            {
                "name": f"/t{i}_{rate:.1f}hz",
                "rate_hz": round(rate, 3),
                "jitter": round(rng.uniform(0.0, 0.12), 4),
                "model": "iid" if rng.random() < 0.5 else "walk",
                "pausing": False,
                "pause_rate_per_s": 0.0,
                "phase": round(rng.uniform(0.0, 1.0 / max(rate, 1e-9)), 9),
            }
        )
    return topics


def build_cases() -> list[dict]:
    cases: list[dict] = []
    idx = 0

    def add_case(
        kind: str,
        subkind: str,
        n_topics: int,
        length_s: float = 0.0,
        placement: str = "none",
        slow_and_fast: bool = False,
        overlap_count: int = 0,
    ):
        nonlocal idx
        rng = random.Random(BASE_SEED + idx)
        topics = make_topics_n(rng, n_topics, slow_and_fast=slow_and_fast)
        need_fit = max(length_s, 10.0) + 2.0 * hg.EDGE_MARGIN_S
        file_durations = hg.make_files(rng, need_fit)
        splits = [round(sum(file_durations[: i + 1]), 6) for i in range(len(file_durations) - 1)]
        duration = round(sum(file_durations), 6)

        pauses: list[list[tuple[float, float]]] = [[] for _ in range(n_topics)]
        natural_overlap = False
        if kind == "normal" and overlap_count >= 2:
            # Force >= 2 or >= 3 topics to have overlapping natural pauses >= 1.5s
            fi = 0
            lo = hg.EDGE_MARGIN_S
            hi = file_durations[0] - hg.EDGE_MARGIN_S - 4.0
            ov_s = round(rng.uniform(lo, max(lo + 0.1, hi)), 6)
            ov_len = round(rng.uniform(1.5, 4.0), 3)
            chosen = rng.sample(range(n_topics), min(overlap_count, n_topics))
            for ci in chosen:
                # slightly staggered start/end so they overlap >= 1.0s
                s_i = round(ov_s + rng.uniform(-0.2, 0.2), 6)
                e_i = round(ov_s + ov_len + rng.uniform(-0.2, 0.2), 6)
                pauses[ci].append((s_i, e_i))
            natural_overlap = True

        gap_start = gap_end = None
        target = None
        crosses_split = False
        if kind == "cross":
            if placement == "mid":
                fi = next(i for i, d in enumerate(file_durations) if d >= length_s + 2.0 * hg.EDGE_MARGIN_S)
                lo = sum(file_durations[:fi]) + hg.EDGE_MARGIN_S
                hi = sum(file_durations[: fi + 1]) - hg.EDGE_MARGIN_S - length_s
                gap_start = round(rng.uniform(lo, hi), 6)
            else:
                sb = rng.choice(splits)
                if placement == "at_split":
                    gap_start = round(sb - length_s / 2.0, 6)
                else:
                    gap_start = round(sb - rng.uniform(0.15, 0.35) * length_s, 6)
            gap_end = round(gap_start + length_s, 6)
            crosses_split = any(gap_start < sb < gap_end for sb in splits)
        elif kind == "single":
            visible = [tp for tp in topics if hg.raw_threshold(1.0 / tp["rate_hz"], tp["jitter"]) < length_s]
            target = dict(rng.choice(visible or topics))
            fi = 0
            lo = hg.EDGE_MARGIN_S
            hi = file_durations[0] - hg.EDGE_MARGIN_S - length_s
            s = round(rng.uniform(lo, max(lo + 0.1, hi)), 6)
            gap_start, gap_end = s, round(s + length_s, 6)

        cases.append({
            "case_id": f"{idx:02d}_{subkind}",
            "index": idx,
            "seed": BASE_SEED + idx,
            "group": "main",
            "kind": kind,
            "subkind": subkind,
            "length_s": length_s,
            "placement": placement,
            "placement_actual": placement,
            "replicate": 0,
            "gap_start_s": gap_start,
            "gap_end_s": gap_end,
            "target_topic": target["name"] if target else None,
            "crosses_split": crosses_split,
            "natural_overlap": natural_overlap,
            "overlap_count": overlap_count,
            "coincides_with_natural_pause": False if kind == "single" else None,
            "duration_s": duration,
            "file_durations_s": file_durations,
            "splits_s": splits,
            "topics": topics,
            "natural_pauses": {topics[i]["name"]: [[round(a, 6), round(b, 6)] for a, b in pauses[i]] for i in range(n_topics)},
        })
        idx += 1

    # (a) Untouched bags with overlapping natural pauses >= 1s (2-of-3, 2-of-4, 3-of-3, 3-of-5)
    for n_tp, ov_cnt in [(3, 2), (3, 2), (4, 2), (4, 2), (3, 3), (3, 3), (5, 3), (5, 3)]:
        add_case("normal", f"nat_ov_{ov_cnt}of{n_tp}", n_tp, overlap_count=ov_cnt)

    # (b) Cross-topic >= 1s in 2, 3, 4+ topic bags
    for n_tp in [2, 3, 4, 6]:
        for L in [1.0, 2.0, 10.0]:
            pl = "spanning" if n_tp == 3 else ("mid" if L == 1.0 else "at_split")
            add_case("cross", f"cross_{n_tp}tp_{L:g}s", n_tp, length_s=L, placement=pl)

    # (c) Slow + fast topic coexisting (with 1.5s and 5s cross-topic loss)
    for n_tp in [3, 4]:
        for L in [1.5, 5.0]:
            add_case("cross", f"slowfast_{n_tp}tp_{L:g}s", n_tp, length_s=L, placement="mid", slow_and_fast=True)

    # (d) Extra 3-topic bags spanning file splits
    for L in [1.0, 3.0, 8.0, 15.0]:
        add_case("cross", f"3tp_split_{L:g}s", 3, length_s=L, placement="spanning")

    # (e) Single-topic pauses
    for n_tp, L in [(3, 2.0), (3, 10.0), (4, 5.0), (5, 10.0)]:
        add_case("single", f"single_{n_tp}tp_{L:g}s", n_tp, length_s=L, placement="mid")

    # (f) Short cross-topic losses 0.3-0.9s (measured only)
    for L in [0.3, 0.5, 0.7, 0.9]:
        add_case("cross", f"short_{L:g}s", 3, length_s=L, placement="mid")

    # (g) Extra negative group (9 cases, separate from the 36-bag main set)
    def add_extra_neg(
        subkind: str,
        n_topics: int,
        overlap_count: int,
        slow_topic: bool = False,
        stagger_range: tuple[float, float] = (-0.2, 0.2),
        asymmetric_start_stagger: tuple[float, float] | None = None,
    ):
        nonlocal idx
        rng = random.Random(BASE_SEED + idx)
        topics = make_topics_n(rng, n_topics, slow_and_fast=slow_topic)
        if slow_topic:
            topics[0]["rate_hz"] = round(rng.uniform(0.5, 1.15), 3)
            topics[0]["name"] = f"/t0_{topics[0]['rate_hz']:.1f}hz"
        file_durations = hg.make_files(rng, 10.0 + 2.0 * hg.EDGE_MARGIN_S)
        splits = [round(sum(file_durations[: i + 1]), 6) for i in range(len(file_durations) - 1)]
        duration = round(sum(file_durations), 6)
        pauses: list[list[tuple[float, float]]] = [[] for _ in range(n_topics)]
        lo = hg.EDGE_MARGIN_S
        hi = file_durations[0] - hg.EDGE_MARGIN_S - 4.5
        ov_s = round(rng.uniform(lo, max(lo + 0.1, hi)), 6)
        ov_len = round(rng.uniform(2.0, 3.5), 3)
        pool = list(range(1, n_topics)) if slow_topic else list(range(n_topics))
        chosen = rng.sample(pool, min(overlap_count, len(pool)))
        for pos, ci in enumerate(chosen):
            if asymmetric_start_stagger is not None and pos == 1:
                shift = rng.uniform(asymmetric_start_stagger[0], asymmetric_start_stagger[1])
                s_i = round(ov_s + shift, 6)
                e_i = round(ov_s + ov_len + shift, 6)
            else:
                s_i = round(ov_s + rng.uniform(stagger_range[0], stagger_range[1]), 6)
                e_i = round(ov_s + ov_len + rng.uniform(stagger_range[0], stagger_range[1]), 6)
            pauses[ci].append((s_i, e_i))
        cases.append({
            "case_id": f"{idx:02d}_{subkind}",
            "index": idx,
            "seed": BASE_SEED + idx,
            "group": "neg_extra",
            "kind": "normal",
            "subkind": subkind,
            "length_s": 0.0,
            "placement": "none",
            "placement_actual": "none",
            "replicate": 0,
            "gap_start_s": None,
            "gap_end_s": None,
            "target_topic": None,
            "crosses_split": False,
            "natural_overlap": True,
            "overlap_count": overlap_count,
            "coincides_with_natural_pause": None,
            "duration_s": duration,
            "file_durations_s": file_durations,
            "splits_s": splits,
            "topics": topics,
            "natural_pauses": {topics[i]["name"]: [[round(a, 6), round(b, 6)] for a, b in pauses[i]] for i in range(n_topics)},
        })
        idx += 1

    for _ in range(3):
        add_extra_neg("extra_neg_2of3_slow", 3, overlap_count=2, slow_topic=True)
    for n_tp in [3, 4]:
        add_extra_neg("extra_neg_2ofN_stagger", n_tp, overlap_count=2, asymmetric_start_stagger=(0.5, 1.0))
    for _ in range(2):
        add_extra_neg("extra_neg_3of3_tight", 3, overlap_count=3, stagger_range=(-0.03, 0.03))
    for _ in range(2):
        add_extra_neg("extra_neg_4of5", 5, overlap_count=4, stagger_range=(-0.15, 0.15))

    return cases


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "reports").mkdir(parents=True, exist_ok=True)
    cases = build_cases()
    # 1. Write ground-truth manifest FIRST
    (OUT / "heldout_manifest.json").write_text(json.dumps(cases, indent=2), encoding="utf-8")
    with (OUT / "heldout_manifest.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["case_id", "kind", "subkind", "n_topics", "length_s", "placement", "overlap_count", "gap_start_s", "gap_end_s"])
        for c in cases:
            w.writerow([c["case_id"], c["kind"], c["subkind"], len(c["topics"]), c["length_s"], c["placement"], c["overlap_count"], c["gap_start_s"], c["gap_end_s"]])

    runs = []
    for i, case in enumerate(cases):
        msgs = hg.generate_messages(case, random.Random(case["seed"] + 100_000))
        plugins = [StoragePlugin.SQLITE3] + ([StoragePlugin.MCAP] if (i % MCAP_EVERY == 0) else [])
        for pl in plugins:
            fmt = "sqlite3" if pl == StoragePlugin.SQLITE3 else "mcap"
            bag_dir = OUT / "bags" / f"{fmt}_{case['case_id']}"
            hg.write_multifile_bag(bag_dir, msgs, pl, case)
            t0 = time.perf_counter()
            res = analyze_bag(bag_dir)
            dt = round(time.perf_counter() - t0, 4)
            rep = build_json_report(res)
            (OUT / "reports" / f"{fmt}_{case['case_id']}.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
            runs.append({"case_id": case["case_id"], "format": fmt, "messages": len(msgs), "analyze_s": dt})

    (OUT / "heldout_runs.json").write_text(json.dumps(runs, indent=2), encoding="utf-8")
    print(json.dumps({"cases": len(cases), "runs": len(runs), "messages_total": sum(r["messages"] for r in runs if r["format"] == "sqlite3")}, indent=2))


if __name__ == "__main__":
    main()
