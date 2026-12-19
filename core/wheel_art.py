"""The wheel for /daily. It really has one slice for each amount, all the same size.
Drawing is slow, so call these through core.drawing."""
import math
from functools import lru_cache

from PIL import Image, ImageDraw

from core.cards import WHITE, jpeg
from core.game_art import CALM, FLASH, HALF, SOFT, WIN, Film, between, face, oval, place, rays, sign, small_rays
from core.shop_art import GOLD, INK, icon

# Clockwise from the pointer. Big and small ones take turns
SLICES = (
    (6_000, GOLD), (1_000, (59, 130, 246)), (3_500, (236, 72, 153)), (2_000, (20, 184, 166)),
    (5_000, (239, 68, 68)), (2_500, (168, 85, 247)), (4_000, (34, 197, 94)), (3_000, (249, 115, 22)),
)
PRIZES = tuple(amount for amount, _ in SLICES)
EACH = 360 / len(SLICES)
AT, R, RIM = (824, 335), 244, 26  # the middle of the wheel, how far it is to the edge, and the ring with the lights around that
LEFT = 254  # the middle of the words
PIN = (244, 63, 94)
UNLIT = (214, 120, 10)
BACK, SPIN = .3, 3.2  # seconds: it's pulled back a bit, and then it goes
TURNS = 3
NEAR = .27  # how far from the middle of the slice it can stop. Any further and the pointer would be on a peg


@lru_cache(maxsize=3)
def disc(k: float, numbers: bool = True) -> Image.Image:
    """The part that turns, with the first slice at the pointer. That's at the top, so the number there is upright.
    The numbers are short and far out, where a slice is wide, so there's always room between them."""
    s = k * 2
    middle = round(R * s)
    out = Image.new("RGBA", (middle * 2, middle * 2), (*INK, 0))
    draw = ImageDraw.Draw(out)
    edges = [math.radians(EACH * (i - .5) - 90) for i in range(len(SLICES))]
    for i, (_, color) in enumerate(SLICES):
        draw.pieslice((0, 0, middle * 2 - 1, middle * 2 - 1), EACH * (i - .5) - 90, EACH * (i + .5) - 90, color)
    for a in edges:
        draw.line((middle, middle, middle + middle * math.cos(a), middle + middle * math.sin(a)), INK, round(7 * s))
    for a in edges:  # the pegs that the pointer clicks on
        x, y = (middle + (R - 13) * s * f(a) for f in (math.cos, math.sin))
        for r, color in ((11, INK), (6.5, WHITE)):
            draw.ellipse((x - r * s, y - r * s, x + r * s, y + r * s), color)
    for i, amount in enumerate(PRIZES if numbers else ()):
        number = sign(f"{amount / 1000:g}K", 66, 96, WHITE, 8, s).rotate(-EACH * i, Image.BICUBIC, expand=True)
        a = math.radians(EACH * i - 90)
        out.alpha_composite(number, tuple(round(middle + 174 * s * f(a) - side / 2) for f, side in zip((math.cos, math.sin), number.size)))
    return out.reduce(2)


@lru_cache(maxsize=1)
def smeared() -> Image.Image:
    """For at half size, when it turns too fast to read."""
    out = sharp = disc(HALF, False)
    for n in range(1, 20):
        out = Image.blend(out, sharp.rotate(-n * 1.5, Image.BILINEAR), 1 / (n + 1))
    return out


def lit(slot: int, k: float) -> Image.Image:
    """Only this slice still has its colors."""
    sharp = disc(k)
    out, only = Image.blend(sharp, Image.new("RGBA", sharp.size, (*INK, 255)), .62), Image.new("L", sharp.size)
    out.putalpha(sharp.getchannel("A"))
    ImageDraw.Draw(only).pieslice((0, 0, sharp.width - 1, sharp.height - 1), EACH * (slot - .5) - 90, EACH * (slot + .5) - 90, 255)
    out.paste(sharp, (0, 0), only)
    return out


def ring(page: Image.Image, k: float) -> Image.Image:
    """The gold ring that stays still."""
    s = k * 2
    far = R + RIM + 8
    art = Image.new("RGBA", (round(far * 2 * s),) * 2, (*INK, 0))
    draw = ImageDraw.Draw(art)
    for r, color in ((far, INK), (R + RIM, GOLD), (R + RIM - 7, (250, 165, 15)), (R + 7, INK)):
        draw.ellipse(((far - r) * s, (far - r) * s, (far + r) * s - 1, (far + r) * s - 1), color)
    art = art.reduce(2)
    page.paste(art, (round(AT[0] * k - art.width / 2), round(AT[1] * k - art.height / 2)), art)
    return page


@lru_cache(maxsize=4)
def lamps(on: int, k: float) -> Image.Image:
    """Every other light is on, and they take turns."""
    s, far = k * 2, R + RIM
    out = Image.new("RGBA", (round(far * 2 * s),) * 2, (*UNLIT, 0))
    draw = ImageDraw.Draw(out)
    for n in range(24):
        a = math.tau * (n + .5) / 24
        x, y = (far + (R + RIM / 2 + 1) * f(a) for f in (math.cos, math.sin))
        draw.ellipse(((x - 8) * s, (y - 8) * s, (x + 8) * s, (y + 8) * s), FLASH if n % 2 == on else UNLIT)
    return out.reduce(2)


