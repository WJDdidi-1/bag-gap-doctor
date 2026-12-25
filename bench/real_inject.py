"""Inject all-topic losses of known length into copies of a sqlite3 rosbag2 and check detection.

Usage: python bench/real_inject.py <bag_dir> <tmp_dir> <bag-gap-doctor executable>

For each of 10 s, 3 s and 1 s, two positions are used: the middle of the recording and 20 %
from its start (for a multi-file bag the first split boundary replaces the 20 % position for
the 10 s window). A copy of the bag is made per window, every message whose receive timestamp
falls inside the window is deleted, and the tool is run on the copy. The injected loss counts
as detected when a ``recorder_loss`` window covers at least half of the injected window and is
at most three times as long. One JSON line is printed; ``fastest_hz`` says which bag can
support the 1 s tier (a bag whose fastest expected-active topic is below 2 Hz cannot).
The original bag is only read.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path


def overlap(a_s: float, a_e: float, b_s: float, b_e: float) -> float:
    return min(a_e, b_e) - max(a_s, b_s)


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__, file=sys.stderr)
        return 2
    src = Path(sys.argv[1]).resolve()
    tmp_root = Path(sys.argv[2]).resolve()
    cli_bin = sys.argv[3]

    orig = subprocess.run([cli_bin, "report", "--json", "--quiet", str(src)], capture_output=True, text=True, check=True)
    orig_rep = json.loads(orig.stdout)
    splits = orig_rep.get("split_boundaries_s", [])
    fastest_hz = max(
        (1.0 / t["expected_dt_s"] for t in orig_rep["topics"] if t["expected_dt_s"] > 0 and t["msg_count"] >= 10),
        default=0.0,
    )

    min_ts, max_ts = None, None
    for db in sorted(src.glob("*.db3")):
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        row = con.execute("SELECT MIN(timestamp), MAX(timestamp) FROM messages").fetchone()
        con.close()
        if row and row[0] is not None:
            min_ts = row[0] if min_ts is None else min(min_ts, row[0])
            max_ts = row[1] if max_ts is None else max(max_ts, row[1])
    total_s = (max_ts - min_ts) / 1e9

    results = []
    for dur_s in (10.0, 3.0, 1.0):
        positions = [("mid", 0.5 * total_s - dur_s / 2.0), ("p20", 0.2 * total_s - dur_s / 2.0)]
        if splits and dur_s == 10.0:
            positions[1] = ("split", splits[0] - dur_s / 2.0)
        for tag, ws in positions:
            ws = max(1.0, min(ws, total_s - dur_s - 1.0))
            we = ws + dur_s
            dst = tmp_root / f"inj_{src.name}_{int(dur_s)}s_{tag}"
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
            lo_ns = min_ts + int(round(ws * 1e9))
            hi_ns = min_ts + int(round(we * 1e9))
            deleted = 0
            for db in sorted(dst.glob("*.db3")):
                con = sqlite3.connect(str(db))
                cur = con.cursor()
                cur.execute("DELETE FROM messages WHERE timestamp >= ? AND timestamp <= ?", (lo_ns, hi_ns))
                deleted += cur.rowcount
                con.commit()
                con.close()
            res = subprocess.run([cli_bin, "report", "--json", "--quiet", str(dst)], capture_output=True, text=True, check=False)
            shutil.rmtree(dst)
            if res.returncode not in (0, 1):
                results.append({"dur_s": dur_s, "pos": tag, "error": f"exit={res.returncode}"})
                continue
            rep = json.loads(res.stdout)
            losses = [w for w in rep["windows"] if w["kind"] == "recorder_loss"]
            matched = [
                w for w in losses
                if overlap(w["start_s"], w["end_s"], ws, we) >= 0.5 * dur_s
                and (w["end_s"] - w["start_s"]) <= 3.0 * dur_s
            ]
            results.append({
                "dur_s": dur_s,
                "pos": tag,
                "inject_s": [round(ws, 3), round(we, 3)],
                "deleted": deleted,
                "detected": bool(matched),
                "matched": [[round(w["start_s"], 3), round(w["end_s"], 3)] for w in matched],
            })
    print(json.dumps({"bag": src.name, "fastest_hz": round(fastest_hz, 2), "splits": len(splits), "runs": results}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
