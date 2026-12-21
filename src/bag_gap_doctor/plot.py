from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def render_timeline_png(report: dict, out_png: str | Path) -> Path:
    out_path = Path(out_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    topics = [t["topic"] for t in report["topics"] if t["msg_count"] > 0]
    rel_ts = report.get("_rel_ts") or {}
    duration_s = report["duration_s"]

    fig_h = max(3.5, 0.55 * len(topics) + 1.5)
    fig, ax = plt.subplots(figsize=(12, fig_h))

    for y, tp in enumerate(topics):
        tss = rel_ts.get(tp, [])
        # Downsample scatter for huge bags while preserving all gaps
        if len(tss) > 4000:
            step = max(1, len(tss) // 4000)
            tss_plot = tss[::step]
        else:
            tss_plot = tss
        ax.scatter(tss_plot, [y] * len(tss_plot), s=4, color="#2563eb", alpha=0.65, linewidths=0)

    # Bursty-source gaps in light red/orange
    topic_y = {tp: i for i, tp in enumerate(topics)}
    for bw in report.get("bursty_windows", []):
        tp = bw["topics"][0]
        if tp in topic_y:
            y = topic_y[tp]
            ax.hlines(y, bw["start_s"], bw["end_s"], colors="#f97316", linewidth=3.5, alpha=0.8)

    # Recorder-loss windows in red across all affected topic rows
    for lw in report.get("recorder_loss_windows", []):
        ax.axvspan(lw["start_s"], lw["end_s"], color="#dc2626", alpha=0.22)
        for tp in lw["topics"]:
            if tp in topic_y:
                ax.hlines(topic_y[tp], lw["start_s"], lw["end_s"], colors="#dc2626", linewidth=4.5)

    # Split boundaries as vertical dashed lines
    for sb in report.get("split_boundaries_s", []):
        ax.axvline(sb, color="#111827", linestyle="--", linewidth=1.3, alpha=0.85)

    ax.set_yticks(range(len(topics)))
    ax.set_yticklabels(topics, fontsize=8)
    ax.set_xlim(0, max(duration_s, 1.0))
    ax.set_xlabel("Time since bag start (s)")
    ax.set_title(
        f"{Path(report['bag_dir']).name} | loss_windows={len(report['recorder_loss_windows'])}, "
        f"bursty={report['bursty_gap_count']}, splits={len(report.get('split_boundaries_s', []))}"
    )
    ax.grid(axis="x", linestyle=":", alpha=0.4)
    fig.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)
    return out_path
