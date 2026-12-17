"""The picture for /socials: a card for each place he's on, with his TikTok numbers and a sign when he's live.
Drawing is slow, so call it through core.drawing."""
import io

from PIL import Image, ImageDraw

from core.cards import WHITE, fit, png
from core.game_art import put
from core.shop_art import ART, INK, icon, rounded, shade

LEFT, TOP, WIDE, TALL, GAP = 30, 152, 590, 138, 18
CARDS = (  # key, name, what's there, edge
    ("tiktok", "TikTok", "Lives and videos", (34, 211, 238)),
    ("twitch", "Twitch", "Streams", (192, 132, 252)),
    ("youtube", "YouTube", "Videos", (248, 80, 80)),
)


def short(n: int) -> str:
    """167900 -> 167.9K"""
    for size, letter in ((1_000_000, "M"), (1_000, "K")):
        if n >= size:
            return f"{n // (size // 10) / 10:g}{letter}"
    return str(n)


def socials(fans: dict, live: list[str]) -> io.BytesIO:
    """fans: followers and likes on TikTok, or empty when they aren't known. live: where he's streaming now."""
    with Image.open(ART / "social" / "scene.png") as scene:
        page = scene.convert("RGB")
    with Image.open(ART / "social" / "word.png") as word:
        put(page, word.convert("RGBA"), LEFT + WIDE // 2, 80)
    draw = ImageDraw.Draw(page)
    for i, (key, name, line, edge) in enumerate(CARDS):
        y = TOP + i * (TALL + GAP)
        if key == "tiktok" and fans:
            line = f"{short(fans['followers'])} followers, {short(fans['likes'])} likes"
        page.paste(INK, (LEFT, y + 7), rounded((WIDE, TALL), 34))
        page.paste(edge, (LEFT, y), rounded((WIDE, TALL), 34))
        page.paste(shade((WIDE - 10, TALL - 10), (91, 40, 180), (49, 20, 110)), (LEFT + 5, y + 5), rounded((WIDE - 10, TALL - 10), 29))
        put(page, icon(f"social/{key}.png", 112), LEFT + 76, y + TALL // 2)
        draw.text((LEFT + 152, y + 46), name, WHITE, fit(draw, name, 56, 300)[1], anchor="lm", stroke_width=6, stroke_fill=INK)
        words, f = fit(draw, line, 36, WIDE - 176)
        draw.text((LEFT + 152, y + 100), words, (233, 224, 255), f, anchor="lm", stroke_width=4, stroke_fill=INK)
        if key in live:
            page.paste(INK, (LEFT + WIDE - 176, y + 16), rounded((156, 62), 31))
            page.paste((239, 30, 60), (LEFT + WIDE - 171, y + 21), rounded((146, 52), 26))
            draw.text((LEFT + WIDE - 98, y + 47), "LIVE", WHITE, fit(draw, "LIVE", 40, 120)[1], anchor="mm")
    return png(page)
