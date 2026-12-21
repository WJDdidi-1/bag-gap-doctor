"""bag-gap-doctor: post-recording gap diagnosis for ROS 2 bags (sqlite3 and MCAP)."""
from .detector import (
    BURSTY_SOURCE,
    RECORDER_LOSS,
    BagReadError,
    analyze_bag,
    classify_timestamps,
)

SCHEMA_VERSION = 1

__all__ = [
    "BURSTY_SOURCE",
    "RECORDER_LOSS",
    "SCHEMA_VERSION",
    "BagReadError",
    "analyze_bag",
    "classify_timestamps",
]
