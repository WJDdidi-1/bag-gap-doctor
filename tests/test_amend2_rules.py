"""Tests for core sub-window re-check, edge tolerance, and baseline parity."""
from __future__ import annotations

import random

import pytest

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


def test_n6_two_fast_pause_with_slow_interarrival_is_not_loss():
    topics = {
        "/a": _drop(_grid(20.0, 120.0), 29.9, 32.1),
        "/b": _drop(_grid(15.0, 120.0), 29.9, 32.1),
        "/slow": _drop(_grid(4.0, 120.0), 30.2, 31.2),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    assert rep["recorder_loss_windows"] == []


def test_three_topic_loss_staggered_t1():
    topics = {
        "/slow": _drop(_grid(1.5, 120.0, 0.1), 28.0, 38.0),
        "/mid": _drop(_grid(5.0, 120.0, 0.02), 28.0, 38.0),
        "/fast": _drop(_grid(25.0, 120.0, 0.01), 28.0, 38.0),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9), split_boundaries_s=[32.0])
    lws = rep["recorder_loss_windows"]
    assert len(lws) == 1
    assert lws[0]["classification"] == RECORDER_LOSS
    assert lws[0]["expected_active_topics"] == 3
    assert lws[0]["quiet_expected_active_topics"] == 3
    assert lws[0]["touches_split"] is True


def test_three_topic_loss_shuffled_timestamps_o1():
    base = {
        "/slow": _drop(_grid(1.5, 120.0, 0.1), 28.0, 38.0),
        "/mid": _drop(_grid(5.0, 120.0, 0.02), 28.0, 38.0),
        "/fast": _drop(_grid(25.0, 120.0, 0.01), 28.0, 38.0),
    }
    rng = random.Random(7)
    shuffled = {}
    for k, v in base.items():
        lst = list(v)
        rng.shuffle(lst)
        shuffled[k] = lst

    rep_base = classify_timestamps(base, 0, int(120 * 1e9))
    rep_shuf = classify_timestamps(shuffled, 0, int(120 * 1e9))
    assert len(rep_shuf["recorder_loss_windows"]) == 1
    assert rep_shuf["recorder_loss_windows"][0]["start_s"] == pytest.approx(
        rep_base["recorder_loss_windows"][0]["start_s"], abs=1e-6
    )
    assert rep_shuf["recorder_loss_windows"][0]["end_s"] == pytest.approx(
        rep_base["recorder_loss_windows"][0]["end_s"], abs=1e-6
    )


def test_three_topic_loss_duplicated_timestamps_d1():
    base = {
        "/slow": _drop(_grid(1.5, 120.0, 0.1), 28.0, 38.0),
        "/mid": _drop(_grid(5.0, 120.0, 0.02), 28.0, 38.0),
        "/fast": _drop(_grid(25.0, 120.0, 0.01), 28.0, 38.0),
    }
    duped = {}
    for k, v in base.items():
        out = []
        for idx, t in enumerate(v):
            out.append(t)
            if idx % 3 == 0:
                out.append(t)
        duped[k] = out

    rep_base = classify_timestamps(base, 0, int(120 * 1e9))
    rep_duped = classify_timestamps(duped, 0, int(120 * 1e9))
    assert len(rep_duped["recorder_loss_windows"]) == 1
    assert rep_duped["recorder_loss_windows"][0]["start_s"] == pytest.approx(
        rep_base["recorder_loss_windows"][0]["start_s"], abs=1e-6
    )
    assert rep_duped["recorder_loss_windows"][0]["end_s"] == pytest.approx(
        rep_base["recorder_loss_windows"][0]["end_s"], abs=1e-6
    )


def test_s1_split_boundary_in_trimmed_edge_marks_touches_split():
    topics = {
        "/slow": _drop(_grid(1.5, 120.0, 0.1), 28.0, 38.0),
        "/mid": _drop(_grid(5.0, 120.0, 0.02), 28.0, 38.0),
        "/fast": _drop(_grid(25.0, 120.0, 0.01), 28.0, 38.0),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9), split_boundaries_s=[27.37])
    lws = rep["recorder_loss_windows"]
    assert len(lws) == 1
    assert lws[0]["touches_split"] is True
    assert lws[0]["start_s"] >= 27.95
    assert lws[0]["end_s"] <= 38.05


