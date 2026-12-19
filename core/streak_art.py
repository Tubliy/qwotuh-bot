"""The pictures for /streak, and the little flame on /rank. The flame gets bigger and hotter the longer the streak is.
Drawing is slow, so call these through core.drawing."""
from functools import lru_cache

from PIL import Image

from core import config, streaks
from core.cards import WHITE, jpeg
from core.game_art import CALM, FLASH, HALF, LOSE, LOST, SOFT, W, Film, between, face, oval, place, rays, sign, small_rays
from core.shop_art import GOLD, INK

FRAMES = 8  # in a loop of assets/streak, made by assets/make_flames.py
HOT = (0, 52, 78, 104, 128, 160, 186, 226, 255)  # from the outline to the middle. Each color below belongs to one of these
COLORS = {
    "orange": (INK, (220, 38, 20), (244, 80, 12), (255, 122, 10), (255, 150, 20), (255, 190, 40), (255, 214, 60), (255, 240, 150), (255, 252, 225)),
    "blue": (INK, (29, 60, 216), (37, 99, 235), (30, 140, 250), (40, 170, 255), (90, 205, 255), (130, 225, 255), (205, 245, 255), WHITE),
    "purple": (INK, (126, 20, 206), (168, 40, 235), (217, 50, 230), (240, 80, 215), (250, 130, 225), (255, 165, 235), (255, 215, 248), WHITE),
    "cold": (INK, (70, 62, 96), (80, 72, 107), (89, 81, 117), (98, 90, 126), (114, 106, 142), (128, 120, 156), (146, 138, 173), (160, 152, 186)),
}
FLAMES = (  # from how many streams, name, shape, color, size, colors behind it
    (0, "No flame yet", "spark", "cold", 250, LOSE),
    (1, "Spark", "spark", "orange", 250, CALM),
    (3, "Campfire", "fire", "orange", 320, CALM),
    (5, "Bonfire", "fire", "orange", 410, ((29, 78, 216), (37, 99, 235))),
    (10, "Blue blaze", "fire", "blue", 410, ((46, 16, 101), (76, 29, 149))),
    (20, "Purple inferno", "fire", "purple", 410, ((24, 10, 56), (49, 20, 110))),
)
X, FLOOR = 812, 408  # where the flame stands
FIRST, NEXT, ROW = 92, 104, 474  # the ten little ones


def stage(days: int) -> int:
    return max(i for i, (least, *_) in enumerate(FLAMES) if days >= least)


@lru_cache(maxsize=2)
def loop(shape: str, size: int) -> Image.Image:
    with Image.open(config.ROOT / "assets" / "streak" / f"{shape}.png") as im:
        return im.resize((size * FRAMES, size), Image.LANCZOS)


@lru_cache(maxsize=16)
def flame(shape: str, color: str, size: int, n: int = 0) -> Image.Image:
    heat, seen = loop(shape, size).crop((n * size, 0, (n + 1) * size, size)).split()
    each = [[round(between(v, *zip(HOT, shades))) for v in range(256)] for shades in zip(*COLORS[color])]
    return Image.merge("RGBA", [*(heat.point(one) for one in each), seen])


def name(days: int) -> str:
    return FLAMES[stage(days)][1]


def small(days: int, size: int) -> Image.Image:
    """The one next to a name."""
    _, _, shape, color, *_ = FLAMES[stage(days)]
    art = flame(shape, color, size)
    return art.crop(art.getbbox())


def short(coins: int) -> str:
    return f"{coins / 1000:g}K"


def ten(days: int, color: str, k: float) -> list[tuple]:
    """The ten streams they're in the middle of, with what's paid at which one."""
    start, size, out = max(0, days - 1) // 10 * 10, round(82 * k), []
    for i in range(10):
        out.append((flame("fire", color if start + i < days else "cold", size), FIRST + i * NEXT, ROW))
        if coins := streaks.reward(start + i + 1):
            out.append((sign(short(coins), 36, 110, GOLD, 6, k), FIRST + i * NEXT, ROW + 64))
    return out


def scene(days: int, line: str, k: float, n: int = 0, grow: float = 1) -> list[tuple]:
    _, _, shape, color, size, _ = FLAMES[stage(days)]
    art = flame(shape, color, round(size * k), n)
    if grow != 1:
        art = art.resize((round(art.width * grow),) * 2, Image.BILINEAR)
    return [
        (art, X, FLOOR - size * grow * .48), (sign(f"{days:,}", 190, 470, GOLD if days else LOST, 15, k), 300, 262),
        (sign("stream so far" if days == 1 else "streams in a row", 54, 500, WHITE, 8, k), 300, 384), *ten(days, color, k),
        *([(sign(line, 40, W - 60, SOFT, 6, k), W // 2, 594)] if line else []),
    ]


def who(avatar: bytes, name: str, k: float) -> list[tuple]:
    photo = face(avatar, 130, GOLD)
    return [(photo if k == 1 else photo.reduce(2), 104, 92), (sign(name, 54, 380, WHITE, 7, k, "lm", 36), 386, 92)]


def burn(avatar: bytes, name: str, days: int, line: str) -> tuple[bytes, float]:
    """It's lit, and grows with every stream until today."""
    best = stage(days)
    backs = {colors: small_rays(colors, X, 232) for *_, colors in FLAMES[min(1, best):best + 1]}
    kinds = [flame(shape, color, 200) for _, _, shape, color, *_ in FLAMES[min(1, best):best + 1]]
    always = who(avatar, name, HALF)
    film = Film(list(backs.values()), [always[0][0], always[0][0], *kinds], [WHITE, SOFT, GOLD, INK, LOST, FLASH, *COLORS["cold"][1:], *COLORS[FLAMES[best][3]][1:]])
    n = -23 - 5 * max(0, best - 1)  # so the last one is 0, which is also how the flame looks on the picture that comes after it
    for at in range(min(1, best), best + 1):
        least, colors = FLAMES[at][0], FLAMES[at][-1]
        if at == best:
            least = max(least, (days - 1) // 10 * 10 + 1)  # only the ten they're in, so the little flames light up once
        most = days if at == best else FLAMES[at + 1][0] - 1
        steps = 24 if at == best else 5
        for i in range(steps):
            done = min(1, (i + 1) / min(steps, 14))
            shown = round(least + (most - least) * (1 - (1 - done) ** 2))
            grow = between(i, (0, .6), (2, 1.08), (5, 1)) if days else 1 - .05 * (n % 8 > 3)
            bright = [(oval(440, 440, FLASH), X, 232)] if days and at == best and not i else []  # once, because flashing isn't for everyone
            film.move(backs[colors], [*bright, *scene(shown, line if at == best and i > 9 else "", HALF, n % FRAMES, grow), *always], 60)
            n += 1
    return film.done(.6)


def burning(avatar: bytes, name: str, days: int, line: str) -> bytes:
    return jpeg(place(rays(FLAMES[stage(days)][-1], X, 232), [*scene(days, line, 1), *who(avatar, name, 1)]))
