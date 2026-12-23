"""Everything that the desk demo shows. It's all made up, except for the meetings, weather, Claude
sessions and my pull requests, see desk_calendar.py, desk_weather.py, desk_claude.py and desk_github.py.

To use real data write another class with the same fields and methods as `MockData`.
"""

import random
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum


@dataclass
class Meeting:
    start: datetime
    end: datetime
    title: str
    room: str  # May be empty


@dataclass
class Weather:
    temperature: int
    condition: str  # sun, moon, cloud or rain
    summary: str
    wind: str


class ChatKind(Enum):
    VIP = "VIPs"
    DM = "DMs"
    GROUP = "Groups"


@dataclass
class Chat:
    kind: ChatKind
    name: str
    unread: int
    preview: str
    url: str = "https://app.slack.com/client"


class SessionState(Enum):
    """By how much it needs my attention"""

    WAITING = "Waiting for me"
    DONE = "Done"  # And I haven't seen it yet
    RUNNING = "In progress"
    IDLE = "Idle"


@dataclass
class Question:
    text: str
    options: list[str]
    details: str = ""
    """What it's about, like the command that Claude wants to run"""
    multiple: bool = False
    chosen: list[str] = field(default_factory=list, compare=False)
    """The options that are checked so far, if there can be multiple"""


@dataclass
class Session:
    id: str
    title: str
    project: str
    state: SessionState
    message: str
    questions: list[Question] = field(default_factory=list)
    """Not answered yet, the first one is the current one"""
    answers: list[str] = field(default_factory=list)
    done_at: float | None = None
    url: str = "https://claude.ai/code"
    on_answer: Callable[["Session", Question, list[str]], None] | None = None
    """For real sessions, the made up ones continue by themselves"""


STALE_PR_AGE = timedelta(weeks=2)  # Since the last push


class CiState(Enum):
    RUNNING = "CI running"
    SUCCESS = "CI passed"
    FAILED = "CI failed"
    NONE = "No CI"


class PrState(Enum):
    """By how much it needs my attention"""

    MERGE_QUEUE_FAILED = "Failed merge queue"
    CHANGES_REQUESTED = "Changes requested"
    CONVERSATIONS = "Open conversations"
    CONFLICTS = "Merge conflicts"
    MERGEABLE = "Mergeable"
    APPROVED = "Approved"
    MERGE_QUEUE = "In merge queue"
    WAITING_REVIEW = "Waiting for review"
    OPEN = "Open"
    DRAFT = "Draft"


@dataclass
class PullRequest:
    title: str
    repo: str
    number: int
    ci: CiState
    state: PrState
    pushed: datetime
    url: str = "https://github.com/pulls"

    @property
    def is_stale(self) -> bool:
        return datetime.now() - self.pushed >= STALE_PR_AGE

    @property
    def is_actionable(self) -> bool:
        """Whether I have something to do about it, and not just wait for the CI, a review or the merge queue."""
        if self.state == PrState.DRAFT or self.is_stale:
            return False
        if self.ci in (CiState.SUCCESS, CiState.NONE):
            return self.state in (
                PrState.MERGE_QUEUE_FAILED, PrState.CHANGES_REQUESTED, PrState.CONVERSATIONS, PrState.CONFLICTS,
                PrState.MERGEABLE,
            )
        return self.ci == CiState.FAILED


@dataclass
class Review:
    title: str
    repo: str
    number: int
    author: str
    requested: datetime
    url: str = "https://github.com/pulls/review-requested"


def clean(text: str | None) -> str:
    """A single line, without emoji and invisible characters that the font doesn't have."""
    kept = (
        char for char in (text or "").replace("→", "›")
        if char != "\ufe0f" and (char < "\u2000" or unicodedata.category(char) not in ("So", "Sk", "Cf"))
    )
    return " ".join("".join(kept).split())