def test_three_of_three_simultaneous_natural_pause_reports_loss():
    topics = {
        "/a": _drop(_grid(20.0, 120.0), 30.0, 32.0),
        "/b": _drop(_grid(15.0, 120.0), 30.0, 32.0),
        "/c": _drop(_grid(10.0, 120.0), 30.0, 32.0),
    }
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    lws = rep["recorder_loss_windows"]
    assert len(lws) == 1
    assert lws[0]["classification"] == RECORDER_LOSS


@pytest.mark.parametrize(
    "name,topics",
    [
        (
            "N3_3of5",
            {
                "/a": _drop(_grid(20.0, 120.0), 29.9, 32.0),
                "/b": _drop(_grid(15.0, 120.0), 30.1, 32.1),
                "/c": _drop(_grid(10.0, 120.0), 30.2, 31.9),
                "/d": _grid(30.0, 120.0, 0.003),
                "/e": _grid(50.0, 120.0, 0.007),
            },
        ),
        (
            "N4_3of4",
            {
                "/a": _drop(_grid(20.0, 120.0), 29.9, 32.0),
                "/b": _drop(_grid(15.0, 120.0), 30.1, 32.1),
                "/c": _drop(_grid(10.0, 120.0), 30.2, 31.9),
                "/d": _grid(30.0, 120.0, 0.003),
            },
        ),
        (
            "N5_2of3",
            {
                "/a": _drop(_grid(20.0, 120.0), 30.0, 33.0),
                "/b": _drop(_grid(15.0, 120.0), 30.0, 33.0),
                "/c": _grid(10.0, 120.0),
            },
        ),
        (
            "P1_single_3tp",
            {
                "/a": _drop(_grid(20.0, 120.0), 30.0, 35.0),
                "/b": _grid(15.0, 120.0, 0.01),
                "/c": _grid(10.0, 120.0, 0.02),
            },
        ),
        (
            "P2_single_2tp",
            {
                "/a": _drop(_grid(20.0, 120.0), 30.0, 40.0),
                "/b": _grid(15.0, 120.0, 0.01),
            },
        ),
    ],
)
def test_n3_n4_n5_and_single_pause_not_reported(name, topics):
    rep = classify_timestamps(topics, 0, int(120 * 1e9))
    assert rep["recorder_loss_windows"] == [], name


def test_two_and_four_plus_topic_baseline_parity():
    t2 = {
        "/slow": _drop(_grid(2.0, 120.0, 0.2), 40.0, 42.0),
        "/fast": _drop(_grid(20.0, 120.0, 0.01), 40.0, 42.0),
    }
    t4 = {
        "/a": _drop(_grid(1.5, 120.0, 0.2), 50.0, 55.0),
        "/b": _drop(_grid(10.0, 120.0, 0.04), 50.0, 55.0),
        "/c": _drop(_grid(20.0, 120.0, 0.01), 50.0, 55.0),
        "/d": _drop(_grid(50.0, 120.0, 0.007), 50.0, 55.0),
    }
    t5 = {
        "/a": _drop(_grid(1.5, 120.0, 0.2), 50.0, 55.0),
        "/b": _drop(_grid(10.0, 120.0, 0.04), 50.0, 55.0),
        "/c": _drop(_grid(20.0, 120.0, 0.01), 50.0, 55.0),
        "/d": _drop(_grid(30.0, 120.0, 0.003), 50.0, 55.0),
        "/e": _drop(_grid(50.0, 120.0, 0.007), 50.0, 55.0),
    }
    for case in (t2, t4, t5):
        rep = classify_timestamps(case, 0, int(120 * 1e9))
        assert len(rep["recorder_loss_windows"]) == 1
