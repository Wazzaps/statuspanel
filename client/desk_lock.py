"""Whether this computer is locked. Only on macOS, other systems are never locked."""

import sys

if sys.platform == "darwin":
    import Quartz


def is_computer_locked() -> bool:
    if sys.platform != "darwin":
        return False
    session = Quartz.CGSessionCopyCurrentDictionary()  # None without a graphical session
    return session is not None and bool(session.get("CGSSessionScreenIsLocked", False))
