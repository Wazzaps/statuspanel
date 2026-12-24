"""Waiting until this computer is really awake. Only on macOS, other systems always are.

While macOS sleeps it still wakes up for a few seconds every now and then, with the screen off and usually before there
is a network. We keep running then, but whatever needs the network or the location is likely to fail.
"""

import asyncio
import ctypes
import sys
import time

CHECK_INTERVAL = 5
VIDEO_CAPABILITY = 2  # kIOPMCapabilityVideo, it's there even when only the screen is off

if sys.platform == "darwin":
    iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")


def is_dark_wake() -> bool:
    if sys.platform != "darwin":
        return False
    return not iokit.IOPMConnectionGetSystemCapabilities() & VIDEO_CAPABILITY


async def wait_awake(seconds: float, settle_time: float) -> None:
    """Waits this long, and then until the computer is awake for at least `settle_time` without a break.

    Unlike with `asyncio.sleep`, the time that the computer sleeps counts as well.
    """
    now = time.time()
    done_at = now + seconds
    settled_at = now + settle_time if is_dark_wake() else now
    while time.time() < max(done_at, settled_at):
        before = time.time()
        await asyncio.sleep(CHECK_INTERVAL)
        now = time.time()
        if is_dark_wake() or now - before > 2 * CHECK_INTERVAL:  # It slept in between
            settled_at = now + settle_time
