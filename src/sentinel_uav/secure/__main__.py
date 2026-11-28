"""Local CLI for the Phase 3 secure SITL lab."""

import argparse
import json
import logging
import signal
import sqlite3
import sys
from contextlib import ExitStack
from dataclasses import replace
from math import isfinite
from pathlib import Path
from threading import Event
from typing import get_args

from sentinel_uav.runtime import resolve_runtime_directory
from sentinel_uav.secure.gateway import run_gateway
from sentinel_uav.secure.intake import IntakeServer
from sentinel_uav.secure.model import Profile, Registration
from sentinel_uav.secure.pki import (
    create_signing_key,
    initialize_lab,
    load_signing_key,
    rotate_client_certificate,
)
from sentinel_uav.secure.provision import provision_sitl
from sentinel_uav.secure.store import open_secure_store, prepare_store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    admin = modes.add_parser("admin", help="Manage credentials in an offline local lab")
    actions = admin.add_subparsers(dest="action", required=True)
    for action in (
        "init",
        "provision-sitl",
        "rotate-signing",
        "rotate-gateway",
        "revoke-gateway",
    ):
        command = actions.add_parser(action)
        command.add_argument("--runtime-dir", required=True, type=Path)
        command.add_argument("--gateway-id", default="sitl-gateway")
        if action == "init":
            command.add_argument("--uav-id", default="sitl-copter")
            command.add_argument(
                "--profile", choices=get_args(Profile), default="sitl-signed"
            )
            command.add_argument(
                "--system-id", type=int, choices=range(1, 256), default=1
            )
            command.add_argument(
                "--component-id", type=int, choices=range(1, 256), default=1
            )
            command.add_argument("--link-id", type=int, choices=range(256), default=1)
    serve = modes.add_parser("serve", help="Run the loopback TLS intake")
    serve.add_argument("--runtime-dir", required=True, type=Path)
    serve.add_argument("--port", type=_port, default=9443)
    serve.add_argument(
        "--signing-future-seconds", type=_positive_seconds, default=120.0
    )
    gateway = modes.add_parser("gateway", help="Run one receive-only gateway")
    gateway.add_argument("--runtime-dir", required=True, type=Path)
    gateway.add_argument("--profile", choices=get_args(Profile), required=True)
    gateway.add_argument("--sitl-port", type=_port, default=14550)
    gateway.add_argument("--intake-port", type=_port, default=9443)
    gateway.add_argument("--system-id", type=int, choices=range(1, 256), default=1)
    gateway.add_argument("--component-id", type=int, choices=range(1, 256), default=1)
    gateway.add_argument(
        "--demo-traffic", choices=("benign", "interruption"),
        help="Run a finite, labeled synthetic communication demonstration",
    )
    gateway.add_argument("--demo-seed", type=int, help="Reproduce the synthetic demonstration timing")
    args = parser.parse_args(argv)
    try:
        runtime = resolve_runtime_directory(args.runtime_dir)
        if args.mode == "admin":
            _admin(args, runtime)
        else:
            _run(args, runtime)
    except (OSError, RuntimeError, sqlite3.Error, ValueError) as error:
        print(f"Secure lab error: {error}", file=sys.stderr)
        return 1
    return 0


def _admin(args: argparse.Namespace, runtime: Path) -> None:
    if args.action == "init":
        profile: Profile = args.profile
        fingerprint, expires, key = initialize_lab(
            runtime, signed=profile == "sitl-signed"
        )
        prepare_store(runtime)
        with open_secure_store(runtime) as store:
            store.register(
                Registration(
                    args.gateway_id,
                    args.uav_id,
                    fingerprint,
                    profile,
                    expires,
                    args.system_id,
                    args.component_id,
                    args.link_id,
                    key,
                )
            )
        print("Created private lab state and registered the gateway.")
        return

    prepare_store(runtime)
    with open_secure_store(runtime) as store:
        reg = store.enrollment(args.gateway_id)
        if reg is None:
            raise ValueError("Gateway registration does not exist")
        if args.action == "revoke-gateway":
            store.revoke(args.gateway_id)
            print("Revoked the gateway registration.")
        elif args.action == "rotate-gateway":
            fingerprint, expires = rotate_client_certificate(runtime)
            store.replace_registration(
                replace(reg, fingerprint=fingerprint, expires_at=expires)
            )
            print("Replaced the gateway certificate and closed the previous run.")
        else:
            key_id = reg.key_id
            if key_id is None:
                raise ValueError(
                    "This gateway profile does not use a simulator signing key"
                )
            if args.action == "rotate-signing":
                store.revoke(args.gateway_id)
                key_id = create_signing_key(runtime)
                reg = replace(reg, key_id=key_id)
            provision_sitl(runtime, reg, load_signing_key(runtime, key_id))
            if args.action == "rotate-signing":
                fingerprint, expires = rotate_client_certificate(runtime)
                store.replace_registration(
                    replace(reg, fingerprint=fingerprint, expires_at=expires)
                )
            print("Verified a signed heartbeat on the private simulator setup link.")


def _run(args: argparse.Namespace, runtime: Path) -> None:
    stop = Event()
    with ExitStack() as stack:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(sig, lambda *_: stop.set())
            stack.callback(signal.signal, sig, previous)
        if args.mode == "serve":
            service = stack.enter_context(
                IntakeServer(
                    runtime, port=args.port, future_limit=args.signing_future_seconds
                )
            )
            print(f"Active TLS intake on 127.0.0.1:{service.port}.", flush=True)
            while not stop.wait(0.25):
                if service.failed.is_set():
                    raise RuntimeError("The local TLS listener stopped unexpectedly")
        else:
            logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
            print("Starting the receive-only gateway.", flush=True)
            counters = run_gateway(
                runtime,
                args.profile,
                stop=stop,
                sitl_port=args.sitl_port,
                intake_port=args.intake_port,
                system_id=args.system_id,
                component_id=args.component_id,
                demo_traffic=args.demo_traffic,
                demo_seed=args.demo_seed,
            )
            print(json.dumps(counters, sort_keys=True))


def _positive_seconds(value: str) -> float:
    number = float(value)
    if not isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("Expected a finite positive number of seconds")
    return number


def _port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("Port must be between 1 and 65535")
    return port


if __name__ == "__main__":
    raise SystemExit(main())
