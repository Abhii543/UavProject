"""Phase 7 monitoring rules over durable local evidence."""

from sentinel_uav.database import Migration

MONITORING_MIGRATION = Migration(
    4,
    "security_monitoring",
    (
        """CREATE VIEW main.monitoring_alerts AS
        WITH transport_rules(reason, kind, severity) AS (
            VALUES ('signature_invalid', 'signature_failure', 'warning'),
                   ('signature_required', 'signature_failure', 'warning'),
                   ('missing_signing_proof', 'signature_failure', 'warning'),
                   ('signing_replay', 'replay_rejection', 'warning'),
                   ('replayed_timestamp', 'replay_rejection', 'warning'),
                   ('sequence_conflict', 'replay_rejection', 'warning'),
                   ('tls_handshake_failed', 'authentication_failure', 'warning'),
                   ('gateway_not_authorized', 'unauthorized_access', 'warning'),
                   ('run_not_authorized', 'unauthorized_access', 'warning'),
                   ('run_mismatch', 'unauthorized_access', 'warning'),
                   ('gateway_connection_closed', 'connection_loss', 'informational')
        ), candidates AS (
            SELECT 'transport' AS source, e.id, e.at_utc, r.uav_id, rule.kind,
                   rule.severity, COALESCE(e.run_id, e.fingerprint) AS subject
            FROM security_events AS e
            JOIN transport_rules AS rule ON rule.reason = e.reason
            LEFT JOIN secure_runs AS s ON s.run_id = e.run_id AND s.fingerprint = e.fingerprint
            LEFT JOIN simulation_runs AS r ON r.id = s.run_id
            UNION ALL
            SELECT 'identity', a.id, a.at_utc, u.id,
                   CASE
                       WHEN a.action IN ('login_throttled', 'login_failure_threshold')
                           THEN 'repeated_failed_logins'
                       WHEN a.action = 'login' OR a.actor IS NULL THEN 'authentication_failure'
                       ELSE 'unauthorized_access'
                   END,
                   CASE WHEN a.action IN ('login_throttled', 'login_failure_threshold')
                        THEN 'critical' ELSE 'warning' END,
                   a.actor
            FROM identity_audit AS a
            LEFT JOIN uavs AS u ON u.id = a.resource
            WHERE a.allowed = 0
            UNION ALL
            SELECT 'telemetry', t.id, t.at_utc, r.uav_id, 'connection_loss', 'warning', t.run_id
            FROM connection_transitions AS t
            JOIN simulation_runs AS r ON r.id = t.run_id
            WHERE t.state = 'timed_out'
        )
        SELECT source || ':' || min(id) AS id, source, min(id) AS first_event_id,
               min(at_utc) AS first_seen_at, max(at_utc) AS last_seen_at,
               uav_id, kind, severity, count(*) AS occurrences
        FROM candidates
        GROUP BY source, uav_id, kind, severity, subject, substr(at_utc, 1, 16)
        """,
        """CREATE TABLE main.incidents (
            id INTEGER PRIMARY KEY,
            alert_id TEXT NOT NULL UNIQUE,
            uav_id TEXT REFERENCES uavs(id),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'acknowledged', 'resolved')),
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 1000),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""",
    ),
)

SEVERITIES = ("informational", "warning", "critical")
INCIDENT_STATUSES = ("open", "acknowledged", "resolved")
