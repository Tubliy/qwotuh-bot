"""What people buy in the shop for everyone to see: a pie in someone's face, and fireworks with their own words.
Drawing is slow, so call these through core.drawing."""
import math
from functools import lru_cache

from PIL import Image, ImageDraw

from core.cards import WHITE, jpeg
from core.game_art import CALM, FLASH, H, HALF, SOFT, W, WIN, Film, between, face, oval, place, rays, sign, small_rays
from core.shop_art import GOLD, INK, icon

TIME = 40  # milliseconds a frame stays

# --- a pie in the face ---
SPOTS = (200, 250, 190), (850, 250, 260)  # who throws and who it's meant for: the middle of the picture, and how big
HAND = 345, 300  # where the pie is held
WIND, FLY, MESS = .5, .44, 1.5  # seconds: pulling back, in the air, and how long the cream slides down
CREAM = (250, 248, 255)


def people(photos: list[Image.Image], moved: dict | None = None) -> list[tuple]:
    """moved: how far someone is pushed aside, and how they lean."""
    out = []
    for i, ((x, y, _), photo) in enumerate(zip(SPOTS, photos)):
        aside, lean = (moved or {}).get(i, (0, 0))
        out.append((photo.rotate(lean, Image.BICUBIC) if lean else photo, x + aside, y))
    return out


def labels(names: list[str], k: float) -> list[tuple]:
    return [(sign(name, 52, 376, WHITE, 8, k, least=36), x, 432) for (x, *_), name in zip(SPOTS, names)]


def splat(size: int, k: float) -> Image.Image:
    return icon("pie/splat.png", 2 * round(size * k / 2))


def path(hit: int, t: float) -> tuple[float, float]:
    """Where the pie is. t goes from 0 to 1. When it slips it goes up and comes down on whoever threw it."""
    (x, y), (to, floor, _) = HAND, SPOTS[hit]
    return x + (to - x) * t, y + (floor - y) * t - (120 if hit else 330) * math.sin(math.pi * t)


def ending(hit: int, k: float, size: int = 150) -> tuple:
    return sign("SPLAT!" if hit else "OOPS!", size, W - 80, GOLD, 14, k), W // 2, 545


