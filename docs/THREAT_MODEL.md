# SENTINEL UAV threat model

The model applies to a single-host, civilian SITL demonstration. The assets are telemetry and its provenance, replay state, user and device identity, signing and TLS private keys, the database, backups, and the integrity of operational and audit records. The approved design and trust boundaries are in [ARCHITECTURE.md](ARCHITECTURE.md). Phase 3 implements signed telemetry verification and mutual TLS intake. The validation record tracks which controls have live evidence. [Phase 3 validation](validation/PHASE_3_VALIDATION.md)

| Risk | Planned control | Verification |
|---|---|---|
| Corrupted, unsigned, or spoofed SITL observations | Validate the original MAVLink 2 frame, source identifiers, and signing freshness. Record the source profile and outcome. Treat synthetic and explicitly unsigned development traffic as distinct provenance. | Phase 3 verifies signed frames from real SITL and checks invalid inputs with defensive fixtures. |
| Unregistered, expired, or revoked gateway | Require mTLS and a certificate mapped to an active registration, UAV, and source profile. Check the registration and credential state per record and record failures. | Phases 3–4 exercise invalid credentials and deny post-revocation intake on an open connection. |
| Stale records, duplicates, or lost replies | Enforce timestamp tolerances and sequence order. Commit replay state and observations together. Return a duplicate acknowledgement only for an identical eligible retry of the latest commit. | Phase 3 checks restart, stale or duplicate rejection, and reply loss. |
| Unauthorized cross-UAV access or stale user sessions | Use Argon2id, secure session cookies, CSRF checks, login throttling, revocable sessions, backend-scoped queries, and an explicit permission matrix. | Phase 4 exercises cross-UAV access, session invalidation, and each role. |
| Misleading UI status | Show observed provenance, freshness and availability, current link state, and the evidence behind each indicator. Record losses and timeouts. | Phases 6–9 compare browser views with backend data during live and fixture runs. |
| Resource exhaustion or interrupted storage | Bound messages, connections, queues, and gateway buffers. Time out idle connections. Report gaps and withhold successful new acknowledgements after storage failure. Store only sanitized diagnostics when SQLite is unavailable. | Phases 3 and 9 exercise saturation, interruptions, and recovery. |
| Synchronized, lost, or stale local state | Keep runtime files outside the source checkout and OneDrive. Verify backups offline. Revalidate assignments and reissue credentials and signing keys before intake resumes after restore. | Phase 1 tests path rejection and transaction rollback. Phase 5 demonstrates backup and recovery. |
| Sensitive data in logs, Git, or exports | Keep passwords, private keys, and raw credentials in their dedicated stores. Record typed decisions and safe identifiers. Limit research export to administrators and omit unnecessary personal data. | Phases 4, 7, and 9 inspect access restrictions and output. |

## Residual limits

- A user with sufficient access to the host can read or alter runtime data and secrets. Database integrity checks support recovery. File permissions provide the local storage access boundary.
- The runtime guard resolves paths and checks standard OneDrive names and configured OneDrive roots. It relies on the host's filesystem permissions and the caller's choice of a local, unsynchronized filesystem. Keep custom sync roots outside the runtime path.
- The SITL link uses signing for authenticity and integrity and remains readable on its local interface. Phase 3 TLS encrypts the gateway-to-intake connection. Browser HTTPS belongs to a later phase.
- A signed record advances the persisted signing floor only in the same transaction as its observation and receipt. The receiver's check against the lab clock does not replace that floor. Lost acknowledgements can leave an unresolved outcome after a retry becomes too old.
- The design omits encryption at rest, tamper-evident audit storage, guaranteed capture through outages, real aircraft integration, and public deployment.
- A verified security event describes an observed condition. Incident classification requires investigation. Keep real SITL, fixture, user-reported environment, and blocked evidence distinct.

The authorized verification surface is the local simulator and controlled defensive fixtures. Use local bindings and obtain approval before system trust changes or exposing services outside the local host.
