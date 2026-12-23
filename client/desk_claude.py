"""The Claude sessions that run in Herdr, on this computer and on the machines it's connected to.

Herdr tells us about every change over its socket. `hc schema` describes everything that can be done with it.
"""

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePath

from desk_data import MockData, Question, Session, SessionState, clean

log = logging.getLogger("desk.claude")

DEFAULT_SOCKET = Path.home() / ".local/state/herdr-core/default/default.sock"
APP_BUNDLE_ID = "dev.herdr.app"
URL_PREFIX = "herdr-terminal:"  # Not a real URL, see `open_terminal`

RETRY_INTERVAL = 5
READ_TIMEOUT = 40  # There's a heartbeat every 15 seconds
MAX_MESSAGE_SIZE = 16 * 1024 * 1024
QUESTION_INTERVAL = 0.5
KEY_TIME = 0.4  # Until the result of a key is on the screen
MAX_DETAILS = 4000
MAX_DETAILS_LINES = 120
ANSWER_TIME = 0.5  # Until the next question is on the screen
ERRORS = (OSError, EOFError, TimeoutError, ValueError, KeyError)

# The state, and what to say when Claude doesn't
STATES = {
    "blocked": (SessionState.WAITING, "Waiting for an answer."),
    "error": (SessionState.WAITING, "Stopped because of an error."),
    "working": (SessionState.RUNNING, "Working."),
    "done": (SessionState.DONE, "Done, ready for you to take a look."),
    "idle": (SessionState.IDLE, "Ready for something to do."),
}
# These only change some of the fields of a terminal. After anything else get all of them again
UPDATES = {"status", "title", "turn", "labels", "size", "keep"}


async def keep_sessions_updated(data: MockData) -> None:
    """Replaces the made up sessions, with none if Herdr isn't running."""
    data.sessions = []
    if not hasattr(asyncio, "open_unix_connection"):
        return  # Windows
    await ClaudeSessions(data).run()


class ClaudeSessions:
    def __init__(self, data: MockData):
        self.data = data
        self.terminals: dict[str, dict] = {}
        self.sessions: dict[str, Session] = {}
        self.asking: set[str] = set()
        self.answering: dict[str, asyncio.Task] = {}

    async def run(self) -> None:
        questions = asyncio.create_task(self.keep_questions_updated())
        last_error = ""
        try:
            while True:
                try:
                    await self.follow()
                    last_error = ""
                    continue
                except ERRORS as e:
                    error = str(e) or type(e).__name__
                    if error != last_error:
                        last_error = error
                        log.warning("no connection to Herdr, so Claude sessions are hidden: %s", error)
                    self.show({})
                await asyncio.sleep(RETRY_INTERVAL)
        finally:
            for task in (questions, *self.answering.values()):
                task.cancel()

    async def follow(self) -> None:
        """Returns when it has to be called again, to get everything from the start."""
        reader, writer = await connect()
        try:
            snapshot = await request(reader, writer, "events.subscribe")
            terminals = {terminal["address"]: terminal for terminal in snapshot["terminals"]}
            self.show(terminals)
            while True:
                message = await read_message(reader)
                if message.get("method") == "heartbeat":
                    continue
                event = message.get("params", {})
                terminal = terminals.get(event.get("terminal"))
                if message.get("method") != "event" or event.get("type") not in UPDATES or terminal is None:
                    return
                # Some events also have the state of Claude, but in a terminal it's whether it's still running
                terminal.update((key, value) for key, value in event["data"].items() if key != "state")
                self.show(terminals)
        finally:
            writer.close()

    def show(self, terminals: dict[str, dict]) -> None:
        """The last changed ones are first. Sessions are updated in place, because one of them may be on screen."""
        self.terminals = terminals
        running = {
            address: terminal for address, terminal in terminals.items()
            if terminal["state"] == "live" and (terminal.get("status") or {}).get("app") == "claude-code"
        }
        for address in self.sessions.keys() - running.keys():
            session = self.sessions.pop(address)
            session.state = SessionState.IDLE
            session.message = "This session has ended."
            session.questions = []
        self.asking = {
            address for address, terminal in running.items()
            if terminal["status"]["state"] == "blocked" and terminal["status"].get("kind") in ("question", "permission")
        }
        for address, terminal in running.items():
            status = terminal["status"]
            state, default_message = STATES.get(status["state"], (SessionState.IDLE, status["state"]))
            if state == SessionState.DONE and was_seen(terminal):
                state, default_message = SessionState.IDLE, "Done."
            folder = (terminal.get("foreground") or {}).get("cwd") or terminal["cwd"]
            if address not in self.sessions:
                self.sessions[address] = Session(
                    address, "", "", state, "", url=URL_PREFIX + address, on_answer=self.answer
                )
            session = self.sessions[address]
            session.title = clean(terminal["title"]) or "Claude"
            session.project = PurePath(folder).name
            session.state = state
            if address not in self.answering:
                session.message = clean(status.get("msg")).removeprefix("answer: ") or default_message
            if address not in self.asking:
                session.questions = []
            elif session.questions:
                session.message = default_message  # It's the same as the question
        order = sorted(running, key=lambda address: running[address].get("status_ms") or 0, reverse=True)
        self.data.sessions = [self.sessions[address] for address in order]

    # Questions. Herdr only tells about the first one and not all of it, so they are taken from the screen of the terminal

    async def keep_questions_updated(self) -> None:
        while True:
            for address in self.asking - self.answering.keys():
                try:
                    question = await read_prompt(address)
                except ERRORS as e:
                    log.debug("can't read the question of %s: %s", address, e)
                    continue
                # Things may have changed while waiting for it
                if address in self.asking and address not in self.answering:
                    self.set_question(self.sessions[address], question)
            await asyncio.sleep(QUESTION_INTERVAL)

    def set_question(self, session: Session, question: Question | None) -> None:
        if question is None:
            session.questions = []
        elif session.questions != [question]:  # Otherwise keep what's been checked on the panel
            session.questions = [question]
        if question is not None:
            session.message = STATES["blocked"][1]

    def answer(self, session: Session, question: Question, answers: list[str]) -> None:
        if session.id not in self.answering:
            task = self.answering[session.id] = asyncio.create_task(self.press(session, question, answers))
            task.add_done_callback(lambda _: self.answered(session))

    def answered(self, session: Session) -> None:
        self.answering.pop(session.id, None)
        self.show(self.terminals)  # Replaces the message about answering

    async def press(self, session: Session, question: Question, answers: list[str]) -> None:
        session.message = f"Answering: {', '.join(answers)}"
        try:
            # It may have been answered on the computer in the meantime
            prompt = await read_prompt(session.id) if session.id in self.asking else None
            if prompt is None or prompt != question:
                log.warning("the question of %s has changed, not answering it", session.id)
                return
            if prompt.multiple:
                await check_options(session.id, prompt, answers)
            else:
                await press_key(session.id, prompt.keys[answers[0]])
            log.info("answered %s", session.id)
            await asyncio.sleep(ANSWER_TIME)
        except ERRORS as e:
            log.warning("can't answer: %s", e)


