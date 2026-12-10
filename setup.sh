#!/usr/bin/env bash

# INWIT one-command installer and launcher for Termux and Linux.
# Run with: bash setup.sh

set -Eeuo pipefail

APP_NAME="INWIT"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SCRIPT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
RUN_APP=1

usage() {
    cat <<'HELP'
INWIT setup helper

Usage:
  bash setup.sh                Install dependencies and start the bot
  bash setup.sh --setup-only   Install dependencies without starting the bot
  bash setup.sh --help         Show this help
HELP
}

log() {
    printf '\n[%s] %s\n' "$APP_NAME" "$1"
}

warn() {
    printf '\n[%s] WARNING: %s\n' "$APP_NAME" "$1" >&2
}

die() {
    printf '\n[%s] ERROR: %s\n' "$APP_NAME" "$1" >&2
    exit 1
}

command_exists() {
    command -v "$1" >/dev/null 2>&1
}

for argument in "$@"; do
    case "$argument" in
        --setup-only|--no-run)
            RUN_APP=0
            ;;
        --help|-h)
            usage
            exit 0
            ;;
        *)
            die "Unknown option: $argument"
            ;;
    esac
done

cd "$SCRIPT_DIR"

SUDO=""
if [[ "$(id -u)" -ne 0 ]] && command_exists sudo; then
    SUDO="sudo"
fi

run_system_command() {
    if [[ -n "$SUDO" ]]; then
        "$SUDO" "$@"
    else
        "$@"
    fi
}

install_system_packages() {
    if command_exists pkg; then
        log "Termux detected. Installing Git, Python, FFmpeg, Node.js and Rust build tools."
        pkg update -y
        pkg install -y git python ffmpeg nodejs rust clang cmake make binutils
        return
    fi

    if command_exists apt-get; then
        log "Debian/Ubuntu detected. Installing Git, Python, FFmpeg and Node.js."
        run_system_command apt-get update
        run_system_command apt-get install -y git python3 python3-pip python3-venv ffmpeg nodejs
        return
    fi

    if command_exists dnf; then
        log "Fedora/RHEL detected. Installing Git, Python, FFmpeg and Node.js."
        run_system_command dnf install -y git python3 python3-pip python3-virtualenv ffmpeg nodejs
        return
    fi

    if command_exists pacman; then
        log "Arch Linux detected. Installing Git, Python, FFmpeg and Node.js."
        run_system_command pacman -Sy --needed --noconfirm git python python-pip ffmpeg nodejs
        return
    fi

    if command_exists apk; then
        log "Alpine Linux detected. Installing Git, Python, FFmpeg and Node.js."
        run_system_command apk add git python3 py3-pip ffmpeg nodejs
        return
    fi

    die "No supported package manager was found. Install Python 3, pip, FFmpeg, ffprobe, Git and Node.js, then run this script again."
}

configure_termux_build() {
    if ! command_exists pkg; then
        return
    fi

    # pydantic-core is Rust code. Termux does not use glibc, so pip normally
    # has to compile it locally instead of using a Linux wheel. Maturin needs
    # this Android API level to choose the correct Rust target.
    if [[ -z "${ANDROID_API_LEVEL:-}" ]]; then
        ANDROID_API_LEVEL="24"
        if command_exists getprop; then
            device_api="$(getprop ro.build.version.sdk 2>/dev/null | tr -d '\r' || true)"
            if [[ "$device_api" =~ ^[0-9]+$ ]] && (( device_api >= 24 )); then
                ANDROID_API_LEVEL="$device_api"
            fi
        fi
        export ANDROID_API_LEVEL
    fi

    # Keep memory use reasonable on phones. Users can override this before
    # running the script: CARGO_BUILD_JOBS=4 bash setup.sh
    export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-2}"
    log "Termux Rust build enabled (Android API ${ANDROID_API_LEVEL}, ${CARGO_BUILD_JOBS} build jobs)."
}

find_python() {
    if command_exists python3; then
        printf '%s' "python3"
    elif command_exists python; then
        printf '%s' "python"
    else
        return 1
    fi
}

