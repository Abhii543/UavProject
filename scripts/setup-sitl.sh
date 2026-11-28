#!/usr/bin/env bash
set -euo pipefail
umask 077

scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
export SENTINEL_SITL_HOME="${SENTINEL_SITL_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/sentinel-uav/sitl-toolchain}"
export SENTINEL_RUNTIME_DIR="${SENTINEL_RUNTIME_DIR:-${SENTINEL_STATE_HOME:-$HOME/.local/state/sentinel-uav}/portable-sitl}"
source "$scripts/signed-sitl.sh"

if [[ $(uname -s) != Linux ]]; then
    echo "Signed SITL requires Ubuntu or Ubuntu in WSL2." >&2
    exit 1
fi

case "${1:-}" in
    ""|doctor) ;;
    *) echo "Usage: bash scripts/setup-sitl.sh [doctor]" >&2; exit 2 ;;
esac

origin=https://github.com/ArduPilot/ardupilot.git
python_packages=(empy==3.3.4 MAVProxy==1.8.75 pymavlink==2.4.50
    dronecan==1.0.27 geocoder==1.38.1 pexpect==4.9.0 PyYAML==6.0.4)

missing_packages() {
    local package release glib=libglib2.0-0
    # Ubuntu 24.04 and later use the time64 package name.
    if [[ -r /etc/os-release ]]; then
        source /etc/os-release
        release=${VERSION_ID:-0}
        if [[ ${ID:-} == ubuntu && ${release%%.*} -ge 24 ]]; then glib=libglib2.0-0t64; fi
    fi
    for package in build-essential ca-certificates gawk git iproute2 libgl1 "$glib" \
        pkg-config python3-dev python3-venv util-linux; do
        if [[ $(dpkg-query -W -f='${Status}' "$package" 2>/dev/null) != "install ok installed" ]]; then
            printf '%s\n' "$package"
        fi
    done
}

install_packages() {
    if ! command -v dpkg-query >/dev/null || ! command -v apt-get >/dev/null; then
        echo "Install native ArduPilot SITL build dependencies on Ubuntu first. See README.md." >&2
        exit 1
    fi
    local packages reply
    mapfile -t packages < <(missing_packages)
    if (("${#packages[@]}" == 0)); then return; fi

    printf 'SITL needs these Ubuntu packages: %s\n' "${packages[*]}"
    if ! command -v sudo >/dev/null || [[ ! -t 0 ]] ||
        ! read -r -p 'Install these packages with sudo? [y/N] ' reply ||
        [[ ! $reply =~ ^[Yy]$ ]]; then
        printf 'Run sudo apt-get update, then sudo apt-get install --no-install-recommends %s\n' "${packages[*]}" >&2
        exit 1
    fi
    sudo apt-get update
    sudo apt-get install --no-install-recommends "${packages[@]}"
}

