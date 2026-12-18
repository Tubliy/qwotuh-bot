"""The pictures for /ppsize: a very scientific measurement. The 8 goes down, the = come out one by one along a ruler, the D
lands, and the lab gives its verdict. Tiny ones get a magnifying glass, and a 12 goes off the end of the ruler.
Drawing is slow, so call these through core.drawing."""
import math
from functools import lru_cache

from PIL import Image, ImageDraw

from core.cards import WHITE, font, jpeg
from core.game_art import CALM, FLASH, LOSE, LOST, SOFT, STEP, WIN, Film, face, oval, place, put, rays, sign, small_rays, words
from core.shop_art import GOLD, INK, rounded

MOST = 12
VERDICTS = (
    ("Microscopic", "Scientists need a magnifying glass"), ("Tiny", "Small but brave"), ("Fun size", "It's not the size that counts"),
    ("Modest", "Humble beginnings"), ("Average", "Perfectly balanced"), ("Decent", "Nothing to complain about"), ("Solid", "Chat approves"),
    ("Impressive", "The lab is taking notes"), ("Big", "Scientists are speechless"), ("Huge", "The ruler is sweating"),
    ("Absolute unit", "Needs a bigger ruler"), ("Off the charts!", "The ruler gave up"),
)
SIZE, BASE, LEFT, PITCH = 140, 300, 95, 62  # the letters, where they stand, where the 8 starts and one = to the next
START = LEFT + 85  # where the = start, so the 0 on the ruler
RULER_TOP, RULER_TALL, MARKS = 334, 70, MOST - 1  # a 12 goes past its end
WOOD, LIT, GLASS, HANDLE, RIM = (255, 222, 120), (225, 29, 72), (186, 230, 253), (120, 53, 15), (203, 213, 225)
TINTS = [tuple(round(a * .88 + b * .12) for a, b in zip(color, GLASS)) for color in LOSE]  # the dark room through the glass, which only a 1 gets
FACE_AT, FACE = (100, 92), 110
OUT, IN = .45, .12  # when the = start coming out, and when the 8 pops up
SHRINKS, LOOKS, TINY, LENS, ZOOM = .25, .5, .28, 100, 2.4  # a 1 shrinks this long after its D, to this, and then the glass comes
TITLE = "Scientific measurement"


def mood(n: int) -> tuple:
    """The background, and the color of the verdict."""
    return (LOSE, LOST) if n <= 3 else (WIN, GOLD) if n >= 9 else (CALM, WHITE)


def times(n: int) -> dict:
    """When each part happens, in seconds."""
    gap = .11 if n <= 8 else .075
    out = OUT + n * gap
    d = out + (.75 if n <= 3 else .55 if n == MOST else .2)  # a small one makes you wait for it, and a 12 strains first
    return {"gap": gap, "out": out, "d": d, "verdict": d + .2, "end": d + (1.3 if n == 1 else .9)}


@lru_cache(maxsize=8)
def letter(ch: str, k: float, size: int = SIZE) -> Image.Image:
    """One letter of 8=D, with its left end on the left edge and the line it stands on at BASE_IN of its height."""
    f, edge = font(round(size * k * 2)), round(9 * k * 2)
    wide = round(f.getlength(ch)) + 2 * edge
    out = Image.new("RGBA", (wide, round(size * 1.3 * k * 2)), (*INK, 0))
    ImageDraw.Draw(out).text((edge, round(size * 1.05 * k * 2)), ch, WHITE, f, anchor="ls", stroke_width=edge, stroke_fill=INK)
    return out.reduce(2)


def stand(ch: str, x: float, k: float, grow: float = 1) -> tuple:
    """A letter with its left end at x on the line, made bigger or smaller from its middle."""
    art = letter(ch, k)
    x += art.width / k / 2 - 9
    if grow != 1:
        art = art.resize((max(1, round(art.width * grow)), max(1, round(art.height * grow))), Image.BILINEAR)
    return art, x, BASE - SIZE * .4


