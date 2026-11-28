"""Build a run-scoped view of secure intake evidence."""

import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime

from sentinel_uav.ids import INTAKE_REJECTIONS
from sentinel_uav.secure.store import SecureStore
from sentinel_uav.telemetry.store import _utc_string

_SIGNATURE = (
    "signature_required",
    "signature_invalid",
    "missing_signing_proof",
    "wrong_link",
    "signing_stale",
    "signing_future",
)
_SIGNING_UNAVAILABLE = ("signing_key_unavailable", "invalid_signing_clock_policy")
_REPLAY = ("sequence_conflict", "signing_replay", "replayed_timestamp")
_SEQUENCE = (
    "invalid_sequence",
    "invalid_timestamp",
    "stale_record",
    "future_record",
    "sequence_conflict",
)
_INTEGRITY = (
    "signature_invalid",
    "malformed_frame",
    "invalid_sample",
    "invalid_record",
    "invalid_payload",
    "invalid_json",
    "incomplete_line",
    "oversized_line",
)
_AUTHORIZATION = (
    "gateway_not_authorized",
    "run_not_authorized",
    "run_mismatch",
    "wrong_profile",
    "profile_mismatch",
    "wrong_source",
    "wrong_link",
)
_HISTORY_LIMIT = 12


def communication_evidence(
    db: sqlite3.Connection,
    uav_id: str,
    channels: Mapping[str, datetime],
    *,
    position_freshness_ms: float,
) -> dict[str, object]:
    now = datetime.now(UTC)
    channel_params = ", ".join("?" for _ in channels) or "NULL"
    runs = [
        dict(row)
        for row in db.execute(
            f"""SELECT r.id AS run_id, s.gateway_id, s.profile,
                       r.started_at_utc, r.ended_at_utc, s.last_sequence
                FROM secure_runs AS s JOIN simulation_runs AS r ON r.id = s.run_id
                WHERE r.uav_id = ?
                ORDER BY (r.ended_at_utc IS NULL AND r.id IN ({channel_params})) DESC,
                         r.started_at_utc DESC, r.id DESC LIMIT ?""",
            (uav_id, *channels, _HISTORY_LIMIT),
        )
    ]
    run = runs[0] if runs else None
    run_id = run["run_id"] if run else None
    profile = run["profile"] if run else None
    configured = [
        row[0]
        for row in db.execute(
            "SELECT DISTINCT profile FROM gateway_registrations WHERE uav_id = ? ORDER BY profile",
            (uav_id,),
        )
    ]
    fingerprint = (
        None
        if run is None
        else db.execute(
            "SELECT fingerprint FROM secure_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()[0]
    )
    registration = (
        SecureStore(db).authorized_registration(fingerprint, now)
        if fingerprint
        else None
    )
    # Historical runs retain their original receipts after suspension, rotation or expiry.
    authorized = bool(registration and run and not run["ended_at_utc"])
    handshake = channels.get(run_id) if run_id is not None else None
    handshake_at = _utc_string(handshake) if handshake is not None else None

    receipts = """FROM secure_observations AS v
                  JOIN telemetry_observations AS o ON o.id = v.observation_id
                  WHERE v.run_id = ? AND o.run_id = v.run_id"""
    signed = "v.signing_timestamp IS NOT NULL AND o.authentication = 'verified'"
    accepted, last_accepted, verified, last_verified = db.execute(
        f"""SELECT count(*), max(o.received_at_utc),
                   count(CASE WHEN {signed} THEN 1 END),
                   max(CASE WHEN {signed} THEN o.received_at_utc END)
            {receipts}""",
        (run_id,),
    ).fetchone()
    if profile != "sitl-signed":
        verified, last_verified = 0, None
    position = db.execute(
        f"""SELECT max(o.received_at_utc) {receipts}
            AND o.message_type = 'GLOBAL_POSITION_INT'
            AND o.lat_deg IS NOT NULL AND o.lon_deg IS NOT NULL""",
        (run_id,),
    ).fetchone()[0]
    observation_rows = [
        dict(row)
        for row in db.execute(
            f"""SELECT o.id, o.received_at_utc, o.message_type, v.gateway_sequence,
                       CASE WHEN ? = 'sitl-signed' AND {signed} THEN 'verified'
                            ELSE 'unverified' END AS authentication
                {receipts} ORDER BY v.gateway_sequence DESC LIMIT ?""",
            (profile, run_id, _HISTORY_LIMIT),
        )
    ]
    # Use the same exact run/certificate attribution as the security events API.
    events = "FROM security_events WHERE run_id = ? AND fingerprint = ?"
    outcome = {
        reason: (count, last_at)
        for reason, count, last_at in db.execute(
            f"SELECT reason, count(*), max(at_utc) {events} GROUP BY reason",
            (run_id, fingerprint),
        )
    }

    def check(
        count: int = 0,
        at: str | None = None,
        reasons: tuple[str, ...] = (),
        *,
        status: str | None = None,
    ) -> dict[str, object]:
        failures = [outcome[reason] for reason in reasons if reason in outcome]
        last_rejected = max((last for _, last in failures), default=None)
        if status is None:
            if last_rejected and (not at or last_rejected > at):
                status = "rejected"
            elif at:
                status = "verified"
            else:
                status = "idle" if configured else "unavailable"
        return {
            "status": status,
            "verified": count,
            "rejected": sum(n for n, _ in failures),
            "last_verified_at_utc": at,
            "last_rejected_at_utc": last_rejected,
        }

    signing_status = None
    if profile and profile != "sitl-signed":
        signing_status = "not_applicable"
    elif any(
        reason in outcome and (not last_verified or outcome[reason][1] > last_verified)
        for reason in _SIGNING_UNAVAILABLE
    ):
        signing_status = "unavailable"

    age_ms = (
        (now - datetime.fromisoformat(position)).total_seconds() * 1000
        if position
        else None
    )
    position_state = "unavailable"
    if age_ms is not None and age_ms >= 0:
        position_state = "stale" if age_ms > position_freshness_ms else "verified"

    authorization_proof = (
        max(at for at in (last_accepted, handshake_at) if at)
        if authorized and handshake_at
        else last_accepted
    )
    registration_denied = run is not None and registration is None
    transport = int(handshake_at is not None)
    return {
        "sampled_at_utc": _utc_string(now),
        "run": run,
        "runs": runs,
        "configured_profiles": configured,
        "registration_denied": registration_denied,
        "connection": "active"
        if handshake_at
        else "idle"
        if configured
        else "unavailable",
        "counts": {
            "accepted": accepted,
            "verified": verified,
            "rejected": sum(
                outcome.get(reason, (0, None))[0] for reason in INTAKE_REJECTIONS
            ),
        },
        "checks": {
            "signing": check(
                verified,
                last_verified,
                _SIGNATURE + _SIGNING_UNAVAILABLE,
                status=signing_status,
            ),
            "tls": check(
                transport, handshake_at, status="active" if transport else None
            ),
            "mtls": check(transport, handshake_at),
            "replay": check(accepted, last_accepted, _REPLAY),
            "sequence": check(accepted, last_accepted, _SEQUENCE),
            "integrity": check(
                verified if profile == "sitl-signed" else accepted,
                last_verified if profile == "sitl-signed" else last_accepted,
                _INTEGRITY,
            ),
            "authorization": check(
                accepted,
                authorization_proof,
                _AUTHORIZATION,
                status="rejected" if registration_denied else None,
            ),
            "position": {
                "status": position_state,
                "observed_at_utc": position,
                "age_ms": age_ms,
                "max_age_ms": position_freshness_ms,
            },
            "policy": check(
                accepted,
                last_accepted,
                INTAKE_REJECTIONS,
                status="rejected" if registration_denied else None,
            ),
        },
        "observations": observation_rows,
        "events": [
            dict(row)
            for row in db.execute(
                f"SELECT id, at_utc, reason {events} ORDER BY id DESC LIMIT ?",
                (run_id, fingerprint, _HISTORY_LIMIT),
            )
        ],
    }


def transport_failures(db: sqlite3.Connection) -> dict[str, object]:
    failures = "FROM security_events WHERE reason = 'tls_handshake_failed'"
    return {
        "rejected": db.execute(f"SELECT count(*) {failures}").fetchone()[0],
        "events": [
            dict(row)
            for row in db.execute(
                f"SELECT id, at_utc, reason {failures} ORDER BY id DESC LIMIT ?",
                (_HISTORY_LIMIT,),
            )
        ],
    }
