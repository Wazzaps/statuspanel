#!/usr/bin/env bash
# Wrapper around ESP-IDF's idf.py, run against ./firmware.
#
# ESP-IDF and its toolchain live entirely in ./.esp (gitignored) and are
# downloaded the first time this script runs. Delete .esp to start over.
#
#   ./idf.sh build
#   ./idf.sh flash monitor        # finds the board's serial port by itself
#   ./idf.sh -p /dev/ttyX flash
set -euo pipefail

IDF_VERSION=v5.4.1
IDF_TARGET_CHIP=esp32s3
PYTHON_VERSION=3.12 # IDF 5.4 predates the python shipped by newer distros

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ESP_DIR="$ROOT/.esp"
STAMP="$ESP_DIR/.installed-$IDF_VERSION-$IDF_TARGET_CHIP"

export IDF_PATH="$ESP_DIR/esp-idf-$IDF_VERSION"
export IDF_TOOLS_PATH="$ESP_DIR/tools"
export IDF_COMPONENT_CACHE_PATH="$ESP_DIR/component-cache"
unset IDF_PYTHON_ENV_PATH # don't pick up some other activated IDF

find_python() {
    if command -v uv >/dev/null; then
        export UV_PYTHON_INSTALL_DIR="$ESP_DIR/python"
        uv python install --no-bin -q "$PYTHON_VERSION" >&2
        uv python find --managed-python --no-project "$PYTHON_VERSION"
    else
        command -v python3
    fi
}

bootstrap() {
    echo ">> Installing ESP-IDF $IDF_VERSION into $ESP_DIR (a few GB, first run only)" >&2
    mkdir -p "$ESP_DIR"

    if [[ ! -e "$IDF_PATH/.clone-complete" ]]; then
        rm -rf "$IDF_PATH" # left over from an interrupted clone
        # No background maintenance, it would keep running after the clone is done
        GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=maintenance.auto GIT_CONFIG_VALUE_0=false \
            git clone --depth 1 --branch "$IDF_VERSION" \
            --recurse-submodules --shallow-submodules --jobs 8 \
            https://github.com/espressif/esp-idf.git "$IDF_PATH"
        touch "$IDF_PATH/.clone-complete"
    fi

    local python
    python="$(find_python)"
    "$python" "$IDF_PATH/tools/idf_tools.py" install --targets "$IDF_TARGET_CHIP"
    "$python" "$IDF_PATH/tools/idf_tools.py" install-python-env
    rm -rf "$IDF_TOOLS_PATH/dist" # archives of what was just installed
    touch "$STAMP"
}

# The board shows up as a CH340 (or native Espressif USB). Match on the USB
# vendor so that we never try to flash some unrelated serial device.
find_port() {
    local tty vendor
    for tty in /dev/ttyUSB* /dev/ttyACM*; do
        [[ -e "$tty" ]] || continue
        vendor="$(udevadm info -q property -n "$tty" 2>/dev/null | sed -n 's/^ID_VENDOR_ID=//p')"
        if [[ "$vendor" == 1a86 || "$vendor" == 303a ]]; then
            echo "$tty"
            return
        fi
    done
}

[[ -e "$STAMP" ]] || bootstrap

if [[ -z "${ESPPORT:-}" ]]; then
    ESPPORT="$(find_port)"
    if [[ -n "$ESPPORT" ]]; then
        export ESPPORT
    else
        unset ESPPORT
        for arg in "$@"; do
            case "$arg" in
                -p|--port|-p?*|--port=*) break ;;
                *flash*|monitor)
                    echo "No CH340/Espressif serial port found, pass one with -p" >&2
                    exit 1 ;;
            esac
        done
    fi
fi

# Equivalent to sourcing export.sh, but that one hides failures
PYTHON="$(echo "$IDF_TOOLS_PATH"/python_env/*/bin/python)"
env_vars="$("$PYTHON" "$IDF_PATH/tools/idf_tools.py" export --format key-value)"
while IFS='=' read -r key value; do
    [[ -n "$key" ]] && export "$key=${value//\$PATH/$PATH}"
done <<<"$env_vars"

exec "$PYTHON" "$IDF_PATH/tools/idf.py" -C "$ROOT/firmware" "$@"
