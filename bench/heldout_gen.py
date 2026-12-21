"""Held-out generator: a second generator, wider parameter ranges than bench_synth.py.

Usage: heldout_gen.py <out_dir> [mcap_every]
1. Builds the ground-truth manifest for all cases and writes it (JSON + CSV) FIRST.
2. Then generates each bag (sqlite3 always, MCAP for every `mcap_every`-th case) and runs the frozen detector.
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

import yaml
from rosbags.rosbag2 import StoragePlugin, Writer
from rosbags.typesys import Stores, get_typestore

from bag_gap_doctor.cli import build_json_report
from bag_gap_doctor.detector import analyze_bag

OUT = Path(sys.argv[1]).resolve()
MCAP_EVERY = int(sys.argv[2]) if len(sys.argv) > 2 else 3

BASE_SEED = 20261221
T0_NS = 1_710_000_000_000_000_000
MSG_TYPE = "std_msgs/msg/Empty"
LENGTHS = [0.5, 1.0, 2.0, 5.0, 10.0, 30.0]
PLACEMENTS = ["mid", "at_split", "spanning"]
SINGLE_LENGTHS = [1.0, 2.0, 5.0, 10.0, 30.0]
SINGLE_PLACEMENTS = ["mid", "at_split"]
EDGE_MARGIN_S = 5.0
PAUSE_SEPARATION_S = 0.5

TYPESTORE = get_typestore(Stores.ROS2_HUMBLE)
PAYLOAD = TYPESTORE.serialize_cdr(TYPESTORE.types[MSG_TYPE](), MSG_TYPE)


def overlaps(a, b, sep: float = 0.0) -> bool:
    return not (a[1] + sep <= b[0] or b[1] + sep <= a[0])


def raw_threshold(dt: float, jitter: float) -> float:
    """Approximate detector raw-gap threshold used only to pick a visible single-pause target."""
    return max(0.08, 3.0 * dt * (1.0 + 2.86 * jitter))


def make_topics(rng: random.Random) -> list[dict]:
    n = rng.randint(3, 12)
    topics = []
    for i in range(n):
        rate = float(math.exp(rng.uniform(0.0, math.log(200.0))))
        topics.append(
            {
                "name": f"/t{i}_{rate:.1f}hz",
                "rate_hz": round(rate, 3),
                "jitter": round(rng.uniform(0.0, 0.15), 4),
                "model": "iid" if rng.random() < 0.5 else "walk",
                "pausing": rng.random() < 0.4,
                "pause_rate_per_s": round(1.0 / rng.uniform(60.0, 300.0), 6) if rng.random() else 0.0,
                "phase": round(rng.uniform(0.0, 1.0 / max(rate, 1e-9)), 9),
            }
        )
    return topics


def make_pauses(rng: random.Random, topics: list[dict], duration_s: float) -> list[list[tuple[float, float]]]:
    """Natural pauses per topic."""
    return [
        [(t, t + rng.uniform(0.3, 8.0)) for t in _poisson_times(rng, tp["pause_rate_per_s"], duration_s)] if tp["pausing"] else []
        for tp in topics
    ]


def _poisson_times(rng: random.Random, rate: float, duration_s: float) -> list[float]:
    out = []
    t = rng.expovariate(rate) if rate > 0 else duration_s + 1.0
    while t < duration_s:
        out.append(t)
        t += rng.expovariate(rate)
    return out


def make_files(rng: random.Random, need_fit_s: float) -> list[float]:
    for _ in range(200):
        durs = [round(rng.uniform(30.0, 180.0), 3) for _ in range(rng.randint(2, 3))]
        if max(durs) >= need_fit_s + 2.0 * EDGE_MARGIN_S:
            return durs
    raise RuntimeError("could not draw files that fit the gap")


def build_case(idx: int) -> dict:
    rng = random.Random(BASE_SEED + idx)
    if idx < 5:
        kind = "normal"
    elif idx < 13:
        kind = "single"
    else:
        kind = "cross"

    if kind == "cross":
        k = idx - 13
        length = LENGTHS[k // 6]
        placement = PLACEMENTS[(k // 2) % 3]
        replicate = k % 2
    else:
        length = 0.0
        placement = "none"
        replicate = 0
    if kind == "single":
        j = idx - 5
        length = SINGLE_LENGTHS[j % 5]
        placement = SINGLE_PLACEMENTS[(j // 5) % 2]

    topics = make_topics(rng)
    need_fit = length + (2.0 * EDGE_MARGIN_S if placement == "mid" else 0.0)
    file_durations = make_files(rng, need_fit)
    splits = [round(sum(file_durations[: i + 1]), 6) for i in range(len(file_durations) - 1)]
    duration = round(sum(file_durations), 6)

    pauses = make_pauses(rng, topics, duration)
    natural_overlap = False
    if kind in ("normal", "single"):
        for _ in range(20):
            natural_overlap = any(
                overlaps(pauses[a][i], pauses[b][j]) for a in range(len(topics)) for b in range(a + 1, len(topics))
                for i in range(len(pauses[a])) for j in range(len(pauses[b]))
            )
            if not natural_overlap:
                break
            pauses = make_pauses(rng, topics, duration)

    gap_start = gap_end = None
    target = None
    crosses_split = False
    coincides = None
    if kind == "cross":
        if placement == "mid":
            fi = next(i for i, d in enumerate(file_durations) if d >= length + 2.0 * EDGE_MARGIN_S)
            lo = sum(file_durations[:fi]) + EDGE_MARGIN_S
            hi = sum(file_durations[: fi + 1]) - EDGE_MARGIN_S - length
            gap_start = round(rng.uniform(lo, hi), 6)
        else:
            sb = rng.choice(splits)
            if placement == "at_split":
                gap_start = round(sb - length / 2.0, 6)
            else:
                gap_start = round(sb - rng.uniform(0.15, 0.35) * length, 6)
        gap_end = round(gap_start + length, 6)
        crosses_split = any(gap_start < sb < gap_end for sb in splits)
        placement_actual = placement
    elif kind == "single":
        visible = [tp for tp in topics if raw_threshold(1.0 / tp["rate_hz"], tp["jitter"]) < length]
        target = dict(rng.choice(visible or topics))
        others = [(i, p) for i in range(len(topics)) for p in pauses[i] if topics[i]["name"] != target["name"]]
        for _ in range(50):
            if placement == "mid":
                fi = rng.randrange(len(file_durations))
                lo = sum(file_durations[:fi]) + EDGE_MARGIN_S
                hi = sum(file_durations[: fi + 1]) - EDGE_MARGIN_S - length
                if hi <= lo:
                    continue
                s = rng.uniform(lo, hi)
            else:
                sb = rng.choice(splits)
                s = sb - length / 2.0
            window = (s, s + length)
            hit = [(i, p) for i, p in others if overlaps(window, p, PAUSE_SEPARATION_S)]
            if not hit:
                coincides = False
                break
            coincides = True
            window = None
        if window is None:
            sb = rng.choice(splits)
            window = (sb - length / 2.0, sb + length / 2.0)
            placement = "at_split_fallback"
        gap_start, gap_end = round(window[0], 6), round(window[1], 6)
        crosses_split = any(gap_start < sb < gap_end for sb in splits)

    return {
        "case_id": f"{idx:02d}_{kind}" + (f"_{length:g}s_{placement}_{replicate}" if kind == "cross" else (f"_{length:g}s_{placement}" if kind == "single" else "")),
        "index": idx,
        "seed": BASE_SEED + idx,
        "kind": kind,
        "length_s": length,
        "placement": placement,
        "placement_actual": placement if kind != "single" else placement,
        "replicate": replicate,
        "gap_start_s": gap_start,
        "gap_end_s": gap_end,
        "target_topic": target["name"] if target else None,
        "crosses_split": crosses_split,
        "natural_overlap": natural_overlap,
        "coincides_with_natural_pause": coincides,
        "duration_s": duration,
        "file_durations_s": file_durations,
        "splits_s": splits,
        "topics": [{k: v for k, v in tp.items()} for tp in topics],
        "natural_pauses": {topics[i]["name"]: [[round(a, 6), round(b, 6)] for a, b in pauses[i]] for i in range(len(topics))},
    }


def generate_messages(case: dict, rng: random.Random) -> list[tuple[str, int]]:
    msgs = []
    gap = (case["gap_start_s"], case["gap_end_s"]) if case["gap_start_s"] is not None else None
    for tp in case["topics"]:
        dt = 1.0 / tp["rate_hz"]
        pauses = case["natural_pauses"][tp["name"]]
        t = tp["phase"]
        k = 0
        while True:
            if tp["model"] == "iid":
                t = k * dt + tp["phase"] + rng.gauss(0.0, tp["jitter"] * dt)
            elif k > 0:
                t += max(dt * 0.2, rng.gauss(dt, tp["jitter"] * dt))
            else:
                t = tp["phase"]
            if t >= case["duration_s"]:
                break
            k += 1
            if any(a <= t <= b for a, b in pauses):
                continue
            if gap is not None and gap[0] <= t <= gap[1]:
                if case["kind"] == "cross" or tp["name"] == case["target_topic"]:
                    continue
            msgs.append((tp["name"], T0_NS + int(t * 1e9)))
    msgs.sort(key=lambda m: m[1])
    return msgs


def write_multifile_bag(bag_dir: Path, msgs: list[tuple[str, int]], plugin: StoragePlugin, case: dict) -> None:
    if bag_dir.exists():
        shutil.rmtree(bag_dir)
    bag_dir.mkdir(parents=True)
    topic_names = [tp["name"] for tp in case["topics"]]
    ext = ".db3" if plugin == StoragePlugin.SQLITE3 else ".mcap"
    storage_id = "sqlite3" if plugin == StoragePlugin.SQLITE3 else "mcap"
    bounds = [0.0] + case["splits_s"] + [case["duration_s"] + 1.0]
    file_entries, rel_paths, topic_counts = [], [], {tp: 0 for tp in topic_names}
    total = 0
    for idx in range(len(bounds) - 1):
        lo_ns = T0_NS + int(bounds[idx] * 1e9)
        hi_ns = T0_NS + int(bounds[idx + 1] * 1e9)
        chunk = [m for m in msgs if lo_ns <= m[1] < hi_ns]
        tmp = bag_dir / f"_chunk_{idx}"
        with Writer(tmp, version=9, storage_plugin=plugin) as w:
            conns = {tp: w.add_connection(tp, MSG_TYPE, typestore=TYPESTORE) for tp in topic_names}
            for tp, ts in chunk:
                w.write(conns[tp], ts, PAYLOAD)
                topic_counts[tp] += 1
                total += 1
        name = f"{bag_dir.name}_{idx}{ext}"
        shutil.move(str(next(tmp.glob(f"*{ext}"))), str(bag_dir / name))
        info = yaml.safe_load((tmp / "metadata.yaml").read_text(encoding="utf-8"))["rosbag2_bagfile_information"]
        fe = info["files"][0]
        fe["path"] = name
        file_entries.append(fe)
        rel_paths.append(name)
        shutil.rmtree(tmp)
    combined = {
        "rosbag2_bagfile_information": {
            "version": 9,
            "storage_identifier": storage_id,
            "duration": {"nanoseconds": int(msgs[-1][1] - msgs[0][1])},
            "starting_time": {"nanoseconds_since_epoch": int(msgs[0][1])},
            "message_count": total,
            "topics_with_message_count": [
                {
                    "topic_metadata": {
                        "name": tp,
                        "type": MSG_TYPE,
                        "serialization_format": "cdr",
                        "offered_qos_profiles": [],
                        "type_description_hash": "",
                    },
                    "message_count": topic_counts[tp],
                }
                for tp in topic_names
            ],
            "compression_format": "",
            "compression_mode": "",
            "relative_file_paths": rel_paths,
            "files": file_entries,
        }
    }
    (bag_dir / "metadata.yaml").write_text(yaml.safe_dump(combined, sort_keys=False), encoding="utf-8")


def main() -> None:
    cases = [build_case(i) for i in range(49)]
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "bags").mkdir(parents=True)
    # Ground truth first, before any bag exists
    (OUT / "heldout_manifest.json").write_text(json.dumps(cases, indent=2), encoding="utf-8")
    flat = [{k: v for k, v in c.items() if k not in ("topics", "natural_pauses")} for c in cases]
    for c, f in zip(cases, flat):
        f["n_topics"] = len(c["topics"])
        f["rates_hz"] = " ".join(str(tp["rate_hz"]) for tp in c["topics"])
        f["jitter"] = " ".join(str(tp["jitter"]) for tp in c["topics"])
    with (OUT / "heldout_manifest.csv").open("w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(flat[0].keys()))
        wr.writeheader()
        wr.writerows(flat)

    runs = []
    for case in cases:
        msgs = generate_messages(case, random.Random(case["seed"] * 7 + 1))
        formats = ["sqlite3"] + (["mcap"] if case["index"] % MCAP_EVERY == 0 else [])
        for fmt in formats:
            bdir = OUT / "bags" / f"{fmt}_{case['case_id']}"
            t_start = time.perf_counter()
            write_multifile_bag(bdir, msgs, StoragePlugin.SQLITE3 if fmt == "sqlite3" else StoragePlugin.MCAP, case)
            t_written = time.perf_counter()
            rep = analyze_bag(bdir)
            jr = build_json_report(rep)
            (OUT / "reports").mkdir(exist_ok=True)
            (OUT / "reports" / f"{fmt}_{case['case_id']}.json").write_text(json.dumps(jr, indent=2), encoding="utf-8")
            runs.append(
                {
                    "case_id": case["case_id"],
                    "format": fmt,
                    "messages": jr["message_count"],
                    "write_s": round(t_written - t_start, 3),
                    "analyze_s": round(time.perf_counter() - t_written, 3),
                    "recorder_loss_windows": jr["summary"]["recorder_loss_windows"],
                    "bursty_source_gaps": jr["summary"]["bursty_source_gaps"],
                }
            )
        shutil.rmtree(OUT / "bags" / f"sqlite3_{case['case_id']}")
        if case["index"] % MCAP_EVERY == 0:
            shutil.rmtree(OUT / "bags" / f"mcap_{case['case_id']}")
    (OUT / "heldout_runs.json").write_text(json.dumps(runs, indent=2), encoding="utf-8")
    print(json.dumps({"cases": len(cases), "runs": len(runs), "messages_total": sum(r["messages"] for r in runs)}, indent=2))


if __name__ == "__main__":
    main()
