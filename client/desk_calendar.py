"""Today's meetings, from the calendars of the Calendar app on macOS. There are none on other systems."""

import asyncio
import logging
import sys
import unicodedata
from datetime import datetime, time, timedelta

from desk_data import Meeting, MockData

if sys.platform == "darwin":
    import EventKit
    import objc
    from Foundation import NSDate

log = logging.getLogger("desk.calendar")

REFRESH_INTERVAL = 30


async def keep_meetings_updated(data: MockData) -> None:
    """Replaces the made up meetings, with none if there is no permission to see the calendar."""
    data.meetings = []
    if sys.platform != "darwin":
        return
    await request_access()
    warned = False
    while True:
        meetings = []
        if has_access():  # Look every time, it can be changed in the system settings
            warned = False
            try:
                meetings = await asyncio.to_thread(fetch_meetings, datetime.now())
            except Exception:
                log.exception("can't read the calendar")
        elif not warned:
            warned = True
            log.warning(
                "no access to the calendar, so meetings are hidden. Allow full access for your terminal in "
                "System Settings > Privacy & Security > Calendars"
            )
        data.meetings = meetings
        await asyncio.sleep(REFRESH_INTERVAL)


def access_status() -> int:
    return EventKit.EKEventStore.authorizationStatusForEntityType_(EventKit.EKEntityTypeEvent)


def has_access() -> bool:
    # Same value as full access, which replaced it in macOS 14. Write only access is a different one
    return access_status() == EventKit.EKAuthorizationStatusAuthorized


async def request_access() -> None:
    """Asks the user, unless they already answered. The question is shown in the name of the terminal."""
    if access_status() != EventKit.EKAuthorizationStatusNotDetermined:
        return
    log.info("waiting for permission to see the calendar")
    loop = asyncio.get_running_loop()
    answered = asyncio.Event()

    def on_answer(_granted: bool, _error: object) -> None:  # From another thread
        loop.call_soon_threadsafe(answered.set)

    store = EventKit.EKEventStore.alloc().init()
    if hasattr(store, "requestFullAccessToEventsWithCompletion_"):
        store.requestFullAccessToEventsWithCompletion_(on_answer)
    else:  # Before macOS 14
        store.requestAccessToEntityType_completion_(EventKit.EKEntityTypeEvent, on_answer)
    await answered.wait()


def fetch_meetings(now: datetime) -> list[Meeting]:
    """All of today's meetings, including those that are already over."""
    start = datetime.combine(now, time())
    end = start + timedelta(days=1)
    with objc.autorelease_pool():
        # An existing store only finds out about changes through a run loop, which we don't have
        store = EventKit.EKEventStore.alloc().init()
        predicate = store.predicateForEventsWithStartDate_endDate_calendars_(
            NSDate.dateWithTimeIntervalSince1970_(start.timestamp()),
            NSDate.dateWithTimeIntervalSince1970_(end.timestamp()),
            None,
        )
        events = store.eventsMatchingPredicate_(predicate) or []
        meetings = [to_meeting(event) for event in events if is_meeting(event)]
    # Without those that ended exactly at midnight
    return sorted((meeting for meeting in meetings if meeting.end > start), key=lambda meeting: meeting.start)


def is_meeting(event: "EventKit.EKEvent") -> bool:
    """Leaves out holidays, birthdays and such, and what I'm not going to."""
    if event.isAllDay() or event.status() == EventKit.EKEventStatusCanceled:
        return False
    return not any(
        attendee.isCurrentUser() and attendee.participantStatus() == EventKit.EKParticipantStatusDeclined
        for attendee in event.attendees() or []
    )


def clean(text: str | None) -> str:
    """A single line, without emoji and invisible characters that the font doesn't have."""
    kept = (
        char for char in text or ""
        if char != "\ufe0f" and (char < "\u2000" or unicodedata.category(char) not in ("So", "Sk", "Cf"))
    )
    return " ".join("".join(kept).split())


def to_meeting(event: "EventKit.EKEvent") -> Meeting:
    title = clean(event.title())
    location = clean(event.location())
    return Meeting(
        datetime.fromtimestamp(event.startDate().timeIntervalSince1970()),
        datetime.fromtimestamp(event.endDate().timeIntervalSince1970()),
        title or "(No title)",
        "Online" if location.startswith(("https://", "http://")) else location,
    )
