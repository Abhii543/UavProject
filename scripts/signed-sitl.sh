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

case "${1:-}" in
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
        cd "$ap"
        if [[ -f "$state/sitl/ArduCopter.log" ]]; then
            cp -p -- "$state/sitl/ArduCopter.log" "$state/sitl/ArduCopter.$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
        fi
        exec env -u SITL_RITW_TERMINAL -u TMUX -u DISPLAY -u STY -u ZELLIJ TMPDIR="$state/sitl" \
            "$ap_python" Tools/autotest/sim_vehicle.py -v ArduCopter \
            --no-rebuild --no-mavproxy --no-wsl2-network --use-dir "$state/sitl" \
            --vehicle-binary "$cache/$binary" --add-param-file "$state/sitl/phase3.parm" \
            -A '--serial0=none --serial1=udpclient:127.0.0.1:14550 --serial2=udpclient:127.0.0.1:14551 --rc-in-port=uds:rcin.sock'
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
        echo "Usage: bash scripts/signed-sitl.sh {build|backend|simulator|gateway|console}" >&2
        exit 2
        ;;
esac
