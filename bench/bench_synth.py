"""Synthetic bench: 9 cases (normal, cross-topic gaps of 1 / 10 / 60 s mid-file and on a split,
single-topic pauses) written as multi-file bags in sqlite3 and MCAP, then analysed.

Usage: bench_synth.py <work_dir> <out_dir>
Writes <work_dir>/synth_truth.json before the detector runs, the bags under <work_dir>/synth/,
and in <out_dir> synth_bench.json plus the two synth_*_10s_split.png timelines. Everything is
synthetic; no recording is needed.
"""
from __future__ import annotations

import json
import random
import shutil
import sys
import time
from pathlib import Path

import yaml
from rosbags.rosbag2 import Reader, StoragePlugin, Writer
from rosbags.typesys import Stores, get_typestore

from bag_gap_doctor.detector import analyze_bag
from bag_gap_doctor.plot import render_timeline_png

WORK = Path(sys.argv[1]).resolve()
OUT_DIR = Path(sys.argv[2]).resolve()
SYNTH_DIR = WORK / "synth"
TRUTH_PATH = WORK / "synth_truth.json"

TOPICS = [
    ("/imu_100hz", 100.0),
    ("/cam_30hz", 30.0),
    ("/odom_20hz", 20.0),
    ("/scan_10hz", 10.0),
    ("/gps_5hz", 5.0),
    ("/diag_2hz", 2.0),
]
DURATION_S = 180.0
SPLIT_POINTS_S = [60.0, 120.0]


def generate_messages(seed: int = 42) -> list[tuple[str, int]]:
    rng = random.Random(seed)
    t0_ns = 1_710_000_000_000_000_000
    msgs: list[tuple[str, int]] = []
    for topic, hz in TOPICS:
        dt = 1.0 / hz
        t = 0.0
        while t < DURATION_S:
            msgs.append((topic, t0_ns + int(t * 1e9)))
            step = max(dt * 0.2, rng.gauss(dt, 0.05 * dt))
            t += step
    msgs.sort(key=lambda x: x[1])
    return msgs


def write_multifile_bag(
    bag_dir: Path,
    msgs: list[tuple[str, int]],
    plugin: StoragePlugin,
    t0_ns: int,
) -> None:
    if bag_dir.exists():
        shutil.rmtree(bag_dir)
    bag_dir.mkdir(parents=True, exist_ok=True)
    typestore = get_typestore(Stores.ROS2_HUMBLE)
    msg_type = "std_msgs/msg/Empty"
    payload = typestore.serialize_cdr(typestore.types[msg_type](), msg_type)

    bounds = [0.0] + SPLIT_POINTS_S + [DURATION_S + 1.0]
    ext = ".mcap" if plugin == StoragePlugin.MCAP else ".db3"
    file_entries = []
    rel_paths = []
    topic_counts = {tp: 0 for tp, _ in TOPICS}
    total_count = 0

    for idx in range(len(bounds) - 1):
        lo_ns = t0_ns + int(bounds[idx] * 1e9)
        hi_ns = t0_ns + int(bounds[idx + 1] * 1e9)
        chunk_msgs = [m for m in msgs if lo_ns <= m[1] < hi_ns]
        tmp_chunk = bag_dir / f"_chunk_{idx}"
        with Writer(tmp_chunk, version=9, storage_plugin=plugin) as w:
            conns = {tp: w.add_connection(tp, msg_type, typestore=typestore) for tp, _ in TOPICS}
            for tp, ts in chunk_msgs:
                w.write(conns[tp], ts, payload)
                topic_counts[tp] += 1
                total_count += 1
        chunk_file = next(tmp_chunk.glob(f"*{ext}"))
        target_name = f"{bag_dir.name}_{idx}{ext}"
        shutil.move(str(chunk_file), str(bag_dir / target_name))
        chunk_meta = yaml.safe_load((tmp_chunk / "metadata.yaml").read_text(encoding="utf-8"))
        cinfo = chunk_meta["rosbag2_bagfile_information"]
        fe = cinfo["files"][0]
        fe["path"] = target_name
        file_entries.append(fe)
        rel_paths.append(target_name)
        shutil.rmtree(tmp_chunk)

    # Write combined metadata.yaml
    start_ns = msgs[0][1]
    end_ns = msgs[-1][1]
    combined = {
        "rosbag2_bagfile_information": {
            "version": 9,
            "storage_identifier": "mcap" if plugin == StoragePlugin.MCAP else "sqlite3",
            "duration": {"nanoseconds": int(end_ns - start_ns)},
            "starting_time": {"nanoseconds_since_epoch": int(start_ns)},
            "message_count": total_count,
            "topics_with_message_count": [
                {
                    "topic_metadata": {
                        "name": tp,
                        "type": msg_type,
                        "serialization_format": "cdr",
                        "offered_qos_profiles": [],
                        "type_description_hash": "",
                    },
                    "message_count": topic_counts[tp],
                }
                for tp, _ in TOPICS
            ],
            "compression_format": "",
            "compression_mode": "",
            "relative_file_paths": rel_paths,
            "files": file_entries,
        }
    }
    (bag_dir / "metadata.yaml").write_text(yaml.safe_dump(combined, sort_keys=False), encoding="utf-8")


