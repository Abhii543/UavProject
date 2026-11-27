"""Values shared by the gateway, verifier and secure storage."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sentinel_uav.telemetry.model import Observation

Profile = Literal["sitl-signed", "sitl-unsigned-dev", "synthetic"]


@dataclass(frozen=True, slots=True)
class Registration:
    gateway_id: str
    uav_id: str
    fingerprint: str
    profile: Profile
    expires_at: datetime
    system_id: int
    component_id: int
    link_id: int
    key_id: str | None


@dataclass(frozen=True, slots=True)
class Record:
    run_id: str
    sequence: int
    observed_at: datetime
    frame: bytes | None = None
    sample: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class Verified:
    observation: Observation
    signing_timestamp: int | None = None


@dataclass(frozen=True, slots=True)
class Result:
    status: str
    reason: str | None = None


class Reject(ValueError):
    """A rejected input with a sanitized reason code."""

    @property
    def reason(self) -> str:
        return str(self)
