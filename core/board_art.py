"""The leaderboard as a picture: three big cards, then two columns. Drawing is slow, so call it through core.drawing."""
from functools import lru_cache

from PIL import Image, ImageDraw

from core.cards import WHITE, fit, jpeg, write
from core.game_art import face
from core.shop_art import ART, COIN, EDGE, GAP, GOLD, HEAD, INK, W, icon, price, rounded, shade, text

MEDALS = (GOLD, (203, 213, 225), (222, 138, 70))
GLOW, SOFT = (168, 85, 247), (221, 206, 255)
BIG, ROW, BETWEEN = 344, 100, 14
WIDE, HALF = (W - 2 * EDGE - 2 * GAP) // 3, (W - 2 * EDGE - GAP) // 2


@lru_cache(maxsize=16)
def card(wide: int, tall: int, edge: tuple) -> Image.Image:
    """An empty card with a colored edge."""
    out = Image.new("RGBA", (wide, tall + 7))
    out.paste(INK, (0, 7), rounded((wide, tall), 28))
    out.paste(edge, (0, 0), rounded((wide, tall), 28))
    out.paste(shade((wide - 10, tall - 10), (91, 40, 180), (49, 20, 110)), (5, 5), rounded((wide - 10, tall - 10), 24))
    return out


def name(draw, x: int, y: int, who: dict, size: int, width: int, anchor: str) -> None:
    """A long name is cut off before it gets too small to read on a phone."""
    words, f = fit(draw, who["name"], size, width, least=32)
    draw.text((x, y), words, WHITE, f, anchor=anchor, stroke_width=4, stroke_fill=INK)


def board(people: list[dict], coin: str = COIN, head: str = "leaderboard") -> bytes:
    """people: place, name, avatar, value, me. The first three get the big cards. coin goes in front of the values, if there is one."""
    rest = people[3:]
    top = HEAD + EDGE
    low = top + BIG + GAP
    lines = (len(rest) + 1) // 2
    high = low + lines * (ROW + BETWEEN) - BETWEEN + EDGE if rest else top + BIG + EDGE
    out = shade((W, high), (46, 16, 101), (17, 6, 44))
    with Image.open(ART / "shop" / f"{head}.png") as banner:
        out.paste(banner.convert("RGB"), (0, 0))
    out.paste(GOLD, (0, HEAD - 3, W, HEAD + 5))
    draw = ImageDraw.Draw(out)

    for who, medal, column in zip(people, MEDALS, (1, 0, 2)):  # first place in the middle, a step higher
        x, drop = EDGE + column * (WIDE + GAP), 0 if column == 1 else 34
        y, middle, size = top + drop, x + WIDE // 2, 150 if column == 1 else 120
        empty = card(WIDE, BIG - drop, WHITE if who["me"] else medal)
        out.paste(empty, (x, y), empty)
        photo = face(who["avatar"], size, medal)
        out.paste(photo, (middle - photo.width // 2, y + 12), photo)
        badge = y + 12 + size + 14
        draw.ellipse((middle - 29, badge - 29, middle + 29, badge + 29), fill=INK)
        draw.ellipse((middle - 24, badge - 24, middle + 24, badge + 24), fill=medal)
        text(draw, middle, badge, str(who["place"]), 36, 60, INK, 0)
        name(draw, middle, top + BIG - 108, who, 44, WIDE - 30, "mm")
        price(out, middle, top + BIG - 48, who["value"], 40, WIDE - 30, coin)

    for i, who in enumerate(rest):
        x, y = EDGE + i % 2 * (HALF + GAP), low + i // 2 * (ROW + BETWEEN)
        empty = card(HALF, ROW, WHITE if who["me"] else GLOW)
        out.paste(empty, (x, y), empty)
        text(draw, x + 54, y + ROW // 2, f"{who['place']:,}", 44, 78, SOFT)
        photo = face(who["avatar"], 56, GLOW)
        out.paste(photo, (x + 98, y + (ROW - photo.height) // 2), photo)
        name(draw, x + 196, y + 32, who, 38, HALF - 216, "lm")
        if coin:
            small = icon(coin, 32)
            out.paste(small, (x + 196, y + 56), small)
        write(draw, (x + (236 if coin else 196), y + 55), who["value"], 30, HALF - 260, GOLD)
    return jpeg(out)
