"""Client for the status panel: shows images on it, and gets clicks back.

    async with await Panel.connect() as panel:
        panel.on_click = lambda click: print(click.x, click.y)
        await panel.show(Image.new("RGB", (panel.width, panel.height), "red"))
"""

import asyncio
import itertools
import struct
import zlib
from collections.abc import Callable
from typing import NamedTuple

import heatshrink2
import numpy as np
from bleak import BleakClient, BleakScanner
from PIL import Image, ImageColor

# Keep all of this in sync with firmware/main/protocol/protocol.h
PROTOCOL_VERSION = 2
SERVICE_UUID = "8d15d44a-0b4d-4df9-9ff8-a15047170001"
INFO_UUID = "8d15d44a-0b4d-4df9-9ff8-a15047170002"
IMAGE_UUID = "8d15d44a-0b4d-4df9-9ff8-a15047170003"
EVENT_UUID = "8d15d44a-0b4d-4df9-9ff8-a15047170004"

INFO = struct.Struct("<BHHIH")  # version, width, height, max image size, max write size
# type, id, format, width, height, header height, view, background, size, crc
IMAGE_BEGIN = struct.Struct("<BBBHHHBHII")
IMAGE_DATA = struct.Struct("<BBI")  # type, id, offset
IMAGE_RESULT = struct.Struct("<BBB")  # type, id, result
CLICK = struct.Struct("<BBHH")  # type, id, x, y

MSG_IMAGE_BEGIN = 0x01
MSG_IMAGE_DATA = 0x02
MSG_KEEPALIVE = 0x03
MSG_IMAGE_RESULT = 0x81
MSG_CLICK = 0x82

FORMAT_BGR565_HEATSHRINK_10_9 = 0x01

RESULT_OK = 0x00
RESULT_NAMES = {1: "bad request", 2: "out of memory", 3: "data lost", 4: "bad crc"}
RETRYABLE_RESULTS = {3, 4}

SEND_ATTEMPTS = 3
# The system queues everything we write, so waiting for the result includes most of the transfer
RESULT_TIMEOUT = 5
MIN_BYTES_PER_SECOND = 5000


class PanelError(Exception):
    pass


class Click(NamedTuple):
    x: int
    y: int
    """In the image, so it doesn't matter how far it was scrolled"""
    image_id: int
    """What `show` returned for the image that was on screen when clicked"""


class EncodedImage(NamedTuple):
    width: int
    height: int
    data: bytes


def encode_color(color: str) -> int:
    """Convert anything that PIL takes as a color to the panel's pixel format."""
    r, g, b = ImageColor.getrgb(color)[:3]
    return b >> 3 << 11 | g >> 2 << 5 | r >> 3


def encode_image(image: Image.Image) -> EncodedImage:
    """Convert to the panel's pixel format (565, blue in the top bits) and compress."""
    rgb = np.asarray(image.convert("RGB"), dtype=np.uint16)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    pixels = (b >> 3 << 11) | (g >> 2 << 5) | (r >> 3)
    data = heatshrink2.compress(pixels.astype("<u2").tobytes(), window_sz2=10, lookahead_sz2=9)
    return EncodedImage(image.width, image.height, data)


class Panel:
    """A connected panel, use `Panel.connect` to get one."""

    def __init__(self, client: BleakClient, disconnected: asyncio.Event):
        self._client = client
        self._disconnected = disconnected
        self._ids = itertools.cycle(range(1, 256))  # 0 means "no image"
        self._result: tuple[int, asyncio.Future[int]] | None = None
        self._send_lock = asyncio.Lock()
        self.on_click: Callable[[Click], None] = lambda click: None
        self.width = 0
        self.height = 0
        self.max_image_size = 0
        self._max_write_size = 0

    @classmethod
    async def connect(cls, address: str | None = None, timeout: float = 10) -> "Panel":
        """Connect to the panel with the given address, or to the first one found."""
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
        await client.connect()
        try:
            panel = cls(client, disconnected)
            info = await client.read_gatt_char(INFO_UUID)
            if info[0] != PROTOCOL_VERSION:
                raise PanelError(f"panel speaks protocol version {info[0]}, expected {PROTOCOL_VERSION}")
            _, panel.width, panel.height, panel.max_image_size, panel._max_write_size = INFO.unpack(info)
            await client.start_notify(EVENT_UUID, panel._handle_event)
            return panel
        except BaseException:
            await client.disconnect()
            raise

    async def __aenter__(self) -> "Panel":
        return self

    async def __aexit__(self, *_) -> None:
        await self._client.disconnect()

    async def show(
        self,
        image: Image.Image | EncodedImage,
        *,
        view: int = 0,
        header_height: int = 0,
        background: str = "black",
    ) -> int:
        """Show an image, returns its id once it is fully received by the panel.

        An image that's taller than the screen can be scrolled, except for the top `header_height`
        rows. The panel takes care of it, and only goes back to the top when `view` (0-255) changes.
        `background` is for what the image doesn't cover, like when scrolling past the end.
        """
        if isinstance(image, Image.Image):
            image = await asyncio.to_thread(encode_image, image)
        if len(image.data) > self.max_image_size:
            raise PanelError(f"image is too big, {len(image.data)} > {self.max_image_size} bytes")
        async with self._send_lock:
            for _ in range(SEND_ATTEMPTS):
                image_id = next(self._ids)
                result = await self._send(image_id, image, view, header_height, encode_color(background))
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

    async def _send(self, image_id: int, image: EncodedImage, view: int, header_height: int, background: int) -> int:
        data = image.data
        chunk_size = self._max_write_size - IMAGE_DATA.size

        future = asyncio.get_running_loop().create_future()
        self._result = (image_id, future)
        try:
            begin = IMAGE_BEGIN.pack(
                MSG_IMAGE_BEGIN,
                image_id,
                FORMAT_BGR565_HEATSHRINK_10_9,
                image.width,
                image.height,
                header_height,
                view,
                background,
                len(data),
                zlib.crc32(data),
            )
            await self._write(begin)
            for offset in range(0, len(data), chunk_size):
                if future.done():
                    break  # Already failed, no point in sending the rest
                header = IMAGE_DATA.pack(MSG_IMAGE_DATA, image_id, offset)
                await self._write(header + data[offset : offset + chunk_size])
            return await self._wait_result(future, RESULT_TIMEOUT + len(data) / MIN_BYTES_PER_SECOND)
        finally:
            self._result = None

    async def _write(self, message: bytes, response: bool = False) -> None:
        if self._disconnected.is_set():
            raise PanelError("disconnected")
        await self._client.write_gatt_char(IMAGE_UUID, message, response=response)

    async def _wait_result(self, future: asyncio.Future[int], timeout: float) -> int:
        disconnected = asyncio.ensure_future(self._disconnected.wait())
        try:
            await asyncio.wait({future, disconnected}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            disconnected.cancel()
        if future.done():
            return future.result()
        raise PanelError("disconnected" if self._disconnected.is_set() else "panel didn't answer")

    def _handle_event(self, _, message: bytearray) -> None:
        if message[0] == MSG_IMAGE_RESULT:
            _, image_id, result = IMAGE_RESULT.unpack(message)
            if self._result is not None and self._result[0] == image_id and not self._result[1].done():
                self._result[1].set_result(result)
        elif message[0] == MSG_CLICK:
            _, image_id, x, y = CLICK.unpack(message)
            self.on_click(Click(x, y, image_id))
