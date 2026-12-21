"""Classifier unit tests on hand-built timestamp sequences (no bag files)."""
from __future__ import annotations

import random

import pytest

from bag_gap_doctor.detector import (
    BURSTY_SOURCE,
    EXP_ACTIVE_MIN_COUNT,
    EXP_ACTIVE_MULT,
    LOSS_QUIET_FRACTION,
    MAD_MULT,
    MIN_GAP_S,
    RATE_MULT,
    RECORDER_LOSS,
    classify_timestamps,
)

T0 = 1_000_000_000_000_000_000  # ns


def periodic(rate_hz: float, duration_s: float, rng: random.Random | None = None, jitter: float = 0.0):
    """Timestamps (ns) of a periodic topic with optional Gaussian jitter (fraction of dt)."""
    dt = 1.0 / rate_hz
    out = []
    k = 0
    while k * dt < duration_s:
        step = rng.gauss(0.0, jitter * dt) if (rng is not None and jitter > 0) else 0.0
        out.append(T0 + int((k * dt + step) * 1e9))
        k += 1
    return out


def without_window(tss, start_s: float, end_s: float):
    return [t for t in tss if not (T0 + int(start_s * 1e9) <= t <= T0 + int(end_s * 1e9))]


def base_topics(duration_s: float = 60.0, jitter: float = 0.02, seed: int = 7):
    rng = random.Random(seed)
    return {
        "/imu_100hz": periodic(100, duration_s, rng, jitter),
        "/cam_30hz": periodic(30, duration_s, rng, jitter),
        "/scan_10hz": periodic(10, duration_s, rng, jitter),
        "/diag_2hz": periodic(2, duration_s, rng, jitter),
    }


def classify(topics, duration_s: float = 60.0, splits=None):
    return classify_timestamps(topics, T0, T0 + int(duration_s * 1e9), splits or [])


def test_frozen_constants():
    assert MIN_GAP_S == 0.08
    assert RATE_MULT == 3.0
    assert MAD_MULT == 3.0
    assert EXP_ACTIVE_MIN_COUNT == 10
    assert EXP_ACTIVE_MULT == 3.0
    assert LOSS_QUIET_FRACTION == 0.8


def test_normal_has_no_windows():
    rep = classify(base_topics())
    assert rep["recorder_loss_windows"] == []
    assert rep["bursty_windows"] == []
    assert rep["advertised_topics"] == 4 and rep["active_topics"] == 4


def test_single_topic_pause_is_bursty_source():
    topics = base_topics()
    topics["/cam_30hz"] = without_window(topics["/cam_30hz"], 20.0, 30.0)  # one topic silent 10 s
    rep = classify(topics)
    assert rep["recorder_loss_windows"] == []
    assert len(rep["bursty_windows"]) == 1
    bw = rep["bursty_windows"][0]
    assert bw["classification"] == BURSTY_SOURCE
    assert bw["topics"] == ["/cam_30hz"]
    assert bw["start_s"] <= 20.0 and bw["end_s"] >= 30.0


@pytest.mark.parametrize("gap_s", [0.5, 1.0, 2.0, 5.0, 10.0, 30.0])
def test_cross_topic_simultaneous_silence_is_recorder_loss(gap_s):
    topics = {tp: without_window(tss, 25.0, 25.0 + gap_s) for tp, tss in base_topics(duration_s=80.0).items()}
    rep = classify(topics, duration_s=80.0)
    assert len(rep["recorder_loss_windows"]) == 1
    lw = rep["recorder_loss_windows"][0]
    assert lw["classification"] == RECORDER_LOSS
    # the 2 Hz topic (raw-gap threshold 1.5 s) only joins the window once the gap exceeds 1.5 s
    assert set(lw["topics"]) <= set(topics) and len(lw["topics"]) >= 2
    if gap_s >= 2.0:
        assert sorted(lw["topics"]) == sorted(topics)
    assert lw["quiet_expected_active_topics"] == lw["expected_active_topics"] or gap_s < 2.0
    assert lw["touches_split"] is False
    assert lw["start_s"] <= 25.0 + 1e-3 and lw["end_s"] >= 25.0 + gap_s - 1e-3


