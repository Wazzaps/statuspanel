"""Client for the status panel: shows images on it, and gets clicks back.

    async with await Panel.connect() as panel:
        panel.on_click = lambda click: print(click.x, click.y)
        await panel.show(Image.new("RGB", (panel.width, panel.height), "red"))
"""

import asyncio
import hmac
import itertools
import os
import struct
import sys
import zlib
from collections.abc import Callable
from enum import IntEnum
from pathlib import Path
from typing import NamedTuple

import heatshrink2
import numpy as np
from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from PIL import Image, ImageColor

# Created by idf.sh, and compiled into the firmware
KEY_FILE = Path(__file__).parent.parent / "statuspanel.key"

# Keep all of this in sync with firmware/main/protocol/protocol.h
PROTOCOL_VERSION = 11
SERVICE_UUID = "8d15d44a-0b4d-4df9-9ff8-a15047170001"
INFO_UUID = "8d15d44a-0b4d-4df9-9ff8-a15047170002"
IMAGE_UUID = "8d15d44a-0b4d-4df9-9ff8-a15047170003"
EVENT_UUID = "8d15d44a-0b4d-4df9-9ff8-a15047170004"

INFO = struct.Struct("<BH16s")  # version, max write size, nonce
HELLO = struct.Struct("<B16s32s")  # type, nonce, proof
WELCOME = struct.Struct("<BHHI")  # type, width, height, max image size
SEALED_OVERHEAD = 4 + 16  # Counter and tag
# type, id, format, width, height, header height, view, background, size, crc
IMAGE_BEGIN = struct.Struct("<BBBBHHHBHBHBBII")
EFFECTS = struct.Struct("<256s3s256sHHBB")
PALETTE_CYCLE = struct.Struct("<BBi")  # start, count, period in ms
ROTATE = struct.Struct("<BB")  # type, rotated
IMAGE_DATA = struct.Struct("<BBI")  # type, id, offset
IMAGE_RESULT = struct.Struct("<BBB")  # type, id, result
CLICK = struct.Struct("<BBHH")  # type, id, x, y
DRAG = struct.Struct("<BBHHHH")
PULL = struct.Struct("<BBB")

MSG_IMAGE_BEGIN = 0x01
MSG_IMAGE_DATA = 0x02
MSG_KEEPALIVE = 0x03
MSG_HELLO = 0x04
MSG_ROTATE = 0x05
MSG_IMAGE_RESULT = 0x81
MSG_CLICK = 0x82
MSG_WELCOME = 0x83
MSG_DRAG = 0x84
MSG_PULL = 0x85

IMAGE_SHOW = 0x00
IMAGE_SHOW_PULLABLE = 0x01
IMAGE_TO_PULL = 0x02

FORMAT_BGR565 = 0x01
FORMAT_INDEXED = 0x02

RESULT_OK = 0x00
RESULT_NAMES = {1: "bad request", 2: "out of memory", 3: "data lost", 4: "bad crc"}
RETRYABLE_RESULTS = {3, 4}

SEND_ATTEMPTS = 3
# The system queues everything we write, so waiting for the result includes most of the transfer
RESULT_TIMEOUT = 5
MIN_BYTES_PER_SECOND = 5000
WELCOME_TIMEOUT = 5
# When the connection is lost because the computer goes to sleep, macOS drops what we send and bleak waits forever
CONNECT_TIMEOUT = 20
RESPONSE_TIMEOUT = 10
DISCONNECT_TIMEOUT = 5
# macOS silently drops what doesn't fit in its queue (somewhere above 22KB), and bleak doesn't check for it. Waiting
# for a response every this many messages, about 8KB, means that everything before it was sent
MESSAGES_PER_RESPONSE = 16 if sys.platform == "darwin" else None


class PanelError(Exception):
    pass


def load_key(path: Path = KEY_FILE) -> bytes:
    try:
        key = bytes.fromhex(path.read_text().strip())
    except FileNotFoundError:
        raise PanelError(f"{path} is missing, it's created when building the firmware") from None
    except ValueError:
        key = b""
    if len(key) != 32:
        raise PanelError(f"{path} must have 64 hex digits")
    return key


