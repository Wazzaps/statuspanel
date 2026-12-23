#!/usr/bin/env bash
# Wrapper around ESP-IDF's idf.py, run against ./firmware.
#
# ESP-IDF and its toolchain live entirely in ./.esp (gitignored) and are
# downloaded the first time this script runs. Delete .esp to start over.
# The only requirement is uv, which takes care of everything Python.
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
TOOLS_STAMP="$ESP_DIR/.installed-$IDF_VERSION-$IDF_TARGET_CHIP"

export IDF_PATH="$ESP_DIR/esp-idf-$IDF_VERSION"
export IDF_TOOLS_PATH="$ESP_DIR/tools"
export IDF_COMPONENT_CACHE_PATH="$ESP_DIR/component-cache"
export IDF_PYTHON_ENV_PATH="$ESP_DIR/python-env-$IDF_VERSION-py$PYTHON_VERSION"
export UV_PYTHON_INSTALL_DIR="$ESP_DIR/python"
PYTHON="$IDF_PYTHON_ENV_PATH/bin/python"

if ! command -v uv >/dev/null; then
    echo "uv is required, see https://docs.astral.sh/uv/getting-started/installation/" >&2
    exit 1
fi

clone_idf() {
    rm -rf "$IDF_PATH" # left over from an interrupted clone
    # No background maintenance, it would keep running after the clone is done
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=maintenance.auto GIT_CONFIG_VALUE_0=false \
        git clone --depth 1 --branch "$IDF_VERSION" \
        --recurse-submodules --shallow-submodules --jobs 8 \
        https://github.com/espressif/esp-idf.git "$IDF_PATH"
    touch "$IDF_PATH/.clone-complete"
}

# Same as `idf_tools.py install-python-env`, but that one uses venv and pip
install_python_env() {
    local version="${IDF_VERSION#v}"
    version="${version%.*}" # just major.minor
    local constraints="espidf.constraints.v$version.txt"

    mkdir -p "$IDF_TOOLS_PATH"
    # idf.py looks for it there as well
    curl -fsSL --retry 3 -o "$IDF_TOOLS_PATH/$constraints" "https://dl.espressif.com/dl/esp-idf/$constraints"

    uv venv --clear --no-project --managed-python --python "$PYTHON_VERSION" "$IDF_PYTHON_ENV_PATH"
    uv pip install --python "$PYTHON" \
        -r "$IDF_PATH/tools/requirements/requirements.core.txt" -c "$IDF_TOOLS_PATH/$constraints"
    echo -n "$version" >"$IDF_PYTHON_ENV_PATH/idf_version.txt"
    touch "$IDF_PYTHON_ENV_PATH/.complete"
}

install_tools() {
    "$PYTHON" "$IDF_PATH/tools/idf_tools.py" install --targets "$IDF_TARGET_CHIP"
    rm -rf "$IDF_TOOLS_PATH/dist" # archives of what was just installed
    touch "$TOOLS_STAMP"
}

# The board shows up as a CH340 (or native Espressif USB). Match on the USB
# vendor so that we never try to flash some unrelated serial device.
find_port() {
    local tty vendor
    if [[ "$(uname)" == Darwin ]]; then # No udev, but pyserial knows the vendor as well
        "$PYTHON" -c 'from serial.tools.list_ports import comports
print(next((p.device for p in comports() if p.vid in (0x1a86, 0x303a)), ""))'
        return
    fi
    for tty in /dev/ttyUSB* /dev/ttyACM*; do
        [[ -e "$tty" ]] || continue
        vendor="$(udevadm info -q property -n "$tty" 2>/dev/null | sed -n 's/^ID_VENDOR_ID=//p')"
        if [[ "$vendor" == 1a86 || "$vendor" == 303a ]]; then
            echo "$tty"
            return
        fi
    done
}

if [[ ! -e "$TOOLS_STAMP" ]]; then
    echo ">> Installing ESP-IDF $IDF_VERSION into $ESP_DIR (a few GB, first run only)" >&2
fi
[[ -e "$IDF_PATH/.clone-complete" ]] || clone_idf
[[ -e "$IDF_PYTHON_ENV_PATH/.complete" ]] || install_python_env
[[ -e "$TOOLS_STAMP" ]] || install_tools

# Shared between the firmware and the client, whoever has it can use the panel
KEY_FILE="$ROOT/statuspanel.key"
if [[ ! -e "$KEY_FILE" ]]; then
    echo ">> Creating a new key in $KEY_FILE" >&2
    (umask 077 && head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n' >"$KEY_FILE.tmp")
    mv "$KEY_FILE.tmp" "$KEY_FILE"
fi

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
env_vars="$("$PYTHON" "$IDF_PATH/tools/idf_tools.py" export --format key-value)"
while IFS='=' read -r key value; do
    [[ -n "$key" ]] && export "$key=${value//\$PATH/$PATH}"
done <<<"$env_vars"

exec "$PYTHON" "$IDF_PATH/tools/idf.py" -C "$ROOT/firmware" "$@"
