"""bag-gap-doctor: post-recording gap diagnosis for ROS 2 bags (sqlite3 and MCAP)."""
from .detector import (
    BURSTY_SOURCE,
    MIN_LOSS_DURATION_S,
    RECORDER_LOSS,
    SHORT_SILENCE,
    STARTUP_QUIET,
    BagReadError,
    analyze_bag,
    classify_timestamps,
)

SCHEMA_VERSION = 1

__all__ = [
    "BURSTY_SOURCE",
    "MIN_LOSS_DURATION_S",
    "RECORDER_LOSS",
    "SCHEMA_VERSION",
    "SHORT_SILENCE",
    "STARTUP_QUIET",
    "BagReadError",
    "analyze_bag",
    "classify_timestamps",
]
