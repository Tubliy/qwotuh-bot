"""The pictures for /8ball: the ball gets shaken, rolls over from the 8 to its window, and the answer floats up in there.
Drawing is slow, so call these through core.drawing."""
import io
import itertools
import math

from PIL import Image, ImageDraw

from core.cards import WHITE, font, png
from core.game_art import W, Film, put
from core.shop_art import ART, INK, icon

MOODS = {"yes": ((22, 163, 74), (21, 128, 61)), "no": ((225, 29, 72), (159, 18, 57)), "maybe": ((124, 58, 237), (91, 33, 182))}
BUBBLE, ORANGE = (145, 67, 211), (255, 130, 0)  # small parts of the window
DISCS = (("eight", .576, 0), ("window", .688, 180))  # how wide on the ball, and where around it
X, Y, NEAR, FAR = W // 2, 315, 1000, 440  # the ball comes closer for the answer


def tent(width: int) -> Image.Image:
    with Image.open(ART / "ball" / "tent.png") as im:
        return im.convert("RGB").resize((width, width * 9 // 16), Image.LANCZOS)


def part(name: str, wide: int, tall: int) -> Image.Image:
    """Every frame needs another size. Only one small copy stays in memory, which is enough for the animation."""
    path = f"ball/{name}.png"
    return icon(path, 500).resize((wide, tall), Image.BILINEAR) if wide <= 500 else icon.__wrapped__(path, wide)


def ball(size: int, turn: float) -> Image.Image:
    """turn 0 shows the 8, and 180 the window."""
    out = part("ball", size, size)
    for name, wide, at in DISCS:
        angle = math.radians((turn - at + 180) % 360 - 180)
        tall = wide * math.cos(angle)
        if tall > .04:  # on this side of the ball
            put(out, part(name, round(wide * size), round(tall * size)), size / 2, size * (.5 + math.sqrt(.25 - wide * wide / 4) * math.sin(angle)))
    out.alpha_composite(part("shine", size, size))
    return out


def window(width: int) -> Image.Image:
    """Up close, with nothing in it yet."""
    page = tent(width)
    put(page, ball(NEAR * width // W, 180), X * width / W, Y * width / W)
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


def die(answer: str, mood: str) -> Image.Image:
    """What floats in the ball: a triangle with the answer on it."""
    out = Image.new("RGBA", (1120, 1120), (*INK, 0))  # twice as big, so the edges get smooth
    draw, (color, shadow) = ImageDraw.Draw(out), MOODS[mood]
    for reach, round_, fill, up in ((380, 96, INK, 46), (380, 74, shadow, 46), (362, 66, color, 62)):
        corners = [(560 + reach * math.cos(math.radians(a)), 560 - up + reach * math.sin(math.radians(a))) for a in (90, 210, 330)]
        draw.polygon(corners, fill)
        draw.line([*corners, corners[0]], fill, round_ * 2)
        for x, y in corners:
            draw.ellipse([x - round_, y - round_, x + round_, y + round_], fill)
    rows, size = lines(answer)
    rows, f = [(row, 490 + (i - (len(rows) - 1) / 2) * size * 2) for i, row in enumerate(rows)], font(round(size * 2))
    for edge in range(4, 23, 2):  # one thick edge would leave dots in the holes of letters
        for row, y in rows:
            draw.text((560, y), row, INK, f, anchor="mm", stroke_width=edge, stroke_fill=INK)
    for row, y in rows:
        draw.text((560, y), row, WHITE, f, anchor="mm")
    return out.resize((560, 560), Image.LANCZOS)


def answered(page: Image.Image, art: Image.Image, up: float = 1, lean: float = 0) -> Image.Image:
    """`up` is how far the answer has come up: it gets bigger and clearer."""
    scale = page.width / W
    page, size = page.copy(), round(art.width * scale * (.55 + .45 * up))
    art = art.resize((size, size), Image.LANCZOS)
    if up < 1:
        art = art.rotate(lean, Image.BICUBIC)
        art.putalpha(art.getchannel("A").point(lambda v: round(v * up)))
    put(page, art, X * scale, (Y + 60 * (1 - up)) * scale)
    return page


def shake(answer: str, mood: str) -> tuple[bytes, float]:
    shakes, rolls, rises, back = 16, 18, 14, tent(W // 2)
    eight, glass, art = ball(FAR // 2, 0), ball(FAR // 2, 180), die(answer, mood)
    film = Film([back], [eight, glass, glass, art, art], [WHITE, INK, BUBBLE, ORANGE, *MOODS[mood]])
    for i in range(shakes + 5):  # and then it hangs still for a moment
        page, hard = back.copy(), math.sin(math.pi * min(1, i / shakes))
        put(page, eight.rotate(18 * hard * math.sin(i * 2.1 + .5), Image.BICUBIC), X / 2 + 52 * hard * math.sin(i * 2.1), Y / 2 - 16 * hard * abs(math.sin(i * 1.3)))
        film.add(page)
    for i in range(rolls):
        t, page = (i + 1) / rolls, back.copy()
        size = FAR + (NEAR - FAR) * t * t * (3 - 2 * t)
        put(page, ball(round(size / 2), 540 * (1 - (1 - t) ** 3)), X / 2, Y / 2)  # one and a half times around
        film.add(page)
    near = window(W // 2)
    film.add(near, 250)
    for i in range(rises):
        t = (i + 1) / rises
        film.add(answered(near, art, 1 - (1 - t) ** 2, 24 * (1 - t) * math.cos(t * 9)), 60)
    return film.done(.4)


def shaken(answer: str, mood: str) -> io.BytesIO:
    return png(answered(window(W), die(answer, mood)))
