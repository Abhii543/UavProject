#!/usr/bin/env bash
set -euo pipefail
umask 077

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
state="$HOME/.local/state/sentinel-uav/handover-signed"
ap="$HOME/src/ardupilot"
ap_python="$HOME/venv-ardupilot/bin/python"
cache="$HOME/.cache/sentinel-uav"
revision=6034266b5abffd36fb4b89f0bf61fb6db8aed85d
patch="$repo/docs/sitl-signing-clock.patch"
patch_digest=$(sha256sum < "$patch" | cut -d' ' -f1)
binary="arducopter-sentinel-$patch_digest"
session=sentinel-signed
services=(backend gateway simulator console)
export PATH="$HOME/.local/bin:$PATH"

check_revision() {
    if [[ $(git -C "$ap" rev-parse HEAD) != "$revision" ]]; then
        echo "The signed SITL demo requires ArduPilot $revision." >&2
        exit 1
    fi
}

check_binary() {
    [[ -x "$cache/$binary" && -f "$cache/$binary.sha256" ]] &&
        (cd "$cache" && sha256sum --check --status "$binary.sha256")
}

listeners() {
    ss -H -lntup '( sport = :8443 or sport = :9443 or sport = :14550 or sport = :14551 )'
}

has_session() {
    tmux has-session -t "=$session" 2>/dev/null
}

owns_session() {
    [[ $(tmux show-environment -t "=$session" SENTINEL_STACK 2>/dev/null) == "SENTINEL_STACK=$state" ]]
}

status() {
    if owns_session; then
        tmux list-panes -s -t "$session:" -F '#{window_name} pid=#{pane_pid} #{?pane_dead,stopped,running}'
    else
        echo "No managed signed SITL session."
    fi
    local ports
    ports=$(listeners)
    printf '%s\n' "${ports:-All four project ports are free.}"
}

wait_for_port() {
    local port=$1 i
    for ((i=0; i<15; i++)); do
        if [[ -n $(ss -H -lntu "( sport = :$port )") ]]; then
            return
        fi
        sleep 1
    done
    echo "Port $port did not open. Inspect the $session tmux session, then run stop before retrying." >&2
    return 1
}

stop_service() {
    local service=$1 pane="$session:$1.0" window pid dead i
    read -r window pid dead < <(tmux list-panes -t "$session:$service" -F '#{window_name} #{pane_pid} #{pane_dead}' 2>/dev/null) || return 0
    [[ $window == "$service" && $dead == 0 ]] || return 0
    printf 'Stopping %s (PID %s)\n' "$service" "$pid"
    case "$service" in
        console) tmux send-keys -t "$pane" C-u C-d ;;
        simulator)
            if [[ $(readlink "/proc/$pid/exe") != "$cache/$binary" ]]; then
                echo "Simulator pane PID $pid does not match the verified executable." >&2
                return 1
            fi
            kill -TERM "$pid"
            ;;
        *) tmux send-keys -t "$pane" C-c ;;
    esac
    for ((i=0; i<15; i++)); do
        if ! dead=$(tmux list-panes -t "$session:$service" -F '#{pane_dead}' 2>/dev/null) || [[ -z $dead || $dead == 1 ]]; then
            return
        fi
        sleep 1
    done
    echo "$service (PID $pid) did not exit cleanly. Inspect its tmux pane." >&2
    return 1
}

case "${1:-}" in
    start)
        command -v tmux >/dev/null
        if has_session || [[ -n $(listeners) ]]; then
            status
            echo "A session exists or a project port is occupied. Stop the current stack before starting another." >&2
            exit 1
        fi
        bash "$repo/scripts/signed-sitl.sh" build
        tmux new-session -d -s "$session" -e "SENTINEL_STACK=$state" -n backend -c "$repo" \
            bash "$repo/scripts/signed-sitl.sh" backend
        tmux set-option -w -t "$session:backend" remain-on-exit on
        wait_for_port 8443
        wait_for_port 9443
        for service in "${services[@]:1}"; do
            tmux new-window -t "$session:" -n "$service" -c "$repo" \
                bash "$repo/scripts/signed-sitl.sh" "$service"
            tmux set-option -w -t "$session:$service" remain-on-exit on
            [[ $service != gateway ]] || wait_for_port 14550
        done
        wait_for_port 14551
        status
        ;;
    status) status ;;
    stop)
        if ! owns_session; then
            status
            [[ -z $(listeners) ]]
            exit
        fi
        for service in console gateway simulator backend; do
            stop_service "$service"
        done
        if owns_session; then
            tmux kill-session -t "=$session"
        fi
        status
        [[ -z $(listeners) ]]
        ;;
    build)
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
        if [[ -n $(git status --porcelain -- "${files[@]}") || ! -x "$stock" ]]; then
            echo "The pinned stock executable and clean signing sources are required." >&2
            exit 1
        fi
        git apply --check "$patch"
        work=$(mktemp -d "$cache/sitl-build.XXXXXX")
        cp -p -- "${files[@]}" "$work"
        restore_stock() {
            for file in "${files[@]}"; do
                cp -p -- "$work/${file##*/}" "$file"
            done
            if [[ -f "$work/stock" ]]; then
                mv -f -- "$work/stock" "$stock"
            fi
        }
        trap restore_stock EXIT
        trap 'exit 130' INT
        trap 'exit 143' TERM
        mv -- "$stock" "$work/stock"
        git apply "$patch"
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
        cd "$repo"
        exec uv run --locked python -m sentinel_uav.backend serve --runtime-dir "$state"
        ;;
    simulator)
        check_revision
        if ! check_binary; then
            echo "Run bash scripts/signed-sitl.sh build to install the signing-clock build." >&2
            exit 1
        fi
        cd "$state/sitl"
        if [[ -f "$state/sitl/ArduCopter.log" ]]; then
            cp -p -- "$state/sitl/ArduCopter.log" "$state/sitl/ArduCopter.$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
        fi
        exec env TMPDIR="$state/sitl" "$cache/$binary" \
            --model quad --speedup 1 --slave 0 --sim-address=127.0.0.1 -I0 \
            --defaults "$state/sitl/phase3.parm" --serial0=none \
            --serial1=udpclient:127.0.0.1:14550 --serial2=udpclient:127.0.0.1:14551 \
            --rc-in-port=uds:rcin.sock > ArduCopter.log 2>&1
        ;;
    gateway)
        cd "$repo"
        exec uv run --locked python -m sentinel_uav.secure gateway --runtime-dir "$state" --profile sitl-signed
        ;;
    console)
        logs=$(mktemp -d "$state/mavproxy.XXXXXX")
        cd "$logs"
        exec "$ap_python" "$repo/scripts/sentinel_signing.py" "$state"
        ;;
    *)
        echo "Usage: bash scripts/signed-sitl.sh {start|status|stop|build|backend|simulator|gateway|console}" >&2
        exit 2
        ;;
esac
