#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["bleak>=1.0", "cryptography>=42", "heatshrink2>=0.13", "numpy", "pillow>=10.1"]
# ///
"""Installs the desk demo as a LaunchAgent, so it always runs in the background on this Mac.

The panel has to be on and nearby, since the agent only connects to the one that's found now. All of the options are
passed to desk_demo.py, for example:

    ./launchagent/install.py --github-org NAME --idle-after 120

Run it again to change the options, or after moving the repository. Use start.sh and stop.sh to start and stop it.
"""

import asyncio
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLIENT = HERE.parent / "client"
sys.path.insert(0, str(CLIENT))

from bleak import BleakScanner
from bleak.exc import BleakError

from statuspanel import KEY_FILE, SERVICE_UUID

LABEL = "local.statuspanel"  # Also in start.sh and stop.sh
SERVICE = f"gui/{os.getuid()}/{LABEL}"
APP = Path.home() / "Applications" / "Status Panel.app"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG = Path.home() / "Library" / "Logs" / "statuspanel.log"

SCAN_TIMEOUT = 15
CONNECT_TIMEOUT = 60
# These make it exit right away, or are up to us
UNSUPPORTED_OPTIONS = ("--address", "--preview", "--setup-weather")

INFO = {
    "CFBundleIdentifier": LABEL,
    "CFBundleName": "Status Panel",
    "CFBundleExecutable": "launcher",
    "CFBundlePackageType": "APPL",
    "CFBundleShortVersionString": "1.0",
    "LSUIElement": True,
    "NSBluetoothAlwaysUsageDescription": "To connect to the status panel on your desk.",
    "NSCalendarsFullAccessUsageDescription": "To show today's meetings on the status panel.",
    "NSCalendarsUsageDescription": "To show today's meetings on the status panel.",
}


def is_loaded() -> bool:
    return subprocess.run(["launchctl", "print", SERVICE], capture_output=True).returncode == 0


def find_panel() -> str:
    """The identifier that macOS gave to the panel. It's different on every Mac, the real address is hidden from us."""
    print("Looking for the panel")
    device = asyncio.run(
        BleakScanner.find_device_by_filter(lambda _, adv: SERVICE_UUID in adv.service_uuids, timeout=SCAN_TIMEOUT)
    )
    if device is None:
        sys.exit("No panel found. It has to be on, nearby, and not connected to anything else. Nothing was changed")
    print(f"Found {device.address}")
    return device.address


def install_app() -> None:
    """macOS only asks for permission to use the calendar and Bluetooth in the name of an app that says why."""
    with tempfile.TemporaryDirectory() as directory:
        app = Path(directory) / APP.name
        launcher = app / "Contents" / "MacOS" / INFO["CFBundleExecutable"]
        launcher.parent.mkdir(parents=True)
        (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(INFO))
        subprocess.run(["/usr/bin/clang", "-O2", "-Wall", "-o", launcher, HERE / "launcher.c"], check=True)
        # The same files get the same signature, so macOS doesn't ask again after installing it again
        subprocess.run(["codesign", "--force", "--sign", "-", "--identifier", LABEL, app], check=True, capture_output=True)
        if APP.exists():
            shutil.rmtree(APP)
        APP.parent.mkdir(exist_ok=True)
        shutil.move(app, APP)


def install_agent(address: str, options: list[str]) -> None:
    uv = os.environ.get("UV") or shutil.which("uv")
    if uv is None:
        sys.exit("uv is required, see https://docs.astral.sh/uv/getting-started/installation/")
    # Agents don't get the PATH of the shell
    path = ["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local/bin"), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    gh = shutil.which("gh")
    if gh is not None and str(Path(gh).parent) not in path:
        path.insert(0, str(Path(gh).parent))
    PLIST.parent.mkdir(exist_ok=True)
    PLIST.write_bytes(plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [
            str(APP / "Contents" / "MacOS" / INFO["CFBundleExecutable"]),
            uv, "run", "--quiet", "--script", str(CLIENT / "desk_demo.py"), "--address", address, *options,
        ],
        "EnvironmentVariables": {"PATH": ":".join(path), "PYTHONUNBUFFERED": "1"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "ProcessType": "Interactive",
        "LimitLoadToSessionType": "Aqua",
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    }, sort_keys=False))


def wait_until_connected(log_start: int, previous: bytes | None) -> None:
    """`previous` is the agent to go back to if this one doesn't run at all."""
    print("Waiting for it to connect")
    deadline = time.monotonic() + CONNECT_TIMEOUT
    while True:
        log = ""
        if LOG.exists():
            with LOG.open("rb") as file:
                file.seek(log_start)
                log = file.read().decode(errors="replace")
        if re.search(r" connected$", log, re.MULTILINE):
            return
        state = subprocess.run(["launchctl", "print", SERVICE], capture_output=True, text=True).stdout
        if re.search(r"last exit code = \d", state):
            subprocess.run([HERE / "stop.sh"], check=True)
            if previous is None:
                PLIST.unlink()  # Otherwise it fails again on every login
                sys.exit(f"{log}\nIt doesn't run with these options, so it was removed")
            PLIST.write_bytes(previous)
            subprocess.run([HERE / "start.sh"], check=True)
            sys.exit(f"{log}\nIt doesn't run with these options, so the previous ones are back")
        if time.monotonic() > deadline:
            sys.exit(f"{log}\nIt's installed and keeps trying, but didn't connect yet. The log is in {LOG}")
        time.sleep(0.5)


def main() -> None:
    sys.stdout.reconfigure(line_buffering=True)  # Keeps the order with what the other scripts print
    options = sys.argv[1:]
    if "-h" in options or "--help" in options:
        print(__doc__)
        subprocess.run([CLIENT / "desk_demo.py", "--help"], check=True)
        return
    for option in options:
        if option.split("=")[0] in UNSUPPORTED_OPTIONS:
            sys.exit(f"{option} can't be used here")
    if sys.platform != "darwin":
        sys.exit("This is only for macOS")
    if not KEY_FILE.exists():
        sys.exit(f"{KEY_FILE} is missing, flash the panel with ./idf.sh first")

    # The panel can't be found while something is connected to it
    was_loaded = is_loaded()
    if was_loaded:
        subprocess.run([HERE / "stop.sh"], check=True)
    try:
        address = find_panel()
    except BaseException as e:
        if was_loaded:
            subprocess.run([HERE / "start.sh"], check=True)
        if isinstance(e, BleakError):
            sys.exit(f"Can't use Bluetooth: {e}")
        raise

    previous = PLIST.read_bytes() if PLIST.exists() else None
    install_app()
    install_agent(address, options)
    log_start = LOG.stat().st_size if LOG.exists() else 0
    subprocess.run([HERE / "start.sh"], check=True)
    wait_until_connected(log_start, previous)
    print("Connected")


if __name__ == "__main__":
    main()