@lru_cache(maxsize=MOST + 1)
def ruler(lit: int, k: float) -> Image.Image:
    """Marks 0 to 11. The ones the measurement went past are lit."""
    edge, wide = 6, MARKS * PITCH + 44
    big = Image.new("RGBA", (round((wide + 2 * edge) * k * 2), round((RULER_TALL + 2 * edge) * k * 2)), (*INK, 0))
    s = k * 2
    big.paste(INK, (0, 0), rounded(big.size, round(16 * s)))
    big.paste(WOOD, (round(edge * s), round(edge * s)), rounded((round(wide * s), round(RULER_TALL * s)), round(12 * s)))
    draw, f = ImageDraw.Draw(big), font(round(30 * s))
    for i in range(MARKS * 2 + 1):
        x = (edge + 22 + i * PITCH / 2) * s
        long = i % 2 == 0
        draw.line([(x, edge * s), (x, (edge + (24 if long else 12)) * s)], INK if not long or i // 2 > lit or i == 0 else LIT, round(4 * s))
        if long:
            draw.text((x, (edge + 48) * s), str(i // 2), LIT if 0 < i // 2 <= lit else INK, f, anchor="mm")
    return big.reduce(2)


def ruler_at(lit: int, k: float, shake: float = 0) -> tuple:
    art = ruler(lit, k)
    return art, START - 22 - 6 + art.width / k / 2 + shake, RULER_TOP + art.height / k / 2 - 6


@lru_cache(maxsize=2)
def nobody(k: float) -> Image.Image:
    """Where the face goes, before we know whose it is."""
    size = round(FACE * k)
    out = Image.new("RGBA", (size + round(28 * k),) * 2)
    out.paste(INK, (0, 0), rounded(out.size, out.width // 2))
    out.paste(SOFT, (round(5 * k),) * 2, rounded((size + round(18 * k),) * 2, out.width // 2 - round(5 * k)))
    out.paste((49, 46, 129), (round(14 * k),) * 2, rounded((size, size), size // 2))
    ImageDraw.Draw(out).text((out.width / 2, out.height / 2), "?", WHITE, font(round(80 * k)), anchor="mm", stroke_width=round(5 * k), stroke_fill=INK)
    return out


@lru_cache(maxsize=2)
def title(k: float) -> Image.Image:
    return sign(TITLE, 54, 860, WHITE, 7, k, "lm")


def title_at(k: float) -> tuple:
    art = title(k)
    return art, FACE_AT[0] + 82 + art.width / k / 2 - 21, FACE_AT[1]


@lru_cache(maxsize=4)
def star(size: int) -> Image.Image:
    """A four pointed sparkle, for at half size."""
    big = Image.new("RGBA", (size * 2, size * 2), (*GOLD, 0))
    c, draw = size, ImageDraw.Draw(big)
    for color, reach in ((INK, size), (GOLD, size * .78)):
        thin = reach * .22
        draw.polygon([(c, c - reach), (c + thin, c - thin), (c + reach, c), (c + thin, c + thin), (c, c + reach), (c - thin, c + thin),
                      (c - reach, c), (c - thin, c - thin)], color)
    return big.reduce(4)


SPARKS = ((-70, -120, 0), (95, -95, .25), (150, 20, .5), (-40, 60, .15), (60, -160, .4), (190, -70, .1))


def sparkles(x: float, since: float, k: float) -> list[tuple]:
    out = []
    for dx, dy, late in SPARKS:
        t = since - late
        if 0 < t < .9:
            size = round(46 * math.sin(math.pi * t / .9) * k * 2)
            if size > 4:
                out.append((star(size), x + dx, BASE - 50 + dy))
    return out


@lru_cache(maxsize=2)
def glass(k: float) -> Image.Image:
    """The rim and handle of the magnifying glass. The middle is see-through, for what it shows."""
    s, r = k * 2, LENS
    big = Image.new("RGBA", (round((r * 2 + 150) * s), round((r * 2 + 150) * s)), (*INK, 0))
    draw, c = ImageDraw.Draw(big), r * s + 20 * s
    hand = [(c + (r - 8) * s * .7071, c + (r - 8) * s * .7071), (c + (r + 120) * s * .7071, c + (r + 120) * s * .7071)]
    draw.line(hand, INK, round(48 * s))
    draw.line(hand, HANDLE, round(32 * s))
    draw.ellipse((c - (r + 16) * s, c - (r + 16) * s, c + (r + 16) * s, c + (r + 16) * s), INK)
    draw.ellipse((c - (r + 9) * s, c - (r + 9) * s, c + (r + 9) * s, c + (r + 9) * s), RIM)
    draw.ellipse((c - r * s, c - r * s, c + r * s, c + r * s), (0, 0, 0, 0))
    return big.reduce(2)


def magnified(page: Image.Image, x: float, y: float, k: float) -> list[tuple]:
    """The glass over x, y on what's on the page so far, twice as big inside."""
    r, zoom = LENS * k, ZOOM
    seen = page.crop((round(x * k - r / zoom), round(y * k - r / zoom), round(x * k + r / zoom), round(y * k + r / zoom)))
    seen = seen.convert("RGB").resize((round(2 * r),) * 2, Image.BILINEAR)
    seen = Image.blend(seen, Image.new("RGB", seen.size, GLASS), .12)  # so the room through it is TINTS
    shine = Image.new("RGBA", seen.size, (*WHITE, 0))
    ImageDraw.Draw(shine).arc((r * .25, r * .25, r * 1.75, r * 1.75), 200, 250, (*WHITE, 170), max(2, round(10 * k)))
    lens = Image.new("RGBA", seen.size)
    lens.paste(seen, (0, 0), rounded(seen.size, seen.width // 2))
    lens.alpha_composite(shine)
    rim = glass(k)
    return [(lens, x, y), (rim, x - LENS - 20 + rim.width / k / 2, y - LENS - 20 + rim.height / k / 2)]


def shrink(one: tuple, f: float, x: float) -> tuple:
    """Smaller by f, toward x on the middle of the letters."""
    art, at, y = one
    return art.resize((max(1, round(art.width * f)), max(1, round(art.height * f))), Image.BILINEAR), x + (at - x) * f, y


def scene(n: int, t: float, k: float) -> tuple[str, list[tuple], tuple | None]:
    """What's there at t seconds: the background, everything on it from back to front, and where the glass is, if it's out."""
    when, art, row = times(n), [], []
    out, d = sum(1 for i in range(n) if t >= OUT + i * when["gap"]), START + n * PITCH + 4
    strain = n == MOST and when["out"] <= t < when["d"]
    shake = 7 * math.sin(t * 70) * min(1, (t - when["out"]) / .3) if strain else 0
    if n == MOST and t >= when["d"] + .15:  # it gave up
        if (fell := (t - when["d"] - .15) / .6) < 1:
            wood, x, y = ruler_at(MARKS, k)
            art.append((wood.rotate(-25 * fell, Image.BILINEAR, expand=True), x + 60 * fell, y + 520 * fell * fell))
    else:
        art.append(ruler_at(min(out, MARKS), k, shake * .5))
    art += [(nobody(k), *FACE_AT), title_at(k)]
    if t >= IN:
        pop = min(1, (t - IN) / .25)
        row.append(stand("8", LEFT + shake, k, 1 + .3 * math.sin(math.pi * pop) if pop < 1 else 1))
    for i in range(out):
        since = t - OUT - i * when["gap"]
        row.append(stand("=", START + i * PITCH + shake - 26 * max(0, 1 - since / .08), k))
    if t >= when["d"]:
        since = t - when["d"]
        row.append(stand("D", d, k, 1 + .45 * max(0, 1 - since / .12) - .12 * math.sin(math.pi * min(1, since / .3))))
        if n >= 9:
            art = [*([(oval(900, 900, FLASH), d + 50, BASE - 40)] if since < .08 else []), *art]
            row += sparkles(d + 50, since, k)
    middle, lens = (LEFT + d + 99) / 2, None
    if n == 1 and t >= when["d"] + SHRINKS:  # so small it needs a closer look
        f = 1 - (1 - TINY) * min(1, (t - when["d"] - SHRINKS) / .25) ** 2
        row = [shrink(one, f, middle) for one in row]
        if t >= when["d"] + LOOKS:
            slide = 1 - (1 - min(1, (t - when["d"] - LOOKS) / .4)) ** 3
            lens = (middle + (1 - slide) * 700, BASE - SIZE * .4 + (1 - slide) * 300 + 5 * math.sin((t - when["d"] - LOOKS) * 5))
    art += row
    back = "calm"
    if t >= when["verdict"]:
        since = t - when["verdict"]
        headline, line = VERDICTS[n - 1]
        back = {LOSE: "lose", WIN: "win", CALM: "calm"}[mood(n)[0]]
        art += words(headline, mood(n)[1], line, k, 124 if since < .1 else 104)
    else:
        art += words("Hmm..." if when["out"] + .2 <= t and n <= 3 else "Measuring...", WHITE, "A very scientific measurement", k)
    return back, art, lens


BACKS = {"calm": CALM, "win": WIN, "lose": LOSE}


def lay(page: Image.Image, art: list[tuple], k: float) -> Image.Image:
    """Like place, on a page k times as big as W."""
    for one, x, y in art:
        page.paste(one, (round(x * k - one.width / 2), round(y * k - one.height / 2)), one)
    return page


@lru_cache(maxsize=1)
def opening() -> Film:
    """Until the = start coming out, which is the same every time."""
    film = Film([small_rays(colors) for colors in BACKS.values()], [letter("8", .5), ruler(0, .5), ruler(5, .5), nobody(.5), glass(.5), star(30)],
                [WHITE, INK, GOLD, WOOD, LIT, SOFT, LOST, FLASH, HANDLE, RIM, *TINTS])
    for i in range(round(OUT * 1000 / STEP)):
        back, art, _ = scene(1, i * STEP / 1000, .5)
        film.move(small_rays(BACKS[back]), art)
    return film


@lru_cache(maxsize=MOST)  # all of them are drawn ahead
def measure(n: int) -> tuple[bytes, float]:
    film, when = opening().copy(), times(n)
    for i in range(round(OUT * 1000 / STEP), round(when["end"] * 1000 / STEP) + 1):
        back, art, lens = scene(n, i * STEP / 1000, .5)
        if lens:
            art += magnified(lay(small_rays(BACKS[back]).copy(), art, .5), *lens, .5)
        film.move(small_rays(BACKS[back]), art)
    return film.done(.6)


def measured(n: int, avatar: bytes | None) -> bytes:
    """The last picture, with whose it is."""
    back, art, lens = scene(n, times(n)["end"], 1)
    page = place(rays(BACKS[back]), art)
    if lens:
        place(page, magnified(page.copy(), *lens, 1))
    if avatar:
        put(page, face(avatar, FACE, SOFT), *FACE_AT)
    return jpeg(page)