class MockData:
    def __init__(self) -> None:
        now = datetime.now()
        base = now.replace(minute=now.minute // 30 * 30, second=0, microsecond=0)

        def meeting(offset: int, length: int, title: str, room: str) -> Meeting:
            start = base + timedelta(minutes=offset)
            return Meeting(start, start + timedelta(minutes=length), title, room)

        self.meetings = [
            meeting(-180, 15, "Team standup", "Olive"),
            meeting(-120, 60, "Firmware planning", "Cedar"),
            meeting(-30, 30, "Coffee with Noa", "Kitchen"),
            meeting(30, 45, "Status panel design review", "Juniper"),
            meeting(90, 30, "1:1 with Maya", "Fig"),
            meeting(150, 60, "Interview: embedded engineer", "Cedar"),
            meeting(210, 30, "Release sync", "Online"),
            meeting(270, 60, "Architecture forum", "Main hall"),
            meeting(330, 30, "Retro", "Olive"),
        ]
        self.weather: Weather | None = Weather(14, "rain", "Rain until 16:00", "18 km/h")
        self.chats = [
            Chat(ChatKind.VIP, "Maya Levin", 2, "Can you look at the budget before our 1:1?"),
            Chat(ChatKind.VIP, "Tom Baker", 1, "Great demo yesterday! One question about the timeline"),
            Chat(ChatKind.DM, "Noa Friedman", 3, "I'm at the coffee machine"),
            Chat(ChatKind.DM, "Sam Ortiz", 1, "The new boards arrived, they're on your desk"),
            Chat(ChatKind.GROUP, "#firmware", 12, "Lena: the touch controller is fine, it was the cable"),
            Chat(ChatKind.GROUP, "#releases", 4, "Release 2.8 is going out tomorrow at 10:00"),
            Chat(ChatKind.GROUP, "#random", 27, "Sam: who left a rubber duck in the server room?"),
            Chat(ChatKind.GROUP, "Lunch crew", 5, "Noa: hummus today?"),
        ]
        waiting, running, idle = SessionState.WAITING, SessionState.RUNNING, SessionState.IDLE
        self.sessions = [
            Session("1", "Add OTA updates", "statuspanel", waiting, "The update needs a second app partition.", [
                Question(
                    "The partition table has to change to fit two apps. How should I split the flash?",
                    ["Two 4MB apps", "Two 2MB apps, rest for data", "Keep a single app"],
                ),
                Question("Should a failed update roll back by itself?", ["Yes, after one failed boot", "No, ask first"]),
            ]),
            Session("2", "Fix flaky login test", "webapp", waiting, "Found the race, the test doesn't wait.", [
                Question("The fix touches the shared test helper. Is it fine to change it?", ["Yes", "No, only this test"]),
            ]),
            Session("3", "Migrate to Postgres 18", "backend", running, "Running the integration tests, 212 of 340 passed."),
            Session("4", "Speed up CI", "webapp", running, "Comparing cache hit rates of the last 50 builds."),
            Session("5", "Write release notes", "webapp", idle, "Done, the notes for 2.8 are in CHANGELOG.md."),
        ]
        self.pull_requests = [
            PullRequest("Retry uploads with backoff", "backend", 1482, CiState.SUCCESS, PrState.MERGE_QUEUE_FAILED,
                        now - timedelta(hours=3)),
            PullRequest("Decode images twice as fast", "statuspanel", 31, CiState.FAILED, PrState.WAITING_REVIEW,
                        now - timedelta(minutes=20)),
            PullRequest("Warm color theme", "webapp", 902, CiState.SUCCESS, PrState.CONVERSATIONS,
                        now - timedelta(hours=6)),
            PullRequest("Drop the legacy login page", "webapp", 897, CiState.SUCCESS, PrState.MERGEABLE,
                        now - timedelta(days=1)),
            PullRequest("Pin the toolchain version", "statuspanel", 29, CiState.SUCCESS, PrState.MERGE_QUEUE,
                        now - timedelta(days=2)),
            PullRequest("Rate limit per account", "backend", 1490, CiState.RUNNING, PrState.WAITING_REVIEW,
                        now - timedelta(days=3)),
        ]
        self.reviews = [
            Review("Add audit log export", "backend", 1475, "Lena", now - timedelta(days=4, hours=3)),
            Review("Use the new date picker", "webapp", 899, "Sam", now - timedelta(days=2)),
            Review("Lower idle power usage", "statuspanel", 30, "Noa", now - timedelta(hours=7)),
            Review("Fix typo in the docs", "webapp", 905, "Tom", now - timedelta(minutes=25)),
        ]
        self._next_message = time.monotonic() + 20

    def update(self) -> None:
        """Called before every render."""
        now = time.monotonic()
        if self.chats and now >= self._next_message:
            self._next_message = now + random.uniform(15, 40)
            random.choice(self.chats).unread += 1
        for session in self.sessions:
            if session.done_at is not None and now >= session.done_at:
                session.done_at = None
                if session.questions:
                    session.state = SessionState.WAITING
                    session.message = "One more thing before I continue."
                else:
                    session.state = SessionState.DONE
                    session.message = "Done, ready for you to take a look."

    def answer(self, session: Session, question: Question, answers: list[str]) -> None:
        """Answer the current question of a session. Does nothing if it's not `question` anymore."""
        if not session.questions or session.questions[0] != question:
            return
        session.questions.pop(0)
        if session.on_answer is not None:
            session.on_answer(session, question, answers)
            return
        session.answers += answers
        session.state = SessionState.RUNNING
        session.message = f"Continuing with: {', '.join(answers)}"
        session.done_at = time.monotonic() + 6
