"""Calm scenes, mostly inspired by nature, that are animated only by moving the colors in their palette.

A pixel that's part of an animation has a phase, which is where in the palette cycle it starts. When the phase
grows along a line of pixels, whatever is bright in the cycle seems to move along that line. So rain is just
vertical lines with a growing phase, and a cycle that's mostly the color of the background.
"""

from collections.abc import Callable
from datetime import datetime
from functools import cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageColor, ImageDraw

from statuspanel import IndexedImage, PaletteCycle

SIZE = 480
PICTURES = Path(__file__).parent / "scenes"
MAX_COLORS = 76
"""Low enough to leave space for more copies of the colors, see `IdlePage` in desk_demo.py"""

Y, X = np.mgrid[0:SIZE, 0:SIZE]

_BAYER = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]])
DITHER = (np.tile(_BAYER, (SIZE // 4, SIZE // 4)) + 0.5) / 16
"""Thresholds for mixing two colors gradually"""


def rgb(color: str) -> np.ndarray:
    return np.array(ImageColor.getrgb(color)[:3], dtype=float)


def blend(a: np.ndarray, b: np.ndarray, amount: float) -> np.ndarray:
    return a * (1 - amount) + b * amount


def wave(seed: int, length: float, size: int = SIZE) -> np.ndarray:
    """A smooth random line, between -1 and 1. Its features are about as long as `length`."""
    random = np.random.default_rng(seed)
    x = np.arange(size)
    line = sum(
        np.sin(2 * np.pi * (x / (length * scale) + random.random())) * scale for scale in (1, 0.53, 0.29, 0.13)
    )
    return line / 1.95


def pulse(count: int, width: float) -> np.ndarray:
    """Weights for a cycle with a single soft bump, `width` entries wide."""
    distance = np.abs(np.arange(count) - count / 2)
    return np.clip(np.cos(np.minimum(distance / width, 1) * np.pi) / 2 + 0.5, 0, 1)


def noise(seed: int, width: float, height: float) -> np.ndarray:
    """Smooth random blobs of about this size, between -1 and 1."""
    random = np.random.default_rng(seed)
    total = np.zeros((SIZE, SIZE))
    for scale in (1, 0.5, 0.25):
        shape = (int(SIZE / (height * scale)) + 3, int(SIZE / (width * scale)) + 3)
        grid = Image.fromarray(random.uniform(-1, 1, shape).astype(np.float32))
        total += np.asarray(grid.resize((SIZE, SIZE), Image.Resampling.BICUBIC)) * scale
    return np.clip(total / 1.2, -1, 1)


def trails(
    seed: int, count: int, cycle: int, step: int, sway: float, size: tuple[int, int], slant: float = 0,
    top: int = 0, bottom: int = SIZE, left: int = 0, right: int = SIZE,
) -> tuple[np.ndarray, np.ndarray]:
    """Dots along swaying vertical lines, for things that float down or up. Returns their mask and phase.

    They jump from dot to dot, but it's smooth since the dots fade.
    """
    random = np.random.default_rng(seed)
    mask = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    for _ in range(count):
        x, start = random.uniform(left, right), random.integers(0, cycle)
        line = wave(int(random.integers(1000)), 170) * sway
        width, height = size if random.random() < 0.6 else size[::-1]
        for i, y in enumerate(range(top + int(random.integers(0, step)), bottom - height, step)):
            dot = int(x + line[y] + slant * (y - top))
            if 0 <= dot < SIZE - width:
                mask[y : y + height, dot : dot + width] = True
                phase[y : y + height, dot : dot + width] = start + i
    return mask, phase


class Scene:
    def __init__(self) -> None:
        self.colors: list[np.ndarray] = []
        self.pixels = np.zeros((SIZE, SIZE), dtype=np.uint8)
        self.cycles: list[PaletteCycle] = []
        self.animated: set[int] = set()

    def add_colors(self, colors: list[np.ndarray]) -> int:
        start = len(self.colors)
        self.colors += colors
        assert len(self.colors) <= MAX_COLORS, "too many colors"
        return start

    def fill(self, mask: np.ndarray, color: str) -> None:
        self.pixels[mask] = self.add_colors([rgb(color)])

    def sky(self, top: str, bottom: str, bands: int, height: int, seed: int = 1) -> None:
        """A gradient made of a few flat bands, with slightly wavy edges."""
        edge = wave(seed, 420) * 7
        start = self.add_colors([blend(rgb(top), rgb(bottom), i / (bands - 1)) for i in range(bands)])
        self.pixels[:] = start + np.clip((Y + edge) * bands // height, 0, bands - 1).astype(np.uint8)

    def picture(self, name: str) -> None:
        """Start from a picture that already has few colors. The last ones are only used by the parts that move."""
        with Image.open(PICTURES / f"{name}.png") as image:
            pixels = np.array(image)
            palette = np.array(image.getpalette(), dtype=float).reshape(-1, 3)
        self.pixels[:] = pixels + self.add_colors(list(palette[: pixels.max() + 1]))

    def common(self, mask: np.ndarray, count: int) -> np.ndarray:
        """The part of the mask that's over its most common colors, since every one of them needs its own cycle."""
        return mask & np.isin(self.pixels, np.argsort(-np.bincount(self.pixels[mask]))[:count])

    def animate(self, mask: np.ndarray, phase: np.ndarray, weights: np.ndarray, color: str, period: float) -> None:
        """Blend a color over the pixels in the mask, by the weight at their phase plus the time.

        Every color that's already there needs a cycle of its own. Pixels that are already animated are left alone.
        """
        count = len(weights)
        phase = np.floor(phase).astype(int) % count
        before = self.pixels.copy()
        for base in np.unique(before[mask]):
            if base in self.animated:
                continue
            start = self.add_colors([blend(self.colors[base], rgb(color), weight) for weight in weights])
            self.animated.update(range(start, start + count))
            self.cycles.append(PaletteCycle(start, count, period))
            where = mask & (before == base)
            self.pixels[where] = start + phase[where]

    def finish(self) -> IndexedImage:
        palette = np.zeros((256, 3), dtype=np.uint8)
        palette[: len(self.colors)] = np.round(self.colors)
        return IndexedImage(self.pixels, palette, tuple(self.cycles))


def paint(draw_shapes: Callable[[ImageDraw.ImageDraw], None]) -> np.ndarray:
    mask = Image.new("1", (SIZE, SIZE))
    draw_shapes(ImageDraw.Draw(mask))
    return np.asarray(mask)


def hills(seed: int, y: float, height: float, length: float) -> np.ndarray:
    return Y > y + wave(seed, length) * height


def pine(draw: ImageDraw.ImageDraw, x: float, y: float, height: float) -> None:
    """A simple pine tree, standing on x, y."""
    width = height * 0.36
    draw.rectangle((x - height * 0.02, y - height * 0.15, x + height * 0.02, y + 4), 1)
    for i in range(4):
        top = y - height + height * 0.19 * i
        half = width / 2 * (0.42 + 0.19 * i)
        draw.polygon([(x, top), (x - half, top + height * 0.33), (x + half, top + height * 0.33)], 1)


def forest(seed: int, y: float, height: float, length: float, trees: int, tree: float) -> np.ndarray:
    """Hills with pines on top."""
    random = np.random.default_rng(seed + 100)
    ground = y + wave(seed, length) * height

    def draw_trees(draw: ImageDraw.ImageDraw) -> None:
        for x in np.linspace(-10, SIZE + 10, trees) + random.uniform(-7, 7, trees):
            height = tree * random.uniform(0.65, 1.25)
            pine(draw, x, ground[int(np.clip(x, 0, SIZE - 1))] + height * 0.2, height)

    return (Y > ground) | paint(draw_trees)


def mounds(spots: list[tuple[float, float, float, float]], light: tuple[float, float]) -> tuple[np.ndarray, np.ndarray]:
    """Round things in front of each other, as x, y, and radius in both directions. Returns them and their lit side."""
    body, lit = np.zeros((SIZE, SIZE), dtype=bool), np.zeros((SIZE, SIZE), dtype=bool)
    for x, y, width, height in spots:
        dx, dy = (X - x) / width, (Y - y) / height
        edge = 1 + np.cos(np.arctan2(dy, dx) * 3 + x) * 0.05
        this = np.hypot(dx, dy) < edge
        body |= this
        lit = (lit & ~this) | (this & (np.hypot(dx - light[0], dy - light[1]) < edge * 0.8))
    return body, lit


def tongues(spots: list[tuple[float, float, float, float]], base: float, scale: float = 1) -> np.ndarray:
    """Flames that stand on the same line, as x, width, height, and how far the tip leans. Smaller ones fit inside."""
    mask = np.zeros((SIZE, SIZE), dtype=bool)
    for x, width, height, lean in spots:
        up = np.clip((base - Y) / (height * scale), 0, 1)
        middle = x + lean * up**2 + np.sin(up * 5 + x) * width * 0.22 * up
        half = width * scale * np.clip(up * 6 + 0.35, 0, 1) ** 0.5 * (1 - up) ** 0.8 * (1 + 0.35 * np.sin(up * np.pi))
        mask |= (np.abs(X - middle) < half) & (Y <= base) & (up < 1)
    return mask


def rain() -> IndexedImage:
    scene = Scene()
    scene.sky("#26343b", "#46585c", 3, 300)
    scene.fill(forest(3, 262, 22, 380, 46, 34), "#33474a")
    scene.fill(forest(8, 322, 24, 300, 30, 62), "#24373a")
    scene.fill(forest(5, 412, 16, 420, 15, 118), "#17272a")

    random = np.random.default_rng(4)
    lines = np.zeros(SIZE * 2, dtype=bool)
    lines[random.choice(SIZE * 2, 150, replace=False)] = True
    offset = random.uniform(0, 10, SIZE * 2)
    column = X + Y // 9  # Falling at a slight angle
    weights = pulse(10, 2.4) * 0.34
    scene.animate(lines[column], Y / 15 + offset[column], weights, "#b4cad0", 1.9)
    return scene.finish()


def waterfall() -> IndexedImage:
    scene = Scene()
    scene.sky("#7f9f9b", "#cfd3bb", 4, 120, seed=2)
    scene.fill(hills(11, 78, 16, 260), "#a3b8a6")
    scene.fill(forest(12, 104, 8, 300, 44, 40), "#7f9c8d")

    # The cliff is made of stone columns, and curves towards us on both sides
    random = np.random.default_rng(15)
    aside = np.abs(np.arange(SIZE) - 240) / 240
    column = np.searchsorted(np.cumsum(random.uniform(7, 19, 60)), np.arange(SIZE))
    rim = 128 - 62 * aside**1.6 + random.uniform(-5, 5, 61)[column] + wave(16, 150) * 4
    scene.fill(forest(14, 122, 3, 260, 34, 46) & (np.abs(X - 240) > 34), "#54766a")
    cliff = Y > rim
    length = random.uniform(38, 95, 61)[column]
    piece = ((Y - rim + random.uniform(0, 90, 61)[column]) // length).astype(int)
    tone = random.uniform(-1, 1, (61, 20))[column, np.clip(piece, 0, 19)]
    # Lit from above, and it's darker around the water
    light = tone * 0.17 + aside * 0.42 + 0.62 - np.clip((Y - rim) / 330, 0, 1) * 0.55
    side = np.flatnonzero(np.diff(column, prepend=0))
    shadow = np.isin(np.arange(SIZE), np.concatenate([side - 1, side - 2, side - 3]))
    light = light - shadow * 0.2
    for limit, color in ((-9, "#20383a"), (0.3, "#2b4745"), (0.5, "#3a5a53"), (0.7, "#4d6f62")):
        scene.fill(cliff & (light > limit), color)
    # Moss on the top and on some of the ledges
    ledge = (Y - rim + random.uniform(0, 90, 61)[column]) % (length * 1.7)
    moss = (Y - rim < 9 + wave(18, 23) * 6) | ((ledge < 5 + wave(19, 9) * 3) & (tone > 0.1))
    scene.fill(cliff & moss, "#6d8f62")
    scene.fill(cliff & (Y - rim < 3 + wave(18, 23) * 3), "#93ad75")

    # A big fall, and thin ones next to it
    random = np.random.default_rng(9)
    strand = wave(25, 41) * 3 + wave(26, 13) * 2.5 + np.repeat(random.uniform(-1, 1, SIZE // 2), 2)
    water = np.zeros((SIZE, SIZE), dtype=bool)
    shade = np.zeros((SIZE, SIZE))
    bottom = 356
    for x, top_width, bottom_width in ((240, 29, 43), (150, 4, 7), (166, 2, 3), (338, 5, 9)):
        top = rim[x] + 1
        progress = np.clip((Y - top) / (bottom - top), 0, 1)
        half = top_width + (bottom_width - top_width) * progress + wave(x, 60)[Y] * top_width * 0.07
        across = np.abs(X - x - wave(x + 1, 300)[Y] * 2) / half
        fall = (across < 1) & (Y > top + across**2 * 5) & (Y < bottom)
        water |= fall
        shade[fall] = (across**2 * 0.75 + wave(27, 17)[X] * 0.28 + wave(28, 7)[X] * 0.2)[fall]
    for start, color in ((-9, "#bcd3cb"), (0.22, "#9dbcb5"), (0.55, "#7a9f9a")):
        scene.fill(water & (shade > start), color)
    speed = np.sqrt(np.maximum(Y - 90, 0)) * 1.9  # Falling faster and faster
    weights = 0.5 * pulse(12, 4) + 0.35 * np.roll(pulse(12, 2), 5)
    scene.animate(water, speed + strand[X], weights * 0.85, "#f1f6ee", 5)

    pool = Y > 358 + wave(33, 240) * 2
    scene.fill(pool, "#4f7f7a")
    scene.fill(pool & (Y > 408 + wave(34, 200) * 5), "#3c6865")
    ripples = np.hypot((X - 240) / 3, (Y - 358) * 1.5) + noise(35, 60, 12) * 4
    scene.animate(pool, ripples / 7, pulse(8, 2.4) * 0.3, "#d5e8dc", 9)

    # Spray where the water lands
    random = np.random.default_rng(36)
    for color, spread, size, y in (("#8fb0a8", 74, 17, 352), ("#b9d0c6", 56, 13, 357), ("#dfeae0", 40, 8, 361)):
        spots = [(240 + offset * spread, y + offset**2 * 7, size * random.uniform(0.8, 1.5), size * random.uniform(0.6, 1.1))
                 for offset in np.linspace(-1, 1, 13)]
        scene.fill(mounds(spots, (0, 0))[0], color)

    stones = [(52, 392, 44, 24), (112, 408, 27, 14), (12, 420, 48, 34), (438, 388, 46, 26), (378, 404, 25, 13), (474, 420, 44, 36), (330, 418, 13, 6), (158, 424, 12, 6)]
    body, lit = mounds(stones, (-0.1, -0.35))
    scene.fill(body, "#223b3b")
    scene.fill(lit, "#456a5b")

    def trees(draw: ImageDraw.ImageDraw) -> None:
        for x, y, height in ((4, 530, 380), (46, 530, 230), (478, 530, 400), (438, 530, 215)):
            pine(draw, x, y, height)

    scene.fill(paint(trees), "#14282a")
    return scene.finish()


def aurora() -> IndexedImage:
    scene = Scene()
    scene.sky("#131a2b", "#22344a", 4, 380)
    random = np.random.default_rng(6)

    def stars(draw: ImageDraw.ImageDraw) -> None:
        for x, y in zip(random.integers(0, SIZE, 70), random.integers(0, 270, 70)):
            draw.point((x, y), 1)

    scene.fill(paint(stars), "#8d99ad")

    # Every column is a ray that starts at the lower edge of the curtain and fades upwards
    levels = 5
    weights = 0.35 + 0.65 * pulse(12, 5)
    starts = []
    for i in range(levels):
        color = blend(rgb("#5a6fa0"), rgb("#6fc7a0"), i / (levels - 1))
        starts.append(scene.add_colors([
            blend(rgb("#1c2b40"), color, weight * (i + 0.6) / levels * 0.72) for weight in weights
        ]))
        scene.cycles.append(PaletteCycle(starts[-1], len(weights), 48))
    for seed, y, height in ((41, 215, 120), (44, 130, 85)):
        bottom = y + wave(seed, 430) * 38
        rays = height * (0.75 + 0.3 * wave(seed + 1, 37) + 0.12 * wave(seed + 2, 11))
        fade = (bottom - Y) / rays
        level = np.floor(np.clip(1 - fade, 0, 0.999) * levels).astype(int)
        phase = np.floor(X / 21 + wave(seed + 3, 130) * 2.5 + seed).astype(int) % len(weights)
        curtain = (fade >= 0) & (fade < 1)
        scene.pixels[curtain] = (np.array(starts)[level] + phase)[curtain]

    scene.fill(hills(51, 318, 26, 420), "#1d2c3e")
    scene.fill(forest(54, 392, 18, 380, 20, 84), "#0e1723")
    return scene.finish()


def ocean() -> IndexedImage:
    scene = Scene()
    scene.sky("#4b3b4e", "#b57c61", 5, 236, seed=5)
    scene.fill(np.hypot(X - 316, Y - 214) < 44, "#d9a67a")
    horizon = 236
    sea = Y >= horizon
    depth = np.clip((Y - horizon) / (SIZE - horizon), 0, 1)
    start = scene.add_colors([blend(rgb("#75616a"), rgb("#26303f"), i / 3) for i in range(4)])
    scene.pixels[sea] = (start + np.minimum(depth**0.7 * 4, 3).astype(int))[sea]

    # Waves are short lines, which get longer and further apart when closer
    random = np.random.default_rng(12)
    glitter = np.zeros((SIZE, SIZE), dtype=bool)
    waves = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    y = horizon + 2.0
    while y < SIZE:
        near = (y - horizon) / (SIZE - horizon)
        thickness = 1 + int(near * 3)
        for _ in range(int(26 - near * 12)):
            length = int(random.uniform(8, 20) + near * 50)
            x = int(random.uniform(-20, SIZE))
            row = slice(int(y), int(y) + thickness)
            waves[row, max(x, 0) : max(x + length, 0)] = True
            phase[row, max(x, 0) : max(x + length, 0)] = random.uniform(0, 8)
        for _ in range(4):
            length = int(random.uniform(8, 24) + near * 26)
            x = int(316 + random.normal(0, 16 + near * 34) - length / 2)
            row = slice(int(y), int(y) + thickness)
            glitter[row, max(x, 0) : max(x + length, 0)] = True
            phase[row, max(x, 0) : max(x + length, 0)] = random.uniform(0, 8)
        y += 3 + near * 9
    scene.animate(glitter, phase, pulse(8, 3.5) * 0.6, "#e9b585", 7)
    scene.animate(waves & ~glitter, phase, pulse(8, 3.5) * 0.2, "#d3a58f", 11)
    return scene.finish()


def fireflies() -> IndexedImage:
    scene = Scene()
    scene.sky("#1b2433", "#3a4a4e", 4, 330, seed=7)
    scene.fill(np.hypot(X - 372, Y - 84) < 27, "#c9c3a6")
    scene.fill(forest(61, 268, 16, 360, 40, 60), "#26363a")
    scene.fill(forest(65, 330, 14, 300, 17, 130), "#1b2a2c")
    scene.fill(hills(63, 366, 10, 380), "#15221f")

    random = np.random.default_rng(23)
    flies = [(random.uniform(10, 470), random.uniform(225, 425), random.uniform(0, 12)) for _ in range(34)]
    phase = np.zeros((SIZE, SIZE))
    distance = np.full((SIZE, SIZE), 1000.0)
    for x, y, start in flies:
        this = np.hypot(X - x, Y - y)
        phase[this < distance] = start
        distance = np.minimum(distance, this)
    # Only where it's dark, there are not enough colors for the sky as well
    dark = scene.pixels >= 5
    scene.animate(dark & (distance < 2.2), phase, pulse(9, 3) * 0.95, "#f0d98a", 13)
    halo = dark & (distance >= 2.2) & (distance < 6)
    scene.animate(halo, phase, pulse(9, 3) * 0.25, "#d8c070", 13)

    def grass(draw: ImageDraw.ImageDraw) -> None:
        for x in random.uniform(-5, SIZE + 5, 260):
            height = random.uniform(22, 62)
            lean = random.uniform(-14, 14)
            draw.polygon([(x - 2, SIZE), (x + 2, SIZE), (x + lean, SIZE - height)], 1)

    scene.fill(paint(grass), "#0d1614")
    return scene.finish()


def snow() -> IndexedImage:
    scene = Scene()
    scene.sky("#3d4757", "#5b6673", 2, 250, seed=9)
    scene.fill(forest(71, 262, 20, 400, 44, 44), "#566372")
    scene.fill(forest(75, 330, 18, 320, 22, 92), "#3b4858")
    scene.fill(hills(77, 388, 14, 460), "#6b7787")

    flakes, phase = trails(31, 64, cycle=12, step=8, sway=13, size=(3, 2))
    scene.animate(flakes, phase, pulse(12, 1.7) * 0.6, "#dfe5ea", 9)
    return scene.finish()


def stars() -> IndexedImage:
    scene = Scene()
    scene.sky("#11162a", "#2b3450", 3, 400, seed=3)
    along = (X - 60) * 0.55 + (Y - 330) * 0.84
    band = np.exp(-((along / 95) ** 2)) + noise(81, 90, 70) * 0.35
    scene.fill((band > 0.6) & (Y < 380), "#26304c")
    scene.fill((band > 0.9) & (Y < 380), "#343c5c")

    random = np.random.default_rng(82)
    mask = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    static = random.random((SIZE, SIZE)) < 0.0012 + np.clip(band, 0, 1) * 0.005
    for _ in range(150):
        x, y, size = random.integers(0, SIZE - 2), random.integers(0, 390), random.integers(1, 3)
        mask[y : y + size, x : x + size] = True
        phase[y : y + size, x : x + size] = random.uniform(0, 8)
    meteor = (np.abs(Y - 60 - (X - 110) * 0.42) < 1) & (X > 110) & (X < 225)
    base = scene.pixels[60, 110]
    scene.animate(meteor & (scene.pixels == base), (X - 110) / 13, pulse(24, 1.6) * 0.75, "#dfe4f2", 17)
    scene.animate(mask, phase, 0.25 + pulse(8, 4) * 0.65, "#e6e3d8", 8)
    scene.fill(static & (scene.pixels < 5), "#77809c")
    scene.fill(hills(83, 372, 34, 330), "#1b2237")
    scene.fill(forest(85, 424, 10, 300, 30, 48), "#0c101d")
    return scene.finish()


def lake() -> IndexedImage:
    scene = Scene()
    shore = 262
    scene.sky("#3a4868", "#c99a88", 5, shore, seed=4)
    scene.fill(np.hypot(X - 128, Y - 88) < 19, "#e6d3bd")
    peaks = 150 + np.abs((np.arange(SIZE) - 285) % 330 - 165) * -0.62 + 60 + wave(91, 60) * 9 + wave(92, 21) * 4
    scene.fill(Y > peaks, "#5d6079")
    snow_line = peaks + 26 + wave(93, 24) * 13
    scene.fill((Y > peaks) & (Y < snow_line) & (Y < 176 + wave(98, 31)[X] * 13), "#b9adb4")
    scene.fill(hills(94, 214, 16, 240), "#454d65")
    scene.fill(forest(95, 250, 6, 300, 62, 28), "#28324a")

    # The reflection is the same picture upside down, darker and stretched sideways by small waves
    above = scene.pixels.copy()
    depth = np.maximum(Y - shore, 0)
    wobble = np.round(np.sin(Y * 1.1 + wave(96, 40)[Y] * 3) * (1 + depth * 0.03)).astype(int)
    mirrored = above[np.clip(shore - 1 - (depth * 1.12).astype(int), 0, SIZE - 1), np.clip(X + wobble, 0, SIZE - 1)]
    start = scene.add_colors([blend(color, rgb("#26304a"), 0.42) for color in scene.colors])
    water = Y >= shore
    scene.pixels[water] = (mirrored + start)[water]

    random = np.random.default_rng(97)
    glints = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    for _ in range(210):
        y = int(shore + 3 + random.random() ** 1.3 * 212)
        length = int(10 + (y - shore) * 0.35 * random.uniform(0.4, 1.3))
        x = int(random.uniform(-20, SIZE))
        area = (slice(y, y + 1 + (y - shore) // 90), slice(max(x, 0), x + length))
        glints[area] = True
        phase[area] = random.uniform(0, 7)
    common = np.argsort(-np.bincount(scene.pixels[water], minlength=64))[:6]
    scene.animate(glints & np.isin(scene.pixels, common), phase, pulse(7, 3) * 0.24, "#ecd0bd", 10)
    return scene.finish()


def river() -> IndexedImage:
    scene = Scene()
    horizon = 190
    scene.sky("#5b7480", "#c2b79c", 4, horizon, seed=6)
    scene.fill(hills(101, 150, 26, 330), "#7d8f8c")
    scene.fill(hills(103, 176, 16, 250), "#647b73")
    scene.fill(forest(104, 200, 5, 260, 60, 24), "#4a6259")
    near = np.clip((Y - horizon - 14) / (SIZE - horizon - 14), 0, 1)
    ground = near > 0
    for limit, color in ((0, "#5c7558"), (0.16, "#4f694e"), (0.42, "#425b45"), (0.74, "#364d3c")):
        scene.fill(near + wave(105, 160)[X] * 0.04 * near**0.5 > max(limit, 0.001), color)

    # Bends get bigger and longer when closer
    middle = 262 + np.sin(np.log(near + 0.07) * 4.1) * (14 + near * 135)
    half = 3 + near * 92
    across = (X - middle) / half
    scene.fill(ground & (np.abs(across) < 1.12), "#2e4338")
    water = ground & (np.abs(across) < 1)
    scene.fill(water, "#7f9a9c")
    scene.fill(water & (np.abs(across + 0.12) < 0.72), "#91aaa8")
    flow = np.log(near + 0.05) * 19 + noise(106, 50, 9) * 2.2 + np.abs(across) * 2.5
    scene.animate(water, flow, pulse(14, 3) * 0.42, "#e4e6d6", 11)

    def trees(draw: ImageDraw.ImageDraw) -> None:
        for x, y, height in ((40, 292, 88), (78, 310, 70), (8, 330, 120), (424, 300, 84), (462, 330, 128), (396, 286, 60)):
            pine(draw, x, y, height)

    scene.fill(paint(trees), "#2a3f36")
    return scene.finish()


def meadow() -> IndexedImage:
    scene = Scene()
    scene.sky("#62748a", "#d6b394", 5, 235, seed=8)
    scene.fill(np.hypot(X - 118, Y - 178) < 30, "#ecd0a2")
    scene.fill(hills(111, 218, 18, 380), "#7c8578")
    grass = [(hills(113, 252, 16, 420), "#6c7f5c"), (hills(115, 306, 18, 360), "#586e4d"), (hills(117, 372, 16, 460), "#465c42")]
    for mask, color in grass:
        scene.fill(mask, color)

    # Wind that goes over the grass, broken up by the blades
    random = np.random.default_rng(118)
    blades = random.uniform(-1.1, 1.1, (SIZE // 6 + 1, SIZE // 2 + 1)).repeat(6, 0).repeat(2, 1)[:SIZE, :SIZE]
    scene.animate(grass[0][0], X / 26 + Y / 34 + noise(119, 150, 70) * 4 + blades, pulse(16, 6) * 0.23, "#d9cf94", 13)

    # Flowers, bigger when closer
    for color, seed in (("#d9a7a0", 1), ("#e0cf98", 2), ("#b7a6c9", 3)):
        random = np.random.default_rng(120 + seed)

        def flowers(draw: ImageDraw.ImageDraw) -> None:
            for _ in range(75):
                y = 275 + random.random() ** 0.8 * 200
                x, size = random.uniform(0, SIZE), 0.6 + (y - 275) / 200 * 2.6
                draw.ellipse((x - size, y - size, x + size, y + size), 1)

        scene.fill(paint(flowers), color)
    return scene.finish()


def birches(draw_trunks: ImageDraw.ImageDraw, draw_marks: ImageDraw.ImageDraw, trunks: list[tuple[int, int]]) -> None:
    random = np.random.default_rng(131)
    for x, width in trunks:
        lean = random.uniform(-14, 14)
        draw_trunks.polygon([(x - width / 2 + lean, -5), (x + width / 2 + lean, -5), (x + width * 0.62, SIZE), (x - width * 0.62, SIZE)], 1)
        for y in np.arange(random.uniform(0, 20), SIZE, 23):
            y += random.uniform(-8, 8)
            middle = x + lean * (1 - y / SIZE)
            length = width * random.uniform(0.25, 0.7)
            left = middle - width / 2 if random.random() < 0.5 else middle + width / 2 - length
            draw_marks.polygon([(left, y), (left + length, y + 1), (left + length * 0.6, y + random.uniform(3, 6))], 1)


def autumn() -> IndexedImage:
    scene = Scene()
    scene.sky("#a87e58", "#8b6247", 2, 400, seed=10)
    far = np.zeros((SIZE, SIZE), dtype=bool)
    for x, width in ((26, 7), (96, 9), (150, 6), (214, 8), (262, 6), (330, 9), (372, 6), (452, 8)):
        far |= np.abs(X - x - wave(x, 300)[Y] * 4) < width / 2
    scene.fill(far, "#7a5a47")
    canopy = Y < 88 + wave(132, 110)[X] * 24 + wave(133, 29)[X] * 11
    scene.fill(canopy, "#94593a")
    scene.fill(canopy & (noise(134, 38, 24) > 0.12), "#a86a3d")
    scene.fill(hills(135, 384, 9, 330), "#5f4234")
    scene.fill(hills(136, 424, 9, 260), "#4a342c")
    leaves, phase = trails(137, 24, cycle=12, step=8, sway=26, size=(5, 3), top=70)
    scene.animate(leaves & np.isin(scene.pixels, [0, 1, 5, 6]), phase, pulse(12, 1.8) * 0.85, "#d99a4e", 14)

    trunks, marks = (Image.new("1", (SIZE, SIZE)) for _ in range(2))
    birches(ImageDraw.Draw(trunks), ImageDraw.Draw(marks), [(58, 27), (300, 22), (424, 33)])
    trunk = np.asarray(trunks)
    scene.fill(trunk, "#b5a390")
    scene.fill(trunk & np.roll(~trunk, -7, axis=1), "#94816f")
    scene.fill(np.asarray(marks) & trunk, "#4b3a33")
    return scene.finish()


def blossom() -> IndexedImage:
    scene = Scene()
    scene.sky("#6d6585", "#c99c9e", 4, 330, seed=11)
    cone = 172 + np.abs(np.arange(SIZE) - 345) ** 0.86 * 1.35 + wave(141, 40) * 2
    scene.fill(Y > cone, "#7b7390")
    scene.fill((Y > cone) & (Y < 214 + wave(142, 27) * 10), "#c8b9c4")
    scene.fill(hills(143, 338, 14, 300), "#5b5672")
    scene.fill(hills(144, 396, 12, 380), "#423f58")
    petals, phase = trails(145, 20, cycle=10, step=9, sway=24, size=(4, 3), slant=-0.25, top=60, right=SIZE + 110)
    common = np.isin(scene.pixels, [1, 2, 3, 4, 6, 7])
    scene.animate(petals & common, phase, pulse(10, 1.7) * 0.8, "#efc6cd", 13)

    # Grow a branch from the corner, with flowers on the thin parts
    random = np.random.default_rng(152)
    flowers: list[tuple[float, float, float]] = []

    def grow(draw: ImageDraw.ImageDraw, x: float, y: float, angle: float, width: float) -> None:
        while width > 1:
            end_x, end_y = x + np.cos(angle) * 15, y + np.sin(angle) * 15
            draw.line((x, y, end_x, end_y), 1, round(width))
            draw.ellipse((end_x - width / 2, end_y - width / 2, end_x + width / 2, end_y + width / 2), 1)
            x, y = end_x, end_y
            angle += random.uniform(-0.24, 0.24)
            width *= 0.93
            if width < 6:
                flowers.extend((x + random.normal(0, 9), y + random.normal(0, 8), random.uniform(3, 7)) for _ in range(4))
            if random.random() < 0.24:
                grow(draw, x, y, angle + random.choice((-1, 1)) * random.uniform(0.4, 0.8), width * 0.66)

    scene.fill(paint(lambda draw: grow(draw, 490, 26, 2.9, 15)), "#3d3040")
    for i, color in enumerate(("#c98f9f", "#dba9b3", "#efcdd0")):
        scene.fill(paint(lambda draw: [
            draw.ellipse((x - r - i, y - r - i, x + r - i * 2, y + r - i * 2), 1) for x, y, r in flowers[i::2 if i else 1]
        ]), color)
    return scene.finish()


def pond() -> IndexedImage:
    """Rain on a pond, from above."""
    scene = Scene()
    scene.fill(Y >= 0, "#28474a")
    random = np.random.default_rng(162)
    phase = np.zeros((SIZE, SIZE))
    strength = np.zeros((SIZE, SIZE), dtype=int)
    count, reach = 14, 52
    centers: list[tuple[float, float]] = []
    for x, y in random.uniform(0, SIZE, (2000, 2)):
        if all(np.hypot(x - a, y - b) > reach * 2 for a, b in centers):  # Rings never touch
            centers.append((x, y))
    for x, y in centers:
        distance = np.hypot(X - x, Y - y)
        inside = distance < reach
        phase[inside] = (random.uniform(0, count) + distance / reach * count)[inside]
        strength[inside] = 3 - (distance[inside] / reach * 3).astype(int)
    # Rings get weaker on their way out
    for level in (1, 2, 3):
        base = scene.add_colors([rgb("#28474a")])
        ring = strength == level
        scene.pixels[ring] = base
        scene.animate(ring, phase, pulse(count, 1.5) * (0.1 + 0.13 * level), "#b9d3cb", 8)

    pads = [(70, 88, 50), (150, 46, 34), (30, 168, 30), (404, 330, 58), (330, 396, 36), (446, 240, 32), (438, 420, 34), (352, 70, 27), (196, 300, 24), (90, 398, 40)]
    for shade, color in ((0, "#1f393b"), (1, "#4c6f4e"), (2, "#5b7f57")):
        mask = np.zeros((SIZE, SIZE), dtype=bool)
        for i, (x, y, radius) in enumerate(pads):
            dx, dy = X - x - (4 if shade == 0 else 0), Y - y - (5 if shade == 0 else 0)
            angle = (np.arctan2(dy, dx) - i * 2.1) % (2 * np.pi)
            distance = np.hypot(dx, dy) / radius
            pad = (distance < 1) & (angle > 0.42)
            if shade == 2:
                pad &= (distance < 0.88) & ((angle - 0.42) % 0.73 > 0.07 / np.maximum(distance, 0.12))
            mask |= pad
        scene.fill(mask, color)

    for layer, color in ((0, "#c58f9c"), (1, "#e2b9bf"), (2, "#e8d49a")):
        mask = np.zeros((SIZE, SIZE), dtype=bool)
        for x, y, size in ((82, 80, 23), (410, 340, 26), (340, 392, 16)):
            angle, distance = np.arctan2(Y - y, X - x) + layer * 0.39, np.hypot(X - x, Y - y)
            petals = (0.62 + 0.38 * np.abs(np.cos(angle * 4))) * size * (1, 0.68, 0.2)[layer]
            mask |= distance < petals
        scene.fill(mask, color)
    return scene.finish()


def underwater() -> IndexedImage:
    scene = Scene()
    # The light comes from a point above the water, and gets weaker around it
    distance = np.hypot((X - 300) * 0.8, Y + 70) + noise(171, 170, 60) * 9
    depth = np.clip((distance - 70) / 78, 0, 5.99).astype(int)
    bands = scene.add_colors([blend(rgb("#86c3bd"), rgb("#1b4a68"), (i / 5) ** 0.75) for i in range(6)])
    scene.pixels[:] = bands + depth
    angle = np.arctan2(X - 300, Y + 70)
    rays = angle * 13 + np.sin(angle * 23) * 0.9 + np.sin(angle * 41 + 1) * 0.5
    for band, strength in enumerate((0.42, 0.32, 0.18)):
        scene.animate(scene.pixels == band, rays, pulse(8, 2.7) * strength, "#d3f0dc", 26)

    scene.fill(hills(176, 338, 26, 210) | hills(177, 372, 40, 120), "#1d4a63")
    scene.fill(hills(178, 392, 26, 170), "#163a52")

    # A school of fish that shimmers when it turns
    random = np.random.default_rng(172)

    def fish(draw: ImageDraw.ImageDraw) -> None:
        spots: list[tuple[float, float]] = []
        while len(spots) < 30:
            x, y = random.normal(0, 46), random.normal(0, 21)
            if all(abs(x - a) > 15 or abs(y - b) > 8 for a, b in spots):
                spots.append((x, y))
        for x, y in spots:
            x, y, size = 142 + x, 196 + y - x * 0.25, random.uniform(5, 7.5)
            draw.ellipse((x - size, y - size * 0.4, x + size, y + size * 0.4), 1)
            draw.polygon([(x - size * 0.7, y), (x - size * 1.6, y - size * 0.5), (x - size * 1.6, y + size * 0.5)], 1)

    school = paint(fish)
    scene.fill(school, "#235a72")
    scene.animate(school, X / 24 + Y / 30, pulse(8, 2.3) * 0.75, "#d9efe0", -8)

    # A turtle on its way up, in coordinates where it swims to the right
    turn = -0.55
    along = (X - 338) * np.cos(turn) + (Y - 196) * np.sin(turn)
    across = -(X - 338) * np.sin(turn) + (Y - 196) * np.cos(turn)

    def oval(x: float, y: float, length: float, width: float, angle: float = 0) -> np.ndarray:
        dx, dy = along - x, across - y
        return np.hypot((dx * np.cos(angle) + dy * np.sin(angle)) / length, (dy * np.cos(angle) - dx * np.sin(angle)) / width) < 1

    limbs = oval(41, 0, 11, 7.5) | oval(10, -34, 27, 7.5, 1.05) | oval(10, 34, 27, 7.5, -1.05)
    limbs |= oval(-34, -17, 13, 5, 0.75) | oval(-34, 17, 13, 5, -0.75)
    shell = oval(0, 0, 34, 25)
    scene.fill(limbs, "#2f6468")
    scene.fill(shell, "#1f4a55")
    plates = np.abs(across) < 9
    seams = (np.abs(np.abs(across) - 9) < 1) | (plates & ((along + 60) % 16 < 1.8)) | (~plates & ((along + 52) % 16 < 1.8))
    scene.fill(oval(0, 0, 30, 21) & ~seams, "#3f7a74")

    bubbles = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    random = np.random.default_rng(173)
    for x, count in ((216, 4), (262, 2)):
        for _ in range(count):
            start, line, size = random.uniform(0, 7), wave(int(random.integers(1000)), 150) * 9, random.uniform(2, 4.6)
            for i, y in enumerate(range(296 + int(random.integers(0, 12)), 444, 12)):
                bubble = np.hypot(X - x - line[y], Y - y) < size
                bubbles |= bubble
                phase[bubble] = start + i
            x += random.uniform(8, 14)
    common = np.argsort(-np.bincount(scene.pixels[bubbles], minlength=64))[:3]
    scene.animate(bubbles & np.isin(scene.pixels, common), phase, pulse(7, 1.7) * 0.6, "#c9e8e0", -7)

    def kelp(seed: int, spots: list[tuple[int, int]]) -> np.ndarray:
        def draw_kelp(draw: ImageDraw.ImageDraw) -> None:
            for i, (x, top) in enumerate(spots):
                line = x + wave(seed + i, 210) * 16
                draw.line([(line[y], y) for y in range(top, SIZE, 4)], 1, 3)
                for j, y in enumerate(range(top + 2, SIZE - 10, 13)):
                    side = 1 if j % 2 else -1
                    length = min(34, 12 + (y - top) * 0.2)
                    leaf = ((0, 3), (0.2, -5), (0.5, -11), (0.8, -15), (1.05, -23), (0.98, -11), (0.75, -3), (0.4, 2))
                    draw.polygon([(line[y] + side * length * out, y + up) for out, up in leaf], 1)
        return paint(draw_kelp)

    scene.fill(kelp(180, [(66, 236), (440, 214)]), "#1f5a62")
    scene.fill(kelp(190, [(18, 120), (468, 92)]), "#123548")

    # The reef
    random = np.random.default_rng(185)

    def branch(draw: ImageDraw.ImageDraw, x: float, y: float, angle: float, length: float, width: float) -> None:
        end_x, end_y = x + np.cos(angle) * length, y - np.sin(angle) * length
        draw.line((x, y, end_x, end_y), 1, round(width))
        draw.ellipse((end_x - width / 2, end_y - width / 2, end_x + width / 2, end_y + width / 2), 1)
        if width > 3.4:
            for turn in (-0.42, 0.38):
                branch(draw, end_x, end_y, angle + turn + random.uniform(-0.15, 0.15), length * random.uniform(0.72, 0.92), width * 0.78)

    def corals(*spots: tuple[float, float, float]) -> np.ndarray:
        return paint(lambda draw: [branch(draw, x, y, np.pi / 2, size, size * 0.42) for x, y, size in spots])

    scene.fill(corals((118, 420, 20), (352, 414, 19)), "#6d5c86")
    scene.fill(corals((56, 428, 25), (292, 436, 15)), "#b0626b")
    scene.fill(corals((412, 432, 26), (176, 438, 14)), "#c98a68")
    body, lit = mounds([(90, 440, 30, 24), (16, 430, 34, 32), (372, 440, 26, 20), (464, 428, 36, 32), (226, 448, 24, 13)], (-0.05, -0.3))
    scene.fill(body, "#2f5262")
    scene.fill(lit, "#4c7776")
    scene.fill(hills(178, 446, 7, 200), "#10293a")
    return scene.finish()


def mist() -> IndexedImage:
    scene = Scene()
    scene.sky("#8b93a8", "#c9b8b4", 3, 190, seed=14)
    scene.fill(np.hypot(X - 340, Y - 92) < 27, "#e2d0c0")
    colors = ("#9a9eb0", "#80889d", "#667088", "#4d5871", "#364158")
    for i, color in enumerate(colors):
        y = 150 + i * 58
        ridge = y + wave(191 + i, 260 - i * 14) * (30 - i * 2) + wave(201 + i, 37) * 5
        scene.fill((Y > ridge) if i < 3 else (Y > ridge) | forest(211 + i, y + 8, 14, 260, 34 - i * 4, 20 + i * 9), color)

    # Fog that lies in the valleys
    drift = X / 30 + noise(221, 170, 34) * 5
    fog = noise(222, 240, 30) + np.cos((Y - 205) / 58 * 2 * np.pi) * 0.5 > 0.12
    scene.animate(fog & (Y > 170), drift, 0.06 + pulse(11, 5) * 0.2, "#d5cdd0", 42)
    return scene.finish()


def campfire() -> IndexedImage:
    scene = Scene()
    scene.sky("#121930", "#36435e", 3, 240, seed=15)
    random = np.random.default_rng(231)

    def stars(draw: ImageDraw.ImageDraw) -> None:
        for x, y, size in zip(random.uniform(0, SIZE, 170), random.uniform(0, 210, 170), random.random(170) ** 5 * 1.6):
            draw.ellipse((x - size, y - size, x + size, y + size), 1)

    scene.fill(paint(stars), "#a3a9b8")
    peaks = 208 + np.abs((np.arange(SIZE) - 330) % 300 - 150) * -0.42 + 34 + wave(238, 60) * 7
    scene.fill(Y > peaks, "#202a42")

    # The trees are warmer around the fire
    middle, base = 250, 348
    trees = forest(232, 292, 6, 330, 32, 84)
    glow = np.hypot((X - middle) * 0.62, Y - 326) + noise(239, 40, 40) * 8
    for radius, color in ((999, "#172036"), (106, "#252537"), (72, "#382b37")):
        scene.fill(trees & (glow < radius), color)

    ground = np.hypot((X - middle) / 2.6, Y - base - 4) + noise(234, 60, 10) * 4
    on_ground = Y > 318 + wave(233, 380) * 4
    for radius, color in ((999, "#161c28"), (88, "#2b2529"), (60, "#4a302b"), (37, "#77462f")):
        scene.fill(on_ground & (ground < radius), color)
    flicker = np.array([0.1, 0.7, 0.3, 0.9, 0.5])
    scene.animate(on_ground & (ground < 60), np.zeros((SIZE, SIZE)), flicker * 0.22, "#d98a4a", 4)

    embers, phase = trails(235, 11, cycle=7, step=9, sway=30, size=(3, 2), top=110, bottom=300, left=218, right=282)
    common = np.argsort(-np.bincount(scene.pixels[embers], minlength=64))[:3]
    scene.animate(embers & np.isin(scene.pixels, common), phase, pulse(7, 1.6) * 0.95, "#f0a55c", -7)

    # A tent, with light from the fire on its front
    def polygon(*points: tuple[float, float]) -> np.ndarray:
        return paint(lambda draw: draw.polygon(points, 1))

    scene.fill(polygon((104, 252), (30, 268), (4, 334), (72, 342)), "#4a3a48")
    scene.fill(polygon((104, 252), (72, 342), (158, 336)), "#a5623f")
    scene.fill(polygon((105, 268), (92, 341), (134, 338)), "#33242c")

    # Three flames inside each other
    flames = [(middle, 21, 104, -8), (middle - 19, 13, 66, -12), (middle + 19, 14, 76, 10), (middle - 33, 7, 34, -6), (middle + 33, 7, 38, 7)]
    for scale, color, bright in ((1, "#b84f2c", "#d8743a"), (0.7, "#dc8339", "#eda853"), (0.42, "#eebb62", "#f8dc98")):
        flame = tongues(flames, base, scale)
        scene.fill(flame, color)
        scene.animate(flame, Y / 9 + np.abs(X - middle) / 9 + noise(237, 22, 30) * 2, pulse(7, 2.8), bright, -3)

    def logs(draw: ImageDraw.ImageDraw) -> None:
        draw.line((middle - 46, 362, middle + 40, 342), 1, 12)
        draw.line((middle - 40, 342, middle + 46, 362), 1, 12)

    scene.fill(paint(logs), "#3a2422")
    ends = np.minimum(np.hypot(X - middle + 46, Y - 362), np.hypot(X - middle - 46, Y - 362))
    scene.fill(ends < 7, "#a86a43")

    stones = [(middle + np.cos(angle) * 66, 358 + np.sin(angle) * 17, 12, 9) for angle in np.linspace(-0.35, np.pi + 0.35, 10)]
    body, lit = mounds(sorted(stones, key=lambda stone: stone[1]), (0, -0.4))
    scene.fill(body, "#2a2328")
    scene.fill(lit, "#6b4a40")

    # Trees that are closer than the fire
    def pines(draw: ImageDraw.ImageDraw) -> None:
        for x, y, height in ((-24, 540, 440), (482, 540, 480), (436, 540, 300), (24, 540, 160)):
            pine(draw, x, y, height)

    scene.fill(paint(pines), "#0d1422")
    return scene.finish()


def dunes() -> IndexedImage:
    scene = Scene()
    scene.sky("#40415f", "#d09a7c", 5, 240, seed=16)
    scene.fill(np.hypot(X - 352, Y - 70) < 17, "#e4d2bb")
    lit = np.zeros((SIZE, SIZE), dtype=bool)
    layers = (
        (241, 226, 16, 330, "#b98a70", "#96705f"), (243, 268, 24, 380, "#aa7a60", "#7f5a4f"),
        (245, 326, 30, 460, "#966751", "#684842"), (247, 400, 32, 560, "#7b5145", "#4e3738"),
    )
    for seed, y, height, length, light, shadow in layers:
        random = np.random.default_rng(seed)
        # Sharp crests, with a long side that's lit and a steep one that isn't
        position = (np.arange(SIZE) / length + random.random()) % 1
        crest = np.where(position < 0.68, position / 0.68, (1 - position) / 0.32) ** 1.3
        ridge = y + height * 0.6 - crest * height * 1.7
        dune = Y > ridge
        scene.fill(dune, light)
        lit = (lit & ~dune) | dune
        # The shadow starts at the crest and its edge winds down from there
        crest_x = (0.68 - position + 0.5) % 1 - 0.5
        edge = crest_x * length + (Y - ridge) * 0.55 + np.sin((Y - ridge) / 17) * 6
        dark = dune & (edge < 0) & (edge > -0.42 * length)
        scene.fill(dark, shadow)
        lit &= ~dark
    # Sand that's blown along the ripples
    ripples = (Y + wave(249, 130)[X] * 7 + X * 0.12) % 9 < 1.3
    scene.animate(lit & ripples, X / 17 + noise(250, 60, 14) * 5, pulse(12, 3.5) * 0.4, "#ecc7a2", 9)
    return scene.finish()


def volcano() -> IndexedImage:
    scene = Scene()
    scene.sky("#1f1b36", "#a35a52", 5, 372, seed=17)
    random = np.random.default_rng(251)

    def stars(draw: ImageDraw.ImageDraw) -> None:
        for x, y, size in zip(random.uniform(0, SIZE, 90), random.uniform(0, 125, 90), random.random(90) ** 5 * 1.5):
            draw.ellipse((x - size, y - size, x + size, y + size), 1)

    scene.fill(paint(stars), "#9a8fa6")

    # Smoke that's blown to the side, lit by the crater from below
    middle, top = 226, 150
    puffs = []
    for up in np.linspace(1, 0, 34):
        size = 13 + up * 44
        x = middle + up**1.5 * 190 + random.normal(0, 5 + up * 17)
        puffs.append((x, top - 8 - up * 150 + random.normal(0, 3 + up * 12), size * random.uniform(0.8, 1.15), size * random.uniform(0.7, 0.95)))
    body, lit = mounds(puffs, (-0.22, 0.3))
    heat = np.hypot(X - middle, Y - top) + noise(253, 40, 40) * 14
    for mask, colors in ((body, ("#3b3049", "#553a4a", "#7d4447")), (lit, ("#4f4058", "#7a4d54", "#c06a4c"))):
        for limit, color in zip((999, 120, 62), colors):
            scene.fill(mask & (heat < limit), color)

    fountain = [(middle, 10, 82, 7), (middle - 5, 8, 40, -13), (middle + 5, 8, 50, 16)]
    for scale, color in ((1, "#e07a38"), (0.6, "#fbcf78")):
        scene.fill(tongues(fountain, top + 12, scale), color)

    # The slope gets steeper on the way up
    side = np.maximum(np.abs(np.arange(SIZE) - middle) - 24, 0)
    cone = top + 270 * (1 - np.exp(-side / 135)) + wave(252, 37) * 3 * np.clip(side / 40, 0, 1)
    half = 24 - 135 * np.log(np.clip(1 - (Y - top) / 270, 0.02, 1))
    across = (X - middle) / half
    mountain = Y > cone
    ridges = np.sin(across * 13 + wave(254, 110)[Y] * 0.7 + noise(255, 60, 90) * 1.5)
    light = ridges * 0.5 - across * 0.9
    for limit, color in ((-9, "#241b30"), (-0.35, "#30233a"), (0.4, "#402c42")):
        scene.fill(mountain & (light > limit), color)

    # Lava follows the slope, and splits on its way down
    lava = np.zeros((SIZE, SIZE))
    for seed, start, turn, begin, end, width in (
        (261, -0.42, -0.1, 150, 344, 4.5), (263, 0.12, 0, 150, 404, 6.5), (265, 0.6, 0, 150, 312, 4),
        (263, 0.12, 0.24, 226, 366, 4.5), (261, -0.465, 0.25, 238, 318, 3.5),
    ):
        down = np.clip((Y - begin) / (end - begin), 0, 1)
        line = middle + (start + turn * down) * half + wave(seed, 90)[Y] * 9 * np.clip((Y - 150) / 60, 0, 1)
        thick = width * (0.6 + down * 0.9) * np.clip((1 - down) * 5, 0, 1) ** 0.5 * (1 + wave(seed + 1, 40)[Y] * 0.25)
        inside = (Y >= begin) & (Y < end)
        lava = np.maximum(lava, np.where(inside, 2 - np.abs(X - line) / np.maximum(thick, 0.1), 0))
    scene.fill(mountain & (lava > 0), "#5c2b32")
    for limit, color in ((1, "#c04a2c"), (1.5, "#e07a38")):
        scene.fill(lava > limit, color)
    scene.animate(lava > 1, Y / 12 + noise(256, 26, 26) * 2, pulse(10, 3.6) * 0.65, "#fbcf78", 16)

    # Sparks fly out of the crater and fall back
    sparks = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    for _ in range(22):
        speed, height, start = random.normal(0, 34), random.uniform(35, 95), random.uniform(0, 8)
        for i, time in enumerate(np.linspace(0.1, 1.9, 17)):
            x, y = int(middle + speed * time), int(top - height * (1 - (time - 1) ** 2))
            sparks[y : y + 2, x : x + 2] = True
            phase[y : y + 2, x : x + 2] = start + i
    common = np.argsort(-np.bincount(scene.pixels[sparks], minlength=64))[:2]
    scene.animate(sparks & np.isin(scene.pixels, common), phase, pulse(8, 2) * 0.95, "#f8b560", 5)

    # A lake that reflects the lava
    shore = 404
    scene.fill(forest(257, shore - 6, 3, 320, 60, 24), "#1b1526")
    water = Y > shore
    scene.fill(water, "#4a3044")
    scene.fill(water & (Y > 436 + wave(258, 160) * 3), "#33233a")
    random = np.random.default_rng(259)
    glints = np.zeros((SIZE, SIZE), dtype=bool)
    for y in range(shore + 4, SIZE, 4):
        near = (y - shore) / (SIZE - shore)
        for _ in range(7):
            length = int(random.uniform(6, 18) + near * 22)
            x = int(middle + 14 + random.normal(0, 26 + near * 30) - length / 2)
            glints[y : y + 1 + round(near), x : x + length] = True
            phase[y : y + 1 + round(near), x : x + length] = random.uniform(0, 8)
    scene.animate(glints, phase, 0.15 + pulse(8, 3.5) * 0.7, "#e88a4a", 7)
    return scene.finish()


def bamboo() -> IndexedImage:
    scene = Scene()
    scene.fill(Y >= 0, "#8aa07c")

    def stalks(seed: int, count: int, width: float, joint: int) -> tuple[np.ndarray, np.ndarray]:
        random = np.random.default_rng(seed)
        body, nodes = np.zeros((SIZE, SIZE), dtype=bool), np.zeros((SIZE, SIZE), dtype=bool)
        for x in np.linspace(0, SIZE, count) + random.uniform(-0.3, 0.3, count) * SIZE / count:
            line = x + (Y - 240) * random.uniform(-0.05, 0.05)
            this = np.abs(X - line) < width * random.uniform(0.7, 1.2) / 2
            body |= this
            nodes |= this & ((Y + random.integers(joint)) % joint < 2 + width / 12)
        return body, nodes

    for seed, count, width, joint, color, node in (
        (271, 17, 9, 46, "#74906b", "#84a078"), (273, 11, 15, 68, "#577655", "#6c8b65"), (275, 6, 26, 98, "#38563f", "#517052"),
    ):
        body, nodes = stalks(seed, count, width, joint)
        scene.fill(body, color)
        scene.fill(nodes, node)
    # Sunlight that comes through the leaves
    shafts = (X + Y * 0.55) / 34 + wave(276, 120)[np.clip((X + Y * 0.55).astype(int) // 2, 0, SIZE - 1)] * 1.5
    main = np.isin(scene.pixels, [0, 1, 3, 5])
    scene.animate(main, shafts, pulse(14, 5) * 0.2, "#efe8b4", 38)

    random = np.random.default_rng(277)

    def leaves(draw: ImageDraw.ImageDraw) -> None:
        for _ in range(46):
            x, y = random.uniform(-10, SIZE + 10), random.uniform(-15, 70)
            for _ in range(4):
                angle, length = random.uniform(0.5, 2.6), random.uniform(28, 58)
                tip = np.array((np.cos(angle), np.sin(angle))) * length
                side = np.array((-np.sin(angle), np.cos(angle))) * 4
                draw.polygon([(x, y), tuple(tip * 0.4 + side + (x, y)), tuple(tip + (x, y)), tuple(tip * 0.4 - side + (x, y))], 1)

    scene.fill(paint(leaves), "#2f4a38")
    scene.fill(hills(278, 446, 8, 200), "#2b4233")
    return scene.finish()


def supernova() -> IndexedImage:
    scene = Scene()
    scene.fill(Y >= 0, "#15132e")
    random = np.random.default_rng(281)
    middle_x, middle_y = 240, 164

    # Everything stays above the clock
    def stars(draw: ImageDraw.ImageDraw) -> None:
        for x, y, size in zip(random.uniform(0, SIZE, 150), random.uniform(0, 352, 150), random.random(150) ** 5 * 1.7):
            draw.ellipse((x - size, y - size, x + size, y + size), 1)

    # Everything turns around the same tilted axis
    tilt = -0.42
    along = (X - middle_x) * np.cos(tilt) + (Y - middle_y) * np.sin(tilt)
    across = (Y - middle_y) * np.cos(tilt) - (X - middle_x) * np.sin(tilt)
    distance, angle = np.hypot(along, across / 0.74), np.arctan2(across / 0.74, along)

    # Clouds of gas inside each other, with rays that are pulled along by the rotation
    twisted = angle - distance / 150
    rays = np.sin(twisted * 7) * 0.5 + np.sin(twisted * 12 + 1) * 0.3 + np.sin(twisted * 23 + 2) * 0.2
    edge = distance * (1 + rays * 0.13) + noise(282, 80, 80) * 16 + noise(283, 26, 26) * 5
    # Stars far away, with only the faintest ones behind the text. The panel blurs the bottom, so they're bigger there
    far = np.random.default_rng(288)
    for count, color, behind_text in ((560, "#3f3b66", True), (260, "#8580ab", False)):
        def distant(draw: ImageDraw.ImageDraw) -> None:
            for x, y, size in zip(far.uniform(0, SIZE, count), far.random(count) ** 0.6 * SIZE, far.uniform(0.2, 0.8, count)):
                if behind_text or y < 362 or 204 < x < 302 or y > 468:
                    size += np.clip((y - 290) / 80, 0, 1) * 1.1
                    draw.ellipse((x - size, y - size, x + size, y + size), 1)

        scene.fill(paint(distant), color)

    scene.fill(edge < 216, "#26194a")
    scene.fill(paint(stars), "#a9a4c4")
    gas = [(178, "#472463"), (142, "#7c2f75"), (108, "#b8436f"), (78, "#e36a55"), (52, "#f3a552"), (30, "#fbdc93")]
    for limit, color in gas:
        scene.fill(edge < limit, color)

    # Colder gas that's torn into arms
    arms = np.cos(angle * 2 - distance / 24 + 0.6 + noise(284, 110, 110) * 0.5) + noise(285, 34, 34) * 0.1
    arms -= np.clip((distance - 150) / 60, 0, 1) ** 2 * 0.25  # Thinner at the end
    cold = (edge > 108) & (distance < 215)
    scene.fill(cold & (arms > 0.86), "#2b6d92")
    scene.fill(cold & (arms > 0.97), "#4bb3b0")

    # Shock waves on their way out
    scene.animate((edge < 108) & (edge >= 52), edge / 9 + rays, pulse(8, 3) * 0.38, "#ffd98a", 6)

    # Shards that tumble along their orbits. Each one is drawn at every place that it goes through
    count = 11
    phase = np.zeros((SIZE, SIZE))

    def shards(draw: ImageDraw.ImageDraw) -> None:
        for radius in np.linspace(98, 242, 9) + random.uniform(-3, 3, 9):
            size = random.choice((1, 1.4, 1.9, 2.5))
            places = round(2 * np.pi * radius / (3.5 + size * 2.1) / count) * count  # Whole cycles, so there is no seam
            corners = np.arange(5) / 5 * 2 * np.pi + random.uniform(-0.4, 0.4, 5)
            reach = size * random.uniform(0.7, 1.3, 5)
            start = random.uniform(0, count)
            for i in range(places):
                turn = 2 * np.pi * i / places
                u, v = np.cos(turn) * radius, np.sin(turn) * radius * 0.74
                x, y = middle_x + u * np.cos(tilt) - v * np.sin(tilt), middle_y + u * np.sin(tilt) + v * np.cos(tilt)
                draw.polygon(list(zip(x + np.cos(corners + i * 0.4) * reach, y + np.sin(corners + i * 0.4) * reach)), 1)
                phase[np.hypot(X - x, Y - y) < size * 1.4 + 1] = start + i

    debris = paint(shards)
    common = np.argsort(-np.bincount(scene.pixels[debris], minlength=64))[:4]
    scene.animate(debris & np.isin(scene.pixels, common), phase, pulse(count, 1.7), "#ffdcae", -20)

    # The star that's left
    glow = np.minimum(np.abs(X - middle_x) * 9 + np.abs(Y - middle_y), np.abs(X - middle_x) + np.abs(Y - middle_y) * 9)
    scene.fill((glow < 62) | (np.hypot(X - middle_x, Y - middle_y) < 11), "#fffaf0")
    return scene.finish()


def hacker() -> IndexedImage:
    """Somebody who's busy at night, in front of too many screens."""
    scene = Scene()
    middle = 240

    # The wall is lit by the screens
    glow = np.hypot((X - middle) * 0.62, (Y - 168) * 1.05) + noise(301, 90, 90) * 9
    scene.fill(Y >= 0, "#0c1419")
    for radius, color in ((205, "#0f1c20"), (165, "#13272a"), (128, "#193534")):
        scene.fill(glow < radius, color)

    def shapes(*polygons: list[tuple[float, float]]) -> np.ndarray:
        return paint(lambda draw: [draw.polygon(points, 1) for points in polygons])

    def box(left: float, top: float, right: float, bottom: float) -> np.ndarray:
        return (X >= left) & (X < right) & (Y >= top) & (Y < bottom)

    # A shelf with machines that blink, and their cables
    machines = [(34, 22, 116, 50), (122, 32, 176, 50), (300, 14, 372, 50), (380, 28, 446, 50)]
    cables = np.zeros((SIZE, SIZE), dtype=bool)
    for start, end, sag in ((60, 150, 26), (150, 318, 20), (330, 420, 30), (96, 40, 44), (410, 462, 48)):
        across = np.clip((X - min(start, end)) / abs(end - start), 0, 1)
        line = 52 + sag * 4 * across * (1 - across)
        cables |= (np.abs(Y - line) < 1.3) & (across > 0) & (across < 1)
    scene.fill(cables | box(18, 50, 462, 56), "#0a1013")
    antennas = shapes([(130, 32), (124, 8), (127, 8), (134, 32)], [(164, 32), (171, 8), (174, 8), (168, 32)])
    scene.fill(antennas | np.any([box(*machine) for machine in machines], axis=0), "#1c2b30")
    random = np.random.default_rng(302)
    vents, lights = np.zeros((SIZE, SIZE), dtype=bool), np.zeros((SIZE, SIZE), dtype=bool)
    amber = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    for left, top, right, bottom in machines:
        for y in range(top + 5, bottom - 3, 9):
            vents |= box(left + 5, y, left + (right - left) * 0.42, y + 2)
            for x in range(int(left + (right - left) * 0.55), right - 5, 7):
                light = box(x, y, x + 3, y + 3)
                (amber if random.random() < 0.25 else lights)[light] = True
                phase[light] = random.integers(0, 6)
    scene.fill(vents, "#0f191d")
    scene.animate(lights, phase, np.array([0.25, 0.9, 0.4, 1, 0.3, 0.6]), "#5fc796", 5)
    scene.animate(amber, phase, np.array([0.3, 0.35, 0.9, 0.4, 0.3, 0.8]), "#d9a253", 7)

    # Three screens on a desk
    center = box(134, 84, 346, 226)
    left_screen = shapes([(14, 104), (118, 92), (118, 220), (14, 230)])
    right_screen = shapes([(362, 92), (466, 104), (466, 230), (362, 220)])
    stands = box(226, 226, 254, 270) | box(60, 220, 74, 270) | box(406, 220, 420, 270)
    frames = box(127, 77, 353, 234) | shapes(
        [(8, 98), (124, 85), (124, 227), (8, 237)], [(356, 85), (472, 98), (472, 237), (356, 227)]
    )
    scene.fill(stands, "#10191c")
    scene.fill(frames, "#080d10")
    scene.fill(center | left_screen | right_screen, "#0e2422")

    # Symbols that rain down the middle one. They are made up, from a few strokes on a small grid
    random = np.random.default_rng(303)
    symbols = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    count = 16
    for x in range(139, 340, 9):
        start, skipped = random.integers(0, count), random.random() < 0.12
        for i, y in enumerate(range(88, 218, 10)):
            if skipped or random.random() < 0.06:
                continue
            strokes = np.zeros((7, 6), dtype=bool)
            for _ in range(3):
                if random.random() < 0.5:
                    strokes[random.choice((0, 3, 6)), : random.integers(3, 7)] = True
                else:
                    strokes[random.choice((0, 3)) :, random.choice((0, 2, 4))] = True
            symbols[y : y + 7, x : x + 6] = strokes
            phase[y : y + 7, x : x + 6] = start + i
    # A bright one in front, with a tail that fades
    tail = 0.1 + 0.68 * np.clip((np.arange(count) - 3) / (count - 4), 0, 1) ** 1.7
    tail[-1] = 1
    scene.animate(symbols & center, phase, tail, "#a4efbd", 6)

    # Code on the left one, with a highlight that goes over it
    random = np.random.default_rng(304)
    code, comments = np.zeros((SIZE, SIZE), dtype=bool), np.zeros((SIZE, SIZE), dtype=bool)
    slope = np.round((66 - X) * 0.1).astype(int)
    indent = 0
    for y in range(108, 222, 8):
        indent = int(np.clip(indent + random.integers(-1, 2), 0, 3))
        x = 22 + indent * 9
        for _ in range(random.integers(1, 5)):
            length = int(random.integers(6, 25))
            if x + length > 111:
                break
            word = (X >= x) & (X < x + length) & (Y - slope >= y) & (Y - slope < y + 3)
            if random.random() < 0.28:
                comments |= word
            else:
                code |= word
            x += length + 4
    scene.fill(comments & left_screen, "#b28a4e")
    scene.animate(code & left_screen, (Y - slope - 108) // 8, 0.4 + pulse(8, 3) * 0.4, "#7fd6b0", 8)

    # A globe on the right one, with signals that spread from a place on it
    dx, dy = (X - 414) / 40, (Y - 162) / 42
    distance = np.hypot(dx, dy)
    ball = distance < 1
    width = np.sqrt(np.clip(1 - dy**2, 0.001, 1))
    longitude = np.arcsin(np.clip(dx / width, -1, 1))
    grid = np.zeros((SIZE, SIZE), dtype=bool)
    for step in np.linspace(-1.05, 1.05, 5):
        grid |= np.abs(dx - np.sin(step) * width) < 0.02
        grid |= np.abs(dy - np.sin(step)) < 0.018
    scene.fill(ball, "#143531")
    land = ball & (noise(309, 34, 30) + np.cos(longitude * 2) * 0.1 > 0.2)
    scene.fill(land, "#27614f")
    scene.fill((ball & grid) | (np.abs(distance - 1) < 0.028), "#3b8a6e")
    signal = np.hypot(X - 402, (Y - 148) * 1.1)
    scene.fill(signal < 3, "#e0705c")
    rings = ball & (signal >= 3) & (signal < 38) & (signal % 9.5 < 1.8)
    common = np.argsort(-np.bincount(scene.pixels[rings], minlength=64))[:2]
    scene.animate(rings & np.isin(scene.pixels, common), signal / 9.5 * 2, pulse(6, 2) * 0.75, "#e0705c", 5)

    # The desk
    scene.fill(Y > 266, "#1a302f")
    scene.fill((Y > 266) & (np.hypot((X - middle) / 2.7, (Y - 266) * 1.8) < 62), "#25473f")
    scene.fill((Y > 306), "#0c1518")
    scene.fill((Y > 306) & (Y < 310), "#305a4d")

    # A mug and some cans, for later
    mug = box(92, 256, 114, 284) | ((np.hypot(X - 90, Y - 269) < 9) & (np.hypot(X - 90, Y - 269) > 5))
    cans = box(376, 250, 391, 286) | box(396, 254, 411, 290) | shapes([(420, 292), (420, 278), (450, 278), (450, 292)])
    scene.fill(mug | cans, "#0f1b1e")
    scene.fill(box(111, 256, 114, 284) | box(376, 250, 379, 286) | box(396, 254, 399, 290) | box(420, 278, 450, 281), "#4f9a7c")
    scene.fill(box(379, 262, 391, 272) | box(399, 266, 411, 276), "#8a4a46")

    # A hood and shoulders, with light from the screens around the edge
    def person(draw: ImageDraw.ImageDraw) -> None:
        left = [
            (3, 160), (-9, 163), (-22, 172), (-33, 187), (-40, 206), (-42, 224), (-40, 240), (-47, 252), (-70, 262),
            (-91, 274), (-105, 292), (-114, 320), (-120, 356), (-122, 480),
        ]
        right = [
            (12, 164), (24, 174), (35, 190), (41, 208), (43, 226), (41, 241), (49, 253), (73, 263),
            (93, 276), (106, 294), (115, 322), (121, 358), (123, 480),
        ]
        draw.polygon([(middle + x, y) for x, y in left[::-1] + right], 1)

    body = paint(person)
    inside = body.copy()
    for shift, axis in ((3, 0), (3, 1), (-3, 1)):
        inside &= np.roll(body, shift, axis=axis)
    scene.fill(body, "#4fa17e")
    scene.fill((body & (Y > 300)) | inside, "#14201f")

    # Folds of the cloth, thicker in the middle
    def folds(draw: ImageDraw.ImageDraw) -> None:
        for points in (
            [(-39, 238), (-24, 254), (0, 260), (25, 254), (40, 239), (26, 260), (0, 268), (-26, 260)],
            [(-28, 266), (0, 277), (30, 266), (0, 283)],
            [(-20, 180), (-29, 202), (-28, 230), (-24, 204)], [(24, 184), (32, 206), (30, 234), (27, 207)],
            [(4, 168), (8, 190), (4, 216), (3, 190)],
            [(-84, 288), (-92, 318), (-94, 364), (-88, 320)], [(86, 290), (94, 320), (96, 366), (90, 322)],
            [(-54, 270), (-70, 288), (-74, 304), (-64, 286)], [(56, 271), (72, 289), (76, 305), (66, 287)],
        ):
            draw.polygon([(middle + x, y) for x, y in points], 1)

    scene.fill(inside & paint(folds), "#233b36")

    # The chair
    chair = paint(lambda draw: draw.rounded_rectangle((middle - 66, 318, middle + 66, 520), 24, 1))
    scene.fill(chair, "#0a1114")
    scene.fill(chair & ~np.roll(chair, 3, axis=0), "#2c5147")
    return scene.finish()


def neon() -> IndexedImage:
    """A city in the rain, that stands on a circuit board."""
    scene = Scene()
    horizon = 272
    scene.sky("#141329", "#6d3c68", 5, horizon, seed=31)

    def towers(seed: int, base: float, height: float, width: tuple[int, int], valley: float) -> list[tuple[int, int, int]]:
        """Buildings next to each other as left, right and top. They are lower in the middle."""
        random = np.random.default_rng(seed)
        result, x = [], -8
        while x < SIZE:
            end = x + int(random.integers(*width))
            aside = abs((x + end) / 2 - 240) / 240
            top = base - height * random.uniform(0.45, 1) * (1 - valley + valley * aside)
            result.append((x, end, int(top)))
            x = end + int(random.integers(0, 4))
        return result

    def skyline(seed: int, buildings: list[tuple[int, int, int]]) -> np.ndarray:
        random = np.random.default_rng(seed)

        def draw_towers(draw: ImageDraw.ImageDraw) -> None:
            for left, right, top in buildings:
                draw.rectangle((left, top, right, horizon), 1)
                width, kind = right - left, random.random()
                if kind < 0.35:  # Steps
                    draw.rectangle((left + width * 0.2, top - 9, right - width * 0.2, top), 1)
                    draw.rectangle((left + width * 0.38, top - 18, right - width * 0.38, top), 1)
                elif kind < 0.6:  # A slanted roof
                    draw.polygon([(left, top), (right, top), (right, top - width * 0.45)], 1)
                if random.random() < 0.5:
                    x = left + width * random.uniform(0.35, 0.65)
                    draw.line((x, top, x, top - random.uniform(16, 38)), 1, 2)

        return paint(draw_towers)

    def windows(seed: int, buildings: list[tuple[int, int, int]], lit: float, size: tuple[int, int]) -> np.ndarray:
        random = np.random.default_rng(seed)
        mask = np.zeros((SIZE, SIZE), dtype=bool)
        width, height = size
        for left, right, top in buildings:
            for y in range(top + 7, horizon - 6, height * 2 + 2):
                for x in range(max(left + 5, 0), right - width - 3, width * 2 + 1):
                    if random.random() < lit:
                        mask[y : y + height, x : x + width] = True
        return mask

    far, mid = towers(311, horizon, 176, (18, 34), 0.15), towers(315, horizon, 196, (28, 50), 0.6)
    scene.fill(skyline(312, far), "#4a3157")
    scene.fill(windows(313, far, 0.2, (2, 2)), "#7d5273")
    scene.fill(skyline(316, mid), "#2c2342")
    scene.fill(windows(317, mid, 0.24, (3, 2)), "#8d6a7c")

    # Rain, only where it's in front of the sky and the far buildings
    random = np.random.default_rng(320)
    lines = np.zeros(SIZE * 2, dtype=bool)
    lines[random.choice(SIZE * 2, 120, replace=False)] = True
    offset = random.uniform(0, 6, SIZE * 2)
    column = X + Y // 7
    wet = lines[column] & (Y < horizon)
    common = np.argsort(-np.bincount(scene.pixels[wet], minlength=64))[:3]
    scene.animate(wet & np.isin(scene.pixels, common), Y / 17 + offset[column], pulse(6, 1.9) * 0.26, "#b9a9d6", 1.8)

    # The closest ones frame it
    near = [(-8, 58, 62), (60, 104, 132), (384, 424, 118), (426, 490, 40)]
    front = skyline(322, near)
    scene.fill(front, "#171530")
    scene.fill(windows(323, near, 0.16, (4, 3)), "#4b4569")

    # Signs with made up letters
    def sign(left: int, top: int, width: int, letters: int, seed: int) -> tuple[np.ndarray, np.ndarray]:
        random = np.random.default_rng(seed)
        bottom = top + letters * width + 6
        board = (X >= left) & (X < left + width + 6) & (Y >= top) & (Y < bottom)
        edge = board & ~((X >= left + 2) & (X < left + width + 4) & (Y >= top + 2) & (Y < bottom - 2))

        def draw_letters(draw: ImageDraw.ImageDraw) -> None:
            size = width - 6
            for i in range(letters):
                x, y = left + 6, top + 6 + i * width
                points = [(x + a * size / 2, y + b * size / 2) for a in range(3) for b in range(3)]
                for _ in range(4):
                    a = int(random.integers(9))
                    b = int(random.choice([j for j in range(9) if (j // 3 == a // 3) != (j % 3 == a % 3)]))
                    draw.line((*points[a], *points[b]), 1, 2)

        return board, edge | (paint(draw_letters) & board)

    signs = {
        "cyan": [(22, 92, 22, 5, 331), (398, 150, 16, 4, 332), (196, 206, 10, 3, 333)],
        "pink": [(76, 156, 18, 4, 334), (446, 78, 24, 4, 335), (292, 196, 12, 3, 336)],
    }
    tubes = {}
    for name, places in signs.items():
        parts = [sign(*place) for place in places]
        scene.fill(np.any([board for board, _ in parts], axis=0), {"cyan": "#16304a", "pink": "#3d1b42"}[name])
        tubes[name] = np.any([tube for _, tube in parts], axis=0)
    roofs = np.zeros((SIZE, SIZE), dtype=bool)
    for left, right, top in near:
        roofs |= (X >= left) & (X <= right) & (np.abs(Y - top - 3) < 1)

    # The board, seen from just above it. One unit is half of the screen, at the bottom of it
    ground = Y > horizon
    depth = (SIZE - horizon) / np.maximum(Y - horizon, 0.5)
    side = (X - 240) / 240 * depth
    scene.fill(ground, "#1c1833")
    scene.fill(ground & (Y > 312 + wave(341, 200) * 3), "#151329")

    # Wet, so the signs are reflected in it
    for name, color in (("cyan", "#1d3a52"), ("pink", "#48224c")):
        reflection = np.zeros((SIZE, SIZE), dtype=bool)
        for left, top, width, letters, seed in signs[name]:
            length = letters * width * 0.62
            x = left + width / 2 + 3 + wave(seed, 23)[Y] * 5
            fade = np.clip((Y - horizon) / length, 0, 1)
            broken = (Y + seed) % 7 < 6 - fade * 4
            reflection |= ground & (fade < 1) & broken & (np.abs(X - x) < (width / 2 + 3) * (1 - fade * 0.35))
        scene.fill(reflection, color)

    # Traces that go to the city, with a few turns on the way
    traces = {"cyan": np.zeros((SIZE, SIZE), dtype=bool), "pink": np.zeros((SIZE, SIZE), dtype=bool)}
    holes = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    random = np.random.default_rng(343)
    for i, start in enumerate(np.linspace(-5.2, 5.2, 27)):
        turn, by = random.uniform(1.3, 5), random.choice((-0.2, 0.2))
        line = start + np.clip((depth - turn) / 0.35, 0, 1) * by
        end = random.uniform(1.6, 3.6) if random.random() < 0.4 else 9
        # In pixels, and across the trace since the ones on the sides are almost horizontal
        distance = np.abs(side - line) * 240 / depth / np.hypot(1, line * 240 / (SIZE - horizon))
        trace = ground & (distance < np.maximum(2.6 / depth, 0.62)) & (depth < end)
        ring = np.hypot(side - start - np.clip((end - turn) / 0.35, 0, 1) * by, (depth - end) * 0.7)
        if end < 9:
            trace |= ground & (ring < 0.1)
            holes |= ground & (ring < 0.05)
        traces["pink" if i % 3 == 1 else "cyan"] |= trace
        phase[trace] = (random.uniform(0, 10) - depth**0.7 * 6)[trace]
    traces["pink"] &= ~traces["cyan"]
    for name, base, bright in (("cyan", "#24566b", "#8fe6e4"), ("pink", "#6b2f66", "#f59acb")):
        mask = traces[name] & ~holes
        scene.fill(mask, base)
        # Away from us, so against the phase
        scene.animate(mask, phase, pulse(10, 2.6) * 0.85, bright, -9)
    for name, base, bright, period in (("cyan", "#3fa3ad", "#a5f0ea", 9), ("pink", "#c04f94", "#ffa9d2", 13)):
        mask = tubes[name] | (roofs & ((X < 200) == (name == "pink")))
        scene.fill(mask, base)
        scene.animate(mask, X // 65 * 2, pulse(6, 2.6) * 0.7, bright, period)
    return scene.finish()


def rift() -> IndexedImage:
    scene = Scene()
    scene.picture("rift")
    crystals, torches = (scene.pixels >= 42) & (scene.pixels < 45), scene.pixels == 45
    scene.animate(crystals, Y / 16 + noise(401, 50, 50) * 1.5, pulse(8, 3.5) * 0.5, "#b8f2ff", -9)
    scene.animate(torches, X // 40, np.array([0.1, 0.7, 0.3, 0.9, 0.5]), "#ffd27a", 4)
    return scene.finish()


def harbor() -> IndexedImage:
    scene = Scene()
    scene.picture("harbor")
    lanterns = scene.pixels >= 42
    scene.animate(lanterns, X // 30 + Y // 24, np.array([0.1, 0.5, 0.25, 0.7, 0.4]), "#ffd98a", 5)

    # Short waves on the open water, longer when closer
    boat = (X > 318) & (X < 424) & (Y > 362) & (Y < 434)
    sea = ((Y > 408) | ((X > 322) & (Y > 352))) & ~boat & ~((Y > 446) & (X < 100))
    random = np.random.default_rng(411)
    glints = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    for _ in range(300):
        y = int(random.integers(353, SIZE - 2))
        length = int(random.uniform(7, 16) + (y - 353) * 0.16)
        x = int(random.uniform(-10, SIZE))
        area = (slice(y, y + 1 + (y - 353) // 70), slice(max(x, 0), x + length))
        glints[area] = True
        phase[area] = random.uniform(0, 7)
    scene.animate(scene.common(glints & sea, 3), phase, pulse(7, 3) * 0.3, "#9fdcc4", 9)
    return scene.finish()


def foundry() -> IndexedImage:
    scene = Scene()
    scene.picture("foundry")
    lava, arrows = (scene.pixels >= 34) & (scene.pixels < 38), scene.pixels == 38
    scene.animate(lava, noise(421, 60, 60) * 5 + (X + Y) / 40, pulse(7, 3) * 0.4, "#ffb347", 14)
    # Arrows go up and then to the right. They are drawn at 5 steps between every two of them
    along = np.where(Y < 197, X - 349, 240 - Y)
    scene.animate(arrows, np.round(along / (26.7 / 5)), pulse(5, 1.2), "#e8261c", 3)
    return scene.finish()


def platform() -> IndexedImage:
    scene = Scene()
    scene.picture("platform")
    flames, stars = (scene.pixels >= 36) & (scene.pixels < 40), scene.pixels == 40
    scene.animate(flames, Y / 9 + X // 33 * 2.3, pulse(6, 2.6) * 0.4, "#b9c4ff", 2.5)
    phase = np.random.default_rng(431).uniform(0, 8, (SIZE, SIZE))
    scene.animate(stars, phase, pulse(8, 3.5) * 0.75, "#0a0909", 11)
    return scene.finish()


def bridge() -> IndexedImage:
    scene = Scene()
    scene.picture("bridge")
    # Mist that drifts through the valley
    valley = (Y > 215) & (np.hypot((X - 262) / 150, (Y - 330) / 125) < 1 + noise(441, 60, 40) * 0.2)
    drift = X / 34 + noise(442, 150, 40) * 4
    scene.animate(scene.common(valley & (scene.pixels < 42), 4), drift, pulse(7, 3.2) * 0.16, "#b7a9ee", 30)
    return scene.finish()


def summit() -> IndexedImage:
    scene = Scene()
    scene.picture("summit")
    flakes, phase = trails(451, 46, cycle=6, step=11, sway=20, size=(3, 2), slant=-0.2, right=SIZE + 90)
    scene.animate(scene.common(flakes, 6), phase, pulse(6, 1.5) * 0.7, "#fff1ee", 7)
    return scene.finish()


SCENES: dict[str, Callable[[], IndexedImage]] = {
    scene.__name__: scene
    for scene in (
        rain, stars, rift, waterfall, dunes, pond, bridge, aurora, meadow, foundry,
        snow, campfire, river, hacker, lake, bamboo, harbor, ocean, blossom, platform,
        fireflies, mist, neon, volcano, summit, underwater, autumn, supernova,
    )
}


@cache
def get_scene(name: str) -> IndexedImage:
    return SCENES[name]()


def scene_name_at(time: datetime) -> str:
    """Changes every hour, and starts from another one every day."""
    return list(SCENES)[(time.toordinal() * 25 + time.hour) % len(SCENES)]