def filter_msgs(msgs: list[tuple[str, int]], t0_ns: int, start_s: float, end_s: float, topic: str | None) -> list[tuple[str, int]]:
    s_ns = t0_ns + int(start_s * 1e9)
    e_ns = t0_ns + int(end_s * 1e9)
    if topic is None:
        return [m for m in msgs if not (s_ns <= m[1] <= e_ns)]
    return [m for m in msgs if not (m[0] == topic and s_ns <= m[1] <= e_ns)]


def overlaps(a_s: float, a_e: float, b_s: float, b_e: float) -> bool:
    return (min(a_e, b_e) - max(a_s, b_s)) >= 0.5


def run_bench() -> None:
    if SYNTH_DIR.exists():
        shutil.rmtree(SYNTH_DIR)
    SYNTH_DIR.mkdir(parents=True, exist_ok=True)

    base_msgs = generate_messages(seed=42)
    t0_ns = base_msgs[0][1]

    cases = [
        {"case_id": "normal", "scope": "none", "placement": "none", "duration_s": 0.0, "start_s": 0.0, "end_s": 0.0, "topic": None, "expect_loss": False, "expect_split": False},
        {"case_id": "all_1s_mid", "scope": "all_topics", "placement": "mid", "duration_s": 1.0, "start_s": 25.0, "end_s": 26.0, "topic": None, "expect_loss": True, "expect_split": False},
        {"case_id": "all_10s_mid", "scope": "all_topics", "placement": "mid", "duration_s": 10.0, "start_s": 85.0, "end_s": 95.0, "topic": None, "expect_loss": True, "expect_split": False},
        {"case_id": "all_60s_mid", "scope": "all_topics", "placement": "mid", "duration_s": 60.0, "start_s": 61.0, "end_s": 121.0, "topic": None, "expect_loss": True, "expect_split": True},  # spans 120s split too
        {"case_id": "all_1s_split", "scope": "all_topics", "placement": "split", "duration_s": 1.0, "start_s": 59.5, "end_s": 60.5, "topic": None, "expect_loss": True, "expect_split": True},
        {"case_id": "all_10s_split", "scope": "all_topics", "placement": "split", "duration_s": 10.0, "start_s": 115.0, "end_s": 125.0, "topic": None, "expect_loss": True, "expect_split": True},
        {"case_id": "all_60s_split", "scope": "all_topics", "placement": "split", "duration_s": 60.0, "start_s": 30.0, "end_s": 90.0, "topic": None, "expect_loss": True, "expect_split": True},
        {"case_id": "single_10s_imu", "scope": "single_topic", "placement": "mid", "duration_s": 10.0, "start_s": 15.0, "end_s": 25.0, "topic": "/imu_100hz", "expect_loss": False, "expect_split": False},
        {"case_id": "single_10s_odom", "scope": "single_topic", "placement": "mid", "duration_s": 10.0, "start_s": 140.0, "end_s": 150.0, "topic": "/odom_20hz", "expect_loss": False, "expect_split": False},
    ]
    # Note: make all_60s_mid strictly inside a single file? 60s fits inside a 60s file only if file > 60s; our files are 60s each, so 60s crosses a split boundary.
    # Write truth BEFORE detector runs
    TRUTH_PATH.write_text(json.dumps(cases, indent=2), encoding="utf-8")

    results_by_fmt = {}
    for fmt_name, plugin in [("sqlite3", StoragePlugin.SQLITE3), ("mcap", StoragePlugin.MCAP)]:
        fmt_results = []
        t_start = time.perf_counter()
        for c in cases:
            if c["scope"] == "none":
                msgs = base_msgs
            else:
                msgs = filter_msgs(base_msgs, t0_ns, c["start_s"], c["end_s"], c["topic"])
            bdir = SYNTH_DIR / f"{fmt_name}_{c['case_id']}"
            write_multifile_bag(bdir, msgs, plugin, t0_ns)
            rep = analyze_bag(bdir)
            lws = rep["recorder_loss_windows"]
            hit = any(overlaps(w["start_s"], w["end_s"], c["start_s"], c["end_s"]) for w in lws) if c["scope"] != "none" else (len(lws) > 0)
            split_hit = any(w["touches_split"] for w in lws)
            fmt_results.append({
                "case_id": c["case_id"],
                "scope": c["scope"],
                "placement": c["placement"],
                "duration_s": c["duration_s"],
                "loss_windows": len(lws),
                "detected_loss": hit,
                "touches_split": split_hit,
                "bursty_gaps": rep["bursty_gap_count"],
            })
            if c["case_id"] == "all_10s_split":
                render_timeline_png(rep, OUT_DIR / f"synth_{fmt_name}_10s_split.png")
        wall_s = round(time.perf_counter() - t_start, 3)
        results_by_fmt[fmt_name] = {"wall_time_s": wall_s, "cases": fmt_results}

    # Check parity between sqlite3 and mcap
    parity_diffs = []
    for s_c, m_c in zip(results_by_fmt["sqlite3"]["cases"], results_by_fmt["mcap"]["cases"]):
        if (s_c["loss_windows"], s_c["detected_loss"], s_c["touches_split"], s_c["bursty_gaps"]) != (
            m_c["loss_windows"], m_c["detected_loss"], m_c["touches_split"], m_c["bursty_gaps"]
        ):
            parity_diffs.append({"case_id": s_c["case_id"], "sqlite3": s_c, "mcap": m_c})

    out = {"results": results_by_fmt, "mcap_sqlite3_parity_diffs": parity_diffs}
    (OUT_DIR / "synth_bench.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    run_bench()
