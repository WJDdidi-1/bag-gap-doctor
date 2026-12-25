"""Tests for AMEND1 startup_quiet >= LOSS_QUIET_FRACTION (80%) rule."""
from __future__ import annotations

from bag_gap_doctor.detector import RECORDER_LOSS, STARTUP_QUIET, classify_timestamps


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


def test_late_starting_minority_does_not_mask_loss():
    # 10 topics start at 0s, 2 topics start at 60s (>=10 msgs each); 10s loss at 20..30s -> recorder_loss.
    topics = {f"/early_{i}": _drop(_grid_range(20.0, 0.0, 120.0), 20.0, 30.0) for i in range(10)}
    for j in range(2):
        topics[f"/late_{j}"] = _grid_range(20.0, 60.0, 120.0)
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    assert rep["startup_quiet_windows"] == []
    assert len(rep["recorder_loss_windows"]) == 1
    w = rep["recorder_loss_windows"][0]
    assert w["classification"] == RECORDER_LOSS
    assert w["in_startup"] is False


def test_documented_limitation_majority_late_starting_masks_loss():
    """Documented limitation: when >=80% of exp_active topics start later (18/20), a true loss is labelled startup_quiet."""
    topics = {f"/early_{i}": _drop(_grid_range(20.0, 0.0, 120.0), 20.0, 30.0) for i in range(2)}
    for j in range(18):
        topics[f"/late_{j}"] = _grid_range(20.0, 100.0, 120.0)
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    assert rep["recorder_loss_windows"] == []
    assert len(rep["startup_quiet_windows"]) == 1
    w = rep["startup_quiet_windows"][0]
    assert w["classification"] == STARTUP_QUIET
    assert w["in_startup"] is True
    assert w["below_min_loss_duration"] is False


def test_startup_fraction_boundary_8_of_10_vs_7_of_9():
    # 8/10 == 0.8 -> startup_quiet
    t10 = {f"/early_{i}": _drop(_grid_range(20.0, 0.0, 120.0), 20.0, 30.0) for i in range(2)}
    for j in range(8):
        t10[f"/late_{j}"] = _grid_range(20.0, 40.0, 120.0)
    r10 = classify_timestamps(t10, 0, int(120 * 1e9))
    assert len(r10["startup_quiet_windows"]) == 1
    assert r10["recorder_loss_windows"] == []
    assert r10["startup_quiet_windows"][0]["in_startup"] is True

    # 7/9 ~= 0.778 < 0.8 -> recorder_loss
    t9 = {f"/early_{i}": _drop(_grid_range(20.0, 0.0, 120.0), 20.0, 30.0) for i in range(2)}
    for j in range(7):
        t9[f"/late_{j}"] = _grid_range(20.0, 40.0, 120.0)
    r9 = classify_timestamps(t9, 0, int(120 * 1e9))
    assert r9["startup_quiet_windows"] == []
    assert len(r9["recorder_loss_windows"]) == 1
    assert r9["recorder_loss_windows"][0]["in_startup"] is False


def test_documented_limitation_small_bag_4_of_6_is_recorder_loss():
    """Documented limitation: in a 6-topic bag where 2 start at 0s (quiet 0..5s) and 4 start at 5.5s, 4/6 < 0.8 -> recorder_loss."""
    topics = {
        "/early_0": [0] + _grid_range(20.0, 5.0, 60.0),
        "/early_1": [0] + _grid_range(20.0, 5.0, 60.0),
    }
    for j in range(4):
        topics[f"/late_{j}"] = _grid_range(20.0, 5.5, 60.0)
    rep = classify_timestamps(topics, 0, int(60 * 1e9))
    assert rep["startup_quiet_windows"] == []
    assert len(rep["recorder_loss_windows"]) == 1
    assert rep["recorder_loss_windows"][0]["in_startup"] is False


def test_five_topic_late_start_3of5_is_recorder_loss():
    # A, B start at 0s (gap 20..30s); C-E start at 35s -> 3/5 = 0.6 < 0.8 -> recorder_loss.
    topics = {
        "/a": _drop(_grid_range(20.0, 0.0, 60.0), 20.0, 30.0),
        "/b": _drop(_grid_range(20.0, 0.01, 60.0), 20.0, 30.0),
        "/c": _grid_range(20.0, 35.0, 60.0),
        "/d": _grid_range(20.0, 35.0, 60.0),
        "/e": _grid_range(20.0, 35.0, 60.0),
    }
    rep = classify_timestamps(topics, 0, int(60 * 1e9))
    assert rep["startup_quiet_windows"] == []
    assert len(rep["recorder_loss_windows"]) == 1
    assert rep["recorder_loss_windows"][0]["in_startup"] is False


def test_first_message_exactly_at_window_end_counts_as_unstarted():
    """Boundary: a first message that lands exactly on the window end was not published inside
    the window, so the topic counts as unstarted (same convention as the quiet test). Two early
    topics drop 20..30 s and resume at 30.05 s; eight late topics first publish at that same
    instant, so the window ends there: 8/10 = 0.8 -> startup_quiet."""
    topics = {
        "/early_0": _drop(_grid_range(20.0, 0.0, 60.0), 20.0, 30.0),
        "/early_1": _drop(_grid_range(20.0, 0.0, 60.0), 20.0, 30.0),
    }
    for j in range(8):
        topics[f"/late_{j}"] = _grid_range(20.0, 30.05, 60.0)
    rep = classify_timestamps(topics, 0, int(60 * 1e9))
    assert rep["recorder_loss_windows"] == []
    assert len(rep["startup_quiet_windows"]) == 1
    w = rep["startup_quiet_windows"][0]
    assert w["end_s"] == 30.05
    assert w["expected_active_topics"] == 10
    assert w["in_startup"] is True