proxy_available() {
    [[ -x $ap_python && -x ${ap_python%/*}/mavproxy.py ]] &&
        "$ap_python" -B -c 'from importlib.util import find_spec; import pymavlink, serial; assert find_spec("MAVProxy.mavproxy")' \
        >/dev/null 2>&1
}

doctor() {
    local failed=0 tool
    for tool in git ss flock; do
        if ! command -v "$tool" >/dev/null; then
            printf 'Missing executable: %s\n' "$tool"
            failed=1
        fi
    done
    if [[ $(git -C "$ap" rev-parse HEAD 2>/dev/null) != "$revision" ]]; then
        printf 'Missing pinned ArduPilot checkout (%s): %s\n' "$revision" "$ap"
        failed=1
    fi
    if ! proxy_available; then
        printf 'Missing MAVProxy environment: %s\n' "$ap_python"
        failed=1
    fi
    if ! check_binary; then
        printf 'Missing or invalid signed SITL executable: %s\n' "$cache/$binary"
        failed=1
    fi
    if [[ ! -s $state/sitl/eeprom.bin || ! -f $state/sitl/phase3.parm ]]; then
        printf 'Missing commissioned simulator state: %s/sitl\n' "$state"
        failed=1
    fi
    if ((failed)); then
        if command -v dpkg-query >/dev/null; then
            local packages
            mapfile -t packages < <(missing_packages)
            if (("${#packages[@]}")); then printf 'Missing Ubuntu packages: %s\n' "${packages[*]}"; fi
        fi
        echo "Run bash scripts/setup.sh sitl."
    else
        echo "Signed SITL prerequisites are present."
    fi
    return "$failed"
}

if [[ ${1:-} == doctor ]]; then
    doctor
    exit
fi

if ((EUID == 0)); then
    echo "Run SENTINEL setup as your normal Ubuntu user." >&2
    exit 1
fi
if [[ ${SENTINEL_APP_PYTHON:-} != /* || ! -x $SENTINEL_APP_PYTHON ]]; then
    echo "Run bash scripts/setup.sh sitl to prepare the application environment first." >&2
    exit 1
fi

# Validate paths before writing toolchain files or simulator state.
"$SENTINEL_APP_PYTHON" - "$sitl_home" "$cache" "$state" <<'PY'
import os
import sys
from pathlib import Path

from sentinel_uav.runtime import resolve_runtime_directory

for argument in sys.argv[1:]:
    path = resolve_runtime_directory(Path(argument))
    if os.environ.get("WSL_DISTRO_NAME") and path.is_relative_to("/mnt"):
        raise SystemExit(f"Use a private Linux filesystem path in WSL: {path}")
PY
require_runtime

if [[ -n ${SENTINEL_ARDUPILOT_PYTHON:-} ]] && ! proxy_available; then
    echo "The specified ArduPilot Python environment cannot run MAVProxy: $ap_python" >&2
    exit 1
fi
if [[ -n ${SENTINEL_ARDUPILOT_DIR:-} ]] && ! check_binary; then
    echo "The existing ArduPilot checkout needs a checksum-verified signed cache." >&2
    echo "Select a managed toolchain or explicitly run bash scripts/signed-sitl.sh build." >&2
    exit 1
fi

if ! check_binary || ! proxy_available || ! command -v ss >/dev/null || ! command -v flock >/dev/null; then
    install_packages
fi
mkdir -p -- "$sitl_home" "$cache"
exec 9>"$sitl_home/setup.lock"
if ! flock -n 9; then
    echo "Another signed SITL setup is already running." >&2
    exit 1
fi

if [[ -z ${SENTINEL_ARDUPILOT_DIR:-} ]]; then
    if [[ -L $ap ]]; then
        echo "Default ArduPilot path is a symlink. Select an existing toolchain explicitly." >&2
        exit 1
    fi
    if [[ ! -e $ap ]]; then
        git init -q "$ap"
        git -C "$ap" remote add origin "$origin"
    fi
    if ! git -C "$ap" rev-parse --verify HEAD >/dev/null 2>&1; then
        if [[ ! -d $ap/.git || $(git -C "$ap" remote get-url origin 2>/dev/null) != "$origin" ||
            -n $(git -C "$ap" status --porcelain) ]]; then
            echo "Cannot resume the ArduPilot checkout at $ap. Set a fresh SENTINEL_SITL_HOME." >&2
            exit 1
        fi
        git -C "$ap" fetch --depth 1 origin "$revision"
        git -C "$ap" checkout --detach "$revision"
    fi
fi
check_revision

if ! proxy_available; then
    if [[ -L $sitl_home/venv ]]; then
        echo "Default ArduPilot environment is a symlink: $sitl_home/venv" >&2
        exit 1
    fi
    if [[ ! -x $ap_python ]]; then /usr/bin/python3 -m venv "$sitl_home/venv"; fi
    "$ap_python" -m pip --require-virtualenv install "${python_packages[@]}"
fi
check_tools

if [[ -z ${SENTINEL_ARDUPILOT_DIR:-} ]] && ! check_binary; then
    if [[ ! -x $stock ]]; then
        (
            flock 6
            if [[ -x $stock ]]; then exit; fi
            if [[ -n $(git -C "$ap" status --porcelain --ignore-submodules=untracked) ]]; then
                echo "The ArduPilot source has local changes. Use a fresh SENTINEL_SITL_HOME." >&2
                exit 1
            fi
            cd "$ap"
            git submodule update --init --recursive --depth 1 --jobs 3
            export PATH="${ap_python%/*}:$PATH"
            "$ap_python" ./waf configure --board sitl
            "$ap_python" ./waf copter -j 3
        ) 6>"$cache/build.lock"
    fi
    bash "$scripts/signed-sitl.sh" build
fi
if ! check_binary; then
    echo "The signed executable is missing or its checksum changed during setup." >&2
    exit 1
fi

# Simulator and provisioning take the same lock. Keep a previous EEPROM in
# place and run first-time commissioning in its own working directory.
claim_simulator
if [[ -s eeprom.bin ]]; then
    printf 'Reusing existing signed simulator state: %s/sitl\n' "$state"
    exit
fi
if [[ -e eeprom.bin || -L eeprom.bin || ! -f phase3.parm || ! -x $stock ]]; then
    echo "Missing stock binary or incomplete SITL state. Existing files were preserved." >&2
    exit 1
fi
if [[ -e phase3-provision.sock || -L phase3-provision.sock ]]; then
    echo "The private provisioning socket already exists. Stop its owner or use a fresh runtime." >&2
    exit 1
fi

work=$(mktemp -d ".provision.XXXXXX")
(
    cd "$work"
    exec env TMPDIR=. "$stock" \
        --model quad --speedup 1 --slave 0 --sim-address=127.0.0.1 -I0 \
        --defaults ../phase3.parm --serial0=uds:../phase3-provision.sock:wait \
        --serial1=none --serial2=none --rc-in-port=uds:rcin.sock
) > "$work/ArduCopter.log" 2>&1 &
simulator=$!
stop_simulator() {
    if [[ -n $simulator ]]; then
        kill -TERM "$simulator" 2>/dev/null || true
        wait "$simulator" 2>/dev/null || true
        simulator=
    fi
    if [[ -S phase3-provision.sock ]]; then rm -- phase3-provision.sock; fi
}
trap stop_simulator EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

for ((attempt = 0; attempt < 150; attempt++)); do
    if [[ -S phase3-provision.sock ]] || ! kill -0 "$simulator" 2>/dev/null; then break; fi
    sleep .1
done
if [[ ! -S phase3-provision.sock ]] ||
    ! SENTINEL_SITL_PROVISION_BINARY="$stock" "$SENTINEL_APP_PYTHON" -m sentinel_uav.secure admin provision-sitl \
        --runtime-dir "$state"; then
    printf 'Signed provisioning failed. See %s/sitl/%s/ArduCopter.log\n' "$state" "$work" >&2
    exit 1
fi
stop_simulator
if [[ ! -s $work/eeprom.bin ]]; then
    echo "Provisioning reported a verified heartbeat but did not persist an EEPROM." >&2
    exit 1
fi
ln -- "$work/eeprom.bin" eeprom.bin
rm -- "$work/eeprom.bin"
echo "Signed simulator setup is ready. Run bash scripts/start.sh sitl."
