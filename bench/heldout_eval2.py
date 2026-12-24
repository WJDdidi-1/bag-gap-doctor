"""Evaluate detector directly on bags produced by heldout_gen2.py.

Usage: heldout_eval2.py <run_dir> <out_json>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from bag_gap_doctor.cli import build_json_report
from bag_gap_doctor.detector import analyze_bag

RUN = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2]).resolve()

cases = json.loads((RUN / "heldout_manifest.json").read_text(encoding="utf-8"))


def overlap(a: dict, b: dict) -> float:
    return min(a["end_s"], b["end_s"]) - max(a["start_s"], b["start_s"])


rows = []
for c in cases:
    bag_dir = RUN / "bags" / f"sqlite3_{c['case_id']}"
    rep = build_json_report(analyze_bag(bag_dir))
    lws = [w for w in rep["windows"] if w["kind"] == "recorder_loss"]
    gap = {"start_s": c["gap_start_s"], "end_s": c["gap_end_s"]} if c["gap_start_s"] is not None else None
    matched = [w for w in lws if gap is not None and overlap(w, gap) >= 0.5 * (gap["end_s"] - gap["start_s"])]

    mcap_dir = RUN / "bags" / f"mcap_{c['case_id']}"
    mcap_parity = None
    if mcap_dir.exists():
        mcap_rep = build_json_report(analyze_bag(mcap_dir))
        key = lambda r: [(w["kind"], round(w["start_s"], 6), round(w["end_s"], 6), tuple(w["topics"])) for w in r["windows"]]
        mcap_parity = key(rep) == key(mcap_rep) and rep["summary"] == mcap_rep["summary"]

    rows.append({
        "case_id": c["case_id"],
        "group": c.get("group", "main"),
        "kind": c["kind"],
        "subkind": c["subkind"],
        "n_topics": len(c["topics"]),
        "length_s": c["length_s"],
        "overlap_count": c["overlap_count"],
        "detected": bool(matched) if gap is not None else None,
        "loss_windows": len(lws),
        "mcap_parity": mcap_parity,
    })

main_rows = [r for r in rows if r["group"] == "main"]
extra_rows = [r for r in rows if r["group"] == "neg_extra"]

cross_ge1 = [r for r in main_rows if r["kind"] == "cross" and r["length_s"] >= 1.0]
cross_short = [r for r in main_rows if r["kind"] == "cross" and r["length_s"] < 1.0]
normal = [r for r in main_rows if r["kind"] == "normal"]
single = [r for r in main_rows if r["kind"] == "single"]


def bucket_stats(rs: list[dict]) -> dict:
    det = sum(1 for r in rs if r["detected"])
    return {"detected": det, "total": len(rs), "recall": round(det / len(rs), 4) if rs else None}


def extra_neg_bucket(subkind: str) -> dict:
    sub = [r for r in extra_rows if r["subkind"] == subkind]
    return {
        "cases": len(sub),
        "cases_with_loss": sum(1 for r in sub if r["loss_windows"] > 0),
        "loss_windows": sum(r["loss_windows"] for r in sub),
    }


mcap_rows = [r for r in main_rows if r["mcap_parity"] is not None]
summary = {
    "n_cases": len(main_rows),
    "recall_ge1_by_ntopics": {
        "2": bucket_stats([r for r in cross_ge1 if r["n_topics"] == 2]),
        "3": bucket_stats([r for r in cross_ge1 if r["n_topics"] == 3]),
        "4+": bucket_stats([r for r in cross_ge1 if r["n_topics"] >= 4]),
        "all": bucket_stats(cross_ge1),
    },
    "recall_short_0.3_0.9s": bucket_stats(cross_short),
    "fp_normal_overlap_2ofN": {
        "cases": len([r for r in normal if r["overlap_count"] == 2]),
        "loss_windows": sum(r["loss_windows"] for r in normal if r["overlap_count"] == 2),
    },
    "fp_normal_overlap_3ofN": {
        "cases": len([r for r in normal if r["overlap_count"] >= 3]),
        "loss_windows": sum(r["loss_windows"] for r in normal if r["overlap_count"] >= 3),
    },
    "fp_single_pause": {
        "cases": len(single),
        "loss_windows": sum(r["loss_windows"] for r in single),
    },
    "mcap_cases_checked": len(mcap_rows),
    "mcap_parity_ok": sum(1 for r in mcap_rows if r["mcap_parity"]),
    "misses_ge1": [r["case_id"] for r in cross_ge1 if not r["detected"]],
    "extra_negatives": {
        "n_cases": len(extra_rows),
        "2of3_slow_lt_1_2hz": extra_neg_bucket("extra_neg_2of3_slow"),
        "2ofN_stagger_0.5_1.0s": extra_neg_bucket("extra_neg_2ofN_stagger"),
        "3of3_tight_lt_0.08s": extra_neg_bucket("extra_neg_3of3_tight"),
        "4of5_simultaneous": extra_neg_bucket("extra_neg_4of5"),
    },
}

OUT.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2), encoding="utf-8")
print(json.dumps(summary, indent=2))
