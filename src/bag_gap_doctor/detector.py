"""Gap detection and classification for ROS 2 bags.

``analyze_bag`` reads a rosbag2 bag (sqlite3 or MCAP) and passes the timestamps to
``classify_timestamps``, the bag-independent part, which is unit-tested on
hand-built timestamp sequences. The threshold constants below are frozen: they
were fixed after the first evaluation round, and the CLI always uses them.
"""
from __future__ import annotations

import bisect
import statistics
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml
from rosbags.rosbag2 import Reader

# frozen after the first evaluation round
MIN_GAP_S = 0.08
RATE_MULT = 3.0
MAD_MULT = 3.0
EXP_ACTIVE_MIN_COUNT = 10
EXP_ACTIVE_MULT = 3.0
LOSS_QUIET_FRACTION = 0.8
SPLIT_TOLERANCE_S = 0.5
CORE_EDGE_DT_MULT = 1.5
MIN_LOSS_DURATION_S = 1.0

RECORDER_LOSS = "recorder_loss"
STARTUP_QUIET = "startup_quiet"
SHORT_SILENCE = "short_silence"
BURSTY_SOURCE = "bursty_source"


@dataclass
class TopicStats:
    topic: str
    msg_count: int
    median_dt_s: float
    mad_dt_s: float
    count_rate_dt_s: float
    expected_dt_s: float
    gap_threshold_s: float
    raw_gap_count: int
    recorder_loss_count: int
    bursty_gap_count: int
    startup_quiet_count: int = 0
    short_silence_count: int = 0


@dataclass
class GapWindow:
    start_s: float
    end_s: float
    duration_s: float
    classification: str  # "recorder_loss", "startup_quiet", "short_silence", or "bursty_source"
    topics: list[str]
    expected_active_topics: int
    quiet_expected_active_topics: int
    touches_split: bool = False
    split_boundary_s: float | None = None
    in_startup: bool = False
    below_min_loss_duration: bool = False


def read_split_boundaries(bag_path: Path, t0_ns: int) -> list[float]:
    meta_path = bag_path / "metadata.yaml"
    if not meta_path.exists():
        return []
    meta = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
    info = meta.get("rosbag2_bagfile_information") or {}
    files = info.get("files") or []
    if len(files) <= 1:
        return []
    boundaries: list[float] = []
    sorted_files = sorted(
        files,
        key=lambda f: int((f.get("starting_time") or {}).get("nanoseconds_since_epoch", 0)),
    )
    for idx in range(1, len(sorted_files)):
        st_ns = int((sorted_files[idx].get("starting_time") or {}).get("nanoseconds_since_epoch", 0))
        boundaries.append(round((st_ns - t0_ns) / 1e9, 6))
    return boundaries


