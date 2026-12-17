"""The pictures for /8ball: the ball gets shaken, rolls over from the 8 to its window, and the answer floats up in there.
Drawing is slow, so call these through core.drawing."""
import itertools
import math
from functools import lru_cache

from PIL import Image, ImageDraw

from core.cards import WHITE, font, jpeg
from core.game_art import W, Film, put
from core.shop_art import ART, INK, icon

MOODS = {"yes": ((22, 163, 74), (21, 128, 61)), "no": ((225, 29, 72), (159, 18, 57)), "maybe": ((124, 58, 237), (91, 33, 182))}
BUBBLE, ORANGE = (145, 67, 211), (255, 130, 0)  # small parts of the window
DISCS = (("eight", .576, 0), ("window", .688, 180))  # how wide on the ball, and where around it
X, Y, NEAR, FAR = W // 2, 315, 1000, 440  # the ball comes closer for the answer


def tent() -> Image.Image:
    with Image.open(ART / "ball" / "tent.png") as im:
        return im.convert("RGB")


def ball(parts: dict[str, Image.Image], size: int, turn: float) -> Image.Image:
    """turn 0 shows the 8, and 180 the window."""
    out = parts["ball"].resize((size, size), Image.BILINEAR)
    for name, wide, at in DISCS:
        angle = math.radians((turn - at + 180) % 360 - 180)
        tall = wide * math.cos(angle)
        if tall > .04:  # on this side of the ball
            put(out, parts[name].resize((round(wide * size), round(tall * size)), Image.BILINEAR),
                size / 2, size * (.5 + math.sqrt(.25 - wide * wide / 4) * math.sin(angle)))
    out.alpha_composite(parts["shine"].resize((size, size), Image.BILINEAR))
    return out


@lru_cache(maxsize=2)
def window(k: float) -> Image.Image:
    """Up close, with nothing in it yet. k is how big the page is."""
    size, page = round(NEAR * k), tent()
    parts = {name: icon.__wrapped__(f"ball/{name}.png", round(size * wide)) for name, wide in (("ball", 1), ("eight", .576), ("window", .688), ("shine", 1))}
    page = page.resize((round(page.width * k), round(page.height * k)), Image.BOX)
    put(page, ball(parts, size, 180), X * k, Y * k)
    return page


def lines(answer: str) -> tuple[list[str], float]:
    """Broken up so it can be written as big as possible, and how big that is."""
    words, f, best = answer.split(), font(100), ([], 0)
    for cuts in itertools.product(" \n", repeat=len(words) - 1):
        rows = "".join(itertools.chain(*itertools.zip_longest(words, cuts, fillvalue=""))).split("\n")
        if len(rows) < 4:
            size = min(270 / len(rows), 120, *(100 * room / f.getlength(row) for row, room in zip(rows, (410, 430, 310))))
            best = max(best, (rows, size), key=lambda b: b[1])
    return best


def die(answer: str, mood: str, k: float) -> Image.Image:
    """What floats in the ball: a triangle with the answer on it."""
    k *= 2  # twice as big first, so the edges get smooth
    side, middle = round(560 * k), 280 * k
    out = Image.new("RGBA", (side, side), (*INK, 0))
    draw, (color, shadow) = ImageDraw.Draw(out), MOODS[mood]
    for reach, round_, fill, up in ((190, 48, INK, 23), (190, 37, shadow, 23), (181, 33, color, 31)):
        reach, round_ = reach * k, round_ * k
        corners = [(middle + reach * math.cos(math.radians(a)), middle - up * k + reach * math.sin(math.radians(a))) for a in (90, 210, 330)]
        draw.polygon(corners, fill)
        draw.line([*corners, corners[0]], fill, round(round_ * 2))
        for x, y in corners:
            draw.ellipse([x - round_, y - round_, x + round_, y + round_], fill)
    rows, size = lines(answer)
    rows, f = [(row, (245 + (i - (len(rows) - 1) / 2) * size) * k) for i, row in enumerate(rows)], font(round(size * k))
    for edge in (3, 6, 9, 11):  # one thick edge would leave dots in the holes of letters
        for row, y in rows:
            draw.text((middle, y), row, INK, f, anchor="mm", stroke_width=edge * k, stroke_fill=INK)
    for row, y in rows:
        draw.text((middle, y), row, WHITE, f, anchor="mm")
    return out.reduce(2)


@lru_cache(maxsize=1)
def shaking() -> tuple[Film, Image.Image]:
    """Everything until the answer comes, which is the same every time, and the window it comes up in."""
    shakes, rolls, back = 27, 26, tent().reduce(2)
    parts = {name: icon.__wrapped__(f"ball/{name}.png", 500) for name in ("ball", "eight", "window", "shine")}
    eight, glass, near = ball(parts, FAR // 2, 0), ball(parts, FAR // 2, 180), window(.5)
    film = Film([back, near], [eight, glass, *(die("Yes", mood, .25) for mood in MOODS)], [WHITE, INK, BUBBLE, ORANGE, *(c for pair in MOODS.values() for c in pair)])
    for i in range(shakes + 7):  # and then it hangs still for a moment
        t, hard = i * .6, math.sin(math.pi * min(1, i / shakes))
        turned = eight.rotate(18 * hard * math.sin(t * 2.1 + .5), Image.BILINEAR) if i < shakes else eight
        film.move(back, [(turned, X + 104 * hard * math.sin(t * 2.1), Y - 32 * hard * abs(math.sin(t * 1.3)))])
    for i in range(rolls):
        t = (i + 1) / rolls
        size = FAR + (NEAR - FAR) * t * t * (3 - 2 * t)
        film.move(back, [(ball(parts, round(size / 2), 540 * (1 - (1 - t) ** 3)), X, Y)])  # one and a half times around
    film.move(near, [], 250)
    return film, near


@lru_cache(maxsize=10)  # there are ten answers, so all of them are ready
def shake(answer: str, mood: str) -> tuple[bytes, float]:
    start, near = shaking()
    film, art, rises = start.copy(), die(answer, mood, .5), 26
    for i in range(rises):  # it gets bigger and clearer on its way up
        t = (i + 1) / rises
        up = 1 - (1 - t) ** 2
        size = round(art.width * (.55 + .45 * up))
        rising = art.resize((size, size), Image.BILINEAR).rotate(24 * (1 - t) * math.cos(t * 9), Image.BILINEAR) if t < 1 else art
        if up < .98:
            rising.putalpha(rising.getchannel("A").point(lambda v, up=up: round(v * up)))
        film.move(near, [(rising, X, Y + 60 * (1 - up))])
    return film.done(.7)


def shaken(answer: str, mood: str) -> bytes:
    page = window(1).copy()
    put(page, die(answer, mood, 1), X, Y)
    return jpeg(page)
