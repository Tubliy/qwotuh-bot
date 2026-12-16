"""Pictures for the games: a GIF that plays once, then a still with the result, so nothing keeps looping.
Drawing is slow, so call these through asyncio.to_thread."""
import io
import math
from functools import lru_cache

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from core.cards import WHITE, png
from core.shop_art import GOLD, INK, icon, rounded, text

W, H = 1120, 630  # stills. The GIFs are half that, and Discord shows both at the same size
SMALL = (W // 2, H // 2)
CALM, WIN, LOSE = ((76, 29, 149), (91, 33, 182)), ((217, 119, 6), (245, 158, 11)), ((44, 24, 84), (54, 30, 102))
SLOTS = ("cherry", "lemon", "grapes", "bell", "diamond")


@lru_cache(maxsize=8)
def rays(colors: tuple, cx: int = W // 2, cy: int = 270) -> Image.Image:
    out = Image.new("RGB", (W, H), colors[0])
    draw = ImageDraw.Draw(out)
    for i in range(0, 32, 2):
        a, b = math.tau * i / 32, math.tau * (i + 1) / 32
        draw.polygon([(cx, cy), *((cx + 1200 * math.cos(t), cy + 1200 * math.sin(t)) for t in (a, b))], colors[1])
    return out


def put(page: Image.Image, art: Image.Image, x: float, y: float) -> None:
    """Centered on x, y."""
    page.paste(art, (round(x - art.width / 2), round(y - art.height / 2)), art)


def gif(frames: list[Image.Image], times: list[int]) -> bytes:
    """Frames share one set of colors, so nothing flickers. Without a loop setting it plays once."""
    if frames[0].mode != "P":
        picks = frames[:: max(1, len(frames) // 5)] + [frames[-1]]
        sheet = Image.new("RGB", (SMALL[0], SMALL[1] * len(picks)))
        for i, f in enumerate(picks):
            sheet.paste(f, (0, i * SMALL[1]))
        colors = sheet.quantize(128)
        frames = [f.quantize(palette=colors, dither=Image.Dither.NONE) for f in frames]
    out = io.BytesIO()
    frames[0].save(out, "GIF", save_all=True, append_images=frames[1:], duration=times, disposal=1, optimize=False)
    return out.getvalue()


def result(page: Image.Image, headline: str, color, line: str) -> io.BytesIO:
    draw = ImageDraw.Draw(page)
    text(draw, W // 2, 492, headline, 104, W - 80, color, 12)
    text(draw, W // 2, 580, line, 40, W - 80, (233, 224, 255), 6)
    return png(page)


# --- coin flip ---
@lru_cache(maxsize=2)
def flip(won: bool) -> tuple[bytes, float]:
    heads, tails = icon("games/qcoin.png", 300), icon("games/skull.png", 300)
    frames, up, turns = [], 24, 7  # half turns in the air
    back = rays(CALM)
    for i in range(up + 7):
        page, t = back.copy(), min(1, i / up)
        hop = math.sin(math.pi * t) * 195 if i <= up else (26, 34, 26, 10, 0, 0, 0)[i - up - 1]
        shadow = round(190 - hop * .4)
        ImageDraw.Draw(page).ellipse((W // 2 - shadow, 500, W // 2 + shadow, 540), fill=(46, 16, 101))
        angle = math.pi * turns * t
        last, first = (heads, tails) if won else (tails, heads)
        face = first if math.floor(angle / math.pi + .5) % 2 == 0 else last
        tall = max(18, round(300 * abs(math.cos(angle))))
        coin = face.resize((300, tall), Image.BILINEAR)
        put(page, coin, W // 2, 352 - hop)
        frames.append(page.resize(SMALL, Image.LANCZOS))
    times = [40] * len(frames)
    times[-1] = 1500
    return gif(frames, times), len(frames) * .04 + .5


def flipped(won: bool, amount: int, line: str) -> io.BytesIO:
    page = rays(WIN if won else LOSE).copy()
    put(page, icon("games/qcoin.png" if won else "games/skull.png", 350), W // 2, 220)
    return result(page, f"+{amount:,}" if won else f"-{amount:,}", GOLD if won else (248, 113, 113), line)


# --- slots ---
LEFT, TOP, WIDE, TALL, STEP, PITCH = 118, 112, 280, 330, 302, 250  # the three windows, and one symbol to the next


@lru_cache(maxsize=1)
def machine() -> Image.Image:
    page = rays(CALM).copy()
    page.paste(INK, (64, 30), rounded((W - 128, 470), 56))
    page.paste(GOLD, (72, 38), rounded((W - 144, 454), 50))
    page.paste((88, 28, 135), (86, 52), rounded((W - 172, 426), 40))
    draw = ImageDraw.Draw(page)
    for i in range(22):
        draw.ellipse((104 + i * 42, 66, 126 + i * 42, 88), fill=(255, 240, 170) if i % 2 else (244, 63, 148), outline=INK, width=4)
    for i in range(3):
        x = LEFT + i * STEP
        page.paste(INK, (x - 8, TOP - 8), rounded((WIDE + 16, TALL + 16), 26))
    return page


@lru_cache(maxsize=2)
def strip(blurred: bool) -> Image.Image:
    """All symbols under each other, twice, so any window fits in it."""
    out = Image.new("RGB", (WIDE, PITCH * 12), (250, 246, 255))
    for i in range(12):
        put(out, icon(f"games/{SLOTS[i % 5]}.png", 210), WIDE // 2, PITCH * i + PITCH // 2)
    return out.filter(ImageFilter.BoxBlur((0, 34))) if blurred else out


@lru_cache(maxsize=1)
def reels() -> tuple[Image.Image, Image.Image, Image.Image]:
    """The machine and both strips at GIF size, in one set of colors. After this a frame is only pasting."""
    parts = [im.resize((im.width // 2, im.height // 2), Image.LANCZOS) for im in (machine(), strip(False), strip(True))]
    sheet = Image.new("RGB", (SMALL[0] + WIDE, PITCH * 6))
    sheet.paste(parts[0], (0, 0))
    sheet.paste(parts[1], (SMALL[0], 0))
    sheet.paste(parts[2], (SMALL[0] + WIDE // 2, 0))
    colors = sheet.quantize(160)
    return tuple(p.quantize(palette=colors, dither=Image.Dither.NONE) for p in parts)


def spin(symbols: list[str]) -> tuple[bytes, float]:
    """The reels stop one by one. The last one takes longer when the first two match."""
    base, sharp, smooth = reels()
    stops = [.9, 1.5, 3.1 if symbols[0] == symbols[1] else 2.1]
    speed, brake = 15, .5  # symbols a second, and how long stopping takes
    frames, pitch = [], PITCH // 2
    for n in range(round((stops[-1] + .25) / .05)):
        now, frame = n * .05, base.copy()
        for i, symbol in enumerate(symbols):
            left = stops[i] - now
            if left >= brake:
                ahead = speed * (left - brake) + speed * brake / 3
            else:
                ahead = speed * brake / 3 * max(0, left / brake) ** 3
                if -.2 < left <= 0:  # a small bump when it stops
                    ahead = -.07 * math.sin(math.pi * -left / .2)
            at = (SLOTS.index(symbol) + ahead) % 5
            top = round((at + (5 if at < .5 else 0) + .5) * pitch - TALL / 4)
            window = (smooth if left >= brake else sharp).crop((0, top, WIDE // 2, top + TALL // 2))
            frame.paste(window, ((LEFT + i * STEP) // 2, TOP // 2))
        frames.append(frame)
    times = [50] * len(frames)
    times[-1] = 1500
    return gif(frames, times), len(frames) * .05 + .3


def spun(symbols: list[str], headline: str, won: bool, line: str) -> io.BytesIO:
    page = machine().copy()
    for i, symbol in enumerate(symbols):
        x, top = LEFT + i * STEP, SLOTS.index(symbol) * PITCH + PITCH // 2 - TALL // 2
        hit = won and symbols.count(symbol) > 1
        page.paste(GOLD if hit else INK, (x - 8, TOP - 8), rounded((WIDE + 16, TALL + 16), 26))
        window = strip(False).crop((0, top + PITCH * 5, WIDE, top + PITCH * 5 + TALL))
        if won and not hit:
            window = ImageEnhance.Brightness(window).enhance(.45)
        page.paste(window, (x, TOP), rounded((WIDE, TALL), 20))
    draw = ImageDraw.Draw(page)
    text(draw, W // 2, 506, headline, 92, W - 80, GOLD if won else (248, 113, 113), 12)
    text(draw, W // 2, 588, line, 38, W - 80, (233, 224, 255), 6)
    return png(page)


# --- mystery box ---
@lru_cache(maxsize=1)
def unbox() -> tuple[bytes, float]:
    closed, opened = icon("shop/box.png", 340), icon("games/open.png", 440)
    frames, times = [], []
    for i in range(30):  # shakes harder and harder
        page = rays(CALM).copy()
        power = i / 30
        turned = closed.rotate(math.sin(i * 1.9) * 16 * power, Image.BICUBIC, expand=True)
        put(page, turned, W // 2 + math.sin(i * 2.7) * 22 * power, 330 - abs(math.sin(i * 1.3)) * 30 * power)
        frames.append(page.resize(SMALL, Image.LANCZOS))
        times.append(50)
    for size in (520, 900, 1500):  # a flash, then it's open
        page = rays(WIN).copy()
        ImageDraw.Draw(page).ellipse((W // 2 - size // 2, 320 - size // 2, W // 2 + size // 2, 320 + size // 2), fill=(255, 250, 225))
        frames.append(page.resize(SMALL, Image.LANCZOS))
        times.append(50)
    for size in (300, 400, 480, 440):
        page = rays(WIN).copy()
        put(page, opened.resize((size, size), Image.BILINEAR), W // 2, 320)
        frames.append(page.resize(SMALL, Image.LANCZOS))
        times.append(50)
    times[-1] = 1500
    return gif(frames, times), len(frames) * .05 + .5


def unboxed(headline: str, line: str) -> io.BytesIO:
    page = rays(WIN).copy()
    put(page, icon("games/open.png", 420), W // 2, 222)
    return result(page, headline, WHITE, line)


# --- duel ---
def face(avatar: bytes, size: int, ring) -> Image.Image:
    out = Image.new("RGBA", (size + 28, size + 28))
    out.paste(INK, (0, 0), rounded((size + 28, size + 28), size // 2 + 14))
    out.paste(ring, (5, 5), rounded((size + 18, size + 18), size // 2 + 9))
    with Image.open(io.BytesIO(avatar)) as im:
        photo = Image.new("RGBA", (size, size), (49, 46, 129, 255))
        photo.alpha_composite(im.convert("RGBA").resize((size, size), Image.LANCZOS))
    out.paste(photo, (14, 14), rounded((size, size), size // 2))
    return out


def dim(art: Image.Image) -> Image.Image:
    dark = ImageEnhance.Brightness(ImageEnhance.Color(art).enhance(.25)).enhance(.5)
    dark.putalpha(art.getchannel("A"))
    return dark


def versus(avatars: list[bytes], names: list[str], line: str, lit: int | None = None) -> Image.Image:
    page = rays(CALM).copy()
    draw = ImageDraw.Draw(page)
    for i, x in enumerate((240, W - 240)):
        on = lit in (None, i)
        art = face(avatars[i], 280 if on else 250, (168, 85, 247) if i == 0 else (249, 115, 22))
        put(page, art if on else dim(art), x, 220)
        text(draw, x, 432, names[i], 52, 420, WHITE if on else (150, 140, 180))
    put(page, icon("games/swords.png", 220), W // 2, 220)
    text(draw, W // 2, 560, line, 64, W - 80, GOLD, 9)
    return page


def challenge(avatars: list[bytes], names: list[str], line: str) -> io.BytesIO:
    return png(versus(avatars, names, line))


def fight(avatars: list[bytes], names: list[str], line: str, winner: int) -> tuple[bytes, float]:
    """The light jumps between the two, slower and slower, and stops on the winner."""
    sides = [versus(avatars, names, line, lit).resize(SMALL, Image.LANCZOS) for lit in (0, 1)]
    times = [70, 70, 70, 80, 80, 90, 100, 120, 140, 170, 210, 260, 330, 420]
    frames = [sides[(len(times) + i + winner) % 2] for i in range(len(times))] + [sides[winner]]
    return gif(frames, [*times, 1500]), sum(times) / 1000 + .7


def fought(avatar: bytes, name: str, prize: int) -> io.BytesIO:
    page = rays(WIN).copy()
    put(page, face(avatar, 310, GOLD), W // 2 - 90, 212)
    put(page, icon("games/trophy.png", 240), W // 2 + 170, 260)
    return result(page, f"+{prize:,}", WHITE, f"{name} wins the duel")
