# SENTINEL UAV project specification

SENTINEL UAV is a local B.Tech cybersecurity project. Its demonstration follows a civilian simulated UAV through telemetry collection, communication validation, an authorized data store, and a Ground Control Station (GCS) website. A student should be able to explain the trust boundaries, repeat the demonstration, and show evidence for each security claim.

## Minor project

- Use ArduPilot Copter software-in-the-loop (SITL) for live simulation and a clearly labeled synthetic fixture for development. Observe stationary, hover, movement, landing, and interruption or recovery scenarios. Keep flight scenario execution in local SITL tools. The GCS receives telemetry and maintains mission records.
- Verify MAVLink 2 signing on the selected live SITL link. Protect the gateway-to-backend connection with mutually authenticated TLS 1.3. Enforce certificate identity, active registration, allowed source, message validation, freshness, and duplicate handling.
- Provide browser HTTPS, local account authentication, revocable sessions, and backend authorization by role, assignment, and applicable UAV state.
- Store telemetry, communication records, security events, authorization decisions, audit records, missions, and incidents in SQLite. Demonstrate history queries, retention, integrity checks, backup, and recovery.
- Show actual backend observations in a responsive GCS. Distinguish live SITL, recorded SITL, synthetic, stale, and unavailable telemetry. Expose communication security and incident investigation while preserving the [permission matrix](docs/ARCHITECTURE.md#browser-and-authorization).
- Keep services local and use the existing Windows and Ubuntu WSL2 environments. Real aircraft integration, external identity providers, paid infrastructure, and public exposure are outside scope.

## Major project

Preserve structured records and a documented export for future anomaly detection and classification. Dataset acquisition, model development, training, and evaluation belong to the major project. Candidate methods include Isolation Forest, Random Forest, and hybrid rule-based and ML detection. See [research candidates](docs/REFERENCES.md#major-project-dataset-candidates).

## Required handoff

Deliver working source and a reproducible local demo with installation instructions, architecture and database diagrams, a threat model, actual test evidence, an academic handover with reference candidates and a major-project roadmap. The final academic report and presentation are prepared separately from the preserved evidence. Record known limitations and identify which parts of the demonstration used fixtures or live SITL.

The [architecture](docs/ARCHITECTURE.md) defines the technical design. The [project handover](docs/PROJECT_HANDOVER.md) summarizes the validation results and limitations.