class Session:
    """Encrypts the messages, with keys that are only good for a single connection. See protocol.h."""

    def __init__(self, key: bytes, panel_nonce: bytes):
        self._key = key
        self._nonces = panel_nonce + os.urandom(16)
        self._to_panel = AESGCM(self._derive(b"to panel"))
        self._to_client = AESGCM(self._derive(b"to client"))
        self._sent = 0
        self._received = 0

    def _derive(self, label: bytes) -> bytes:
        return hmac.digest(self._key, label + self._nonces, "sha256")

    def hello(self) -> bytes:
        return HELLO.pack(MSG_HELLO, self._nonces[16:], self._derive(b"hello"))

    def seal(self, message: bytes) -> bytes:
        self._sent += 1
        if self._sent >= 2**32:
            raise PanelError("too many messages, have to reconnect")
        counter = self._sent.to_bytes(4, "little")
        return counter + self._to_panel.encrypt(counter + bytes(8), message, None)

    def open(self, sealed: bytes) -> bytes | None:
        """Returns None if it's not from the panel, or was already received."""
        counter = int.from_bytes(sealed[:4], "little")
        if counter <= self._received:
            return None
        try:
            message = self._to_client.decrypt(sealed[:4] + bytes(8), sealed[4:], None)
        except InvalidTag:
            return None
        self._received = counter
        return message


class Click(NamedTuple):
    x: int
    y: int
    """In the image, so it doesn't matter how far it was scrolled"""
    image_id: int
    """What `show` returned for the image that was on screen when clicked"""


class Pull(NamedTuple):
    """The image from `set_pull_image` was pulled from the top of the screen, and the finger was lifted."""

    opened: bool
    """Whether it's shown now, otherwise it went back up"""
    image_id: int


class Wipe(IntEnum):
    """Which way the edge between the old image and the new one moves."""

    DOWN = 1
    LEFT = 2
    RIGHT = 3
    UP = 4


class Transition(NamedTuple):
    """Replaces the last image gradually."""

    wipe: Wipe
    seconds: float
    blur: bool = True
    """Without it a transition between blurred images is much smoother, and the blur grows back at the end"""


class Drag(NamedTuple):
    """The panel was touched in a way that's not a click. If the image can be scrolled then it already did."""

    start_x: int
    start_y: int
    end_x: int
    end_y: int
    """All of these are on the screen, not in the image"""
    image_id: int


class EncodedImage(NamedTuple):
    width: int
    height: int
    data: bytes
    format: int = FORMAT_BGR565


class PaletteCycle(NamedTuple):
    """Moves the colors of palette entries `start` to `start + count - 1` in a circle, once every `period` seconds.

    They go to higher entries, or to lower ones if the period is negative.
    """

    start: int
    count: int
    period: float


class Overlay(NamedTuple):
    """A color that's mixed over the image, after it's blurred."""

    color: tuple[int, int, int] = (0, 0, 0)
    opacity: np.ndarray = np.zeros(256)
    """From 0 to 1, for every palette entry"""


class Blur(NamedTuple):
    """Rows from `start` until before `end` are blurred, more and more on the way down.

    It grows from a single pixel to `width` x `height`, which are up to 8. The image must be as wide as the screen and up to twice its height.
    """

    start: int = 0
    end: int = 0
    width: int = 1
    height: int = 1


