#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "bleak>=1.0", "cryptography>=42", "heatshrink2>=0.13", "numpy", "pillow>=10.1", "python-bidi>=0.6",
#     "pyobjc-framework-EventKit>=10; sys_platform == 'darwin'",
#     "pyobjc-framework-Quartz>=10; sys_platform == 'darwin'",
# ]
# ///
"""A desk companion for the status panel: clock, meetings, weather, Slack, Claude sessions and GitHub.

Click a card to see more. Lists are scrolled by the panel itself. When nobody touches it for a while, it shows
a calm animated scene with only what needs attention. Meetings and weather are from macOS, Claude sessions from
Herdr and my pull requests from GitHub, all of them are hidden if there are none. Slack and pull requests to review
are made up, so they are only in the previews for now, see desk_data.py.
"""

import argparse
import asyncio
import logging
import random
import time
import webbrowser
from collections import OrderedDict
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from functools import cache, partial
from itertools import groupby
from pathlib import Path

import numpy as np
from bidi.algorithm import get_display
from bleak.exc import BleakError
from PIL import Image, ImageColor, ImageDraw, ImageFont

import art
from desk_calendar import keep_meetings_updated
from desk_claude import URL_PREFIX, keep_sessions_updated, open_terminal
from desk_data import (
    Chat, ChatKind, CiState, Meeting, MockData, PrState, PullRequest, Question, Review, Session, SessionState,
)
from desk_github import keep_pull_requests_updated
from desk_lock import is_computer_locked
from desk_weather import keep_weather_updated, set_up as set_up_weather
from statuspanel import (
    Blur, Click, Drag, EncodedImage, IndexedImage, Overlay, Panel, PanelError, Pull, Transition, Wipe,
    encode_image,
)

log = logging.getLogger("desk")

FONT = Path(__file__).parent / "fonts" / "Nunito.ttf"
# Nunito has no Hebrew. This one comes with macOS, where the meetings are real
HEBREW_FONT = Path("/System/Library/Fonts/SFHebrewRounded.ttf")
REGULAR, SEMIBOLD, BOLD = 500, 650, 800

BACKGROUND = "#241b18"
CARD = "#34281f"
RAISED = "#4a382b"  # On top of a card
TEXT = "#f8ecdd"
MUTED = "#b8a08c"
FAINT = "#7d6a5c"
AMBER = "#f4ab5c"
RED = "#ea7a62"
GREEN = "#a3c48c"
BLUE = "#93b8c8"
ORANGE = "#e2906b"

# Backgrounds in the statusline, with light text on top
DARK_AMBER = "#5c4228"
DARK_BLUE = "#2f4048"
DARK_ORANGE = "#54362b"
DARK_GREEN = "#3a4733"
DARK_TEAL = "#2c4a47"

SIZE = 480
MARGIN = 16
GAP = 10
HEADER_HEIGHT = 76
KEEPALIVE_INTERVAL = 10
TOAST_TIME = 2.5
MIN_QUESTION_TIME = 0.8  # Before it can be answered, so a click for the previous page doesn't do it

MIN_SWIPE = SIZE / 6

TRANSITION_TIME = 5
SWIPE_TRANSITION_TIME = 1
PULL_DOWN_TRANSITION_TIME = 0.4
PAGE_TRANSITION_TIME = 0.08

IDLE_AFTER = 60
LOCKED_IDLE_AFTER = 5
LOCK_CHECK_INTERVAL = 0.25
IDLE_VIEW = 255  # The rest are for pages
IDLE_OPTIONS = {"view": IDLE_VIEW, "background": BACKGROUND, "autolock": False}
IDLE_TEXT_OPACITY = (0.45, 0.85)  # Over dark and bright scenes
IDLE_SHADE = 0.32
IDLE_SHADE_TOP = 290
# Width and height at the bottom, it grows along the same part. Any blur makes the panel draw at 28 FPS and not 56
IDLE_BLUR = (8, 8)
IDLE_SHADE_FADE = 80  # Height of the gradual part
MIN_STATUSLINE_COLORS = 16
STATUSLINE_HEIGHT = 42
MEETING_NOTICE = timedelta(minutes=30)

CI_COLORS = {CiState.RUNNING: AMBER, CiState.SUCCESS: GREEN, CiState.FAILED: RED, CiState.NONE: FAINT}
PR_COLORS = {
    PrState.MERGE_QUEUE_FAILED: RED,
    PrState.CHANGES_REQUESTED: AMBER,
    PrState.CONVERSATIONS: AMBER,
    PrState.CONFLICTS: AMBER,
    PrState.MERGEABLE: GREEN,
    PrState.APPROVED: GREEN,
    PrState.MERGE_QUEUE: BLUE,
    PrState.WAITING_REVIEW: MUTED,
    PrState.OPEN: MUTED,
    PrState.DRAFT: FAINT,
}
PR_SHORT_NAMES = {
    PrState.MERGE_QUEUE_FAILED: "Queue failed",
    PrState.CHANGES_REQUESTED: "Changes",
    PrState.CONVERSATIONS: "Open threads",
    PrState.CONFLICTS: "Conflicts",
    PrState.MERGEABLE: "Mergeable",
    PrState.APPROVED: "Approved",
    PrState.MERGE_QUEUE: "In queue",
    PrState.WAITING_REVIEW: "In review",
    PrState.OPEN: "Open",
    PrState.DRAFT: "Drafts",
}
SESSION_COLORS = {
    SessionState.WAITING: AMBER, SessionState.DONE: GREEN, SessionState.RUNNING: BLUE, SessionState.IDLE: FAINT,
}
CHAT_COLORS = {ChatKind.VIP: AMBER, ChatKind.DM: BLUE, ChatKind.GROUP: MUTED}

Box = tuple[int, int, int, int]
Action = Callable[[], None]


@cache
def get_font(size: int, weight: int, path: Path = FONT) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(path, size)
    font.set_variation_by_axes([weight])
    return font


def is_hebrew(char: str) -> bool:
    return "\u0590" <= char <= "\u05ff"


def split_by_font(text: str, size: int, weight: int) -> list[tuple[ImageFont.FreeTypeFont, str]]:
    """The parts of a line from left to right, each with the font to draw it with."""
    font = get_font(size, weight)
    if not any(map(is_hebrew, text)) or not HEBREW_FONT.exists():
        return [(font, text)]
    hebrew_font = get_font(size, weight, HEBREW_FONT)
    return [
        (hebrew_font if hebrew else font, "".join(part)) for hebrew, part in groupby(get_display(text), is_hebrew)
    ]


def text_width(text: str, size: int, weight: int) -> float:
    return sum(font.getlength(part) for font, part in split_by_font(text, size, weight))


def soften(mask: Image.Image) -> Image.Image:
    """Leave just a few levels of anti-aliasing. Still looks smooth, but compresses a lot better."""
    return mask.point([round(value / 85) * 85 for value in range(256)])


@cache
def rounded_mask(width: int, height: int, radius: int) -> Image.Image:
    scale = 4
    mask = Image.new("L", (width * scale, height * scale))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width * scale - 1, height * scale - 1), radius * scale, 255)
    return soften(mask.resize((width, height), Image.Resampling.BOX))