@lru_cache(maxsize=2)
def pointer(k: float) -> Image.Image:
    """It sits in the middle of this picture, so it can be turned around that."""
    s = k * 3
    out = Image.new("RGBA", (round(240 * s),) * 2, (*INK, 0))
    draw, c = ImageDraw.Draw(out), 120 * s
    for r, tip, color in ((34, 70, INK), (25, 53, PIN)):
        draw.ellipse((c - r * s, c - r * s, c + r * s, c + r * s), color)
        draw.polygon([(c - r * s * .97, c + r * s * .25), (c + r * s * .97, c + r * s * .25), (c, c + tip * s)], color)
    draw.ellipse((c - 10 * s, c - 10 * s, c + 10 * s, c + 10 * s), WHITE)
    return out.reduce(3)


def wheel(art: Image.Image, turned: float, k: float, how: Image.Resampling = Image.BICUBIC) -> list[tuple]:
    """turned is how many degrees, clockwise. The pegs push the pointer aside when they come by."""
    by = (turned / EACH + .5) % 1  # how far the last peg is past the pointer, where 1 is the next one
    push = between(by, (0, 4), (.1, 26), (.16, -5), (.22, 0))
    point, hub = pointer(k), icon("games/qcoin.png", round(150 * k))
    return [(art.rotate(-turned, how), *AT), (hub, *AT),
            (point.rotate(push, Image.BILINEAR) if push else point, AT[0], AT[1] - R - RIM - 12)]


def who(photo: Image.Image, name: str, k: float) -> list[tuple]:
    return [(photo, LEFT, 222), (sign(name, 62, 480, WHITE, 9, k, least=36), LEFT, 378)]


def ended(amount: int, total: int, line: str, k: float, size: int = 130) -> list[tuple]:
    top = amount == max(PRIZES)
    return [(sign("TOP PRIZE!" if top else "DAILY SPIN", 76, 490, GOLD if top else WHITE, 11, k), LEFT, 66),
            (sign(f"+{total:,}", size, 500, GOLD, 14, k), LEFT, 480), (sign(line, 42, 500, SOFT, 6, k), LEFT, 588)]


def stop(slot: int, off: float) -> float:
    """Where it ends, in degrees. off is how far from the middle of the slice, in slices."""
    return 360 * TURNS - EACH * (slot - off)


def spin(avatar: bytes, name: str, amount: int, off: float, line: str) -> tuple[bytes, float]:
    slot, photo = PRIZES.index(amount), face(avatar, 190, GOLD).reduce(2)
    calm, win = (ring(small_rays(colors, *AT).copy(), HALF) for colors in (CALM, WIN))
    sharp, bright, coin, end = disc(HALF), lit(slot, HALF), icon("games/qcoin.png", 37), stop(slot, off)
    film = Film([calm, win], [photo, photo, sharp, bright, coin], [WHITE, SOFT, GOLD, INK, FLASH, PIN, UNLIT, *(color for _, color in SLICES[1:])])
    words = [(sign("DAILY SPIN", 76, 490, WHITE, 11, HALF), LEFT, 66), *who(photo, name, HALF), (sign("What will it be?", 50, 500, SOFT, 7, HALF), LEFT, 490)]
    before, time = 0.0, 50
    for n in range(round((BACK + SPIN) * 1000 / time) + 1):
        t = n * time / 1000
        turned = -14 * math.sin(math.pi / 2 * t / BACK) if t < BACK else -14 + (end + 14) * (1 - (1 - min(1, (t - BACK) / SPIN)) ** 3)
        fast = turned - before > 12
        film.move(calm, [*words, (lamps(n // 4 % 2, HALF), *AT), *wheel(
            smeared() if fast else sharp, turned, HALF, Image.NEAREST if fast else Image.BILINEAR)], time)
        before = turned
    film.times[-1] += 300
    still = wheel(bright, end, HALF)
    for i in range(18):
        done = min(1, (i + 1) / 11)
        rain = [(coin, 44 + n * 112, (i * 46 + n * 271) % 760 - 70) for n in range(5)]
        film.move(win, [
            *(rain if i else [(oval(560, 560, FLASH), LEFT, 222)]), *who(photo, name, HALF),
            *ended(amount, round(amount * (1 - (1 - done) ** 2)), line if done == 1 else "", HALF, round(between(i, (10, 130), (11, 150), (13, 130)))),
            (lamps(i // 3 % 2, HALF), *AT), *still], 50)
    return film.done(.6)


def spun(avatar: bytes, name: str, amount: int, off: float, line: str) -> bytes:
    slot = PRIZES.index(amount)
    return jpeg(place(ring(rays(WIN, *AT), 1), [
        *who(face(avatar, 190, GOLD), name, 1), *ended(amount, amount, line, 1), (lamps(1, 1), *AT), *wheel(lit(slot, 1), stop(slot, off), 1)]))
