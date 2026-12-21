"""Injected-gap bench on one real bag: copies it and deletes the messages of a time window
(all topics, or only ``/tf``) with sqlite3, then analyses every copy.

Usage: bench.py <src_bag> <work_dir> <out_json>
<src_bag> must be a single-file sqlite3 rosbag2 with a ``/tf`` topic and longer than 66 s.
Writes <work_dir>/truth.json, the copies under <work_dir>/bench_bags/ and <out_json>.
"""
from __future__ import annotations

import json
import shutil
import sys
import sqlite3
import time
from pathlib import Path

from rosbags.rosbag2 import Reader

from bag_gap_doctor.detector import analyze_bag

WORK = Path(sys.argv[2]).resolve()
SRC_BAG = Path(sys.argv[1]).resolve()
OUT_JSON = Path(sys.argv[3]).resolve()
BENCH_DIR = WORK / "bench_bags"
TRUTH_PATH = WORK / "truth.json"

LENGTHS = [0.1, 1.0, 10.0, 60.0]


def prepare_bench_bags() -> list[dict]:
    if BENCH_DIR.exists():
        shutil.rmtree(BENCH_DIR)
    BENCH_DIR.mkdir(parents=True, exist_ok=True)

    with Reader(SRC_BAG) as reader:
        t0 = reader.start_time
        duration_s = (reader.end_time - reader.start_time) / 1e9

    truth_cases: list[dict] = []
    for dur in LENGTHS:
        # Place the 60 s window at [5.0, 65.0]; shorter windows at [10.0, 10.0 + dur]
        start_s = 5.0 if dur >= 60.0 else 10.0
        end_s = start_s + dur
        assert end_s < duration_s - 1.0, f"Window [{start_s}, {end_s}] exceeds bag duration {duration_s}"

        for scope in ["single_topic", "all_topics"]:
            case_id = f"{scope}_{dur}s"
            dst = BENCH_DIR / case_id
            shutil.copytree(SRC_BAG, dst)
            db_files = sorted(dst.glob("*.db3"))
            assert len(db_files) == 1, f"Expected 1 db3 file, got {len(db_files)}"
            db_path = db_files[0]

            s_ns = t0 + int(start_s * 1e9)
            e_ns = t0 + int(end_s * 1e9)
            conn = sqlite3.connect(db_path)
            cur = conn.cursor()
            if scope == "single_topic":
                cur.execute("SELECT id FROM topics WHERE name = ?", ("/tf",))
                tid = cur.fetchone()[0]
                cur.execute(
                    "DELETE FROM messages WHERE topic_id = ? AND timestamp >= ? AND timestamp <= ?",
                    (tid, s_ns, e_ns),
                )
                target_topics = ["/tf"]
            else:
                cur.execute(
                    "DELETE FROM messages WHERE timestamp >= ? AND timestamp <= ?",
                    (s_ns, e_ns),
                )
                target_topics = ["ALL"]
            deleted = cur.rowcount
            conn.commit()
            conn.close()

            truth_cases.append({
                "case_id": case_id,
                "bag_dir": str(dst),
                "scope": scope,
                "duration_s": dur,
                "start_s": start_s,
                "end_s": end_s,
                "topics": target_topics,
                "deleted_messages": deleted,
                "split_boundary": False,
                "split_note": "source bag has 1 .db3 file; split-boundary cell skipped",
            })

    TRUTH_PATH.write_text(json.dumps(truth_cases, indent=2), encoding="utf-8")
    return truth_cases


def overlaps(a_s: float, a_e: float, b_s: float, b_e: float, min_overlap: float = 0.05) -> bool:
    return (min(a_e, b_e) - max(a_s, b_s)) >= min_overlap


def evaluate() -> dict:
    if not TRUTH_PATH.exists():
        truth_cases = prepare_bench_bags()
    else:
        truth_cases = json.loads(TRUTH_PATH.read_text(encoding="utf-8"))

    t_start = time.perf_counter()

    # 1. Normal, unmodified source bag
    normal_rep = analyze_bag(SRC_BAG)
    normal_loss_windows = len(normal_rep["recorder_loss_windows"])
    false_flags_per_topic = {
        t["topic"]: t["recorder_loss_count"]
        for t in normal_rep["topics"]
        if t["msg_count"] > 0
    }

    # 2. Injected cases
    case_results = []
    for c in truth_cases:
        rep = analyze_bag(c["bag_dir"])
        hit = any(
            overlaps(w["start_s"], w["end_s"], c["start_s"], c["end_s"], min_overlap=min(0.05, c["duration_s"] * 0.5))
            for w in rep["recorder_loss_windows"]
        )
        case_results.append({
            "case_id": c["case_id"],
            "scope": c["scope"],
            "duration_s": c["duration_s"],
            "detected_recorder_loss": hit,
            "recorder_loss_window_count": len(rep["recorder_loss_windows"]),
        })

    wall_s = round(time.perf_counter() - t_start, 3)

    all_ge_1s = [r for r in case_results if r["scope"] == "all_topics" and r["duration_s"] >= 1.0]
    recall_all_ge_1s = sum(1 for r in all_ge_1s if r["detected_recorder_loss"]) / len(all_ge_1s)

    by_len = {}
    for dur in LENGTHS:
        a = [r for r in case_results if r["scope"] == "all_topics" and r["duration_s"] == dur]
        s = [r for r in case_results if r["scope"] == "single_topic" and r["duration_s"] == dur]
        by_len[str(dur)] = {
            "all_topics_recall": sum(1 for r in a if r["detected_recorder_loss"]) / len(a),
            "single_topic_recall": sum(1 for r in s if r["detected_recorder_loss"]) / len(s),
        }

    summary = {
        "normal_recorder_loss_windows": normal_loss_windows,
        "false_flags_per_topic_normal": false_flags_per_topic,
        "recall_all_topics_ge_1s": recall_all_ge_1s,
        "by_length": by_len,
        "cases": case_results,
        "wall_time_s": wall_s,
    }
    print(json.dumps(summary, indent=2))
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    evaluate()