class Canvas:
    """An image, together with what happens when clicking on parts of it."""

    def __init__(self, height: int = SIZE):
        self.image = Image.new("RGB", (SIZE, height), BACKGROUND)
        self.draw = ImageDraw.Draw(self.image)
        self.actions: list[tuple[Box, Action]] = []

    def encode(self) -> EncodedImage:
        return encode_image(self.image)

    def on_click(self, box: Box, action: Action) -> None:
        self.actions.append((box, action))

    def click(self, x: int, y: int) -> None:
        for (left, top, right, bottom), action in self.actions:
            if left <= x < right and top <= y < bottom:
                action()
                return

    def card(self, box: Box, color: str = CARD, radius: int = 18) -> None:
        left, top, right, bottom = box
        self.image.paste(color, (left, top), rounded_mask(right - left, bottom - top, radius))

    def shape(self, x: int, y: int, width: int, height: int, color: str, paint: Callable[[ImageDraw.ImageDraw, float], None]) -> None:
        """Draw anything with smooth edges, `paint` gets something to draw on and the scale of the coordinates."""
        scale = 4
        mask = Image.new("L", (width * scale, height * scale))
        paint(ImageDraw.Draw(mask), scale)
        self.image.paste(color, (x, y), soften(mask.resize((width, height), Image.Resampling.BOX)))

    def dot(self, x: int, y: int, color: str, radius: int = 5) -> None:
        self.card((x - radius, y - radius, x + radius, y + radius), color, radius)

    def text(
        self, x: int, y: int, text: str, size: int, color: str = TEXT, weight: int = REGULAR,
        anchor: str = "ls", max_width: int | None = None,
    ) -> int:
        """Draw a single line, by default with `y` as the baseline. Returns its width."""
        if max_width is not None and text_width(text, size, weight) > max_width:
            while text and text_width(text + "…", size, weight) > max_width:
                text = text[:-1]
            text = text.rstrip() + "…"
        parts = split_by_font(text, size, weight)
        total = text_width(text, size, weight)
        if len(parts) > 1:
            x -= round({"l": 0, "m": total / 2, "r": total}[anchor[0]])
            # The middle depends on the font, so put all of them on the baseline of the usual one
            if anchor[1] == "m":
                font = get_font(size, weight)
                y += font.getbbox("x", anchor="lm")[1] - font.getbbox("x", anchor="ls")[1]
            anchor = "ls"
        offset = 0.0
        for font, part in parts:
            left, top, right, bottom = map(int, font.getbbox(part, anchor=anchor))
            mask = Image.new("L", (right - left + 2, bottom - top + 2))
            ImageDraw.Draw(mask).text((-left, -top), part, 255, font, anchor=anchor)
            self.image.paste(color, (x + round(offset) + left, y + top), soften(mask))
            offset += font.getlength(part)
        return round(total)

    def paragraph(self, x: int, y: int, text: str, size: int, max_width: int, color: str = TEXT, weight: int = REGULAR) -> int:
        """Draw wrapped text, with `y` as the top. Returns where it ends."""
        for line in wrap(text, size, max_width, weight):
            self.text(x, y + size, line, size, color, weight)
            y += line_height(size)
        return y

    def pill(self, x: int, y: int, text: str, color: str) -> int:
        """A colored dot with a label, vertically centered on `y`. Returns where it ends."""
        self.dot(x + 5, y, color)
        return x + 17 + self.text(x + 17, y, text, 18, color, SEMIBOLD, anchor="lm")


def line_height(size: int) -> int:
    return round(size * 1.3)


def split_long_words(text: str, font: ImageFont.FreeTypeFont, max_width: int) -> Iterator[str]:
    """Words, with the ones that don't fit on a line (like paths) in pieces."""
    for word in text.split():
        while font.getlength(word) > max_width:
            length = next(i for i in range(len(word) - 1, 0, -1) if i == 1 or font.getlength(word[:i]) <= max_width)
            yield word[:length]
            word = word[length:]
        yield word


@cache
def wrap_code(text: str, size: int, max_width: int, weight: int) -> list[str]:
    """Keeps all of the spaces and line breaks."""
    font = get_font(size, weight)
    lines = []
    for line in text.split("\n"):
        start = 0
        for end in range(1, len(line) + 1):
            if end - start > 1 and font.getlength(line[start:end]) > max_width:
                lines.append(line[start : end - 1])
                start = end - 1
        lines.append(line[start:])
    return lines


def wrap(text: str, size: int, max_width: int, weight: int) -> list[str]:
    font = get_font(size, weight)
    lines = [""]
    for word in split_long_words(text, font, max_width):
        longer = f"{lines[-1]} {word}".strip()
        if lines[-1] and font.getlength(longer) > max_width:
            lines.append(word)
        else:
            lines[-1] = longer
    return lines


def draw_weather_icon(canvas: Canvas, x: int, y: int, condition: str) -> None:
    """Draw a 64x56 icon."""

    def circle(draw: ImageDraw.ImageDraw, scale: int, cx: int, cy: int, radius: int) -> None:
        draw.ellipse([v * scale for v in (cx - radius, cy - radius, cx + radius, cy + radius)], 255)

    def cloud(draw: ImageDraw.ImageDraw, scale: int) -> None:
        circle(draw, scale, 24, 24, 13)
        circle(draw, scale, 39, 20, 15)
        circle(draw, scale, 51, 29, 9)
        draw.rounded_rectangle([v * scale for v in (8, 20, 60, 38)], 9 * scale, 255)

    def drops(draw: ImageDraw.ImageDraw, scale: int) -> None:
        for cx in (20, 34, 48):
            draw.line([v * scale for v in (cx + 1, 44, cx - 3, 53)], 255, 4 * scale)

    if condition == "sun":
        canvas.shape(x, y, 64, 56, AMBER, lambda draw, scale: circle(draw, scale, 32, 28, 19))
        return
    if condition == "moon":
        def moon(draw: ImageDraw.ImageDraw, scale: int) -> None:
            circle(draw, scale, 32, 28, 19)
            draw.ellipse([v * scale for v in (31, 3, 63, 35)], 0)

        canvas.shape(x, y, 64, 56, TEXT, moon)
        return
    canvas.shape(x, y, 64, 56, TEXT if condition == "cloud" else MUTED, cloud)
    if condition == "rain":
        canvas.shape(x, y, 64, 56, BLUE, drops)


# Icons for the statusline, all are 22x22 when the scale is 1


def paint_chat_icon(draw: ImageDraw.ImageDraw, scale: float) -> None:
    draw.rounded_rectangle([v * scale for v in (1, 2, 21, 16)], 5 * scale, 255)
    draw.polygon([v * scale for v in (5, 14, 5, 21, 12, 15)], 255)


def paint_check_icon(draw: ImageDraw.ImageDraw, scale: float) -> None:
    draw.line([(x * scale, y * scale) for x, y in ((3, 12), (9, 18), (19, 5))], 255, round(3.4 * scale), joint="curve")


