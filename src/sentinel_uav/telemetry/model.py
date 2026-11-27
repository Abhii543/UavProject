"""Normalized observations and collector connection states."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

Source = Literal["sitl", "synthetic"]
ConnectionState = Literal[
    "waiting", "active", "initial_timeout", "timed_out", "stopped"
]


@dataclass(frozen=True, slots=True)
class Observation:
    message_type: str
    received_at: datetime
    system_id: int
    component_id: int
    mavlink_version: int
    frame_length: int
    lat_deg: float | None = None
    lon_deg: float | None = None
    altitude_msl_m: float | None = None
    altitude_home_m: float | None = None
    groundspeed_m_s: float | None = None
    source_boot_ms: int | None = None
    mode: str | None = None
    mode_code: int | None = None
    armed: bool | None = None
    battery_voltage_v: float | None = None
    battery_current_a: float | None = None
    battery_remaining_pct: int | None = None


@dataclass(frozen=True, slots=True)
class ReceivedFrame:
    observation: Observation
    raw_frame: bytes


@dataclass(frozen=True, slots=True)
class Transition:
    at: datetime
    previous: ConnectionState | None
    state: ConnectionState
    reason: str