show_logo() {
    printf '\n'
    printf '  ██╗███╗   ██╗██╗    ██╗██╗████████╗\n'
    printf '  ██║████╗  ██║██║    ██║██║╚══██╔══╝\n'
    printf '  ██║██╔██╗ ██║██║ █╗ ██║██║   ██║   \n'
    printf '  ██║██║╚██╗██║██║███╗██║██║   ██║   \n'
    printf '  ██║██║ ╚████║╚███╔███╔╝██║   ██║   \n'
    printf '  ╚═╝╚═╝  ╚═══╝ ╚══╝╚══╝ ╚═╝   ╚═╝   \n'
    printf '\n'
}

has_configured_token() {
    if [[ -n "${BOT_TOKEN:-}" ]]; then
        return 0
    fi

    if [[ ! -f "$SCRIPT_DIR/secrets.json" ]]; then
        return 1
    fi

    "$VENV_PYTHON" -c 'import json, sys; data=json.load(open(sys.argv[1], encoding="utf-8")); token=data.get("bot_token"); raise SystemExit(0 if isinstance(token, str) and token.strip() else 1)' "$SCRIPT_DIR/secrets.json" >/dev/null 2>&1
}

create_config_from_prompt() {
    if ! [[ -t 0 ]]; then
        return 1
    fi

    printf '\nPaste your Telegram BotFather token. It will not be shown while typing.\n'
    read -r -s token
    printf '\n'

    if [[ -z "${token//[[:space:]]/}" ]]; then
        return 1
    fi

    BOT_TOKEN_INPUT="$token" "$VENV_PYTHON" - "$SCRIPT_DIR/secrets.json" <<'PY'
import json
import os
import sys

token = os.environ["BOT_TOKEN_INPUT"].strip()
with open(sys.argv[1], "w", encoding="utf-8") as file:
    json.dump({"bot_token": token}, file, indent=2)
    file.write("\n")
PY
    unset token BOT_TOKEN_INPUT
    chmod 600 "$SCRIPT_DIR/secrets.json" 2>/dev/null || true
}

log "Starting setup in $SCRIPT_DIR"

configure_termux_build

if ! command_exists python3 && ! command_exists python; then
    install_system_packages
fi

# Install the media tools even when Python was already present.
if ! command_exists ffmpeg || ! command_exists ffprobe || ! command_exists node; then
    install_system_packages
fi

# The first condition above may have installed Python before Termux was
# configured, so make sure the Rust build tools are present as well.
if command_exists pkg; then
    pkg install -y rust clang cmake make binutils
fi

PYTHON_BIN="$(find_python)" || die "Python was not found after installation."

if [[ ! -d "$VENV_DIR" ]]; then
    log "Creating the project Python environment."
    "$PYTHON_BIN" -m venv "$VENV_DIR" || die "Could not create the Python virtual environment."
fi

[[ -x "$VENV_PYTHON" ]] || die "The virtual environment is incomplete: $VENV_PYTHON was not found."

log "Installing Python packages."
PIP_DISABLE_PIP_VERSION_CHECK=1 "$VENV_PYTHON" -m pip install --upgrade pip
if command_exists pkg; then
    PIP_DISABLE_PIP_VERSION_CHECK=1 "$VENV_PYTHON" -m pip install --no-binary pydantic-core -r "$SCRIPT_DIR/requirements.txt"
else
    PIP_DISABLE_PIP_VERSION_CHECK=1 "$VENV_PYTHON" -m pip install -r "$SCRIPT_DIR/requirements.txt"
fi

if [[ ! -f "$SCRIPT_DIR/main_logo.png" ]]; then
    warn "main_logo.png is missing. The bot can run, but it cannot set its profile photo."
else
    log "Logo found: main_logo.png"
fi

if ! command_exists ffmpeg || ! command_exists ffprobe; then
    die "FFmpeg or ffprobe is still missing. Install them and run this script again."
fi

if ! command_exists node && ! command_exists deno; then
    warn "Node.js or Deno was not found. Some YouTube downloads may not work."
fi

if ! has_configured_token; then
    if [[ "$RUN_APP" -eq 0 ]]; then
        warn "No bot token is configured yet. Run this script again without --setup-only and paste the token from @BotFather."
    elif ! create_config_from_prompt; then
        die "No bot token found. Run this script in an interactive terminal, or create secrets.json beside main.py."
    fi
fi

if [[ "$RUN_APP" -eq 0 ]]; then
    log "Setup complete. Start the bot later with: bash setup.sh"
    exit 0
fi

show_logo
log "Starting the bot. Keep this terminal open. Press Ctrl+C to stop it."
exec "$VENV_PYTHON" "$SCRIPT_DIR/main.py"
