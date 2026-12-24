"""Tests pinning documented limitations of CORE_EDGE_DT_MULT = 1.5 sub-window gating.

Each test below documents current observed behavior of the edge-tolerance gate
(not desired ideal behavior) so future changes to the gate are explicit.
"""
from __future__ import annotations

from bag_gap_doctor.detector import RECORDER_LOSS, classify_timestamps


def _grid(rate_hz: float, duration_s: float, phase_s: float = 0.0) -> list[int]:
    dt = 1.0 / rate_hz
    out = []
    k = 0
    while phase_s + k * dt < duration_s:
        out.append(int(round((phase_s + k * dt) * 1e9)))
        k += 1
    return out


def _drop(tss: list[int], start_s: float, end_s: float) -> list[int]:
    lo = int(round(start_s * 1e9))
    hi = int(round(end_s * 1e9))
    return [t for t in tss if not (lo <= t <= hi)]


def test_documented_limitation_n8_wide_stagger_natural_pause_not_reported():
    """Documented limitation: widely staggered 3-of-3 natural pause (>1.5*expected_dt edge) is not reported."""
    topics = {
        "/a": _drop(_grid(20.0, 120.0), 29.0, 32.5),
        "/b": _drop(_grid(15.0, 120.0), 30.0, 32.0),
        "/c": _drop(_grid(10.0, 120.0), 30.5, 31.9),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    assert rep["recorder_loss_windows"] == []


def test_documented_limitation_pr4_slow_interarrival_within_edge_tol_still_reports():
    """Documented limitation: 2-topic pause + 3rd-topic long gap starting within 1.5*period of edge still reports."""
    topics = {
        "/a": _drop(_grid(20.0, 120.0), 29.9, 36.1),
        "/b": _drop(_grid(15.0, 120.0), 29.9, 36.1),
        "/slow": _drop(_grid(1.0, 120.0, 0.3), 31.3, 36.3),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    lws = rep["recorder_loss_windows"]
    assert len(lws) == 1
    assert lws[0]["classification"] == RECORDER_LOSS
    assert 5.5 <= (lws[0]["end_s"] - lws[0]["start_s"]) <= 6.1


def test_documented_limitation_pr5_slow_interarrival_beyond_edge_tol_not_reported():
    """Documented limitation: same 2-topic pause when 3rd-topic gap starts >1.5*period inside edge is not reported."""
    topics = {
        "/a": _drop(_grid(20.0, 120.0), 29.9, 36.1),
        "/b": _drop(_grid(15.0, 120.0), 29.9, 36.1),
        "/slow": _drop(_grid(1.0, 120.0, 0.85), 31.9, 36.4),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    assert rep["recorder_loss_windows"] == []


def test_documented_limitation_adj3_two_adjacent_losses_inside_slow_pause_both_missed():
    """Documented limitation: two adjacent ~1 s true losses inside longer slow-topic pauses are both missed."""
    topics = {
        "/s1": _drop(_grid(1.0, 120.0, 0.3), 30.0, 33.0),
        "/s2": _drop(_grid(1.0, 120.0, 0.6), 30.0, 33.0),
        "/f": _drop(_drop(_grid(20.0, 120.0, 0.0), 30.0, 31.0), 31.2, 32.2),
        "/g": _drop(_drop(_grid(20.0, 120.0, 0.0), 30.0, 31.0), 31.2, 32.2),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    assert rep["recorder_loss_windows"] == []


def test_documented_limitation_pr3_fast_loss_inside_slow_natural_pauses_not_reported():
    """Documented limitation: ~1 s fast-topic true loss nested inside two slow topics' natural pauses is not reported."""
    topics = {
        "/f": _drop(_grid(20.0, 120.0, 0.0), 30.0, 31.0),
        "/g": _drop(_grid(20.0, 120.0, 0.0), 30.0, 31.0),
        "/s1": _drop(_grid(1.0, 120.0, 0.3), 30.0, 33.0),
        "/s2": _drop(_grid(1.0, 120.0, 0.6), 30.0, 33.0),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    assert rep["recorder_loss_windows"] == []
