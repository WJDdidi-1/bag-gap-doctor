"""Regression tests for three-topic recorder_loss dilution."""
from __future__ import annotations

from bag_gap_doctor.detector import RECORDER_LOSS, classify_timestamps


def _grid(rate_hz: float, duration_s: float, phase_s: float = 0.0) -> list[int]:
    dt = 1.0 / rate_hz
    t = phase_s
    out = []
    while t < duration_s:
        out.append(int(round(t * 1e9)))
        t += dt
    return out


def _drop(tss: list[int], start_s: float, end_s: float) -> list[int]:
    lo = int(round(start_s * 1e9))
    hi = int(round(end_s * 1e9))
    return [t for t in tss if not (lo <= t <= hi)]


def test_three_topic_loss_with_staggered_pre_gap_messages_is_detected():
    # Slow topic (1.5 Hz) has its last pre-loss message >0.08 s before the fast topic (25 Hz),
    # creating a >=0.08 s 2-topic prefix before the 10 s 3-topic silent core.
    topics = {
        "/slow": _drop(_grid(1.5, 120.0, phase_s=0.1), 28.0, 38.0),
        "/mid": _drop(_grid(5.0, 120.0, phase_s=0.02), 28.0, 38.0),
        "/fast": _drop(_grid(25.0, 120.0, phase_s=0.01), 28.0, 38.0),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9), split_boundaries_s=[32.0])
    lws = rep["recorder_loss_windows"]
    assert len(lws) == 1
    assert lws[0]["classification"] == RECORDER_LOSS
    assert lws[0]["expected_active_topics"] == 3
    assert lws[0]["quiet_expected_active_topics"] == 3
    assert lws[0]["touches_split"] is True


def test_two_of_three_natural_pause_with_active_third_is_not_loss():
    topics = {
        "/a": _drop(_grid(20.0, 120.0), 30.0, 40.0),
        "/b": _drop(_grid(15.0, 120.0), 30.0, 40.0),
        "/c": _grid(10.0, 120.0),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    assert rep["recorder_loss_windows"] == []