def pie(avatars: list[bytes], names: list[str], hit: int) -> tuple[bytes, float]:
    """hit is who gets it in the face: 1 for who it was meant for, 0 if it slipped."""
    calm, win = small_rays(CALM), small_rays(WIN)
    photos = [face(avatar, size, ring).reduce(2) for avatar, (*_, size), ring in zip(avatars, SPOTS, (GOLD, WHITE))]
    held, flying, (x, y, wide) = icon("shop/pie.png", 80), icon("pie/flying.png", 96), SPOTS[hit]
    film = Film([calm, win], [*photos, held, flying, splat(wide, HALF)], [WHITE, GOLD, INK, FLASH, CREAM])
    named = labels(names, HALF)
    before = [*named, (sign("Incoming...", 92, W - 80, SOFT, 11, HALF), W // 2, 550)]
    for i in range(round(WIND * 1000 / TIME)):
        t = i * TIME / 1000 / WIND
        pull = math.sin(math.pi / 2 * t)
        film.move(calm, [*before, *people(photos, {0: (-26 * pull, 12 * pull)}),
                         (held.rotate(34 * pull, Image.BILINEAR, expand=True), HAND[0] - 70 * pull, HAND[1] + 30 * pull)])
    steps = round(FLY * 1000 / TIME * (1 if hit else 1.6))
    for i in range(steps):
        t = i / steps
        (ax, ay), (bx, by) = path(hit, t), path(hit, t + .02)
        lean = -math.degrees(math.atan2(by - ay, bx - ax))
        film.move(calm, [
            *before, *people(photos, {0: (round(22 * (1 - t)), -8)}), (flying.rotate(lean, Image.BICUBIC, expand=True), ax, ay)], TIME)
    side = 1 if hit else -1
    for i in range(round(MESS * 1000 / TIME)):
        t = i * TIME / 1000
        back = between(t, (0, 30), (.08, 60), (.35, 0))  # knocked back, then upright again
        size = round(wide * between(t, (0, .7), (.08, 1.6), (.2, 1.34)) / 4) * 4
        drops = [(oval(*[round(between(t, (0, 40), (.5, 12)))] * 2, CREAM),
                  x + math.cos(a) * t * 900, y + math.sin(a) * t * 800 + 900 * t * t) for a in (n * math.tau / 9 + .3 for n in range(9))] if t < .55 else []
        film.move(win, [
            *([(oval(420, 420, FLASH), x, y)] if i == 0 else []),
            *people(photos, {hit: (back * side, -back / 5 * side)}),
            (splat(size, HALF), x + back * side, y + 10 + round(26 * min(1, t / MESS))), *drops, *named,
            *([ending(hit, HALF, round(between(t, (.12, 90), (.24, 180), (.36, 150)) / 6) * 6)] if t >= .12 else []),
        ], TIME)
    return film.done(.7)


def pied(avatars: list[bytes], names: list[str], hit: int) -> bytes:
    photos, (x, y, wide) = [face(avatar, size, ring) for avatar, (*_, size), ring in zip(avatars, SPOTS, (GOLD, WHITE))], SPOTS[hit]
    return jpeg(place(rays(WIN), [*people(photos), (splat(round(wide * 1.34), 1), x, y + 36), *labels(names, 1), ending(hit, 1)]))


# --- fireworks ---
PINK, BLUE, VIOLET, ORANGE, YELLOW = (255, 72, 176), (56, 208, 255), (186, 104, 255), (255, 140, 48), (255, 220, 70)
SKY = (12, 9, 44), (20, 13, 64), (31, 18, 88), (45, 24, 112), (62, 31, 134)
HOUSES = 92, 138, 70, 112, 160, 84, 126, 60, 148, 104, 78, 132, 96, 152, 72  # how high each one is
SHOW = (  # each rocket: when it starts, where it bursts, how big, and its color
    (0, 230, 200, 190, PINK), (.12, 890, 170, 210, BLUE), (.45, 560, 160, 230, YELLOW), (.75, 150, 330, 170, ORANGE), (.9, 980, 340, 190, VIOLET),
    (1.4, 330, 130, 180, BLUE), (1.65, 800, 130, 190, PINK), (2.0, 120, 250, 190, VIOLET), (2.15, 1010, 260, 190, YELLOW),
    (2.65, 170, 130, 200, PINK), (2.7, 950, 130, 200, BLUE), (2.75, 360, 290, 150, YELLOW), (2.8, 770, 300, 150, ORANGE), (2.85, 60, 390, 130, BLUE), (2.85, 1060, 390, 130, VIOLET),
)
RISE, GLOW = .35, 1.0  # seconds: on its way up, and until it's gone
ENTER, LASTS = 1.2, 3.65  # when the face comes, and how long it all goes on
LAST = LASTS - .05  # the still is how the sky looked then


@lru_cache(maxsize=1)
def night() -> Image.Image:
    page = Image.new("RGB", (W, H))
    draw, band, wide = ImageDraw.Draw(page), H / len(SKY), W / len(HOUSES)
    for i, color in enumerate(SKY):
        draw.rectangle((0, round(i * band), W, H), color)
    for n in range(46):  # stars, always in the same places
        x, y, r = n * n * 59 % 1103, (n * n * 37 + n * 83) % 409, 1.5 + n % 3
        draw.ellipse((x - r, y - r, x + r, y + r), (190, 180, 235))
    for i, tall in enumerate(HOUSES):
        left = round(i * wide)
        draw.rectangle((left, H - tall, round(left + wide), H), (9, 6, 30))
        for n in range(tall // 30 * 3):  # some windows are lit
            if n * 7 % 11 in (1, 4, 5) and (top := H - tall + 14 + n // 3 * 28) < H - 12:
                draw.rectangle((left + 12 + n % 3 * 20, top, left + 22 + n % 3 * 20, top + 13), (255, 214, 102))
    return page


def burst(t: float, size: int, color: tuple, k: float) -> Image.Image:
    """One firework, t from 0 to 1: the sparks shoot out, slow down, sink a little and burn out."""
    s = k * 2
    far, middle = size * (1 - (1 - t) ** 3), (size + 40) * s
    out = Image.new("RGBA", (round(middle * 2),) * 2, (*color, 0))
    draw, thick = ImageDraw.Draw(out), 19 * (1 - t) ** .6 + 2
    light = tuple(c + (255 - c) * 2 // 3 for c in color)
    for ring, many, shade in ((1, 18, color), (.58, 12, light)):
        tail = far * ring * (.35 + .55 * t)  # nothing is left of a spark where it came from
        for n in range(many):
            a = math.tau * (n + (ring < 1) / 2) / many
            (x, y), (fx, fy) = ((middle + r * math.cos(a) * s, middle + (r * math.sin(a) + 34 * t * t) * s) for r in (tail, far * ring))
            r = thick * s / 2
            draw.line((x, y, fx, fy), shade, round(r * 1.1))
            draw.ellipse((fx - r, fy - r, fx + r, fy + r), WHITE if ring == 1 and t < .35 else shade)
    return out.reduce(2)


def sky(t: float, k: float) -> list[tuple]:
    """Every rocket and burst there is at this moment."""
    out = []
    for start, x, y, size, color in SHOW:
        now = t - start
        if 0 <= now < RISE:
            up = 1 - (1 - now / RISE) ** 2
            out.append((oval(*(round(d * k * 2) for d in (12, 60)), (255, 236, 170)), x, H + 40 - (H + 40 - y) * up))
        elif RISE <= now < RISE + GLOW:
            out.append((burst((now - RISE) / GLOW, size, color, k), x, y))
    return out


def star(photo: Image.Image, words: str, line: str, k: float, size: int = 112) -> list[tuple]:
    return [(photo, W // 2, 208), (sign(words, size, W - 90, GOLD, 14, k, least=40), W // 2, 432), (sign(line, 44, W - 120, SOFT, 7, k), W // 2, 530)]


def fireworks(avatar: bytes, words: str, line: str) -> tuple[bytes, float]:
    back, photo = night().reduce(2), face(avatar, 230, GOLD).reduce(2)
    film = Film([back], [photo, *(burst(.4, 120, color, HALF) for color in (PINK, BLUE, VIOLET, ORANGE, YELLOW))],
                [GOLD, INK, SOFT, WHITE, PINK, BLUE, VIOLET, ORANGE, YELLOW])
    for i in range(round(LASTS * 1000 / 50)):
        t = i * .05
        here = []
        if t >= ENTER:
            grow = round(between(t, (ENTER, .3), (ENTER + .15, 1.15), (ENTER + .3, 1)) * photo.width / 2) * 2
            here = star(photo if grow == photo.width else photo.resize((grow, grow), Image.BILINEAR), words, line if t > ENTER + .3 else "", HALF,
                        round(between(t, (ENTER, 60), (ENTER + .15, 136), (ENTER + .3, 112)) / 4) * 4)
        film.move(back, [*sky(t, HALF), *here], 50)
    return film.done(1.2)


def lit(avatar: bytes, words: str, line: str) -> bytes:
    return jpeg(place(night().copy(), [*sky(LAST, 1), *star(face(avatar, 230, GOLD), words, line, 1)]))
