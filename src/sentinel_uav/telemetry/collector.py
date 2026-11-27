"""Advance the receive-only collector state and track measurement freshness."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sentinel_uav.telemetry.model import (
    ConnectionState,
    Observation,
    Source,
    Transition,
)
from sentinel_uav.telemetry.store import TelemetryStore

_MESSAGE_FIELDS = {
    "HEARTBEAT": ("armed", "mode", "mode_code"),
    "GLOBAL_POSITION_INT": (
        "lat_deg",
        "lon_deg",
        "altitude_msl_m",
        "altitude_home_m",
        "groundspeed_m_s",
    ),
    "SYS_STATUS": ("battery_voltage_v", "battery_current_a", "battery_remaining_pct"),
    "BATTERY_STATUS": ("battery_current_a", "battery_remaining_pct"),
}
_FIELDS = tuple(
    dict.fromkeys(field for fields in _MESSAGE_FIELDS.values() for field in fields)
)


@dataclass(frozen=True, slots=True)
class CollectionConfig:
    source: Source
    uav_id: str
    system_id: int = 1
    component_id: int = 1
    startup_timeout: float = 15.0
    heartbeat_timeout: float = 5.0
    freshness: float = 5.0


class Collector:
    """Keep one live view and persist state changes before publishing them."""

    def __init__(
        self, store: TelemetryStore, config: CollectionConfig, at: datetime, tick: float
    ) -> None:
        self._store = store
        self._config = config
        self._started = tick
        self._last_heartbeat: float | None = None
        self._active_since: float | None = None
        self._latest: dict[str, tuple[Observation, float]] = {}
        self.run_id = store.start_run(
            config.uav_id, config.source, config.system_id, config.component_id, at
        )
        self.state: ConnectionState = "waiting"

    def advance(self, at: datetime, tick: float) -> bool:
        """Record a timeout even when unrelated datagrams continue arriving."""
        if (
            self.state == "waiting"
            and tick - self._started >= self._config.startup_timeout
        ):
            transition = Transition(
                at, self.state, "initial_timeout", "startup_heartbeat_missing"
            )
        elif (
            self.state == "active"
            and self._last_heartbeat is not None
            and tick - self._last_heartbeat >= self._config.heartbeat_timeout
        ):
            transition = Transition(at, self.state, "timed_out", "heartbeat_lost")
        else:
            return False
        self._store.append(self.run_id, transition=transition)
        self.state = transition.state
        return True

    def consume(
        self, observations: tuple[Observation, ...], at: datetime, tick: float
    ) -> bool:
        if not observations or self.state in ("initial_timeout", "stopped"):
            return False

        has_heartbeat = any(
            observation.message_type == "HEARTBEAT" for observation in observations
        )
        transition = None
        if has_heartbeat and self.state != "active":
            reason = (
                "first_heartbeat" if self.state == "waiting" else "heartbeat_recovered"
            )
            transition = Transition(at, self.state, "active", reason)

        self._store.append(self.run_id, observations, transition)
        if has_heartbeat:
            self._last_heartbeat = tick
        if transition is not None:
            self.state = transition.state
            self._active_since = tick
        for observation in observations:
            for field in _MESSAGE_FIELDS.get(observation.message_type, ()):
                self._latest[field] = (observation, tick)
        return transition is not None

    def close(self, at: datetime, *, reason: str = "shutdown") -> None:
        if self.state != "stopped":
            self._store.stop(self.run_id, Transition(at, self.state, "stopped", reason))
            self.state = "stopped"

    def snapshot(self, tick: float) -> dict[str, object]:
        telemetry: dict[str, dict[str, object]] = {}
        for field in _FIELDS:
            measurement: dict[str, object] = {
                "value": None,
                "received_at_utc": None,
                "freshness": "unavailable",
            }
            sample = self._latest.get(field)
            if sample is not None:
                observation, received_tick = sample
                measurement["received_at_utc"] = (
                    observation.received_at.astimezone(UTC)
                    .isoformat(timespec="microseconds")
                    .replace("+00:00", "Z")
                )
                value = getattr(observation, field)
                if value is not None:
                    if (
                        self.state == "active"
                        and self._active_since is not None
                        and received_tick >= self._active_since
                        and tick - received_tick < self._config.freshness
                    ):
                        measurement.update(value=value, freshness="fresh")
                    else:
                        measurement["freshness"] = "stale"
            telemetry[field] = measurement
        return {
            "run_id": self.run_id,
            "uav_id": self._config.uav_id,
            "source": self._config.source,
            "authentication": "unverified",
            "connection_state": self.state,
            "telemetry": telemetry,
        }
