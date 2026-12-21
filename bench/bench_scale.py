"""Scale bench: repeats a source bag 1 / 2 / 5 / 10 times into one sqlite3 bag (10 ms apart)
and times the detector on each.

Usage: bench_scale.py <src_bag> <work_dir> <out_json>
Writes the scaled bags under <work_dir>/scale_bags/ and scale_bench.json next to <out_json>
(the name of <out_json> itself is not used).
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from rosbags.rosbag2 import Reader, StoragePlugin, Writer
from rosbags.typesys import Stores, get_typestore

from bag_gap_doctor.detector import analyze_bag

WORK = Path(sys.argv[2]).resolve()
SRC_BAG = Path(sys.argv[1]).resolve()
OUT_JSON = Path(sys.argv[3]).resolve()
SCALE_DIR = WORK / "scale_bags"


def build_scaled_bag(mult: int) -> tuple[Path, int]:
    out_dir = SCALE_DIR / f"scaled_{mult}x"
    if out_dir.exists():
        shutil.rmtree(out_dir)

    with Reader(SRC_BAG) as reader:
        t0 = reader.start_time
        span = (reader.end_time - reader.start_time) + 10_000_000  # +10ms between repeats
        raw_msgs = [(conn.topic, conn.msgtype, ts, raw) for conn, ts, raw in reader.messages()]
        conns_info = {c.topic: c.msgtype for c in reader.connections}

    typestore = get_typestore(Stores.ROS2_HUMBLE)
    total = 0
    with Writer(out_dir, version=9, storage_plugin=StoragePlugin.SQLITE3) as w:
        w_conns = {tp: w.add_connection(tp, mt, typestore=typestore) for tp, mt in conns_info.items()}
        for k in range(mult):
            offset = k * span
            for tp, _, ts, raw in raw_msgs:
                w.write(w_conns[tp], ts + offset, raw)
                total += 1
    return out_dir, total


def main() -> None:
    if SCALE_DIR.exists():
        shutil.rmtree(SCALE_DIR)
    SCALE_DIR.mkdir(parents=True, exist_ok=True)

    rows = []
    for mult in [1, 2, 5, 10]:
        bdir, n_msgs = build_scaled_bag(mult)
        t0 = time.perf_counter()
        rep = analyze_bag(bdir)
        wall_s = time.perf_counter() - t0
        sec_per_10k = (wall_s / n_msgs) * 10_000.0
        rows.append({
            "mult": f"{mult}x",
            "messages": n_msgs,
            "wall_time_s": round(wall_s, 4),
            "sec_per_10k_msgs": round(sec_per_10k, 4),
            "loss_windows": len(rep["recorder_loss_windows"]),
        })

    (OUT_JSON.parent / "scale_bench.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