def classify_timestamps(
    ts_by_topic: dict[str, list[int]],
    start_time_ns: int,
    end_time_ns: int,
    split_boundaries_s: list[float] | None = None,
    min_gap_s: float = MIN_GAP_S,
    rate_mult: float = RATE_MULT,
    min_loss_duration_s: float = MIN_LOSS_DURATION_S,
) -> dict[str, Any]:
    """Pure classifier: the bag-independent part that runs after the bag read."""
    if split_boundaries_s is None:
        split_boundaries_s = []

    t0 = start_time_ns
    duration_s = max((end_time_ns - start_time_ns) / 1e9, 1e-9)

    topic_stats: dict[str, TopicStats] = {}
    raw_gaps_by_topic: dict[str, list[tuple[float, float]]] = {}
    rel_ts_by_topic: dict[str, list[float]] = {}

    for topic in sorted(ts_by_topic):
        tss = sorted(ts_by_topic[topic])
        n = len(tss)
        if n < 2:
            topic_stats[topic] = TopicStats(
                topic=topic,
                msg_count=n,
                median_dt_s=0.0,
                mad_dt_s=0.0,
                count_rate_dt_s=duration_s if n == 1 else 0.0,
                expected_dt_s=duration_s if n == 1 else 0.0,
                gap_threshold_s=0.0,
                raw_gap_count=0,
                recorder_loss_count=0,
                bursty_gap_count=0,
            )
            raw_gaps_by_topic[topic] = []
            rel_ts_by_topic[topic] = [(t - t0) / 1e9 for t in tss]
            continue

        rel = [(t - t0) / 1e9 for t in tss]
        rel_ts_by_topic[topic] = rel
        dts = [rel[i + 1] - rel[i] for i in range(n - 1)]
        med = statistics.median(dts)
        mad = statistics.median([abs(x - med) for x in dts])
        count_dt = duration_s / n
        expected_dt = max(med + MAD_MULT * mad, count_dt)
        gap_thresh = max(min_gap_s, rate_mult * expected_dt)

        gaps: list[tuple[float, float]] = []
        for i, dt in enumerate(dts):
            if dt > gap_thresh:
                gaps.append((rel[i], rel[i + 1]))
        raw_gaps_by_topic[topic] = gaps
        topic_stats[topic] = TopicStats(
            topic=topic,
            msg_count=n,
            median_dt_s=round(med, 6),
            mad_dt_s=round(mad, 6),
            count_rate_dt_s=round(count_dt, 6),
            expected_dt_s=round(expected_dt, 6),
            gap_threshold_s=round(gap_thresh, 6),
            raw_gap_count=len(gaps),
            recorder_loss_count=0,
            bursty_gap_count=0,
        )

    all_events: list[tuple[float, int, str]] = []
    for topic, gaps in raw_gaps_by_topic.items():
        for s, e in gaps:
            all_events.append((s, 1, topic))
            all_events.append((e, -1, topic))
    all_events.sort(key=lambda x: (x[0], x[1]))

    active_quiet: set[str] = set()
    candidate_windows: list[tuple[float, float, list[str]]] = []
    prev_t: float | None = None
    for t, delta, topic in all_events:
        if prev_t is not None and t > prev_t and len(active_quiet) >= 2:
            candidate_windows.append((prev_t, t, sorted(active_quiet)))
        if delta == 1:
            active_quiet.add(topic)
        else:
            active_quiet.discard(topic)
        prev_t = t

    merged_windows: list[tuple[float, float, set[str]]] = []
    for s, e, tset in candidate_windows:
        if e - s < min_gap_s:
            continue
        if merged_windows and s <= merged_windows[-1][1] + 1e-6:
            ps, pe, pt = merged_windows[-1]
            merged_windows[-1] = (ps, max(pe, e), pt | set(tset))
        else:
            merged_windows.append((s, e, set(tset)))

    def _eval_window(win_s: float, win_e: float, win_qtopics: set[str]) -> tuple[bool, list[str], int]:
        win_dur = win_e - win_s
        win_exp_active = [
            tp for tp, st in topic_stats.items()
            if st.msg_count >= EXP_ACTIVE_MIN_COUNT and win_dur >= EXP_ACTIVE_MULT * st.expected_dt_s
        ]
        eps = 1e-6
        win_quiet_exp = 0
        for tp in win_exp_active:
            rel = rel_ts_by_topic[tp]
            # O(log N) binary search instead of linear scan so runtime scales linearly at 70k+ msgs
            idx = bisect.bisect_right(rel, win_s + eps)
            if idx >= len(rel) or rel[idx] >= (win_e - eps):
                win_quiet_exp += 1
        win_is_loss = (
            len(win_qtopics) >= 2
            and len(win_exp_active) >= 2
            and win_quiet_exp >= 2
            and (win_quiet_exp / len(win_exp_active)) >= LOSS_QUIET_FRACTION
        )
        return win_is_loss, win_exp_active, win_quiet_exp

    recorder_loss_windows: list[GapWindow] = []
    startup_quiet_windows: list[GapWindow] = []
    short_silence_windows: list[GapWindow] = []
    first_rel_ts = {tp: rel[0] for tp, rel in rel_ts_by_topic.items() if rel}
    for s, e, qtopics in merged_windows:
        is_loss, exp_active, quiet_exp = _eval_window(s, e, qtopics)
        win_s, win_e, win_qtopics = s, e, qtopics
        if not is_loss:
            # A staggered pre/post-loss message on one topic can merge a >=min_gap_s
            # partial-overlap edge into the full-overlap core, diluting quiet_exp/exp_active
            # (e.g., 2/3 < 0.8 in 3-topic bags). Re-check unmerged candidate sub-windows whose
            # edges stay within CORE_EDGE_DT_MULT * max(expected_dt_s) of the merged window.
            max_dt = max(topic_stats[tp].expected_dt_s for tp in qtopics)
            edge_tol = CORE_EDGE_DT_MULT * max_dt
            cores = sorted(
                (
                    (cs, ce, set(ctset))
                    for cs, ce, ctset in candidate_windows
                    if cs >= s - 1e-6
                    and ce <= e + 1e-6
                    and ce - cs >= min_gap_s
                    and (cs - s) <= edge_tol
                    and (e - ce) <= edge_tol
                ),
                key=lambda item: item[1] - item[0],
                reverse=True,
            )
            for cs, ce, ctset in cores:
                c_is_loss, c_exp_active, c_quiet_exp = _eval_window(cs, ce, ctset)
                if c_is_loss:
                    is_loss = True
                    exp_active = c_exp_active
                    quiet_exp = c_quiet_exp
                    win_s, win_e, win_qtopics = cs, ce, ctset
                    # Only take the longest passing core sub-window; a second shorter
                    # loss inside the same merged window is not split out.
                    break

        if is_loss:
            dur = win_e - win_s
            matched_split = next(
                (sb for sb in split_boundaries_s if (s - SPLIT_TOLERANCE_S) <= sb <= (e + SPLIT_TOLERANCE_S)),
                None,
            )
            # Startup period: at least 80% (LOSS_QUIET_FRACTION) of expected-active topics
            # have not yet emitted their first message by the end of the window.
            not_started = sum(
                1 for tp in exp_active
                if tp in first_rel_ts and first_rel_ts[tp] >= win_e - 1e-9
            )
            in_startup = (not_started / len(exp_active)) >= LOSS_QUIET_FRACTION if exp_active else False
            below_min = dur < min_loss_duration_s
            if in_startup:
                win_cls = STARTUP_QUIET
                target_list = startup_quiet_windows
            elif below_min:
                win_cls = SHORT_SILENCE
                target_list = short_silence_windows
            else:
                win_cls = RECORDER_LOSS
                target_list = recorder_loss_windows

            target_list.append(
                GapWindow(
                    start_s=round(win_s, 6),
                    end_s=round(win_e, 6),
                    duration_s=round(dur, 6),
                    classification=win_cls,
                    topics=sorted(win_qtopics),
                    expected_active_topics=len(exp_active),
                    quiet_expected_active_topics=quiet_exp,
                    touches_split=matched_split is not None,
                    split_boundary_s=matched_split,
                    in_startup=in_startup,
                    below_min_loss_duration=below_min,
                )
            )

    def _overlaps_any(gs: float, ge: float, windows: list[GapWindow]) -> bool:
        return any(min(ge, w.end_s) - max(gs, w.start_s) > 0.01 for w in windows)

    bursty_windows: list[GapWindow] = []
    for topic, gaps in raw_gaps_by_topic.items():
        for s, e in gaps:
            if _overlaps_any(s, e, recorder_loss_windows):
                topic_stats[topic].recorder_loss_count += 1
            elif _overlaps_any(s, e, short_silence_windows):
                topic_stats[topic].short_silence_count += 1
            elif _overlaps_any(s, e, startup_quiet_windows):
                topic_stats[topic].startup_quiet_count += 1
            else:
                topic_stats[topic].bursty_gap_count += 1
                bursty_windows.append(
                    GapWindow(
                        start_s=round(s, 6),
                        end_s=round(e, 6),
                        duration_s=round(e - s, 6),
                        classification="bursty_source",
                        topics=[topic],
                        expected_active_topics=1,
                        quiet_expected_active_topics=1,
                    )
                )

    return {
        "bag_dir": "",
        "duration_s": round(duration_s, 6),
        "advertised_topics": len(topic_stats),
        "active_topics": sum(1 for st in topic_stats.values() if st.msg_count > 0),
        "split_boundaries_s": split_boundaries_s,
        "min_loss_duration_s": min_loss_duration_s,
        "recorder_loss_windows": [asdict(w) for w in recorder_loss_windows],
        "startup_quiet_windows": [asdict(w) for w in startup_quiet_windows],
        "short_silence_windows": [asdict(w) for w in short_silence_windows],
        "bursty_gap_count": len(bursty_windows),
        "bursty_windows": [asdict(w) for w in bursty_windows],
        "topics": [asdict(st) for st in topic_stats.values()],
        "_rel_ts": rel_ts_by_topic,
    }