def paint_spark_icon(draw: ImageDraw.ImageDraw, scale: float) -> None:
    for i in range(4):
        x, y = np.cos(i * np.pi / 4) * 9.5, np.sin(i * np.pi / 4) * 9.5
        draw.line([v * scale for v in (11 - x, 11 - y, 11 + x, 11 + y)], 255, round(2.8 * scale))


def paint_pull_request_icon(draw: ImageDraw.ImageDraw, scale: float) -> None:
    for x, y in ((5, 4.5), (5, 17.5), (17, 17.5)):
        draw.ellipse([v * scale for v in (x - 3.8, y - 3.8, x + 3.8, y + 3.8)], 255)
        draw.ellipse([v * scale for v in (x - 1.4, y - 1.4, x + 1.4, y + 1.4)], 0)
    draw.line([v * scale for v in (5, 8, 5, 14)], 255, round(2.4 * scale))
    draw.line([v * scale for v in (10, 4.5, 17, 4.5, 17, 14)], 255, round(2.4 * scale), joint="curve")


class IdlePage:
    """An animated scene, with some text blended over it and optionally a statusline at the bottom.

    The panel moves the colors in the palette to animate the scene. The dark part needs a copy
    of these colors, and the text another one, to tell the panel to darken it and mix the text in after blurring.
    There isn't enough space for copies of everything, so each layer only gets the colors that it covers. The
    statusline gets the ones that are left.
    """

    def __init__(self, scene: IndexedImage, text: Image.Image, statusline: Canvas | None, blur: tuple[int, int]):
        """`text` is a mask with the size of the screen."""
        self.scene = scene
        self.statusline = statusline
        height = SIZE if statusline is None else SIZE - STATUSLINE_HEIGHT
        text_level = np.digitize(np.asarray(text), (64, 192))
        behind = scene.palette[scene.pixels[text_level > 0]].mean() / 255
        text_opacity = np.clip(0.3 + behind, *IDLE_TEXT_OPACITY)

        # The bottom is slightly darker, with a dithered edge so it isn't visible
        layer = (art.Y - IDLE_SHADE_TOP) / IDLE_SHADE_FADE > art.DITHER
        layer = np.where(text_level > 0, text_level + 1, layer)
        layer[height:] = -1

        pixels = np.zeros((SIZE, SIZE), dtype=np.uint8)
        colors: list[np.ndarray] = []
        shade, opacity = np.zeros(256), np.zeros(256)
        cycles = []
        for i, (layer_shade, layer_opacity) in enumerate((
            (0, 0),
            (IDLE_SHADE, 0),
            (IDLE_SHADE, text_opacity / 2),
            (IDLE_SHADE, text_opacity),
        )):
            mask = layer == i
            used = np.isin(np.arange(256), scene.pixels[mask])
            used_cycles = [cycle for cycle in scene.cycles if used[cycle.start : cycle.start + cycle.count].any()]
            for cycle in used_cycles:
                used[cycle.start : cycle.start + cycle.count] = True  # They'll all be on screen at some point
            moved_to = len(colors) + np.cumsum(used) - 1
            cycles += [cycle._replace(start=int(moved_to[cycle.start])) for cycle in used_cycles]
            pixels[mask] = moved_to[scene.pixels[mask]]
            entries = slice(len(colors), len(colors) + np.count_nonzero(used))
            shade[entries] = layer_shade
            opacity[entries] = layer_opacity
            colors.extend(scene.palette[used])
        assert len(colors) <= 256 - MIN_STATUSLINE_COLORS, "too many colors"

        if statusline is not None:
            few_colors = statusline.image.quantize(256 - len(colors), dither=Image.Dither.NONE)
            pixels[height:] = np.asarray(few_colors) + len(colors)
            colors.extend(np.array(few_colors.getpalette()).reshape(-1, 3)[: 256 - len(colors)])

        palette = np.zeros((256, 3), dtype=np.uint8)
        palette[: len(colors)] = np.round(colors)
        self.image = IndexedImage(
            pixels, palette, tuple(cycles), shade,
            Overlay(ImageColor.getrgb(TEXT), opacity), Blur(IDLE_SHADE_TOP, height, *blur),
        )

    def encode(self) -> EncodedImage:
        return self.image.encode()

    def click(self, x: int, y: int) -> None:
        if self.statusline is not None:
            self.statusline.click(x, y - (SIZE - STATUSLINE_HEIGHT))


