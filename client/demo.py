#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["bleak>=1.0", "cryptography>=42", "heatshrink2>=0.13", "numpy", "pillow>=10.1", "psutil"]
# ///
"""Keeps a small dashboard on the status panel up to date, and reacts to clicks on it."""

import argparse
import asyncio
import logging
import time
from collections import deque
from datetime import datetime

import psutil
from bleak.exc import BleakError
from PIL import Image, ImageDraw, ImageFont

from statuspanel import Click, Panel, PanelError, encode_image

log = logging.getLogger("demo")

KEEPALIVE_INTERVAL = 10

BACKGROUND = "#101418"
CARD = "#1c242c"
TEXT = "#f0f4f8"
MUTED = "#8090a0"
ACCENTS = ["#30b0ff", "#40d080", "#ffb020", "#ff5060"]

MINUS_BUTTON = (20, 370, 120, 460)
PLUS_BUTTON = (360, 370, 460, 460)
GRAPH = (20, 130, 460, 350)


def contains(box: tuple[int, int, int, int], click: Click) -> bool:
    return box[0] <= click.x <= box[2] and box[1] <= click.y <= box[3]


class Dashboard:
    """Click the graph to change its color, and the buttons to change the counter."""

    def __init__(self) -> None:
        self.cpu: deque[float] = deque([0.0] * 45, maxlen=45)
        self.counter = 0
        self.accent = 0
        self.last_click: Click | None = None
        self.last_sample = 0.0

    def click(self, click: Click) -> None:
        self.last_click = click
        if contains(MINUS_BUTTON, click):
            self.counter -= 1
        elif contains(PLUS_BUTTON, click):
            self.counter += 1
        elif contains(GRAPH, click):
            self.accent = (self.accent + 1) % len(ACCENTS)

    def render(self, width: int, height: int) -> Image.Image:
        if time.monotonic() - self.last_sample >= 1:
            self.last_sample = time.monotonic()
            self.cpu.append(psutil.cpu_percent())

        image = Image.new("RGB", (width, height), BACKGROUND)
        draw = ImageDraw.Draw(image)
        draw.fontmode = "1"  # No anti-aliasing, compresses a lot better
        accent = ACCENTS[self.accent]
        now = datetime.now()

        draw.text((20, 20), now.strftime("%H:%M:%S"), TEXT, ImageFont.load_default(64))
        draw.text((460, 30), now.strftime("%a"), accent, ImageFont.load_default(28), anchor="ra")
        draw.text((460, 65), now.strftime("%d %b"), MUTED, ImageFont.load_default(24), anchor="ra")

        left, top, right, bottom = GRAPH
        draw.rounded_rectangle(GRAPH, 12, CARD)
        draw.text((left + 15, top + 10), "CPU", MUTED, ImageFont.load_default(24))
        draw.text((right - 15, top + 10), f"{self.cpu[-1]:.0f}%", TEXT, ImageFont.load_default(24), anchor="ra")
        for i, percent in enumerate(self.cpu):
            x = left + 18 + i * 9
            bar = round(percent / 100 * (bottom - top - 65))
            draw.rectangle((x, bottom - 12 - bar, x + 6, bottom - 12), accent)

        for box, label in ((MINUS_BUTTON, "-"), (PLUS_BUTTON, "+")):
            draw.rounded_rectangle(box, 12, accent)
            center = ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
            draw.text(center, label, BACKGROUND, ImageFont.load_default(56), anchor="mm")
        draw.text((240, 415), str(self.counter), TEXT, ImageFont.load_default(64), anchor="mm")

        if self.last_click is not None:
            x, y = self.last_click.x, self.last_click.y
            draw.ellipse((x - 10, y - 10, x + 10, y + 10), outline=TEXT, width=3)

        return image


async def run(panel: Panel, dashboard: Dashboard, interval: float) -> None:
    clicked = asyncio.Event()

    def on_click(click: Click) -> None:
        log.info("click at %d, %d", click.x, click.y)
        dashboard.click(click)
        clicked.set()

    panel.on_click = on_click

    shown = None
    sent_at = 0.0
    while True:
        clicked.clear()
        start = time.monotonic()

        image = dashboard.render(panel.width, panel.height)
        encoded = await asyncio.to_thread(encode_image, image)
        if encoded != shown:
            sent_at = time.monotonic()
            await panel.show(encoded)
            shown = encoded
            log.debug(
                "sent %d bytes in %.0f ms (rendered and compressed in %.0f ms)",
                len(encoded.data), (time.monotonic() - sent_at) * 1000, (sent_at - start) * 1000,
            )
        elif start - sent_at > KEEPALIVE_INTERVAL:
            sent_at = start
            await panel.keepalive()

        # Wait for the next update, but react to clicks right away
        try:
            await asyncio.wait_for(clicked.wait(), max(0, start + interval - time.monotonic()))
        except TimeoutError:
            pass


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", help="BLE address of the panel, default is the first one found")
    parser.add_argument("--rotate", action="store_true", help="rotate the screen by 180 degrees")
    parser.add_argument("--interval", type=float, default=0.25, help="seconds between updates (default: %(default)s)")
    parser.add_argument("--preview", metavar="FILE", help="save the image to a file instead of using a panel")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every update")
    args = parser.parse_args()

    logging.basicConfig(format="%(asctime)s %(message)s", level=logging.INFO)
    log.setLevel(logging.DEBUG if args.verbose else logging.INFO)

    dashboard = Dashboard()
    if args.preview:
        dashboard.render(480, 480).save(args.preview)
        return

    while True:
        try:
            log.info("looking for the panel")
            async with await Panel.connect(args.address, rotate=args.rotate) as panel:
                log.info("connected, screen is %dx%d", panel.width, panel.height)
                await run(panel, dashboard, args.interval)
        except (PanelError, BleakError, TimeoutError, OSError) as e:
            log.warning("%s, trying again", e or type(e).__name__)
            await asyncio.sleep(1)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
