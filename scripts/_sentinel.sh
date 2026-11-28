# Shared by the Bash entry points. The checkout is independent of the calling directory.
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
tools_dir="$repo/.sentinel-tools/linux"
project_env="$repo/.venv-sentinel-linux"
uv_release=0.11.25

supported_uv() {
    local version
    version=$("$1" --version 2>/dev/null) || return 1
    [[ $version =~ ^uv[[:space:]]([0-9]+)\.([0-9]+)\.([0-9]+)([[:space:]]|$) ]] || return 1
    (( BASH_REMATCH[1] > 0 || BASH_REMATCH[2] > 11 ||
        (BASH_REMATCH[2] == 11 && BASH_REMATCH[3] >= 25) ))
}

find_uv() {
    local candidate
    if [[ -x $tools_dir/uv ]] && supported_uv "$tools_dir/uv"; then
        printf '%s\n' "$tools_dir/uv"
    elif candidate=$(type -P uv) && supported_uv "$candidate"; then
        printf '%s\n' "$candidate"
    elif [[ -x $HOME/.local/bin/uv ]] && supported_uv "$HOME/.local/bin/uv"; then
        printf '%s\n' "$HOME/.local/bin/uv"
    else
        return 1
    fi
}

install_uv() (
    local arch checksum asset work downloaded tool answer
    local missing=()
    for tool in curl tar sha256sum; do
        command -v "$tool" >/dev/null || missing+=("$tool")
    done
    if ((${#missing[@]})); then
        printf 'Missing download tools: %s\n' "${missing[*]}" >&2
        if [[ -t 0 ]] && command -v sudo >/dev/null && command -v apt-get >/dev/null &&
            read -r -p 'Allow sudo to install the Ubuntu download prerequisites? [y/N] ' answer &&
            [[ $answer == [yY] || $answer == [yY][eE][sS] ]]; then
            sudo apt-get update
            sudo apt-get install -y ca-certificates curl tar coreutils
        else
            echo 'On Ubuntu run: sudo apt install ca-certificates curl tar coreutils' >&2
            return 1
        fi
    fi
    arch=$(uname -m)
    # SHA-256 values from the immutable upstream uv 0.11.25 release.
    case "$arch" in
        x86_64) checksum=1db18b5e76fa645a7f3865773139bdec8e2d46adbdbb35e7410b34fa8015ccd2 ;;
        aarch64) checksum=e0e9d73f74e06a7dcd53910d5962146ab48f0af9c92cc8df33a37baa0121014d ;;
        *) printf 'Install uv %s or newer for %s, then rerun setup.\n' "$uv_release" "$arch" >&2; return 1 ;;
    esac
    asset="uv-$arch-unknown-linux-gnu"
    mkdir -p -- "$tools_dir"
    work=$(mktemp -d -- "$tools_dir/uv.XXXXXXXX")
    trap 'rm -f -- "$work/$asset.tar.gz" "$work/uv"; rmdir -- "$work"' EXIT
    downloaded="$work/$asset.tar.gz"
    printf 'Downloading uv %s into %s\n' "$uv_release" "$tools_dir"
    curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --tlsv1.2 \
        --output "$downloaded" "https://releases.astral.sh/github/uv/releases/download/$uv_release/$asset.tar.gz"
    if ! printf '%s  %s\n' "$checksum" "$downloaded" | sha256sum --check --status; then
        echo 'Downloaded uv failed SHA-256 verification.' >&2
        return 1
    fi
    tar -xOf "$downloaded" "$asset/uv" > "$work/uv"
    chmod 700 "$work/uv"
    mv -f -- "$work/uv" "$tools_dir/uv"
)

sentinel_entrypoint() {
    local action=$1 uv_command pin interpreter
    shift
    if [[ $(uname -s) != Linux ]]; then
        echo 'Use the Bash scripts inside Ubuntu/WSL or use the PowerShell scripts on native Windows.' >&2
        return 2
    fi
    if [[ ${1:-} == --help || ${1:-} == -h ]]; then
        printf 'Usage: bash scripts/%s.sh' "$action"
        case "$action" in setup|start|restart|doctor) printf ' [sitl]' ;; esac
        if [[ $action == console ]]; then printf ' [tui]'; fi
        printf '\n'
        return 0
    fi
    if [[ $# -gt 0 ]]; then
        case "$action:$#:$1" in
            setup:1:sitl|start:1:sitl|restart:1:sitl|doctor:1:sitl|console:1:tui) ;;
            *) printf 'Invalid arguments. Run bash scripts/%s.sh --help.\n' "$action" >&2; return 2 ;;
        esac
    fi

    cd -- "$repo"
    uv_command=$(find_uv) || uv_command=
    if [[ $action == setup ]]; then
        if [[ -z $uv_command ]]; then
            install_uv
            uv_command="$tools_dir/uv"
        fi
        export UV_PYTHON_INSTALL_DIR="$tools_dir/python"
        export UV_PROJECT_ENVIRONMENT="$project_env"
        export UV_CACHE_DIR="${UV_CACHE_DIR:-$tools_dir/cache}"
        pin=$(tr -d '\r\n' < .python-version)
        if ! interpreter=$("$uv_command" python find "$pin" --system --no-python-downloads 2>/dev/null); then
            UV_PYTHON_DOWNLOADS=manual "$uv_command" python install "$pin" --no-bin
            interpreter=$("$uv_command" python find "$pin" --system --no-python-downloads)
        fi
        "$uv_command" sync --locked --extra ml --no-dev --python "$interpreter"
    fi

    export SENTINEL_UV="$uv_command"
    if [[ -n $uv_command ]]; then
        export PATH="$(dirname -- "$uv_command"):$PATH"
    fi
    export SENTINEL_APP_PYTHON="$project_env/bin/python"
    if [[ ! -x $SENTINEL_APP_PYTHON ]]; then
        if [[ $action == doctor ]]; then
            printf 'uv %s or newer: %s\n' "$uv_release" "${uv_command:-missing}"
            printf 'Project Python environment: missing (%s)\n' "$project_env"
            if [[ -z $uv_command ]]; then
                local tool
                for tool in curl tar sha256sum; do
                    command -v "$tool" >/dev/null || printf 'Bootstrap tool missing: %s\n' "$tool"
                done
            fi
        fi
        if [[ ${1:-} == sitl ]]; then
            echo 'Run bash scripts/setup.sh sitl first.' >&2
        else
            echo 'Run bash scripts/setup.sh first.' >&2
        fi
        return 1
    fi
    exec "$SENTINEL_APP_PYTHON" "$repo/scripts/sentinel.py" "$action" "$@"
}
