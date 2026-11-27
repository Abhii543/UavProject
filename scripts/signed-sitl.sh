#!/usr/bin/env bash
set -euo pipefail
umask 077

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
state="${SENTINEL_RUNTIME_DIR:-$HOME/.local/state/sentinel-uav/handover-signed}"
ap="$HOME/src/ardupilot"
ap_python="$HOME/venv-ardupilot/bin/python"
cache="$HOME/.cache/sentinel-uav"
revision=6034266b5abffd36fb4b89f0bf61fb6db8aed85d
patch="$repo/docs/sitl-signing-clock.patch"
battery="$repo/src/sentinel_uav/secure/sitl-battery.parm"
patch_digest=$(tr -d '\r' < "$patch" | sha256sum | cut -d' ' -f1)
binary="arducopter-sentinel-$patch_digest"
export PATH="$HOME/.local/bin:$PATH"

check_revision() {
    if [[ $(git -C "$ap" rev-parse HEAD) != "$revision" ]]; then
        echo "The signed SITL demo requires ArduPilot $revision." >&2
        exit 1
    fi
}

check_tools() {
    local tool
    for tool in git sha256sum tr cut cmp flock mkdir cp mv install mktemp ss uv; do
        if ! command -v "$tool" >/dev/null 2>&1; then
            echo "Missing required tool: $tool" >&2
            exit 1
        fi
    done
    if [[ ! -x $ap_python ]]; then
        echo "Missing ArduPilot Python interpreter: $ap_python" >&2
        exit 1
    fi
    if [[ ! -x ${ap_python%/*}/mavproxy.py ]]; then
        echo "Missing MAVProxy in ${ap_python%/*}" >&2
        exit 1
    fi
    if [[ ! -f $patch ]]; then
        echo "Missing signing-clock patch: $patch" >&2
        exit 1
    fi
}

check_binary() {
    [[ -x $cache/$binary && -f $cache/$binary.sha256 ]] &&
        (cd "$cache" && sha256sum --check --status "$binary.sha256")
}

listeners() {
    ss -H -lntup '( sport = :8443 or sport = :9443 or sport = :14550 or sport = :14551 )'
}

status() {
    echo "ArduPilot checkout: $ap"
    echo "ArduPilot revision: $(git -C "$ap" rev-parse HEAD 2>/dev/null || echo unavailable)"
    echo "Application checkout: $repo"
    echo "Lab runtime: $state"
    echo "Signed binary: $cache/$binary"
    if check_binary; then echo "Signed binary checksum: OK"; else echo "Signed binary checksum: NOT READY"; fi
    local ports
    ports=$(listeners)
    printf '%s\n' "${ports:-All four project ports are free.}"
    active_launchers
}

active_launchers() {
    local service
    for service in backend gateway simulator console; do
        if [[ -f "$cache/$service.lock" ]] && ! flock -n "$cache/$service.lock" true; then
            printf '%s launcher is active.\n' "$service"
        fi
    done
}

claim_service() {
    local service=$1 occupied
    shift
    # Hold the lock through exec, including for SITL which owns no listener on a project port.
    mkdir -p "$cache"
    exec 8>"$cache/$service.lock"
    if ! flock -n 8; then
        echo "$service is already running. Use or stop its existing terminal." >&2
        exit 1
    fi
    if (($#)); then
        occupied=$(ss -H "$@")
        if [[ -n $occupied ]]; then
            printf '%s cannot start. Its port is occupied by:\n%s\n' "$service" "$occupied" >&2
            exit 1
        fi
    fi
}

require_runtime() {
    if [[ $state != /* || ! -f "$state/sentinel.sqlite3" ]]; then
        echo "Signed lab missing at $state. See docs/DEMO.md to provision it." >&2
        exit 1
    fi
}

print_four_terminal_workflow() {
    local launcher
    printf -v launcher 'bash %q' "$repo/scripts/signed-sitl.sh"
    cat <<EOF
Four ordinary Ubuntu terminals; no tmux required.
 1 backend:    $launcher backend
 2 gateway:    $launcher gateway
 3 simulator:  $launcher simulator
 4 console:    $launcher console

Start order: backend; gateway; simulator; console.
If the signed binary is missing: $launcher build
Stop order: console (Ctrl+D at its prompt); simulator, gateway, backend (Ctrl+C).
Then run: $launcher stop
Restart: run stop, verify ports are free, then repeat the four commands.
EOF
}

case "${1:-}" in
    start)
        check_tools
        check_revision
        require_runtime
        if [[ -n $(listeners) || -n $(active_launchers) ]]; then
            status
            echo "A project port is occupied. Stop the current stack before starting another." >&2
            exit 1
        fi
        status
        if ! check_binary; then
            echo "Run bash scripts/signed-sitl.sh build before starting the simulator." >&2
            exit 1
        fi
        print_four_terminal_workflow
        ;;
    status) status ;;
    stop)
        echo "Press Ctrl+D at the console prompt, then Ctrl+C in simulator, gateway, and backend."
        status
        [[ -z $(listeners) && -z $(active_launchers) ]]
        ;;
    build)
        check_tools
        check_revision
        cd "$ap"
        mkdir -p "$cache"
        exec 9>"$cache/build.lock"
        flock 9
        if check_binary; then
            echo "$cache/$binary"
            exit 0
        fi
        stock=build/sitl/bin/arducopter
        files=(libraries/AP_RTC/AP_RTC.cpp libraries/GCS_MAVLink/GCS_MAVLink.cpp)
        if [[ -n $(git status --porcelain -- "${files[@]}") || ! -x $stock ]]; then
            echo "The pinned stock executable and clean signing sources are required." >&2
            exit 1
        fi
        git apply --check <(tr -d '\r' < "$patch")
        work=$(mktemp -d "$cache/sitl-build.XXXXXX")
        cp -p -- "${files[@]}" "$work"
        restore_stock() {
            for file in "${files[@]}"; do
                cp -p -- "$work/${file##*/}" "$file"
            done
            if [[ -f $work/stock ]]; then
                mv -f -- "$work/stock" "$stock"
            fi
        }
        trap restore_stock EXIT
        trap 'exit 130' INT
        trap 'exit 143' TERM
        mv -- "$stock" "$work/stock"
        git apply <(tr -d '\r' < "$patch")
        "$ap_python" ./waf copter -j 3
        if cmp -s "$stock" "$work/stock"; then
            echo "The build did not produce a patched executable." >&2
            exit 1
        fi
        install -m 700 -- "$stock" "$cache/$binary"
        (cd "$cache" && sha256sum -- "$binary" > "$binary.sha256")
        echo "$cache/$binary"
        ;;
    backend)
        require_runtime
        claim_service backend -lntp '( sport = :8443 or sport = :9443 )'
        cd "$repo"
        exec uv run --locked python -m sentinel_uav.backend serve --runtime-dir "$state"
        ;;
    simulator)
        require_runtime
        claim_service simulator
        check_revision
        if ! check_binary; then
            echo "Run bash scripts/signed-sitl.sh build to install the signing-clock build." >&2
            exit 1
        fi
        if [[ ! -s "$state/sitl/eeprom.bin" || ! -f "$state/sitl/phase3.parm" ]]; then
            echo "Simulator signing state is missing. See docs/DEMO.md to provision it." >&2
            exit 1
        fi
        if [[ $state == *,* || $repo == *,* ]]; then
            echo "ArduCopter defaults paths cannot contain commas." >&2
            exit 1
        fi
        cd "$state/sitl"
        exec 7>launcher.lock
        if ! flock -n 7; then
            echo "The simulator runtime is already in use." >&2
            exit 1
        fi
        if [[ -f $state/sitl/ArduCopter.log ]]; then
            cp -p -- "$state/sitl/ArduCopter.log" "$state/sitl/ArduCopter.$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
        fi
        echo "Starting signed SITL. See $state/sitl/ArduCopter.log for simulator output."
        exec env TMPDIR="$state/sitl" "$cache/$binary" \
            --model quad --speedup 1 --slave 0 --sim-address=127.0.0.1 -I0 \
            --defaults "$battery,$state/sitl/phase3.parm" --serial0=none \
            --serial1=udpclient:127.0.0.1:14550 --serial2=udpclient:127.0.0.1:14551 \
            --rc-in-port=uds:rcin.sock > ArduCopter.log 2>&1
        ;;
    gateway)
        require_runtime
        claim_service gateway -lnup '( sport = :14550 )'
        cd "$repo"
        exec uv run --locked python -m sentinel_uav.secure gateway --runtime-dir "$state" --profile sitl-signed
        ;;
    console)
        require_runtime
        claim_service console -lnup '( sport = :14551 )'
        logs=$(mktemp -d "$state/mavproxy.XXXXXX")
        cd "$logs"
        exec "$ap_python" "$repo/scripts/sentinel_signing.py" "$state"
        ;;
    *)
        echo "Usage: bash scripts/signed-sitl.sh {start|status|stop|build|backend|simulator|gateway|console}" >&2
        exit 2
        ;;
esac