class BagReadError(Exception):
    """The path is not a readable rosbag2 directory or storage file."""


def detect_storage_id(bag_path: Path) -> str:
    """"sqlite3" / "mcap" from the storage files present (annotation only, no effect on detection)."""
    names = [bag_path.name] if bag_path.is_file() else [p.name for p in bag_path.iterdir()]
    if any(n.lower().endswith(".db3") for n in names):
        return "sqlite3"
    if any(n.lower().endswith(".mcap") for n in names):
        return "mcap"
    return "unknown"


def analyze_bag(
    bag_dir: str | Path,
    min_gap_s: float = MIN_GAP_S,
    rate_mult: float = RATE_MULT,
    min_loss_duration_s: float = MIN_LOSS_DURATION_S,
) -> dict[str, Any]:
    """Read a rosbag2 directory (sqlite3 or MCAP) and classify its gaps.

    ``min_gap_s`` / ``rate_mult`` are accepted for backwards compatibility;
    the frozen defaults are what the CLI uses.
    Raises ``BagReadError`` when the bag cannot be read.
    """
    bag_path = Path(bag_dir)
    try:
        with Reader(bag_path) as reader:
            t0 = reader.start_time
            t1 = reader.end_time
            ts_by_topic: dict[str, list[int]] = {c.topic: [] for c in reader.connections}
            for conn, ts, _ in reader.messages():
                ts_by_topic.setdefault(conn.topic, []).append(ts)
    except Exception as exc:  # noqa: BLE001 - any failure means "bag unreadable" for the CLI
        raise BagReadError(f"cannot read rosbag2 bag {bag_path}: {exc!r}") from exc

    split_boundaries_s = read_split_boundaries(bag_path, t0)
    report = classify_timestamps(
        ts_by_topic,
        t0,
        t1,
        split_boundaries_s,
        min_gap_s=min_gap_s,
        rate_mult=rate_mult,
        min_loss_duration_s=min_loss_duration_s,
    )
    report["bag_dir"] = str(bag_path)
    try:
        report["storage"] = detect_storage_id(bag_path)
    except OSError:  # pragma: no cover - defensive
        report["storage"] = "unknown"
    return report
