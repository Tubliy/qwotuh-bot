"""Welcome and rank pictures. Drawing is slow, so call these through core.drawing."""
import io
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from core import config

W, H = 1000, 320
WHITE, SOFT, DARK = (255, 255, 255), (221, 214, 254), (24, 10, 56)
STYLES = {  # for the rank card, from the shop: the name and the color of the bar. The picture behind it is in assets/cards
    "galaxy": ("Galaxy", (196, 130, 255)), "fire": ("Fire", (255, 140, 30)), "gold": ("Gold", (255, 205, 40)),
    "ocean": ("Ocean", (70, 205, 255)), "blossom": ("Blossom", (255, 130, 190)), "neon": ("Neon city", (0, 235, 245)),
}


@lru_cache(maxsize=64)
def font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(config.ROOT / "assets" / "fonts" / "FredokaOne-Regular.ttf", size)


PLAIN = str.maketrans("‘’“”–—", "''\"\"--")  # what phones make of those


def printable(name: str, fallback: str) -> str:
    """Display names can hold symbols this font can't draw. Usernames never do."""
    plain = name.strip()
    return plain if plain and all(32 <= ord(c) < 127 for c in plain) else fallback


def fit(draw: ImageDraw.ImageDraw, text: str, size: int, width: int, least: int = 20) -> tuple[str, ImageFont.FreeTypeFont]:
    while size > least and draw.textlength(text, font(size)) > width:
        size -= 2
    while len(text) > 1 and draw.textlength(text, font(size)) > width:
        text = text[:-2].rstrip() + "…"
    return text, font(size)


def write(draw, xy, text, size, width, color=WHITE) -> None:
    text, f = fit(draw, text, size, width)
    draw.text(xy, text, color, f, stroke_width=max(2, f.size // 14), stroke_fill=DARK)


@lru_cache(maxsize=2)
def base(style: str = "") -> Image.Image:
    """Violet card with slanted stripes, or a style from the shop, and the cartoon on the right."""
    if style in STYLES:
        with Image.open(config.ROOT / "assets" / "cards" / f"{style}.jpg") as im:
            card = im.convert("RGBA")
        calm = Image.new("RGBA", (W, H))  # behind the words, so they can be read on anything
        ImageDraw.Draw(calm).rounded_rectangle((262, 34, 688, 286), 30, (*DARK, 135))
        card.alpha_composite(calm)
    else:
        card = Image.new("RGBA", (W, H), (91, 33, 182, 255))
        draw = ImageDraw.Draw(card)
        for i in range(-2, 14):
            if i % 2:
                x = i * 100
                draw.polygon([(x, H), (x + 100, H), (x + 220, 0), (x + 120, 0)], fill=(109, 40, 217, 255))
    file = config.ROOT / "assets" / "mascot.png"
    if file.exists():
        mascot = Image.open(file).convert("RGBA")
        mascot = mascot.resize((round(mascot.width * 330 / mascot.height), 330), Image.LANCZOS)
        card.alpha_composite(mascot.crop((0, 0, mascot.width, H - 8)), (W - mascot.width - 12, 8))
    corners = Image.new("L", (W * 2, H * 2))
    ImageDraw.Draw(corners).rounded_rectangle((0, 0, W * 2 - 1, H * 2 - 1), 64, fill=255)
    card.putalpha(corners.resize((W, H), Image.LANCZOS))
    return card


def with_avatar(avatar: bytes, style: str = "") -> tuple[Image.Image, ImageDraw.ImageDraw]:
    card = base(style).copy()
    size, x, y = 200, 40, 60
    ring = Image.new("L", ((size + 20) * 2,) * 2)
    ImageDraw.Draw(ring).ellipse((0, 0, ring.width - 1, ring.height - 1), fill=255)
    card.paste(WHITE, (x - 10, y - 10), ring.resize((size + 20, size + 20), Image.LANCZOS))
    face = Image.open(io.BytesIO(avatar)).convert("RGBA").resize((size, size), Image.LANCZOS)
    back = Image.new("RGBA", (size, size), (49, 46, 129, 255))
    back.alpha_composite(face)
    card.paste(back.convert("RGB"), (x, y), ring.resize((size, size), Image.LANCZOS))
    return card, ImageDraw.Draw(card)


def jpeg(page: Image.Image) -> bytes:
    """For pictures without see-through parts: a quarter of the size of a PNG, and four times as fast."""
    out = io.BytesIO()
    page.save(out, "JPEG", quality=89, subsampling=0)
    return out.getvalue()


def png(card: Image.Image) -> io.BytesIO:
    out = io.BytesIO()
    card.save(out, "PNG")
    out.seek(0)
    return out


def welcome(avatar: bytes, name: str, number: int) -> io.BytesIO:
    card, draw = with_avatar(avatar)
    write(draw, (285, 70), "Welcome", 40, 360, SOFT)
    write(draw, (285, 118), name, 66, 380)
    write(draw, (285, 212), f"Member #{number:,}", 34, 360, SOFT)
    return png(card)


def rank(
    avatar: bytes, name: str, level: int, have: int, need: int, place: int | None, coins: int, streak=None, style: str = "",
) -> io.BytesIO:
    """streak is a flame and what goes next to it, if they have one."""
    card, draw = with_avatar(avatar, style)
    room = 380
    if streak:
        flame, days = streak
        room = 416 - flame.width - round(draw.textlength(days, font(44)))  # up to his headphones
    short, f = fit(draw, name, 52, room, 28)
    write(draw, (285, 48 + (52 - f.size) // 2), short, f.size, room)
    if streak:
        x = 285 + round(draw.textlength(short, f)) + 12
        card.alpha_composite(flame, (x, 42))
        write(draw, (x + flame.width + 6, 53), days, 44, 120, (255, 205, 40))
    write(draw, (285, 122), f"Level {level}" + (f"   Rank #{place:,}" if place else ""), 34, 380, SOFT)
    x, y, width, height = 285, 184, 380, 34
    draw.rounded_rectangle((x - 4, y - 4, x + width + 4, y + height + 4), 21, fill=(66, 54, 104) if style in STYLES else DARK)
    if filled := round(width * min(1, have / need)):
        draw.rounded_rectangle((x, y, x + max(filled, height), y + height), 17, fill=STYLES.get(style, ("", (196, 160, 255)))[1])
    write(draw, (285, 234), f"{have:,} / {need:,} XP     {coins:,} coins", 26, 400, SOFT)
    return png(card)


@lru_cache(maxsize=1)
def looks() -> bytes:
    """All styles on one picture, to pick from."""
    wide, tall, gap = 590, 189, 20
    page = Image.new("RGB", (2 * wide + gap, (len(STYLES) + 1) // 2 * (tall + gap) - gap), DARK)
    for i, (style, (name, _)) in enumerate(STYLES.items()):
        card = base.__wrapped__(style).copy()  # not kept, because it's six of them
        draw = ImageDraw.Draw(card)
        draw.text((475, H // 2), name, WHITE, fit(draw, name, 96, 390)[1], anchor="mm", stroke_width=7, stroke_fill=DARK)
        card = card.resize((wide, tall), Image.LANCZOS)
        page.paste(card, (i % 2 * (wide + gap), i // 2 * (tall + gap)), card)
    return jpeg(page)