def format_age(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 24 * 60:
        return f"{minutes // 60}h"
    return f"{minutes // (24 * 60)}d"


def format_countdown(delta: timedelta) -> str:
    minutes = max(0, int(-(-delta.total_seconds() // 60)))
    if minutes == 0:
        return "now"
    if minutes < 60:
        return f"in {minutes} min"
    return f"in {minutes // 60}h {minutes % 60:02}m" if minutes % 60 else f"in {minutes // 60}h"


class Desk:
    """All of the pages, and which one is open."""

    def __init__(
        self, data: MockData, open_url: Callable[[str], None], idle_after: float | None = None, scene: str | None = None,
        locked: bool = False,
    ):
        """`idle_after` is the same when it's locked, and the default isn't."""
        self.data = data
        self.open_url = open_url
        self._idle_after = idle_after
        self.scene = scene
        self.locked = locked
        self.blur = IDLE_BLUR
        self._manual_transition: Transition | None = None  # Set when the next change of the art comes from a swipe
        self.scene_offset = 0  # From the random start and swiping, the art still changes every hour
        self._last_touch = -float("inf")  # Start with the minimal view
        self.page = self.home
        self.view = 0
        self._page_wipe = Wipe.LEFT  # How the current page was opened
        self._question: Question | None = None  # The one on the current page
        self._question_since = 0.0
        self.header_height = 0
        self._toast = ""
        self._toast_until = 0.0

    def go(self, page: Callable[[], Canvas], wipe: Wipe = Wipe.LEFT) -> None:
        self.page = page
        self._question = None
        self._page_wipe = wipe
        self.view = (self.view + 1) % IDLE_VIEW  # Makes the panel scroll back to the top

    def open_on_pc(self, url: str) -> None:
        self.open_url(url)
        self._toast = "Opened on your computer"
        self._toast_until = time.monotonic() + TOAST_TIME

    @property
    def idle_after(self) -> float:
        if self._idle_after is not None:
            return self._idle_after
        return LOCKED_IDLE_AFTER if self.locked else IDLE_AFTER

    @property
    def is_idle(self) -> bool:
        """Whether to show the minimal view."""
        return time.monotonic() - self._last_touch >= self.idle_after

    def set_locked(self, locked: bool) -> None:
        """Locking starts the minimal view. Unlocking doesn't leave it, only a touch does."""
        if locked == self.locked:
            return
        if locked and not self.is_idle:
            self._manual_transition = Transition(Wipe.DOWN, PULL_DOWN_TRANSITION_TIME, blur=False)
        if locked or self.is_idle:  # It may not be idle anymore with the longer time of when it isn't locked
            self._last_touch = -float("inf")
        self.locked = locked
        log.info("locked" if locked else "unlocked")

    def touch(self) -> None:
        """Call on anything that means that someone is using the panel."""
        self._last_touch = time.monotonic()

    def drag(self, drag: Drag, page: "Canvas | IdlePage | None") -> None:
        """Swiping sideways in the minimal view switches the art. Anything else is just a touch.

        Pulling down from the top of the main page starts the minimal view. That's usually done by the panel so it
        can follow the finger, see `pull`, but it gets here if the panel didn't have the image yet.
        """
        right, down = drag.end_x - drag.start_x, drag.end_y - drag.start_y
        if isinstance(page, IdlePage) and abs(right) > MIN_SWIPE and abs(right) > abs(down):
            self.scene_offset += 1 if right < 0 else -1
            self._manual_transition = Transition(Wipe.LEFT if right < 0 else Wipe.RIGHT, SWIPE_TRANSITION_TIME, blur=False)
            return  # Without waking up

        self.touch()
        if (
            self.page == self.home and isinstance(page, Canvas)
            and drag.start_y < SIZE / 4 and down > MIN_SWIPE and down > abs(right)
        ):
            self._last_touch = -float("inf")
            self._manual_transition = Transition(Wipe.DOWN, PULL_DOWN_TRANSITION_TIME, blur=False)

    def pull(self, pull: Pull) -> None:
        """The panel opened the minimal view by itself, or almost did."""
        self.touch()
        if pull.opened:
            self._last_touch = -float("inf")

    def transition(self, last: Canvas | IdlePage | None, page: Canvas | IdlePage, new_view: bool) -> Transition | None:
        """How to replace the last page. Only the art is slow, anything else should react quickly."""
        if last is None:
            return None
        if isinstance(page, Canvas):
            if not new_view:
                return None  # Just an update
            wipe = Wipe.UP if isinstance(last, IdlePage) else self._page_wipe
            return Transition(wipe, PAGE_TRANSITION_TIME, blur=False)
        if isinstance(last, IdlePage) and last.scene is page.scene:
            return None
        manual, self._manual_transition = self._manual_transition, None
        if manual is not None:
            return manual
        return Transition(Wipe.LEFT if isinstance(last, IdlePage) else Wipe.DOWN, TRANSITION_TIME)

    def render(self) -> tuple[Canvas | IdlePage, dict]:
        """Returns the page, and how to show it."""
        self.data.update()
        if self.is_idle:
            if self.page != self.home:
                self.go(self.home)  # That's what a touch will wake up to
            return self.idle(), IDLE_OPTIONS
        self.header_height = 0
        page = self.page()
        return page, {
            "view": self.view, "header_height": self.header_height, "background": BACKGROUND,
            "pullable": self.page == self.home,
        }

    # Idle

    def idle(self) -> IdlePage:
        now = datetime.now()
        text = Image.new("L", (SIZE, SIZE))
        draw = ImageDraw.Draw(text)
        statusline = self._statusline(now)
        baseline = SIZE - 20 - (STATUSLINE_HEIGHT if statusline is not None else 0)
        weather = self.data.weather
        draw.text((MARGIN, baseline), now.strftime("%H:%M"), 255, get_font(68, SEMIBOLD), anchor="ls")
        if weather is not None:
            right = SIZE - MARGIN
            draw.text((right, baseline - 25), f"{weather.temperature}°", 255, get_font(30, BOLD), anchor="rs")
            draw.text((right, baseline), weather.summary, 255, get_font(20, BOLD), anchor="rs")

        names = list(art.SCENES)
        current = names.index(self.scene or art.scene_name_at(now))
        scene = art.get_scene(names[(current + self.scene_offset) % len(names)])
        return IdlePage(scene, text, statusline, self.blur)

    def _statusline(self, now: datetime) -> Canvas | None:
        """Only what needs my attention, like the statusline of a terminal. None if there is nothing."""
        meeting = next(
            (meeting for meeting in self.data.meetings if timedelta(0) <= meeting.start - now <= MEETING_NOTICE), None
        )
        unread = sum(chat.unread for chat in self.data.chats if chat.kind in (ChatKind.VIP, ChatKind.DM))
        waiting, done = (
            sum(session.state == state for session in self.data.sessions)
            for state in (SessionState.WAITING, SessionState.DONE)
        )
        actionable = sum(pr.is_actionable for pr in self.data.pull_requests)
        counts = [
            (unread, paint_chat_icon, BLUE, DARK_BLUE, self.slack),
            (waiting, paint_spark_icon, ORANGE, DARK_ORANGE, self.claude),
            (done, paint_check_icon, GREEN, DARK_TEAL, self.claude),
            (actionable, paint_pull_request_icon, GREEN, DARK_GREEN, self.pull_requests),
        ]
        counts = [count for count in counts if count[0]]
        if meeting is None and not counts:
            return None

        height, middle, arrow = STATUSLINE_HEIGHT, STATUSLINE_HEIGHT // 2, 14
        canvas = Canvas(height)

        # The counts are on the right side, so go backwards and let every one cover the start of the next
        icon, font_size = 18, 21
        widths = [arrow + icon + 16 + round(get_font(font_size, BOLD).getlength(str(count[0]))) for count in counts]
        x = left_end = SIZE - sum(widths)
        if meeting is not None:
            # Everything up to the counts, including what's behind the first arrow
            canvas.draw.rectangle((0, 0, left_end + arrow, height), CARD)
        for (count, paint_icon, color, background, page), width in zip(counts, widths):
            canvas.draw.rectangle((x + arrow, 0, SIZE, height), background)
            canvas.shape(x, 0, arrow, height, background, lambda draw, scale: draw.polygon(
                [(arrow * scale, 0), (0, middle * scale), (arrow * scale, height * scale)], 255
            ))
            canvas.shape(
                x + arrow + 4, middle - icon // 2, icon, icon, color,
                lambda draw, scale: paint_icon(draw, scale * icon / 22),
            )
            canvas.text(x + arrow + 4 + icon + 6, middle, str(count), font_size, TEXT, BOLD, anchor="lm")
            canvas.on_click((x, 0, x + width, height), lambda page=page: self.go(page))
            x += width

        if meeting is not None:
            minutes = format_countdown(meeting.start - now).removeprefix("in ").replace(" min", "m")
            end = MARGIN + round(get_font(21, BOLD).getlength(minutes)) + 6
            canvas.draw.rectangle((0, 0, end - 1, height), DARK_AMBER)
            canvas.text(MARGIN, middle, minutes, 21, TEXT, BOLD, anchor="lm")
            canvas.shape(end, 0, arrow, height, DARK_AMBER, lambda draw, scale: draw.polygon(
                [(0, 0), (arrow * scale, middle * scale), (0, height * scale)], 255
            ))
            left = end + arrow + 6
            canvas.text(left, middle, meeting.title, 20, TEXT, SEMIBOLD, anchor="lm", max_width=left_end - 2 - left)
            canvas.on_click((0, 0, left_end, height), lambda: self.go(self.meetings))
        return canvas

    # Home

    def lock_screen(self) -> Canvas:
        def paint_lock(draw: ImageDraw.ImageDraw, scale: int) -> None:
            def box(*values: float) -> list[float]:
                return [value * scale for value in values]

            draw.arc(box(28, 4, 112, 88), 180, 360, 255, 15 * scale)
            draw.rectangle(box(28, 46, 43, 90), 255)
            draw.rectangle(box(97, 46, 112, 90), 255)
            draw.rounded_rectangle(box(8, 76, 132, 172), 18 * scale, 255)
            draw.ellipse(box(58, 102, 82, 126), 0)
            draw.polygon(box(66, 118, 74, 118, 78, 148, 62, 148), 0)

        canvas = Canvas(SIZE)
        canvas.shape(SIZE // 2 - 70, 116, 140, 176, AMBER, paint_lock)
        canvas.text(SIZE // 2, 348, "Locked", 44, TEXT, SEMIBOLD, anchor="mm")
        return canvas

    def home(self) -> Canvas:
        if self.locked:
            return self.lock_screen()  # There's no way to the other pages, see `PanelLoop.handle`
        canvas = Canvas()
        now = datetime.now()

        weather = self.data.weather
        if weather is None:
            canvas.text(SIZE // 2, 92, now.strftime("%H:%M"), 104, weight=SEMIBOLD, anchor="ms")
        else:
            canvas.text(MARGIN, 92, now.strftime("%H:%M"), 104, weight=SEMIBOLD)
            draw_weather_icon(canvas, 318, 14, weather.condition)
            canvas.text(SIZE - MARGIN, 60, f"{weather.temperature}°", 46, weight=SEMIBOLD, anchor="rs")
            canvas.text(SIZE - MARGIN, 87, weather.summary, 18, MUTED, SEMIBOLD, anchor="rs", max_width=164)
            canvas.text(SIZE - MARGIN, 109, f"Wind {weather.wind}", 18, MUTED, SEMIBOLD, anchor="rs", max_width=164)

        top = 124
        if self.data.meetings:
            self._home_meeting(canvas, (MARGIN, top, SIZE - MARGIN, top + 84), now)
            top += 84 + GAP

        # These take the place of the ones that have nothing to show
        rows = [
            [
                *([self._home_slack] if self.data.chats else []),
                *([self._home_claude] if self.data.sessions else []),
            ],
            [
                *([self._home_pull_requests] if self.data.pull_requests else []),
                *([self._home_reviews] if self.data.reviews else []),
            ],
        ]
        rows = [row for row in rows if row]
        for i, row in enumerate(rows):
            height = (SIZE - MARGIN - top - GAP * (len(rows) - 1)) // len(rows)
            width = (SIZE - 2 * MARGIN - GAP * (len(row) - 1)) // len(row)
            for j, draw_card in enumerate(row):
                x, y = MARGIN + j * (width + GAP), top + i * (height + GAP)
                draw_card(canvas, (x, y, x + width, y + height))
        return canvas

    def _home_slack(self, canvas: Canvas, box: Box) -> None:
        unread = {kind: sum(chat.unread for chat in self.data.chats if chat.kind == kind) for kind in ChatKind}
        self._home_counts(canvas, box, "Slack", self.slack, [
            (unread[kind], kind.value, CHAT_COLORS[kind]) for kind in ChatKind
        ])

    def _home_claude(self, canvas: Canvas, box: Box) -> None:
        counts = [
            (sum(session.state == state for session in self.data.sessions), state.value, SESSION_COLORS[state])
            for state in SessionState
        ]
        # There's only room for 3, so leave out one that has none, or otherwise the idle ones
        counts.remove(next((count for count in reversed(counts) if not count[0]), counts[-1]))
        self._home_counts(canvas, box, "Claude", self.claude, counts)

    def _home_pull_requests(self, canvas: Canvas, box: Box) -> None:
        failed, running = (
            sum(pr.ci == state for pr in self.data.pull_requests) for state in (CiState.FAILED, CiState.RUNNING)
        )
        states = [(failed, "CI failed", RED), (running, "CI running", AMBER)] + [
            (sum(pr.state == state for pr in self.data.pull_requests), PR_SHORT_NAMES[state], PR_COLORS[state])
            for state in PrState
        ]
        # There's only room for a few, so go by what needs my attention the most
        priority = {RED: 0, GREEN: 1, AMBER: 2, BLUE: 3, MUTED: 4, FAINT: 5}
        states = sorted((state for state in states if state[0]), key=lambda state: priority[state[2]])
        self._home_counts(canvas, box, "My PRs", self.pull_requests, states[:3], len(self.data.pull_requests))

    def _home_meeting(self, canvas: Canvas, box: Box, now: datetime) -> None:
        left, top, right, bottom = box
        canvas.card(box)
        canvas.on_click(box, lambda: self.go(self.meetings))
        meeting = next((meeting for meeting in self.data.meetings if meeting.start >= now), None)
        if meeting is None:
            canvas.text(left + 18, (top + bottom) // 2, "No more meetings today", 24, MUTED, SEMIBOLD, anchor="lm")
            return
        canvas.text(left + 18, top + 36, meeting.title, 25, weight=BOLD, max_width=right - left - 36)
        countdown = canvas.text(right - 18, top + 66, format_countdown(meeting.start - now), 22, AMBER, BOLD, anchor="rs")
        # Separately from the room, that may be written from right to left
        start = f"{meeting.start:%H:%M}" + ("  ·  " if meeting.room else "")
        x = left + 18 + canvas.text(left + 18, top + 66, start, 20, MUTED, SEMIBOLD)
        canvas.text(x, top + 66, meeting.room, 20, MUTED, SEMIBOLD, max_width=right - 18 - countdown - 12 - x)

    def _home_title(self, canvas: Canvas, box: Box, title: str, page: Callable[[], Canvas], total: int | None) -> None:
        canvas.card(box)
        canvas.on_click(box, lambda: self.go(page))
        canvas.text(box[0] + 16, box[1] + 28, title, 20, MUTED, BOLD)
        if total is not None:
            canvas.text(box[2] - 16, box[1] + 28, str(total), 20, MUTED, BOLD, anchor="rs")

    def _home_rows(self, box: Box) -> list[int]:
        """The baselines of the 3 rows under the title, spread over the height of the card."""
        step = (box[3] - box[1] - 43) // 3
        return [box[1] + 43 + step // 2 + i * step for i in range(3)]

    def _home_counts(
        self, canvas: Canvas, box: Box, title: str, page: Callable[[], Canvas],
        counts: list[tuple[int, str, str]], total: int | None = None,
    ) -> None:
        self._home_title(canvas, box, title, page, total)
        if not counts:
            canvas.text(box[0] + 16, box[1] + 64, "All clear", 20, FAINT, SEMIBOLD)
        for y, (count, label, color) in zip(self._home_rows(box), counts):
            canvas.text(box[0] + 28, y, str(count), 21, color if count else FAINT, BOLD, anchor="ms")
            canvas.text(box[0] + 48, y, label, 19, TEXT if count else FAINT, SEMIBOLD, max_width=box[2] - box[0] - 58)

    def _home_reviews(self, canvas: Canvas, box: Box) -> None:
        now = datetime.now()
        reviews = self._sorted_reviews()
        self._home_title(canvas, box, "To review", self.reviews, len(reviews))
        for i, (y, review) in enumerate(zip(self._home_rows(box), reviews)):
            canvas.text(box[0] + 16, y, format_age(now - review.requested), 19, AMBER if i == 0 else MUTED, BOLD)
            canvas.text(box[0] + 58, y, review.title, 19, weight=SEMIBOLD, max_width=box[2] - box[0] - 70)

    def _sorted_reviews(self) -> list[Review]:
        return sorted(self.data.reviews, key=lambda review: review.requested)

    # Lists

    def _page(self, title: str, height: int, back: Callable[[], Canvas] | None = None) -> Canvas:
        """Start a page with a header that stays in place, and content of the given height under it."""
        canvas = Canvas(max(SIZE, HEADER_HEIGHT + height + MARGIN))
        self.header_height = HEADER_HEIGHT
        # The entire header is the back button, so there's no need to aim
        canvas.on_click((0, 0, SIZE, HEADER_HEIGHT), lambda: self.go(back or self.home, Wipe.RIGHT))
        canvas.draw.line([(34, 26), (22, 38), (34, 50)], AMBER, 5, joint="curve")
        toast = time.monotonic() < self._toast_until
        canvas.text(56, 48, self._toast if toast else title, 28, AMBER if toast else TEXT, BOLD, max_width=SIZE - 72)
        return canvas

    def _rows(self, canvas: Canvas, count: int, height: int, top: int = HEADER_HEIGHT) -> list[Box]:
        return [
            (MARGIN, top + i * (height + GAP), SIZE - MARGIN, top + i * (height + GAP) + height) for i in range(count)
        ]

    def meetings(self) -> Canvas:
        now = datetime.now()
        meetings = self.data.meetings
        canvas = self._page("Today", len(meetings) * (84 + GAP) - GAP)
        upcoming = next((meeting for meeting in meetings if meeting.start >= now), None)
        for box, meeting in zip(self._rows(canvas, len(meetings), 84), meetings):
            self._meeting_row(canvas, box, meeting, now, meeting is upcoming)
        return canvas

    def _meeting_row(self, canvas: Canvas, box: Box, meeting: Meeting, now: datetime, upcoming: bool) -> None:
        left, top, right, _ = box
        past = meeting.end <= now
        current = meeting.start <= now < meeting.end
        if not past:
            canvas.card(box)
        time_color = FAINT if past else AMBER if current or upcoming else TEXT
        canvas.text(left + 16, top + 37, f"{meeting.start:%H:%M}", 24, time_color, BOLD)
        canvas.text(left + 16, top + 64, f"{meeting.end:%H:%M}", 18, FAINT if past else MUTED, SEMIBOLD)
        width = right - left - 112
        canvas.text(left + 98, top + 37, meeting.title, 23, FAINT if past else TEXT, BOLD, max_width=width)
        color = FAINT if past else MUTED
        when = "now" if current else format_countdown(meeting.start - now) if upcoming else ""
        if meeting.room and when:
            when = f"  ·  {when}"
        # A long room shouldn't hide the time
        room_width = canvas.text(
            left + 98, top + 64, meeting.room, 19, color, SEMIBOLD,
            max_width=width - round(get_font(19, SEMIBOLD).getlength(when)),
        )
        canvas.text(left + 98 + room_width, top + 64, when, 19, color, SEMIBOLD)

    def slack(self) -> Canvas:
        section_height, row_height = 38, 78
        groups = [
            (kind, chats)
            for kind in ChatKind
            if (chats := [chat for chat in self.data.chats if chat.kind == kind and chat.unread])
        ]
        rows = sum(len(chats) for _, chats in groups)
        canvas = self._page("Slack", len(groups) * section_height + rows * (row_height + GAP) - GAP)
        y = HEADER_HEIGHT
        for kind, chats in groups:
            canvas.text(MARGIN + 4, y + 23, kind.value, 19, CHAT_COLORS[kind], BOLD)
            y += section_height
            for box, chat in zip(self._rows(canvas, len(chats), row_height, y), chats):
                self._chat_row(canvas, box, chat)
            y += len(chats) * (row_height + GAP)
        return canvas

    def _chat_row(self, canvas: Canvas, box: Box, chat: Chat) -> None:
        left, top, right, _ = box
        canvas.card(box)
        canvas.on_click(box, lambda: self.open_on_pc(chat.url))
        count = str(chat.unread)
        badge = max(30, round(get_font(18, BOLD).getlength(count)) + 18)
        canvas.card((right - 14 - badge, top + 12, right - 14, top + 40), CHAT_COLORS[chat.kind], 14)
        canvas.text(right - 14 - badge // 2, top + 26, count, 18, BACKGROUND, BOLD, anchor="mm")
        canvas.text(left + 16, top + 34, chat.name, 23, weight=BOLD, max_width=right - left - badge - 46)
        canvas.text(left + 16, top + 61, chat.preview, 19, MUTED, max_width=right - left - 32)

    def claude(self) -> Canvas:
        order = list(SessionState)
        sessions = sorted(self.data.sessions, key=lambda session: order.index(session.state))
        canvas = self._page("Claude", len(sessions) * (104 + GAP) - GAP)
        for box, session in zip(self._rows(canvas, len(sessions), 104), sessions):
            left, top, right, _ = box
            canvas.card(box)
            canvas.on_click(box, lambda session=session: self.go(lambda: self.session(session)))
            canvas.text(left + 16, top + 34, session.title, 23, weight=BOLD, max_width=right - left - 32)
            waiting = session.state == SessionState.WAITING
            preview = session.questions[0].text if waiting and session.questions else session.message
            canvas.text(left + 16, top + 60, preview, 19, MUTED, max_width=right - left - 32)
            end = canvas.pill(left + 16, top + 83, session.state.value, SESSION_COLORS[session.state])
            canvas.text(end + 12, top + 83, session.project, 18, FAINT, SEMIBOLD, anchor="lm")
        return canvas

    def session(self, session: Session) -> Canvas:
        width = SIZE - 2 * MARGIN - 8
        option_size, option_padding = 22, 17
        details_size, details_padding = 17, 14
        waiting = session.state == SessionState.WAITING
        question = session.questions[0] if waiting and session.questions else None
        if question is not None and question != self._question:
            if self._question is not None:
                self.view = (self.view + 1) % IDLE_VIEW  # Start reading from the top
            self._question = question
            self._question_since = time.monotonic()

        def answer(answers: list[str]) -> None:
            if time.monotonic() - self._question_since >= MIN_QUESTION_TIME:
                self.data.answer(session, question, answers)

        def toggle(option: str) -> None:
            if option in question.chosen:
                question.chosen.remove(option)
            else:
                question.chosen.append(option)

        # The height isn't known before wrapping the text, so do that first
        message = wrap(session.message, 20, width, REGULAR)
        height = 40 + len(message) * line_height(20) + 14
        options: list[tuple[str, int]] = []
        details: list[str] = []
        option_left = MARGIN + 18
        if question is not None:
            if question.details:
                details = wrap_code(question.details, details_size, width - 24, REGULAR)
                height += len(details) * line_height(details_size) + 2 * details_padding + 16
            if question.multiple:
                option_left += 38  # After the checkbox
                height += 58 + GAP
            height += len(wrap(question.text, 25, width, BOLD)) * line_height(25) + 16
            for option in question.options:
                lines = len(wrap(option, option_size, SIZE - MARGIN - 18 - option_left, SEMIBOLD))
                options.append((option, lines * line_height(option_size) + 2 * option_padding))
                height += options[-1][1] + GAP
        height += 58

        canvas = self._page(session.title, height, self.claude)
        x, y = MARGIN + 4, HEADER_HEIGHT
        end = canvas.pill(x, y + 14, session.state.value, SESSION_COLORS[session.state])
        canvas.text(end + 12, y + 14, session.project, 18, FAINT, SEMIBOLD, anchor="lm")
        y = canvas.paragraph(x, y + 40, session.message, 20, width, MUTED) + 14

        if question is not None:
            if details:
                bottom = y + len(details) * line_height(details_size) + 2 * details_padding
                canvas.card((MARGIN, y, SIZE - MARGIN, bottom))
                for i, line in enumerate(details):
                    baseline = y + details_padding + i * line_height(details_size) + details_size
                    canvas.text(MARGIN + 16, baseline, line, details_size)
                y = bottom + 16
            y = canvas.paragraph(x, y, question.text, 25, width, weight=BOLD) + 16
            for option, option_height in options:
                box = (MARGIN, y, SIZE - MARGIN, y + option_height)
                canvas.card(box, RAISED)
                if question.multiple:
                    canvas.on_click(box, lambda option=option: toggle(option))
                    self._checkbox(canvas, MARGIN + 18, y + option_height // 2, option in question.chosen)
                else:
                    canvas.on_click(box, lambda option=option: answer([option]))
                canvas.paragraph(
                    option_left, y + option_padding, option, option_size, SIZE - MARGIN - 18 - option_left,
                    weight=SEMIBOLD,
                )
                y += option_height + GAP
            if question.multiple:
                box = (MARGIN, y, SIZE - MARGIN, y + 58)
                canvas.card(box, AMBER if question.chosen else CARD)
                color = BACKGROUND if question.chosen else FAINT
                canvas.text(SIZE // 2, y + 29, "Done", option_size, color, BOLD, anchor="mm")
                if question.chosen:
                    canvas.on_click(box, lambda: answer([o for o in question.options if o in question.chosen]))
                y += 58 + GAP

        box = (MARGIN, y, SIZE - MARGIN, y + 58)
        canvas.on_click(box, lambda: self.open_on_pc(session.url))
        label = "Open on computer"
        if waiting:
            label = "Something else, reply on computer" if question is not None else "Reply on computer"
        canvas.text(SIZE // 2, y + 29, label, 20, AMBER, BOLD, anchor="mm")
        return canvas

    def _checkbox(self, canvas: Canvas, x: int, middle: int, checked: bool) -> None:
        """24 pixels wide."""
        box = (x, middle - 12, x + 24, middle + 12)
        canvas.card(box, AMBER if checked else FAINT, 7)
        if checked:
            points = [(6, 12.5), (10.5, 17), (18, 8)]
            canvas.shape(x, middle - 12, 24, 24, BACKGROUND, lambda draw, scale: draw.line(
                [(a * scale, b * scale) for a, b in points], 255, round(3 * scale), joint="curve"
            ))
        else:
            canvas.card((x + 2, middle - 10, x + 22, middle + 10), RAISED, 5)

    def pull_requests(self) -> Canvas:
        pull_requests = sorted(self.data.pull_requests, key=lambda pr: pr.pushed, reverse=True)
        canvas = self._page("My PRs", len(pull_requests) * (104 + GAP) - GAP)
        for box, pr in zip(self._rows(canvas, len(pull_requests), 104), pull_requests):
            left, top, right, _ = box
            canvas.card(box)
            canvas.on_click(box, lambda pr=pr: self.open_on_pc(pr.url))
            title_color, repo_color, ci_color, state_color = (
                (FAINT,) * 4 if pr.is_stale else (TEXT, MUTED, CI_COLORS[pr.ci], PR_COLORS[pr.state])
            )
            canvas.text(left + 16, top + 34, pr.title, 23, title_color, BOLD, max_width=right - left - 32)
            canvas.text(left + 16, top + 59, f"{pr.repo} #{pr.number}", 18, repo_color, SEMIBOLD)
            end = canvas.pill(left + 16, top + 83, pr.ci.value, ci_color)
            canvas.pill(max(end + 20, left + 160), top + 83, pr.state.value, state_color)
        return canvas

    def reviews(self) -> Canvas:
        now = datetime.now()
        reviews = self._sorted_reviews()
        canvas = self._page("To review", len(reviews) * (84 + GAP) - GAP)
        for i, (box, review) in enumerate(zip(self._rows(canvas, len(reviews), 84), reviews)):
            left, top, right, _ = box
            canvas.card(box)
            canvas.on_click(box, lambda review=review: self.open_on_pc(review.url))
            age = canvas.text(
                right - 16, top + 36, format_age(now - review.requested), 22, AMBER if i == 0 else MUTED, BOLD, anchor="rs"
            )
            canvas.text(left + 16, top + 36, review.title, 23, weight=BOLD, max_width=right - left - 48 - age)
            canvas.text(left + 16, top + 64, f"{review.author}  ·  {review.repo} #{review.number}", 19, MUTED, SEMIBOLD)
        return canvas


async def cancel(task: asyncio.Task | None) -> None:
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class PanelLoop:
    """Keeps the panel up to date with the desk."""

    def __init__(self, panel: Panel, desk: Desk):
        self.panel = panel
        self.desk = desk
        self.touches: asyncio.Queue[Click | Drag | Pull] = asyncio.Queue()
        # A click is about what was on screen at that time, which may not be the last thing we sent
        self.pages: OrderedDict[int, Canvas | IdlePage] = OrderedDict()

        # What's on screen
        self.shown: tuple[EncodedImage, dict] | None = None
        self.shown_page: Canvas | IdlePage | None = None
        self.sent_at = 0.0
        self.sending = False
        self.interrupted = False

        # The minimal view is sent before it's needed, so it can follow the finger when it's pulled down
        self.ready: EncodedImage | None = None
        self.ready_id = 0
        self.preparing: asyncio.Task | None = None

        panel.on_click = self.touches.put_nowait
        panel.on_drag = self.touches.put_nowait
        panel.on_pull = self.on_pull

    def on_pull(self, pull: Pull) -> None:
        if pull.opened and self.sending:
            self.interrupted = True
        self.touches.put_nowait(pull)

    def add_page(self, image_id: int, page: Canvas | IdlePage) -> None:
        self.pages[image_id] = page
        if len(self.pages) > 16:
            self.pages.popitem(last=False)

    async def run(self) -> None:
        try:
            while True:
                await self.update()
                try:
                    touch = await asyncio.wait_for(self.touches.get(), 0.5)
                except TimeoutError:
                    continue
                log.debug("%s", touch)
                self.handle(touch)
        finally:
            await cancel(self.preparing)

    async def update(self) -> None:
        page, options = self.desk.render()
        encoded = await asyncio.to_thread(page.encode)
        if (encoded, options) != self.shown:
            await self.show(page, encoded, options)
        elif time.monotonic() - self.sent_at > KEEPALIVE_INTERVAL:
            self.sent_at = time.monotonic()
            await self.panel.keepalive()

        if self.preparing is not None and self.preparing.done():
            task, self.preparing = self.preparing, None
            task.result()
        if options.get("pullable") and self.preparing is None and self.touches.empty():
            page = self.desk.idle()
            encoded = await asyncio.to_thread(page.encode)
            if encoded != self.ready:
                self.preparing = asyncio.create_task(self.prepare(page, encoded))

    async def show(self, page: Canvas | IdlePage, encoded: EncodedImage, options: dict) -> None:
        await cancel(self.preparing)  # This is more important
        self.preparing = None

        self.sent_at = time.monotonic()
        transition = self.desk.transition(
            self.shown_page, page, self.shown is None or self.shown[1]["view"] != options["view"]
        )
        self.sending = True
        try:
            image_id = await self.panel.show(encoded, transition=transition, **options)
        finally:
            self.sending = False
        self.shown = (encoded, options)
        self.shown_page = page
        self.add_page(image_id, page)
        log.debug(
            "sent %d bytes in %.0f ms%s", len(encoded.data), (time.monotonic() - self.sent_at) * 1000,
            f", {transition.wipe.name} wipe of {transition.seconds} s" if transition is not None else "",
        )

    async def prepare(self, page: IdlePage, encoded: EncodedImage) -> None:
        self.ready_id = await self.panel.set_pull_image(encoded, **IDLE_OPTIONS)
        self.ready = encoded
        self.add_page(self.ready_id, page)
        log.debug("prepared %d bytes for pulling", len(encoded.data))

    def handle(self, touch: Click | Drag | Pull) -> None:
        page = self.pages.get(touch.image_id)
        if isinstance(touch, Pull):
            self.desk.pull(touch)
            if touch.opened:
                if touch.image_id == self.ready_id and self.ready is not None and not self.interrupted:
                    self.shown = (self.ready, IDLE_OPTIONS)
                    self.shown_page = page
                else:
                    # Not sure what's on screen, so send it again
                    self.shown = None
                    self.shown_page = None
                self.interrupted = False
                self.ready = None
        elif isinstance(touch, Drag):
            self.desk.drag(touch, page)
        else:
            self.desk.touch()
            # What's on screen may be from before it was locked, or the other way around
            if page is not None and not self.desk.locked:
                page.click(touch.x, touch.y)


async def keep_lock_updated(desk: Desk) -> None:
    """Locks the panel together with the computer."""
    while True:
        desk.set_locked(is_computer_locked())
        await asyncio.sleep(LOCK_CHECK_INTERVAL)


def save_previews(desk: Desk, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    pages = {
        "home": desk.home,
        "locked": desk.lock_screen,
        "meetings": desk.meetings,
        "slack": desk.slack,
        "claude": desk.claude,
        "session": lambda: desk.session(desk.data.sessions[0]),
        "prs": desk.pull_requests,
        "reviews": desk.reviews,
    }
    for name, page in pages.items():
        image = page().image
        image.save(directory / f"{name}.png")
        print(f"{name}: {image.width}x{image.height}, {len(encode_image(image).data)} bytes")
    for name in art.SCENES:
        desk.scene = name
        page = desk.idle()
        page.image.frame(time=2).save(directory / f"idle-{name}.png")
        print(f"idle-{name}: {len(page.encode().data)} bytes")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", help="BLE address of the panel, default is the first one found")
    parser.add_argument("--rotate", action="store_true", help="rotate the screen by 180 degrees")
    parser.add_argument("--preview", metavar="DIR", type=Path, help="save all pages as images instead of using a panel, with made up data")
    parser.add_argument(
        "--setup-weather", action="store_true", help="add the shortcut that gets the weather on macOS, and exit"
    )
    parser.add_argument(
        "--idle-after", metavar="SECONDS", type=float,
        help=f"show the minimal view when not touched for this long (default: {IDLE_AFTER}, or {LOCKED_IDLE_AFTER} when locked)",
    )
    parser.add_argument(
        "--locked", action="store_true", help="always show a lock instead of the main page, and not only when the computer is locked"
    )
    parser.add_argument("--scene", choices=art.SCENES, help="start from this one, instead of a random one that changes every hour")
    parser.add_argument(
        "--blur", metavar="SIZE", nargs=2, type=int, choices=range(1, 9), default=IDLE_BLUR,
        help="width and height of the blur at the bottom of the art, 1 is none (default: 8 8)",
    )
    parser.add_argument(
        "--github-org", metavar="NAME", action="append", default=[],
        help="only show pull requests in repositories of this organization or user, can be repeated (default: all)",
    )
    parser.add_argument(
        "--exclude-check", metavar="NAME", action="append", default=[],
        help="ignore the check with this name in the CI status of pull requests, can be repeated",
    )
    parser.add_argument("--no-open", action="store_true", help="only log the links that would be opened")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every update and click")
    args = parser.parse_args()

    logging.basicConfig(format="%(asctime)s %(message)s", level=logging.INFO)
    log.setLevel(logging.DEBUG if args.verbose else logging.INFO)

    if args.setup_weather:
        set_up_weather()
        return

    opening: set[asyncio.Task] = set()

    def open_url(url: str) -> None:
        log.info("opening %s", url)
        if args.no_open:
            return
        if url.startswith(URL_PREFIX):
            task = asyncio.create_task(open_terminal(url))
            opening.add(task)  # Otherwise it may be garbage collected
            task.add_done_callback(opening.discard)
        else:
            asyncio.get_running_loop().run_in_executor(None, webbrowser.open, url)

    desk = Desk(MockData(), open_url, args.idle_after, args.scene, args.locked)
    desk.blur = tuple(args.blur)
    if args.preview is not None:
        save_previews(desk, args.preview)
        return

    if args.scene is None:
        desk.scene_offset = random.randrange(len(art.SCENES))

    # These aren't connected to anything real yet, so hide them for now. The previews still have them
    desk.data.chats = []
    desk.data.reviews = []

    updates = [
        asyncio.create_task(update(desk.data))
        for update in (
            keep_meetings_updated, keep_weather_updated, keep_sessions_updated,
            partial(keep_pull_requests_updated, orgs=args.github_org, excluded_checks=args.exclude_check),
        )
    ]
    if not args.locked:
        updates.append(asyncio.create_task(keep_lock_updated(desk)))
    try:
        while True:
            try:
                log.info("looking for the panel")
                async with await Panel.connect(args.address, rotate=args.rotate) as panel:
                    log.info("connected")
                    await PanelLoop(panel, desk).run()
            except (PanelError, BleakError, TimeoutError, OSError) as e:
                log.warning("%s, trying again", e or type(e).__name__)
                await asyncio.sleep(1)
    finally:
        for task in updates:
            await cancel(task)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