def was_seen(terminal: dict) -> bool:
    """Whether someone looked at it in the Herdr app since the last time it finished something."""
    seen = terminal.get("labels", {}).get("herdr.seen", "")
    return seen.isdecimal() and int(seen) >= terminal.get("turn", 0)


async def check_options(address: str, prompt: "Prompt", answers: list[str]) -> None:
    for option in prompt.options:
        if (option in answers) != (option in prompt.chosen):
            await press_key(address, prompt.keys[option])
    await asyncio.sleep(KEY_TIME)
    now = await read_prompt(address)
    if now != prompt or set(now.chosen) != set(answers):
        raise ValueError("the options didn't get checked")
    # To the next question. If this is the only one, that's the button to submit it
    await press_key(address, "right")
    await asyncio.sleep(KEY_TIME)
    now = await read_prompt(address)
    if now == prompt:
        if not now.on_button:
            raise ValueError("can't submit it")
        await press_key(address, "enter")


async def press_key(address: str, key: str) -> None:
    await call("terminal.keys", terminal=address, keys=[key])


# What Claude shows in the terminal


@dataclass
class Prompt(Question):
    keys: dict[str, str] = field(default_factory=dict)
    """What to press for each option"""
    on_button: bool = field(default=False, compare=False)
    """The cursor is at the button under options with checkboxes"""


async def read_prompt(address: str) -> Prompt | None:
    screen = await call("terminal.read", terminal=address, lines=0)
    return parse_prompt(screen["text"])


def parse_prompt(screen: str) -> Prompt | None:
    """The question at the bottom of the terminal. None if there isn't one that can be answered from the panel."""
    lines = [line.rstrip() for line in screen.rstrip().splitlines()]
    # It starts with a line over the entire width. When it's too high for the terminal that's not there
    start = max((i for i, line in enumerate(lines) if line.startswith("─" * 10)), default=None)
    if start is None:
        return None
    lines = lines[start + 1 :]
    # The keys are explained at the end, on multiple lines if the terminal is narrow
    end = max((i for i, line in enumerate(lines) if not line), default=0)
    keys = " ".join(line.strip() for line in lines[end:]).lower()
    if "esc to cancel" not in keys:
        return None
    return parse_question(lines[:end]) if "to navigate" in keys else parse_permission(lines[:end])


