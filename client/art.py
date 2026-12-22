"""Calm, nature inspired scenes that are animated only by moving the colors in their palette.

A pixel that's part of an animation has a phase, which is where in the palette cycle it starts. When the phase
grows along a line of pixels, whatever is bright in the cycle seems to move along that line. So rain is just
vertical lines with a growing phase, and a cycle that's mostly the color of the background.
"""

from collections.abc import Callable
from datetime import datetime
from functools import cache

import numpy as np
from PIL import Image, ImageColor, ImageDraw

from statuspanel import IndexedImage, PaletteCycle

SIZE = 480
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
    scene.sky("#53706c", "#8aa396", 3, 130, seed=2)
    scene.fill(forest(12, 92, 14, 300, 40, 44), "#5d7d73")
    scene.fill(forest(14, 122, 10, 260, 26, 62), "#416259")

    # The cliff is lit from above, so the ledges are brighter than what's under them
    cliff = Y > 128 + wave(15, 200) * 8 + np.abs(X - 235) * 0.05
    ledges = noise(16, 90, 26) + noise(17, 26, 60) * 0.35
    for limit, color in ((-9, "#263f3b"), (0.12, "#2f4c45"), (0.5, "#3d5f50")):
        scene.fill(cliff & (ledges > limit), color)

    # Two tiers, the water of the first one lands on a ledge and spreads out before it falls again
    tiers = ((236, 24, 40, 124, 246, 21), (250, 43, 84, 242, 398, 24))
    random = np.random.default_rng(9)
    strand = wave(25, 41) * 4 + wave(26, 13) * 2.5 + np.repeat(random.uniform(-1, 1, SIZE // 2), 2)
    water = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    shade = np.zeros((SIZE, SIZE))
    for middle, top_width, bottom_width, top, bottom, seed in tiers:
        progress = np.clip((Y - top) / (bottom - top), 0, 1)
        half = top_width + (bottom_width - top_width) * progress**0.7 + wave(seed, 70)[Y] * 4
        across = (X - middle - wave(seed + 1, 260)[Y] * 5) / half
        # The lip of the cliff isn't straight
        fall = (np.abs(across) < 1) & (Y >= top + wave(seed + 2, 60)[X] * 6) & (Y <= bottom)
        water |= fall
        phase[fall] = (np.sqrt(np.maximum(Y - top + 25, 0)) * 1.9 + strand[X])[fall]  # Falling faster and faster
        shade[fall] = (np.abs(across) + wave(seed + 3, 19)[X] * 0.35)[fall]

    weights = 0.5 * pulse(12, 4) + 0.35 * np.roll(pulse(12, 2), 5)
    for start, color in ((-9, "#a3bdb6"), (0.42, "#85a59f"), (0.8, "#64877f")):
        this = water & (shade > start)
        scene.fill(this, color)
    scene.animate(water, phase, weights * 0.75, "#e3eee8", 5)

    pool = Y > 392 + wave(33, 240) * 3
    scene.fill(pool, "#416a64")
    scene.fill(pool & (Y > 432 + wave(34, 200) * 6), "#355a56")
    ripples = np.hypot((X - 252) / 2.8, (Y - 396) * 1.6) + noise(35, 60, 16) * 5
    scene.animate(pool, ripples / 6, pulse(10, 3) * 0.22, "#c4dcd3", 9)

    # Mist where the water lands
    for x, y, width, height, seed in ((238, 249, 54, 9, 36), (252, 394, 112, 17, 37)):
        distance = np.hypot((X - x) / width, (Y - y) / height) + noise(seed, 26, 12) * 0.3
        scene.fill(distance < 1, "#9db9b1")
        scene.fill(distance < 0.62, "#c3d6ce")

    def trees(draw: ImageDraw.ImageDraw) -> None:
        for x, y, height in ((6, 500, 330), (62, 520, 235), (108, 530, 150), (474, 500, 350), (420, 520, 215), (376, 530, 135)):
            pine(draw, x, y, height)

    scene.fill(hills(38, 462, 12, 300) & (np.abs(X - 240) > 60 + (SIZE - Y) * 1.2), "#1b312e")
    scene.fill(paint(trees), "#15292a")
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
    scene.sky("#3f7f8c", "#1a3d55", 4, 420, seed=13)
    bubbles = np.zeros((SIZE, SIZE), dtype=bool)
    phase = np.zeros((SIZE, SIZE))
    for i, x in enumerate((92, 236, 388)):
        mask, this = trails(171 + i, 5, cycle=8, step=9, sway=9, size=(4, 4), top=40, bottom=440, left=x - 14, right=x + 14)
        phase[mask] = this[mask]
        bubbles |= mask
    scene.animate(bubbles & (scene.pixels >= 2), phase, pulse(8, 1.5) * 0.45, "#b5dcdc", -6)
    rays = (X - 300) / (Y + 170) * 30 + wave(174, 300)[Y] * 0.3
    for band, strength in enumerate((0.22, 0.14, 0.06)):
        scene.animate(scene.pixels == band, rays + wave(175, 90)[X] * 0.8, pulse(12, 4) * strength, "#a8dcd2", 26)

    scene.fill(hills(176, 418, 14, 260), "#173349")

    def kelp(seed: int, spots: list[tuple[int, int]]) -> np.ndarray:
        def draw_kelp(draw: ImageDraw.ImageDraw) -> None:
            for i, (x, top) in enumerate(spots):
                line = x + wave(seed + i, 190) * 15
                for y in range(top, SIZE, 2):
                    draw.line((line[y] - 1.5, y, line[y] + 1.5, y), 1, 3)
                for j, y in enumerate(range(top + 4, SIZE - 10, 17)):
                    side = 1 if j % 2 else -1
                    length = min(30, 10 + (y - top) * 0.16)
                    draw.polygon([(line[y], y + 5), (line[y] + side * length * 0.5, y - 7), (line[y] + side * length, y - 13), (line[y] + side * length * 0.6, y + 2)], 1)
        return paint(draw_kelp)

    scene.fill(kelp(180, [(150, 262), (322, 236), (452, 290)]), "#1c4a55")
    scene.fill(kelp(190, [(26, 128), (62, 238), (420, 172), (470, 96)]), "#122b3b")
    scene.fill(hills(178, 450, 10, 200), "#0f2433")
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
    scene.sky("#141b2c", "#273243", 2, 260, seed=15)
    random = np.random.default_rng(231)
    scene.fill((random.random((SIZE, SIZE)) < 0.0012) & (Y < 200), "#8790a5")
    scene.fill(forest(232, 262, 10, 330, 24, 105), "#1c2735")
    middle, base = 240, 366
    scene.fill(hills(233, 322, 7, 380), "#1a2029")
    ground = np.hypot((X - middle) / 2.5, Y - base) + noise(234, 40, 14) * 6
    on_ground = Y > 322 + wave(233, 380) * 7
    for radius, color in ((92, "#2b2728"), (62, "#43302a"), (36, "#66412d")):
        scene.fill(on_ground & (ground < radius), color)

    embers, phase = trails(235, 13, cycle=9, step=8, sway=30, size=(2, 2), top=90, bottom=340, left=205, right=275)
    scene.animate(embers & np.isin(scene.pixels, [0, 1, 3]), phase, pulse(9, 1.6) * 0.8, "#e89a55", -7)

    # Three flames inside each other
    height = np.clip((base - Y) / 112, 0, 1)
    for scale, color, bright in ((1, "#b5522f", "#cf6d38"), (0.68, "#d5803f", "#e5a055"), (0.38, "#e8b868", "#f3d796")):
        up = height / scale
        sway = np.sin(Y / 21 + scale * 4) * 7 * up
        width = 38 * scale * np.sqrt(np.clip(up * 5, 0, 1)) * np.clip(1 - up, 0, 1) ** 0.75 * (1 + wave(236, 34)[X] * 0.12)
        flame = (np.abs(X - middle - sway) < width) & (Y < base)
        scene.fill(flame, color)
        scene.animate(flame, Y / 9 + np.abs(X - middle) / 9 + noise(237, 22, 30) * 2, pulse(10, 4), bright, -3.5)

    def logs(draw: ImageDraw.ImageDraw) -> None:
        draw.line((196, 377, 284, 357), 1, 12)
        draw.line((196, 357, 284, 377), 1, 12)
        for angle in np.linspace(0, 2 * np.pi, 15)[:-1]:
            x, y = middle + np.cos(angle) * 66, 374 + np.sin(angle) * 19
            if np.sin(angle) > -0.3:
                draw.ellipse((x - 11, y - 7, x + 11, y + 8), 1)

    scene.fill(paint(logs), "#2a1f20")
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
    scene.sky("#241f31", "#6d4147", 4, 330, seed=17)
    side = np.abs(np.arange(SIZE) - 240)
    cone = 142 + np.maximum(side - 34, 0) ** 0.93 * 1.12 + wave(251, 50) * 5
    cone[side < 34] = 150 + wave(252, 20)[side < 34] * 3

    # Smoke that rises from the crater and is blown to the side
    height = np.clip((152 - Y) / 152, 0, 1)
    center = 240 + height**1.5 * 120
    plume = np.abs(X - center) / (24 + height * 74) + noise(253, 48, 40) * 0.42
    smoke = (plume < 0.85) & (Y < 156)
    scene.fill(smoke, "#443640")
    scene.fill(smoke & (plume < 0.42), "#574049")
    scene.animate(smoke, Y / 15 + noise(254, 60, 40) * 3, pulse(12, 5) * 0.2, "#a5706a", -22)

    scene.fill(Y > cone, "#2c2430")
    scene.fill((Y > cone) & (X > 240 + wave(255, 60)[Y] * 14 + (Y - 150) * 0.12), "#231d29")
    lava = np.zeros((SIZE, SIZE))
    for seed, slope, width, end in ((261, -0.42, 7, 420), (263, 0.1, 9, 480), (265, 0.62, 5, 350), (267, -0.9, 4, 300)):
        down = np.clip(Y - 148, 0, None)
        line = 240 + slope * down + wave(seed, 120)[Y] * down * 0.09
        half = (width + down * 0.018) * np.clip((end - Y) / 60, 0, 1) * (1 + wave(seed + 1, 70)[Y] * 0.3)
        lava = np.maximum(lava, np.where((Y > 146) & (half > 0.5), 1.9 - np.abs(X - line) / np.maximum(half, 0.5), 0))
    scene.fill(lava > 0, "#4f2a2c")
    for limit, color in ((0.9, "#a8452d"), (1.4, "#cf6d38")):
        scene.fill(lava > limit, color)
    scene.animate(lava > 0.9, Y / 12 + noise(256, 26, 26) * 2.5, pulse(14, 5) * 0.55, "#f0b060", 24)
    scene.fill(forest(257, 440, 12, 320, 26, 52), "#17131d")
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


SCENES: dict[str, Callable[[], IndexedImage]] = {
    scene.__name__: scene
    for scene in (
        rain, stars, waterfall, dunes, pond, aurora, meadow,
        snow, campfire, river, lake, bamboo, ocean, blossom,
        fireflies, mist, volcano, underwater, autumn,
    )
}


@cache
def get_scene(name: str) -> IndexedImage:
    return SCENES[name]()


def scene_name_at(time: datetime) -> str:
    """Changes every hour, and starts from another one every day."""
    return list(SCENES)[(time.toordinal() * 25 + time.hour) % len(SCENES)]