class IndexedImage(NamedTuple):
    """An image with 256 colors, that the panel can animate without getting anything else from us."""

    pixels: np.ndarray
    """uint8, height x width"""
    palette: np.ndarray
    """uint8, 256 x 3, red green blue"""
    cycles: tuple[PaletteCycle, ...] = ()
    shade: np.ndarray = np.zeros(256)
    """How much darker to make every palette entry after the blur, from 0 to 1"""
    overlay: Overlay = Overlay()
    blur: Blur = Blur()

    def encode(self) -> EncodedImage:
        height, width = self.pixels.shape
        header = self.palette.astype(np.uint8).tobytes()
        header += EFFECTS.pack(
            np.round(self.shade * 32).astype(np.uint8).tobytes(),
            bytes(self.overlay.color),
            np.round(self.overlay.opacity * 32).astype(np.uint8).tobytes(),
            self.blur.start,
            self.blur.end,
            self.blur.width,
            self.blur.height,
        )
        header += bytes([len(self.cycles)])
        for cycle in self.cycles:
            header += PALETTE_CYCLE.pack(cycle.start, cycle.count, round(cycle.period * 1000))
        return EncodedImage(width, height, header + compress(self.pixels.astype(np.uint8).tobytes()), FORMAT_INDEXED)

    def frame(self, time: float) -> Image.Image:
        """What the panel shows at the given time in seconds."""
        palette = self.palette.astype(float)
        for start, count, period in self.cycles:
            moved = time / period % 1 * count
            colors = self.palette[start : start + count].astype(float)
            whole, fraction = int(moved), moved % 1
            palette[start : start + count] = (
                np.roll(colors, whole, axis=0) * (1 - fraction) + np.roll(colors, whole + 1, axis=0) * fraction
            )
        pixels = palette[self.pixels]
        blurred = pixels.copy()
        for y in range(self.blur.start, self.blur.end):
            width, height = (
                1 + (y - self.blur.start) * size // (self.blur.end - self.blur.start)
                for size in (self.blur.width, self.blur.height)
            )
            rows = np.clip(np.arange(y - height // 2, y - height // 2 + height), 0, self.blur.end - 1)
            # The center gets what's left when 32 can't be divided equally, like in the panel
            weight = 32 // height * height / 32
            line = pixels[rows].mean(axis=0) * weight + pixels[y] * (1 - weight)
            columns = np.clip(np.arange(len(line))[:, None] - width // 2 + np.arange(width), 0, len(line) - 1)
            weight = 32 // width * width / 32
            blurred[y] = line[columns].mean(axis=1) * weight + line * (1 - weight)
        shade, opacity = np.round(self.shade * 32), np.round(self.overlay.opacity * 32)
        kept = (32 - shade) * (32 - opacity) // 32
        mixed = (blurred * kept[self.pixels][..., None] + np.array(self.overlay.color) * opacity[self.pixels][..., None]) / 32
        return Image.fromarray(mixed.astype(np.uint8))


def compress(data: bytes) -> bytes:
    return heatshrink2.compress(data, window_sz2=10, lookahead_sz2=9)


def encode_color(color: str) -> int:
    """Convert anything that PIL takes as a color to the panel's pixel format."""
    r, g, b = ImageColor.getrgb(color)[:3]
    return b >> 3 << 11 | g >> 2 << 5 | r >> 3


def encode_image(image: Image.Image) -> EncodedImage:
    """Convert to the panel's pixel format (565, blue in the top bits) and compress."""
    rgb = np.asarray(image.convert("RGB"), dtype=np.uint16)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    pixels = (b >> 3 << 11) | (g >> 2 << 5) | (r >> 3)
    return EncodedImage(image.width, image.height, compress(pixels.astype("<u2").tobytes()))


async def disconnect(client: BleakClient, device: BLEDevice) -> None:
    try:
        async with asyncio.timeout(DISCONNECT_TIMEOUT):
            await client.disconnect()
    except TimeoutError:
        pass  # Already lost
    finally:
        if sys.platform == "darwin":
            # After sleeping bleak thinks that it's disconnected, but macOS keeps the connection for as long as this
            # object exists, and nobody can find the panel until then
            _, manager = device.details
            manager.central_manager = None


class Panel:
    """A connected panel, use `Panel.connect` to get one."""

    def __init__(
        self, client: BleakClient, device: BLEDevice, disconnected: asyncio.Event, session: Session, max_write_size: int,
    ):
        self._client = client
        self._device = device
        self._session = session
        self._welcome = asyncio.Event()
        self._disconnected = disconnected
        self._ids = itertools.cycle(range(1, 256))  # 0 means "no image"
        self._result: tuple[int, asyncio.Future[int]] | None = None
        self._send_lock = asyncio.Lock()
        self.on_click: Callable[[Click], None] = lambda click: None
        self.on_drag: Callable[[Drag], None] = lambda drag: None
        self.on_pull: Callable[[Pull], None] = lambda pull: None
        self.width = 0
        self.height = 0
        self.max_image_size = 0
        self._max_message_size = max_write_size - SEALED_OVERHEAD

    @classmethod
    async def connect(
        cls, address: str | None = None, timeout: float = 10, key: bytes | None = None, *, rotate: bool = False,
    ) -> "Panel":
        """Connect to the panel with the given address, or to the first one found.

        `key` must be the one that's in the firmware, the default is to take it from `KEY_FILE`.
        `rotate` turns everything by 180 degrees. The panel does that by itself, so images and clicks stay the same.
        """
        if key is None:
            key = load_key()
        if address is not None:
            device = await BleakScanner.find_device_by_address(address, timeout=timeout)
        else:
            device = await BleakScanner.find_device_by_filter(
                lambda _, adv: SERVICE_UUID in adv.service_uuids, timeout=timeout
            )
        if device is None:
            raise PanelError("no panel found")

        disconnected = asyncio.Event()
        client = BleakClient(device, disconnected_callback=lambda _: disconnected.set())
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                await client.connect()
            async with asyncio.timeout(RESPONSE_TIMEOUT):
                info = await client.read_gatt_char(INFO_UUID)
                if info[0] != PROTOCOL_VERSION:
                    raise PanelError(f"panel speaks protocol version {info[0]}, expected {PROTOCOL_VERSION}")
                _, max_write_size, nonce = INFO.unpack(info)
                panel = cls(client, device, disconnected, Session(key, nonce), max_write_size)
                await client.start_notify(EVENT_UUID, panel._handle_event)
                await panel._handshake()
                # Also when it's off, the last client could have turned it on
                await panel._write(ROTATE.pack(MSG_ROTATE, rotate), response=True)
            return panel
        except BaseException as e:
            await disconnect(client, device)
            if isinstance(e, TimeoutError):
                raise PanelError("panel didn't answer") from e
            raise

    async def _handshake(self) -> None:
        try:
            await self._client.write_gatt_char(IMAGE_UUID, self._session.hello(), response=True)
            await asyncio.wait_for(self._welcome.wait(), WELCOME_TIMEOUT)
        except (BleakError, TimeoutError) as e:
            raise PanelError("the panel didn't accept our key, was it flashed with another one?") from e

    async def __aenter__(self) -> "Panel":
        return self

    async def __aexit__(self, *_) -> None:
        await disconnect(self._client, self._device)

    async def show(
        self,
        image: Image.Image | IndexedImage | EncodedImage,
        *,
        view: int = 0,
        header_height: int = 0,
        background: str = "black",
        transition: Transition | None = None,
        pullable: bool = False,
        autolock: bool = True,
    ) -> int:
        """Show an image, returns its id once it is fully received by the panel.

        An image that's taller than the screen can be scrolled, except for the top `header_height`
        rows. The panel takes care of it, and only goes back to the top when `view` (0-255) changes.
        `background` is for what the image doesn't cover, like when scrolling past the end.

        This doesn't wait for the `transition` to end. An image without one that's sent in the middle
        doesn't stop it if `view` is the same, and otherwise it's shown right away.

        The panel stops showing the image after 60 seconds without `keepalive` or a new one, like when the
        computer is off or too far. It also disconnects then, so connect and show it again. Turn `autolock` off
        only for images that are fine to leave on screen, like art.

        With `pullable` the image from `set_pull_image` can be pulled down over this one. An image that's sent
        while that happens is dropped, so when `on_pull` is called in the middle of this send it again.
        """
        role = IMAGE_SHOW_PULLABLE if pullable else IMAGE_SHOW
        return await self._send_image(image, role, view, header_height, background, transition, autolock)

    async def set_pull_image(
        self, image: Image.Image | IndexedImage | EncodedImage, *, view: int = 0, background: str = "black",
        autolock: bool = True,
    ) -> int:
        """Give the panel an image that can be pulled down from the top of the screen, following the finger.

        It replaces the last one. After it's opened (see `on_pull`) it's the same as an image from `show`,
        and a new one is needed for the next time. It's fine to cancel this in the middle.
        """
        return await self._send_image(image, IMAGE_TO_PULL, view, 0, background, None, autolock)

    async def _send_image(
        self,
        image: Image.Image | IndexedImage | EncodedImage,
        role: int,
        view: int,
        header_height: int,
        background: str,
        transition: Transition | None,
        autolock: bool,
    ) -> int:
        if isinstance(image, Image.Image):
            image = await asyncio.to_thread(encode_image, image)
        elif isinstance(image, IndexedImage):
            image = await asyncio.to_thread(image.encode)
        if len(image.data) > self.max_image_size:
            raise PanelError(f"image is too big, {len(image.data)} > {self.max_image_size} bytes")
        async with self._send_lock:
            for _ in range(SEND_ATTEMPTS):
                image_id = next(self._ids)
                result = await self._send(
                    image_id, image, role, view, header_height, encode_color(background), transition, autolock
                )
                if result == RESULT_OK:
                    return image_id
                if result not in RETRYABLE_RESULTS:
                    break
        raise PanelError(f"panel refused the image: {RESULT_NAMES.get(result, result)}")

    async def keepalive(self) -> None:
        """Tell the panel that the image is still up to date, for when there is nothing new to show.

        After 30 seconds without this or a new image, the panel marks the image as outdated.
        """
        await self._write(bytes([MSG_KEEPALIVE]), response=True)

    async def _send(
        self,
        image_id: int,
        image: EncodedImage,
        role: int,
        view: int,
        header_height: int,
        background: int,
        transition: Transition | None,
        autolock: bool,
    ) -> int:
        data = image.data
        chunk_size = self._max_message_size - IMAGE_DATA.size

        future = asyncio.get_running_loop().create_future()
        self._result = (image_id, future)
        try:
            begin = IMAGE_BEGIN.pack(
                MSG_IMAGE_BEGIN,
                image_id,
                role,
                image.format,
                image.width,
                image.height,
                header_height,
                view,
                background,
                transition.wipe if transition is not None else 0,
                round(transition.seconds * 1000) if transition is not None else 0,
                transition is None or transition.blur,
                autolock,
                len(data),
                zlib.crc32(data),
            )
            await self._write(begin)
            for i, offset in enumerate(range(0, len(data), chunk_size), 1):
                if future.done():
                    break  # Already failed, no point in sending the rest
                header = IMAGE_DATA.pack(MSG_IMAGE_DATA, image_id, offset)
                wait = MESSAGES_PER_RESPONSE is not None and i % MESSAGES_PER_RESPONSE == 0
                await self._write(header + data[offset : offset + chunk_size], response=wait)
            return await self._wait_result(future, RESULT_TIMEOUT + len(data) / MIN_BYTES_PER_SECOND)
        finally:
            self._result = None

    async def _write(self, message: bytes, response: bool = False) -> None:
        if self._disconnected.is_set():
            raise PanelError("disconnected")
        try:
            async with asyncio.timeout(RESPONSE_TIMEOUT):
                await self._client.write_gatt_char(IMAGE_UUID, self._session.seal(message), response=response)
        except TimeoutError as e:
            raise PanelError("panel didn't answer") from e

    async def _wait_result(self, future: asyncio.Future[int], timeout: float) -> int:
        disconnected = asyncio.ensure_future(self._disconnected.wait())
        try:
            await asyncio.wait({future, disconnected}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            disconnected.cancel()
        if future.done():
            return future.result()
        raise PanelError("disconnected" if self._disconnected.is_set() else "panel didn't answer")

    def _handle_event(self, _, sealed: bytearray) -> None:
        message = self._session.open(bytes(sealed))
        if message is None:
            return
        if message[0] == MSG_WELCOME:
            _, self.width, self.height, self.max_image_size = WELCOME.unpack(message)
            self._welcome.set()
        elif message[0] == MSG_IMAGE_RESULT:
            _, image_id, result = IMAGE_RESULT.unpack(message)
            if self._result is not None and self._result[0] == image_id and not self._result[1].done():
                self._result[1].set_result(result)
        elif message[0] == MSG_DRAG:
            _, image_id, *positions = DRAG.unpack(message)
            self.on_drag(Drag(*positions, image_id))
        elif message[0] == MSG_PULL:
            _, image_id, opened = PULL.unpack(message)
            self.on_pull(Pull(opened != 0, image_id))
        elif message[0] == MSG_CLICK:
            _, image_id, x, y = CLICK.unpack(message)
            self.on_click(Click(x, y, image_id))