def parse_question(lines: list[str]) -> Prompt | None:
    # The first line has the names of all of the questions
    content = [line for line in lines if line][1:]
    text: list[str] = []
    options: dict[str, str] = {}
    chosen: list[str] = []
    checkboxes = 0
    for line in content:
        # The descriptions of options have more space in front of them, and the question less
        match = re.match(r"  (?:❯ |  )(\d+)\. (?:\[(.)\] )?(.+)", line)
        if match is not None and int(match[1]) == len(options) + 1:
            # There may be a preview on the right side
            option = clean(re.split(r"\s{2,}|[│┌└]", match[3])[0])
            if option in options:
                return None
            options[option] = match[1]
            if match[2] is not None:
                checkboxes += 1
                if match[2] != " ":
                    chosen.append(option)
        elif not options:
            text.append(clean(line))
    if checkboxes not in (0, len(options)):
        return None
    if options and list(options)[-1].startswith("Type something"):
        option, _ = options.popitem()  # That needs a keyboard
        if option in chosen:
            return None
    if not text or not options:
        return None
    return Prompt(
        (" · " if "Submit answers" in options else " ").join(text), list(options), multiple=checkboxes > 0,
        chosen=chosen, keys=options, on_button=re.match(r"  ❯ +(Submit|Next)$", content[-1]) is not None,
    )


def parse_permission(lines: list[str]) -> Prompt | None:
    """Only yes and no. The other options allow more than what's on the screen, that's better done on the computer."""
    pattern = re.compile(r" (?:❯ |  )(\d+)\. (.+)")
    matches = [(i, match) for i, line in enumerate(lines) if (match := pattern.match(line)) is not None]
    # A command may also have something that looks like options, but these are the last ones
    first = max((n for n, (_, match) in enumerate(matches) if match[1] == "1"), default=None)
    if first is None:
        return None
    options = {match[2]: match[1] for _, match in matches[first:]}
    if [match[1] for _, match in matches[first:]] != [str(n + 1) for n in range(len(matches) - first)]:
        return None
    if "Yes" not in options or "No" not in options:
        return None

    # The question is right before the options, after an empty line or a separator
    end = matches[first][0]
    start = end
    while start > 0 and lines[start - 1] and not lines[start - 1].startswith("╌"):
        start -= 1
    details = [
        visible(line.removeprefix(" ").removeprefix("│ ")) if not line.startswith("╌") else ""
        for line in lines[:start]
    ]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(details)).strip("\n")
    if start == end or not text or len(text) > MAX_DETAILS or len(details) > MAX_DETAILS_LINES:
        return None
    if re.search(r"… *\+?\d+ (more )?lines", text):
        return None  # Claude doesn't show all of it
    keys = {option: options[option] for option in ("Yes", "No")}
    return Prompt(" ".join(clean(line) for line in lines[start:end]), list(keys), details=text, keys=keys)


def visible(text: str) -> str:
    """Shows that there is something when the font doesn't have it, because it may matter in a command."""
    return "".join("?" if unicodedata.category(char) in ("Cc", "Cf", "Co", "Cn", "So") else char for char in text)


# The connection


async def connect() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    path = os.environ.get("HC_TERMINAL_SOCKET") or DEFAULT_SOCKET
    return await asyncio.open_unix_connection(path, limit=MAX_MESSAGE_SIZE)


async def call(method: str, **parameters: object) -> dict:
    reader, writer = await connect()
    try:
        return await request(reader, writer, method, **parameters)
    finally:
        writer.close()


async def request(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, method: str, **parameters: object
) -> dict:
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": parameters}
    writer.write(json.dumps(message).encode() + b"\n")
    reply = await read_message(reader)
    if "result" not in reply:
        raise ValueError(f"{method} failed: {reply.get('error')}")
    return reply["result"]


async def read_message(reader: asyncio.StreamReader) -> dict:
    line = await asyncio.wait_for(reader.readline(), READ_TIMEOUT)
    if not line:
        raise EOFError("Herdr closed the connection")
    return json.loads(line)


async def open_terminal(url: str) -> None:
    """Shows the terminal of a session in the Herdr app."""
    app = shutil.which("herdr-app") or str(Path.home() / ".local/bin/herdr-app")
    await run_command(app, "do", "agent.focus", "--terminal", url.removeprefix(URL_PREFIX))
    if sys.platform == "darwin":
        # That's only inside of its window, which may be behind other ones
        await run_command("open", "-b", APP_BUNDLE_ID)


async def run_command(*command: str) -> None:
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as e:
        log.warning("can't open the session: %s", e)
        return
    output, _ = await process.communicate()
    if process.returncode != 0:
        log.warning("can't open the session: %s", clean(output.decode(errors="replace")))
