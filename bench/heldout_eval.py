"""Evaluate detector reports against the held-out manifest.

Match rule (fixed before the run): a truth gap is detected iff some
recorder_loss window overlaps it by >= 50 % of the gap length.
Usage: heldout_eval.py <run_dir> <out_json>
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

RUN = Path(sys.argv[1])
OUT = Path(sys.argv[2])

cases = json.loads((RUN / "heldout_manifest.json").read_text(encoding="utf-8"))
runs = json.loads((RUN / "heldout_runs.json").read_text(encoding="utf-8"))


def load(case_id: str, fmt: str) -> dict:
    return json.loads((RUN / "reports" / f"{fmt}_{case_id}.json").read_text(encoding="utf-8"))


def loss_windows(rep: dict) -> list[dict]:
    return [w for w in rep["windows"] if w["kind"] == "recorder_loss"]


def overlap(a, b) -> float:
    return min(a["end_s"], b["end_s"]) - max(a["start_s"], b["start_s"])


rows = []
for c in cases:
    rep = load(c["case_id"], "sqlite3")
    lws = loss_windows(rep)
    gap = {"start_s": c["gap_start_s"], "end_s": c["gap_end_s"]} if c["gap_start_s"] is not None else None
    matched = [w for w in lws if gap is not None and overlap(w, gap) >= 0.5 * (gap["end_s"] - gap["start_s"])]
    L = c["length_s"]
    expected_active = sum(
        1 for t in rep["topics"] if t["msg_count"] >= 10 and gap is not None and L >= 3.0 * t["expected_dt_s"]
    )
    bursty_at_pause = None
    if c["kind"] == "single":
        bursty_at_pause = any(
            w["kind"] == "bursty_source"
            and w["topics"] == [c["target_topic"]]
            and overlap(w, gap) >= 0.5 * (gap["end_s"] - gap["start_s"])
            for w in rep["windows"]
        )
    mcap = load(c["case_id"], "mcap") if (RUN / "reports" / f"mcap_{c['case_id']}.json").exists() else None
    parity = None
    if mcap is not None:
        key = lambda r: [(w["kind"], round(w["start_s"], 6), round(w["end_s"], 6), tuple(w["topics"])) for w in r["windows"]]
        parity = key(rep) == key(mcap) and rep["summary"] == mcap["summary"]
    rows.append(
        {
            "case_id": c["case_id"],
            "kind": c["kind"],
            "length_s": L,
            "placement": c["placement"],
            "placement_actual": c["placement_actual"],
            "n_topics": len(c["topics"]),
            "natural_overlap": c["natural_overlap"],
            "coincides": c["coincides_with_natural_pause"],
            "truth_crosses_split": c["crosses_split"],
            "loss_windows": len(lws),
            "detected": bool(matched) if gap is not None else None,
            "spurious_loss_windows": (len(lws) - len(matched)) if gap is not None else len(lws),
            "touches_split": matched[0]["touches_split"] if matched else None,
            "expected_active_topics": expected_active,
            "bursty_at_pause": bursty_at_pause,
            "mcap_checked": mcap is not None,
            "mcap_parity": parity,
            "max_gap_s": max((t["gap_threshold_s"] for t in rep["topics"]), default=None),
        }
    )

# ---- cross-topic recall tables -------------------------------------------------------
cross = [r for r in rows if r["kind"] == "cross"]
lengths = sorted({r["length_s"] for r in cross})
placements = ["mid", "at_split", "spanning"]


def recall(rs):
    return round(sum(1 for r in rs if r["detected"]) / len(rs), 4) if rs else None


by_length = {str(L): {"recall": recall([r for r in cross if r["length_s"] == L]), "n": len([r for r in cross if r["length_s"] == L])} for L in lengths}
by_placement = {p: {"recall": recall([r for r in cross if r["placement"] == p]), "n": len([r for r in cross if r["placement"] == p])} for p in placements}
grid = {str(L): {p: recall([r for r in cross if r["length_s"] == L and r["placement"] == p]) for p in placements} for L in lengths}
ge1 = [r for r in cross if r["length_s"] >= 1.0]
recall_ge1 = recall(ge1)
recall_all = recall(cross)

# ---- false positives ----------------------------------------------------------------
normal = [r for r in rows if r["kind"] == "normal"]
single = [r for r in rows if r["kind"] == "single"]
fp_normal = sum(r["loss_windows"] for r in normal)
fp_single = sum(r["loss_windows"] for r in single)
single_no_coinc = [r for r in single if not r["coincides"]]
fp_single_no_coinc = sum(r["loss_windows"] for r in single_no_coinc)
normal_no_overlap = [r for r in normal if not r["natural_overlap"]]
fp_normal_no_overlap = sum(r["loss_windows"] for r in normal_no_overlap)

# ---- split annotation ----------------------------------------------------------------
ts_rows = [r for r in cross if r["touches_split"] is not None]
ts_ok = sum(1 for r in ts_rows if r["touches_split"] == r["truth_crosses_split"])

# ---- parity --------------------------------------------------------------------------
par = [r for r in rows if r["mcap_checked"]]
par_ok = sum(1 for r in par if r["mcap_parity"])

runs_by = {(r["case_id"], r["format"]): r for r in runs}
summary = {
    "n_cases": len(rows),
    "n_cross": len(cross),
    "n_cross_ge_1s": len(ge1),
    "recall_cross_ge_1s": recall_ge1,
    "recall_cross_all_lengths": recall_all,
    "recall_by_length": by_length,
    "recall_by_placement": by_placement,
    "recall_grid_length_x_placement": grid,
    "spurious_loss_windows_cross": sum(r["spurious_loss_windows"] for r in cross),
    "fp_recorder_loss_windows_normal": fp_normal,
    "fp_recorder_loss_windows_normal_no_natural_overlap": fp_normal_no_overlap,
    "n_normal": len(normal),
    "fp_recorder_loss_windows_single": fp_single,
    "fp_recorder_loss_windows_single_not_coinciding": fp_single_no_coinc,
    "n_single": len(single),
    "single_pause_seen_as_bursty": sum(1 for r in single if r["bursty_at_pause"]),
    "touches_split_checked": len(ts_rows),
    "touches_split_correct": ts_ok,
    "mcap_cases_checked": len(par),
    "mcap_parity_ok": par_ok,
    "messages_total_sqlite3": sum(r["messages"] for r in runs if r["format"] == "sqlite3"),
    "analyze_time_s_total": round(sum(r["analyze_s"] for r in runs), 3),
    "pass_line_recall_ge_1s": recall_ge1 is not None and recall_ge1 >= 0.95,
    "pass_line_fp_normal": fp_normal == 0,
    "pass_line_fp_single": fp_single == 0,
}
OUT.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2), encoding="utf-8")

print(json.dumps(summary, indent=2))
print("\nmisses / FP rows:")
for r in rows:
    if (r["kind"] == "cross" and not r["detected"]) or (r["kind"] != "cross" and r["loss_windows"] > 0):
        print("  ", {k: r[k] for k in ("case_id", "kind", "length_s", "placement_actual", "n_topics", "expected_active_topics", "loss_windows", "coincides", "natural_overlap")})
