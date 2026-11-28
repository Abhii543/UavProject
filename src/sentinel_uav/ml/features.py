"""Versioned application-layer features over committed gateway observations."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from math import ceil
from statistics import fmean, median

WINDOW_SECONDS = 30
FEATURE_SCHEMA = 1
MIN_OBSERVATIONS = 8

_MESSAGES = frozenset(
    ("HEARTBEAT", "GLOBAL_POSITION_INT", "SYS_STATUS", "BATTERY_STATUS")
)
_TIMING_FEATURES = (
    "message_rate_hz",
    "heartbeat_rate_hz",
    "position_fraction",
    "power_fraction",
    "median_interarrival_ms",
    "p95_interarrival_ms",
    "max_observed_heartbeat_gap_s",
)
PROFILE_FEATURES = {
    "synthetic": _TIMING_FEATURES,
    "sitl-signed": (
        *_TIMING_FEATURES,
        "mean_signed_frame_bytes",
        "p95_signed_frame_bytes",
    ),
}


@dataclass(frozen=True, slots=True)
class WindowObservation:
    at: datetime
    message_type: str
    frame_length: int | None = None


@dataclass(frozen=True, slots=True)
class FeatureWindow:
    profile: str
    start: datetime
    end: datetime
    names: tuple[str, ...]
    values: tuple[float, ...]
    observation_count: int


def extract_window(
    profile: str, start: datetime, observations: Sequence[WindowObservation]
) -> FeatureWindow | None:
    """Compute one full window from one securely attributed run and profile.

    Timestamps come from gateway observations. Interarrival and heartbeat gap
    features describe committed application records, never network packets.
    Heartbeat gaps include the observed silence at both window edges.
    """
    names = PROFILE_FEATURES.get(profile)
    if names is None or start.utcoffset() is None:
        return None
    start = start.astimezone(UTC)
    end = start + timedelta(seconds=WINDOW_SECONDS)
    samples = sorted(
        (
            row
            for row in observations
            if row.at.utcoffset() is not None and start <= row.at < end
        ),
        key=lambda row: row.at,
    )
    count = len(samples)
    if count < MIN_OBSERVATIONS or any(
        row.message_type not in _MESSAGES for row in samples
    ):
        return None

    counts = Counter(row.message_type for row in samples)
    gaps_ms = [(b.at - a.at).total_seconds() * 1000 for a, b in pairwise(samples)]
    heartbeat_times = (
        start,
        *(row.at for row in samples if row.message_type == "HEARTBEAT"),
        end,
    )
    values: tuple[float, ...] = (
        count / WINDOW_SECONDS,
        counts["HEARTBEAT"] / WINDOW_SECONDS,
        counts["GLOBAL_POSITION_INT"] / count,
        (counts["BATTERY_STATUS"] + counts["SYS_STATUS"]) / count,
        median(gaps_ms),
        _nearest_rank(gaps_ms, 0.95),
        max((b - a).total_seconds() for a, b in pairwise(heartbeat_times)),
    )
    if profile == "sitl-signed":
        lengths = [
            float(row.frame_length)
            for row in samples
            if row.frame_length is not None and 25 <= row.frame_length <= 280
        ]
        if len(lengths) != count:
            return None
        values = (*values, fmean(lengths), _nearest_rank(lengths, 0.95))
    return FeatureWindow(profile, start, end, names, values, count)


def _nearest_rank(values: Sequence[float], fraction: float) -> float:
    return sorted(values)[ceil(len(values) * fraction) - 1]
