"""Command-line interface: ``bag-gap-doctor report <bag> [...]``.

Exit codes (fixed):
  0  nothing triggered: no ``--fail-on`` condition met.
  1  the ``--fail-on`` condition is met.
  2  usage error, the bag cannot be read, or the ``--plot`` PNG cannot be written.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import logging
import math
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION
from .detector import (
    BURSTY_SOURCE,
    EXP_ACTIVE_MIN_COUNT,
    EXP_ACTIVE_MULT,
    LOSS_QUIET_FRACTION,
    MAD_MULT,
    MIN_GAP_S,
    MIN_LOSS_DURATION_S,
    RATE_MULT,
    RECORDER_LOSS,
    SHORT_SILENCE,
    SPLIT_TOLERANCE_S,
    STARTUP_QUIET,
    BagReadError,
    analyze_bag,
)

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2

TOOL_VERSION = "0.3.1"


def format_table(report: dict[str, Any]) -> str:
    startup_wins = report.get("startup_quiet_windows", [])
    short_wins = report.get("short_silence_windows", [])
    min_loss = report.get("min_loss_duration_s", MIN_LOSS_DURATION_S)
    lines = [
        f"Bag: {report['bag_dir']} (duration={report['duration_s']:.2f}s, "
        f"topics={report['active_topics']}/{report['advertised_topics']} active, "
        f"splits={len(report.get('split_boundaries_s', []))})",
        f"Recorder-loss windows: {len(report['recorder_loss_windows'])} | "
        f"Startup-quiet windows: {len(startup_wins)} | "
        f"Short-silence windows: {len(short_wins)} | "
        f"Bursty-source gaps: {report['bursty_gap_count']} "
        f"(min_loss_duration={min_loss:.2f}s; windows < {min_loss:.2f}s are not labelled recorder_loss)",
        "",
        f"{'Topic':34s} {'Msgs':>6s} {'ExpDt':>8s} {'Thresh':>8s} {'Raw':>4s} {'Loss':>4s} {'Start':>5s} {'Short':>5s} {'Bursty':>6s}",
        "-" * 88,
    ]
    for t in report["topics"]:
        lines.append(
            f"{t['topic'][:34]:34s} {t['msg_count']:6d} "
            f"{t['expected_dt_s']:7.3f}s {t['gap_threshold_s']:7.3f}s "
            f"{t['raw_gap_count']:4d} {t['recorder_loss_count']:4d} "
            f"{t.get('startup_quiet_count', 0):5d} {t.get('short_silence_count', 0):5d} {t['bursty_gap_count']:6d}"
        )
    for label, wins in (
        ("Recorder-loss windows:", report["recorder_loss_windows"]),
        ("Startup-quiet windows:", startup_wins),
        ("Short-silence windows:", short_wins),
    ):
        if wins:
            lines.append(f"\n{label}")
            for w in wins:
                split_tag = f" [SPLIT@{w['split_boundary_s']:.3f}s]" if w.get("touches_split") else ""
                lines.append(
                    f"  [{w['start_s']:.3f}s .. {w['end_s']:.3f}s] dur={w['duration_s']:.3f}s "
                    f"quiet={w['quiet_expected_active_topics']}/{w['expected_active_topics']} "
                    f"topics={w['topics']}{split_tag}"
                )
    return "\n".join(lines)


def _touches_split(start_s: float, end_s: float, boundaries: list[float]) -> tuple[bool, float | None]:
    """Same rule as the detector: a split boundary within SPLIT_TOLERANCE_S of the window."""
    matched = next(
        (sb for sb in boundaries if (start_s - SPLIT_TOLERANCE_S) <= sb <= (end_s + SPLIT_TOLERANCE_S)),
        None,
    )
    return matched is not None, matched


def build_json_report(report: dict[str, Any]) -> dict[str, Any]:
    """Public JSON schema (``schema_version`` 1)."""
    boundaries = list(report.get("split_boundaries_s", []))
    startup_wins = report.get("startup_quiet_windows", [])
    short_wins = report.get("short_silence_windows", [])
    windows: list[dict[str, Any]] = []
    for kind, src_list in (
        (RECORDER_LOSS, report["recorder_loss_windows"]),
        (STARTUP_QUIET, startup_wins),
        (SHORT_SILENCE, short_wins),
    ):
        for w in src_list:
            windows.append(
                {
                    "kind": kind,
                    "start_s": w["start_s"],
                    "end_s": w["end_s"],
                    "duration_s": w["duration_s"],
                    "touches_split": bool(w.get("touches_split")),
                    "split_boundary_s": w.get("split_boundary_s"),
                    "topics": list(w["topics"]),
                    "expected_active_topics": w["expected_active_topics"],
                    "quiet_expected_active_topics": w["quiet_expected_active_topics"],
                    "in_startup": bool(w.get("in_startup")),
                    "below_min_loss_duration": bool(w.get("below_min_loss_duration")),
                }
            )
    for w in report["bursty_windows"]:
        touches, matched = _touches_split(w["start_s"], w["end_s"], boundaries)
        windows.append(
            {
                "kind": BURSTY_SOURCE,
                "start_s": w["start_s"],
                "end_s": w["end_s"],
                "duration_s": w["duration_s"],
                "touches_split": touches,
                "split_boundary_s": matched,
                "topics": list(w["topics"]),
            }
        )
    windows.sort(key=lambda w: (w["start_s"], w["end_s"], w["kind"]))

    n_loss = len(report["recorder_loss_windows"])
    n_startup = len(startup_wins)
    n_short = len(short_wins)
    n_bursty = len(report["bursty_windows"])
    message_count = sum(int(t["msg_count"]) for t in report["topics"])
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": {"name": "bag-gap-doctor", "version": TOOL_VERSION},
        "bag_dir": report["bag_dir"],
        "storage": report.get("storage"),
        # rosbags reports start=INT64_MAX, end=0 for a bag without messages
        "duration_s": report["duration_s"] if message_count else 0.0,
        "message_count": message_count,
        "advertised_topics": report["advertised_topics"],
        "active_topics": report["active_topics"],
        "split_boundaries_s": boundaries,
        "min_loss_duration_s": report.get("min_loss_duration_s", MIN_LOSS_DURATION_S),
        "thresholds": {
            "MIN_GAP_S": MIN_GAP_S,
            "RATE_MULT": RATE_MULT,
            "MAD_MULT": MAD_MULT,
            "EXP_ACTIVE_MIN_COUNT": EXP_ACTIVE_MIN_COUNT,
            "EXP_ACTIVE_MULT": EXP_ACTIVE_MULT,
            "LOSS_QUIET_FRACTION": LOSS_QUIET_FRACTION,
            "SPLIT_TOLERANCE_S": SPLIT_TOLERANCE_S,
            "MIN_LOSS_DURATION_S": MIN_LOSS_DURATION_S,
        },
        "summary": {
            "recorder_loss_windows": n_loss,
            "startup_quiet_windows": n_startup,
            "short_silence_windows": n_short,
            "bursty_source_gaps": n_bursty,
        },
        "windows": windows,
        "topics": report["topics"],
    }


def fail_condition_met(json_report: dict[str, Any], fail_on: str | None) -> bool:
    summary = json_report["summary"]
    if fail_on == "loss":
        return summary["recorder_loss_windows"] > 0
    if fail_on == "any":
        return (
            summary["recorder_loss_windows"]
            + summary["startup_quiet_windows"]
            + summary["short_silence_windows"]
            + summary["bursty_source_gaps"]
        ) > 0
    return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bag-gap-doctor",
        description="Post-recording gap diagnosis for ROS 2 bags (sqlite3 or MCAP), no ROS 2 install needed. "
        "Exit codes: 0 = nothing triggered; 1 = --fail-on condition met; 2 = usage error or unreadable bag.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    rep = sub.add_parser("report", help="Analyze a rosbag2 directory (or a single .db3/.mcap file)")
    rep.add_argument("bag", help="Path to a rosbag2 directory or storage file")
    rep.add_argument("--json", action="store_true", help="Print the JSON report (schema_version 1) to stdout")
    rep.add_argument("--plot", dest="plot_out", default="", metavar="OUT_PNG", help="Also write a timeline PNG")
    rep.add_argument("--quiet", action="store_true", help="Suppress the human-readable table and status lines")
    rep.add_argument(
        "--min-loss-duration",
        type=float,
        default=MIN_LOSS_DURATION_S,
        help="Minimum duration in seconds for a multi-topic quiet window to be labelled recorder_loss (default: 1.0)",
    )
    rep.add_argument(
        "--fail-on",
        choices=["loss", "any"],
        default=None,
        help="Exit 1 when recorder_loss windows are found (loss) or when any window is found (any)",
    )
    return parser


@contextlib.contextmanager
def _silence_matplotlib_notice() -> Generator[None, None, None]:
    """Keep Matplotlib's one-time notice off stderr under ``--quiet``.

    The first time Matplotlib runs in a HOME / MPLCONFIGDIR without a font cache it logs
    "Matplotlib is building the font cache; this may take a moment." (INFO) from its
    ``matplotlib.font_manager`` logger, at import time. ``--quiet`` promises no status output,
    so that logger is disabled while the plot module is imported and the PNG is rendered.
    Errors still propagate and are reported on stderr.
    """
    font_manager_log = logging.getLogger("matplotlib.font_manager")
    was_disabled = font_manager_log.disabled
    font_manager_log.disabled = True
    try:
        yield
    finally:
        font_manager_log.disabled = was_disabled


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    def status(msg: str) -> None:
        if not args.quiet:
            print(msg, file=sys.stderr if args.json else sys.stdout)

    if not math.isfinite(args.min_loss_duration) or args.min_loss_duration <= 0:
        print("bag-gap-doctor: error: --min-loss-duration must be > 0", file=sys.stderr)
        return EXIT_USAGE

    try:
        report = analyze_bag(args.bag, min_loss_duration_s=args.min_loss_duration)
    except BagReadError as exc:
        print(f"bag-gap-doctor: error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    if args.plot_out:
        # matplotlib is imported lazily so that a text-only report does not pay for it
        try:
            with _silence_matplotlib_notice() if args.quiet else contextlib.nullcontext():
                from .plot import render_timeline_png

                png_path = render_timeline_png(report, args.plot_out)
        except Exception as exc:  # noqa: BLE001 - an output path we cannot write is a usage error
            print(f"bag-gap-doctor: error: cannot write PNG {args.plot_out!r}: {exc!r}", file=sys.stderr)
            return EXIT_USAGE
        status(f"PNG written to: {png_path}")

    json_report = build_json_report(report)
    if args.json:
        # stdout carries exactly one JSON document; the human table goes to stderr unless quiet
        print(json.dumps(json_report, indent=2))
        if not args.quiet:
            print(format_table(report), file=sys.stderr)
    elif not args.quiet:
        print(format_table(report))

    return EXIT_FAIL if fail_condition_met(json_report, args.fail_on) else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