def test_two_of_five_quiet_is_not_loss():
    """LOSS_QUIET_FRACTION = 0.8: only 2 of 5 expected-active topics quiet is not recorder loss."""
    topics = base_topics()
    topics["/gps_5hz"] = periodic(5, 60.0)
    for tp in ("/imu_100hz", "/cam_30hz"):
        topics[tp] = without_window(topics[tp], 20.0, 25.0)
    rep = classify(topics)
    assert rep["recorder_loss_windows"] == []
    assert len(rep["bursty_windows"]) == 2


def test_split_boundary_is_annotated():
    def bag(gap_center: float):
        topics = {tp: without_window(tss, gap_center - 2.5, gap_center + 2.5) for tp, tss in base_topics().items()}
        return classify(topics, splits=[30.0])

    at_split = bag(30.0)["recorder_loss_windows"][0]
    assert at_split["touches_split"] is True and at_split["split_boundary_s"] == 30.0
    mid = bag(15.0)["recorder_loss_windows"][0]
    assert mid["touches_split"] is False and mid["split_boundary_s"] is None


def test_fewer_than_two_topics_never_loss():
    topics = {"/only": without_window(periodic(50, 60.0), 10.0, 40.0)}
    rep = classify(topics)
    assert rep["recorder_loss_windows"] == []
    assert rep["advertised_topics"] == 1
    assert len(rep["bursty_windows"]) == 1


def test_empty_bag():
    rep = classify({})
    assert rep["recorder_loss_windows"] == [] and rep["bursty_windows"] == []
    assert rep["advertised_topics"] == 0 and rep["active_topics"] == 0
    assert rep["topics"] == []


def test_low_count_topics_are_not_expected_active():
    """EXP_ACTIVE_MIN_COUNT = 10: topics with fewer than 10 messages cannot vote for recorder loss."""
    topics = base_topics()
    # two sparse topics (5 messages each) share a 10 s hole; the dense topics keep publishing
    sparse = [T0 + int(x * 1e9) for x in (0.0, 5.0, 25.0, 40.0, 55.0)]
    topics["/sparse_a"] = sparse
    topics["/sparse_b"] = list(sparse)
    for tp in ("/imu_100hz", "/cam_30hz"):
        topics[tp] = without_window(topics[tp], 5.0, 15.0)
    rep = classify(topics)
    assert rep["recorder_loss_windows"] == []


def test_sub_threshold_gap_is_ignored():
    topics = base_topics()
    for tp in ("/imu_100hz", "/cam_30hz"):
        topics[tp] = without_window(topics[tp], 20.0, 20.0 + MIN_GAP_S / 2)
    rep = classify(topics)
    assert rep["recorder_loss_windows"] == [] and rep["bursty_windows"] == []


def test_overlapping_natural_pauses_are_reported_as_recorder_loss():
    """Known limitation, pinned on purpose: this is what the frozen heuristic does, not what we want.

    Three topics that genuinely stop publishing over the same window (e.g. a driver pausing
    several sensors at once) leave the same trace in a bag as a recorder drop, so one
    recorder_loss window is reported with 3/3 quiet topics. The zero
    false-positive count of the held-out set therefore holds only where natural pauses of
    different topics do not overlap; that generator excluded overlaps. Changing this needs a
    new rule, not a threshold tweak.
    """
    base = periodic(20, 60.0)  # identical timestamps on all three topics, as from one driver tick
    topics = {f"/sensor_{name}": without_window(list(base), 10.0, 20.0) for name in ("a", "b", "c")}
    rep = classify(topics)
    assert len(rep["recorder_loss_windows"]) == 1
    lw = rep["recorder_loss_windows"][0]
    assert sorted(lw["topics"]) == sorted(topics)
    assert lw["quiet_expected_active_topics"] == lw["expected_active_topics"] == 3
    assert rep["bursty_windows"] == []


def test_windows_sorted_and_counts_consistent():
    topics = {tp: without_window(tss, 25.0, 30.0) for tp, tss in base_topics().items()}
    topics["/cam_30hz"] = without_window(topics["/cam_30hz"], 45.0, 50.0)  # extra single-topic pause
    rep = classify(topics)
    assert [w["classification"] for w in rep["recorder_loss_windows"]] == [RECORDER_LOSS]
    assert rep["bursty_gap_count"] == len(rep["bursty_windows"]) == 1
    for t in rep["topics"]:
        if t["topic"] == "/cam_30hz":
            assert t["raw_gap_count"] == 2 and t["recorder_loss_count"] == 1 and t["bursty_gap_count"] == 1
