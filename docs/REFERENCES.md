# SENTINEL UAV references

## Implementation references

- ArduPilot's developer guide covers running SITL under WSL. The project's pinned executable and observed bindings are documented in the Phase 2 results. [ArduPilot SITL on WSL](https://ardupilot.ardupilot.org/dev/docs/sitl-on-windows-wsl.html) · [Phase 2 validation record](validation/PHASE_2_VALIDATION.md)
- MAVLink documents signing and replay state. ArduPilot's upstream implementation describes its sending behavior. The selected simulator revision and live link require project-specific verification. [MAVLink message signing](https://mavlink.io/en/guide/message_signing.html) · [Pymavlink message signing](https://mavlink.io/en/mavgen_python/message_signing.html) · [ArduPilot signing source](https://raw.githubusercontent.com/ArduPilot/ardupilot/master/libraries/GCS_MAVLink/GCS_Signing.cpp)
- Python documents the standard-library TLS and SQLite interfaces. SQLite documents local write-ahead logging and the online backup API. [Python TLS](https://docs.python.org/3.11/library/ssl.html) · [Python SQLite](https://docs.python.org/3.11/library/sqlite3.html) · [SQLite WAL](https://sqlite.org/wal.html) · [SQLite backup](https://sqlite.org/backup.html)
- FastAPI documents templates and lifespan hooks for the planned local backend. Microsoft documents Windows-to-WSL localhost communication. [FastAPI templates](https://fastapi.tiangolo.com/advanced/templates/) · [FastAPI lifespan](https://fastapi.tiangolo.com/advanced/events/) · [WSL networking](https://learn.microsoft.com/en-us/windows/wsl/networking)

## Academic reading candidates

These are candidate references from the project specification. Verify the primary publication metadata, full text, relevance, and any claim drawn from it before citing it in the academic report.

| Candidate supplied in the specification | Intended review |
|---|---|
| *Empirical Analysis of MAVLink Protocol Vulnerability for Attacking Unmanned Aerial Vehicles*, IEEE Access, 2018. DOI `10.1109/ACCESS.2018.2863237`. | Cite only after verifying what the paper establishes about the protocol and the context of its analysis. |
| *Enhancing Network-edge Connectivity and Computation Security in Drone Video Analytics*, IEEE AIPR, 2020. DOI `10.1109/AIPR50011.2020.9425341`. | Verify relevance to communication and edge security before including it in the literature review. |

## Major-project dataset candidates

- UAV-NIDD
- SHADOW-GCS
- UAVIDS-2025
- Project-specific controlled SITL recordings

During the major project, verify availability, licenses, feature definitions, labels, run boundaries, and comparability before selecting datasets. Split experimental data by complete runs or sessions where appropriate and keep final evaluation separate from preprocessing and tuning.
