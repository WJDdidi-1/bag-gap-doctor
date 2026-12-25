"""Tests for 0.3.1 startup_quiet, short_silence, --min-loss-duration, and per-topic counts."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from rosbags.rosbag2 import StoragePlugin, Writer
from rosbags.typesys import Stores, get_typestore

from bag_gap_doctor.detector import classify_timestamps


def _write_sqlite_bag(bag_dir: Path, topics: dict[str, list[int]]) -> None:
    t0 = 1_000_000_000_000_000_000
    typestore = get_typestore(Stores.ROS2_HUMBLE)
    msg_type = "std_msgs/msg/Empty"
    payload = typestore.serialize_cdr(typestore.types[msg_type](), msg_type)
    with Writer(bag_dir, version=9, storage_plugin=StoragePlugin.SQLITE3) as w:
        conns = {tp: w.add_connection(tp, msg_type, typestore=typestore) for tp in sorted(topics)}
        all_msgs = sorted((t0 + ts, tp) for tp, tss in topics.items() for ts in tss)
        for ts, tp in all_msgs:
            w.write(conns[tp], ts, payload)


def _grid_range(rate_hz: float, start_s: float, end_s: float) -> list[int]:
    dt = 1.0 / rate_hz
    out = []
    k = 0
    while start_s + k * dt < end_s:
        out.append(int(round((start_s + k * dt) * 1e9)))
        k += 1
    return out


def _drop(tss: list[int], start_s: float, end_s: float) -> list[int]:
    lo = int(round(start_s * 1e9))
    hi = int(round(end_s * 1e9))
    return [t for t in tss if not (lo <= t <= hi)]


def test_startup_quiet_when_topics_wait_3s_to_start():
    # /a and /b emit an initial t=0 message then stay quiet until 3.0s; 8 topics start at 3.05s (8/10 >= 0.8).
    topics = {
        "/a": [0] + _grid_range(20.0, 3.0, 60.0),
        "/b": [0] + _grid_range(15.0, 3.0, 60.0),
    }
    for i in range(8):
        topics[f"/c{i}"] = _grid_range(10.0, 3.05, 60.0)
    rep = classify_timestamps(topics, 0, int(60 * 1e9))
    assert len(rep["startup_quiet_windows"]) == 1
    assert rep["recorder_loss_windows"] == []
    assert rep["short_silence_windows"] == []
    w = rep["startup_quiet_windows"][0]
    assert w["classification"] == "startup_quiet"
    assert w["in_startup"] is True
    assert w["below_min_loss_duration"] is False


def test_true_loss_within_2s_after_all_topics_started_is_recorder_loss():
    # All topics start at 0s, then drop together for 10s starting at 1.5s (<2s after start).
    topics = {
        "/a": _drop(_grid_range(20.0, 0.0, 60.0), 1.5, 11.5),
        "/b": _drop(_grid_range(15.0, 0.02, 60.0), 1.5, 11.5),
        "/c": _drop(_grid_range(10.0, 0.04, 60.0), 1.5, 11.5),
    }
    rep = classify_timestamps(topics, 0, int(60 * 1e9))
    assert rep["startup_quiet_windows"] == []
    assert len(rep["recorder_loss_windows"]) == 1
    w = rep["recorder_loss_windows"][0]
    assert w["in_startup"] is False
    assert w["below_min_loss_duration"] is False


def test_late_starting_topic_separates_startup_quiet_from_later_loss():
    # /a1 and /a2 start at 0s; 8 /b* topics start at 30s (8/10 >= 0.8).
    # Quiet at 5..8s (before /b* start) -> startup_quiet.
    # Quiet at 40..43s (after /b* start) -> recorder_loss.
    topics = {
        "/a1": _drop(_drop(_grid_range(20.0, 0.0, 60.0), 5.0, 8.0), 40.0, 43.0),
        "/a2": _drop(_drop(_grid_range(15.0, 0.01, 60.0), 5.0, 8.0), 40.0, 43.0),
    }
    for i in range(8):
        topics[f"/b{i}"] = _drop(_grid_range(10.0, 30.0, 60.0), 40.0, 43.0)
    rep = classify_timestamps(topics, 0, int(60 * 1e9))
    assert len(rep["startup_quiet_windows"]) == 1
    assert rep["startup_quiet_windows"][0]["start_s"] == pytest.approx(5.0, abs=0.1)
    assert len(rep["recorder_loss_windows"]) == 1
    assert rep["recorder_loss_windows"][0]["start_s"] == pytest.approx(40.0, abs=0.1)


def test_short_silence_default_and_cli_override(tmp_path: Path):
    topics = {
        "/a": _drop(_grid_range(20.0, 0.0, 60.0), 30.0, 30.5),
        "/b": _drop(_grid_range(20.0, 0.01, 60.0), 30.0, 30.5),
        "/c": _drop(_grid_range(20.0, 0.02, 60.0), 30.0, 30.5),
    }
    rep = classify_timestamps(topics, 0, int(60 * 1e9))
    assert rep["recorder_loss_windows"] == []
    assert len(rep["short_silence_windows"]) == 1
    sw = rep["short_silence_windows"][0]
    assert sw["classification"] == "short_silence"
    assert sw["in_startup"] is False
    assert sw["below_min_loss_duration"] is True

    bag = tmp_path / "short_bag"
    _write_sqlite_bag(bag, topics)
    r = subprocess.run(
        [sys.executable, "-m", "bag_gap_doctor", "report", "--json", "--quiet", "--min-loss-duration", "0.3", str(bag)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0
    d = json.loads(r.stdout)
    assert d["min_loss_duration_s"] == 0.3
    assert d["summary"]["recorder_loss_windows"] == 1
    assert d["summary"]["short_silence_windows"] == 0


@pytest.mark.parametrize("dur_s", [1.0, 3.0, 10.0])
def test_long_windows_1s_3s_10s_remain_recorder_loss(dur_s: float):
    topics = {
        "/a": _drop(_grid_range(20.0, 0.0, 60.0), 30.0, 30.0 + dur_s),
        "/b": _drop(_grid_range(20.0, 0.01, 60.0), 30.0, 30.0 + dur_s),
        "/c": _drop(_grid_range(20.0, 0.02, 60.0), 30.0, 30.0 + dur_s),
    }
    rep = classify_timestamps(topics, 0, int(60 * 1e9))
    assert len(rep["recorder_loss_windows"]) == 1
    assert rep["short_silence_windows"] == []
    assert rep["recorder_loss_windows"][0]["below_min_loss_duration"] is False


def test_raw_gaps_in_startup_quiet_not_counted_as_bursty():
    topics = {
        "/a": [0] + _grid_range(20.0, 3.0, 60.0),
        "/b": [0] + _grid_range(15.0, 3.0, 60.0),
    }
    for i in range(8):
        topics[f"/c{i}"] = _grid_range(10.0, 3.05, 60.0)
    rep = classify_timestamps(topics, 0, int(60 * 1e9))
    by_tp = {t["topic"]: t for t in rep["topics"]}
    assert by_tp["/a"]["startup_quiet_count"] == 1
    assert by_tp["/a"]["bursty_gap_count"] == 0
    assert by_tp["/b"]["startup_quiet_count"] == 1
    assert by_tp["/b"]["bursty_gap_count"] == 0


def test_json_schema_and_min_loss_duration_validation(tmp_path: Path):
    topics = {
        "/a": _drop(_grid_range(20.0, 0.0, 60.0), 30.0, 30.5),
        "/b": _drop(_grid_range(20.0, 0.01, 60.0), 30.0, 30.5),
        "/c": _drop(_grid_range(20.0, 0.02, 60.0), 30.0, 30.5),
    }
    bag = tmp_path / "schema_bag"
    _write_sqlite_bag(bag, topics)

    r_ok = subprocess.run(
        [sys.executable, "-m", "bag_gap_doctor", "report", "--json", "--quiet", str(bag)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_ok.returncode == 0
    d = json.loads(r_ok.stdout)
    assert d["schema_version"] == 1
    assert d["min_loss_duration_s"] == 1.0
    assert d["thresholds"]["MIN_LOSS_DURATION_S"] == 1.0
    assert set(["recorder_loss_windows", "startup_quiet_windows", "short_silence_windows", "bursty_source_gaps"]).issubset(
        d["summary"].keys()
    )
    assert d["summary"]["short_silence_windows"] == 1
    for t in d["topics"]:
        assert "startup_quiet_count" in t
        assert "short_silence_count" in t
    for w in d["windows"]:
        if w["kind"] in ("recorder_loss", "startup_quiet", "short_silence"):
            assert "in_startup" in w
            assert "below_min_loss_duration" in w

    for bad in ("0", "-0.5"):
        r_bad = subprocess.run(
            [sys.executable, "-m", "bag_gap_doctor", "report", "--min-loss-duration", bad, str(bag)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_bad.returncode == 2
