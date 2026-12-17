"""The shop's pages as pictures. Names and prices come from the shop itself, so a picture can't show an old price.
Drawing is slow, so call these through core.drawing."""
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw

from core import config
from core.cards import WHITE, fit, jpeg

W, H, HEAD, EDGE, GAP = 1200, 1080, 350, 30, 22
NAME, NOTE = 46, 32  # a phone shows the page at about a quarter of its size, so nothing smaller than this
ART = config.ROOT / "assets"
INK, GOLD = (16, 6, 40), (255, 205, 40)
COIN, DIAMOND = "games/qcoin.png", "games/diamond.png"


@lru_cache(maxsize=24)  # about what one picture needs, because hosts have little memory
def icon(path: str, size: int) -> Image.Image:
    with Image.open(ART / path) as im:
        return im.convert("RGBA").resize((size, size), Image.LANCZOS)


@lru_cache(maxsize=32)
def corner(radius: int) -> Image.Image:
    """The left top one, drawn bigger first, so it's smooth."""
    out = Image.new("L", (radius * 3, radius * 3))
    ImageDraw.Draw(out).ellipse((0, 0, radius * 6 - 1, radius * 6 - 1), 255)
    return out.reduce(3)


def rounded(size: tuple[int, int], radius: int) -> Image.Image:
    (wide, tall), radius = size, min(radius, size[0] // 2, size[1] // 2)
    mask, one = Image.new("L", size, 255), corner(radius)
    for x, turned in ((0, one), (wide - radius, one.transpose(Image.Transpose.FLIP_LEFT_RIGHT))):
        mask.paste(turned, (x, 0))
        mask.paste(turned.transpose(Image.Transpose.FLIP_TOP_BOTTOM), (x, tall - radius))
    return mask


def shade(size: tuple[int, int], top, bottom) -> Image.Image:
    """Top color to bottom color."""
    return Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), Image.linear_gradient("L").resize(size))


def text(
    draw, x: int, y: int, words: str, size: int, width: int, color=WHITE, edge: float | None = None, least: int = 20, anchor: str = "mm",
) -> None:
    """Centered on x, y, or from there with another anchor."""
    words, f = fit(draw, words, size, width, least)
    draw.text((x, y), words, color, f, anchor=anchor, stroke_width=max(3, f.size // 9) if edge is None else edge, stroke_fill=INK)


def price(page: Image.Image, x: int, y: int, amount: str, size: int, width: int, coin: str = COIN) -> None:
    """A gold pill, centered on x, y. coin is the little picture in it, and can be empty."""
    draw = ImageDraw.Draw(page)
    amount, f = fit(draw, amount, size, width - (size + 34 if coin else 24))
    wide = round(draw.textlength(amount, f)) + (size + 34 if coin else 28)
    tall = round(size * 1.35)
    left, top = x - wide // 2, y - tall // 2
    page.paste(INK, (left - 5, top - 5), rounded((wide + 10, tall + 12), tall // 2 + 5))
    page.paste(shade((wide, tall), (255, 222, 89), (250, 165, 15)), (left, top), rounded((wide, tall), tall // 2))
    if coin:
        face = icon(coin, size)
        page.paste(face, (left + 8, y - size // 2), face)
    draw.text((left + (size + 14 if coin else 14), y), amount, INK, f, anchor="lm")


def page(cards: list[dict], columns: int, glow: tuple[int, int, int]) -> bytes:
    """cards: picture, name, price, note, on. Two rows under the header."""
    out = shade((W, H), (46, 16, 101), (17, 6, 44))
    with Image.open(ART / "shop" / "header.png") as head:
        out.paste(head.convert("RGB"), (0, 0))
    out.paste(glow, (0, HEAD - 3, W, HEAD + 5))
    wide = (W - 2 * EDGE - (columns - 1) * GAP) // columns
    tall = (H - HEAD - 2 * EDGE - GAP + 4) // 2
    mask, inner = rounded((wide, tall), 30), rounded((wide - 10, tall - 10), 26)
    face = shade((wide - 10, tall - 10), (91, 40, 180), (49, 20, 110))
    light = Image.radial_gradient("L").resize((wide - 10, tall - 10))  # a soft glow behind the icon
    face = Image.composite(face, Image.blend(face, Image.new("RGB", face.size, glow), .45), light.point(lambda v: min(255, v * 2)))
    small = columns > 3
    for i, card in enumerate(cards):
        x, y = EDGE + i % columns * (wide + GAP), HEAD + EDGE + i // columns * (tall + GAP)
        out.paste(INK, (x, y + 7), mask)
        out.paste(glow if card["on"] else (90, 84, 110), (x, y), mask)
        out.paste(face if card["on"] else face.convert("L").convert("RGB"), (x + 5, y + 5), inner)
        size, middle = (168 if small else 150), x + wide // 2
        art = icon(card["picture"], size)
        out.paste(art, (middle - size // 2, y + (18 if small else 12)), art if card["on"] else ImageChops.multiply(
            art.getchannel("A"), Image.new("L", art.size, 110)))
        draw = ImageDraw.Draw(out)
        if small:
            text(draw, middle, y + 216, card["name"], 40, wide - 24)
            price(out, middle, y + 276, card["price"], 44, wide - 20)
        else:
            text(draw, middle, y + 188, card["name"], NAME, wide - 30)
            text(draw, middle, y + 230, card["note"], NOTE, wide - 30, (221, 206, 255), 4)
            price(out, middle, y + 282, card["price"], 42, wide - 30, COIN if card["on"] else "")
    return jpeg(out)
