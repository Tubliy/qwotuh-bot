"""Pictures for the games: a GIF that plays once, then a still with the result, so nothing keeps looping.
Drawing is slow and needs memory, so call these through core.drawing."""
import io
import math
from collections.abc import Iterator
from functools import lru_cache

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from core.cards import WHITE, png
from core.shop_art import GOLD, INK, icon, rounded, text

W, H = 1120, 630  # stills. The GIFs are half that, and Discord shows both at the same size
SMALL = (W // 2, H // 2)
CALM, WIN, LOSE = ((76, 29, 149), (91, 33, 182)), ((217, 119, 6), (245, 158, 11)), ((44, 24, 84), (54, 30, 102))
SLOTS = ("cherry", "lemon", "grapes", "bell", "diamond")
DROPS = {
    "stack": CALM, "bag": ((29, 78, 216), (37, 99, 235)),
    "group": ((14, 116, 144), (8, 145, 178)), "chest": ((190, 24, 93), (219, 39, 119)), "vault": ((24, 10, 56), (120, 72, 8)),
}


@lru_cache(maxsize=2)  # an animation never needs more, and each is 3 MB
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


def gif(frames: Iterator[Image.Image], times: list[int]) -> bytes:
    """Frames that already share their colors. Without a loop setting it plays once."""
    out = io.BytesIO()
    next(frames).save(out, "GIF", save_all=True, append_images=frames, duration=times, disposal=1, optimize=False)
    return out.getvalue()


def animated(draw, times: list[int], shades: int = 128) -> bytes:
    """draw(i) gives frame i. A few are drawn first, to choose one set of colors, so nothing flickers.
    Then only one at a time is there in full color, because all of them together need a lot of memory."""
    last = len(times) - 1
    picks = [*range(0, last + 1, max(1, (last + 1) // 5)), last]
    sheet = Image.new("RGB", (SMALL[0], SMALL[1] * len(picks)))
    for row, i in enumerate(picks):
        sheet.paste(draw(i), (0, row * SMALL[1]))
    colors = sheet.quantize(shades)
    del sheet
    return gif((draw(i).quantize(palette=colors, dither=Image.Dither.NONE) for i in range(len(times))), times)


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


class Film:
    """Frames at half size, and how long each stays. The colors are chosen before the first frame, so every frame can be
    stored small right away: hosts have little memory. `art` is what would lose its colors to the backgrounds, and
    `words` are colors that have to be exact."""

    def __init__(self, backs: list[Image.Image], art: list[Image.Image], words: list[tuple]):
        self.frames, self.times = [], []
        wide, tall = backs[0].size
        rooms, things = Image.new("RGB", (wide, tall * len(backs))), Image.new("RGB", (70 * len(art), 140))
        for i, part in enumerate(backs):
            rooms.paste(part, (0, i * tall))
        for i, one in enumerate(art):
            one = one.resize((70, 70))
            put(things, one, 35 + i * 70, 35)
            put(things, dim(one), 35 + i * 70, 105)
        left = 166 - len(words)  # each gets its own share of the 256
        self.colors = Image.new("P", (1, 1))
        self.colors.putpalette([
            *rooms.quantize(90).getpalette()[:270], *things.quantize(left).getpalette()[:left * 3], *(c for color in words for c in color)])

    def add(self, page: Image.Image, time: int = 50) -> None:
        self.frames.append((page.reduce(2) if page.width == W else page).quantize(palette=self.colors, dither=Image.Dither.NONE))
        self.times.append(time)

    def done(self, stay: float = 1.6) -> tuple[bytes, float]:
        """`stay` is how long people get to look at the last frame."""
        self.times[-1] = 1500
        self.frames.reverse()
        frames = (self.frames.pop() for _ in range(len(self.frames)))  # saving makes its own copy, so each one can go right away
        return gif(frames, self.times), (sum(self.times) - 1500) / 1000 + stay


def words(page: Image.Image, headline: str, color, line: str, size: int = 104) -> Image.Image:
    draw = ImageDraw.Draw(page)
    text(draw, W // 2, 492, headline, size, W - 80, color, 12)
    text(draw, W // 2, 580, line, 40, W - 80, (233, 224, 255), 6)
    return page


def result(page: Image.Image, headline: str, color, line: str) -> io.BytesIO:
    return png(words(page, headline, color, line))


# --- coin flip ---
@lru_cache(maxsize=2)
def flip(won: bool) -> tuple[bytes, float]:
    heads, tails = icon("games/qcoin.png", 300), icon("games/skull.png", 300)
    up, turns = 24, 7  # half turns in the air

    def draw(i: int) -> Image.Image:
        page, t = rays(CALM).copy(), min(1, i / up)
        hop = math.sin(math.pi * t) * 195 if i <= up else (26, 34, 26, 10, 0, 0, 0)[i - up - 1]
        shadow = round(190 - hop * .4)
        ImageDraw.Draw(page).ellipse((W // 2 - shadow, 500, W // 2 + shadow, 540), fill=(46, 16, 101))
        angle = math.pi * turns * t
        last, first = (heads, tails) if won else (tails, heads)
        face = first if math.floor(angle / math.pi + .5) % 2 == 0 else last
        tall = max(18, round(300 * abs(math.cos(angle))))
        coin = face.resize((300, tall), Image.BILINEAR)
        put(page, coin, W // 2, 352 - hop)
        return page.resize(SMALL, Image.LANCZOS)
    times = [*[40] * (up + 6), 1500]
    return animated(draw, times), len(times) * .04 + .5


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


def strip() -> Image.Image:
    """All symbols under each other, twice, so any window fits in it."""
    out = Image.new("RGB", (WIDE, PITCH * 12), (250, 246, 255))
    for i in range(12):
        put(out, icon(f"games/{SLOTS[i % 5]}.png", 210), WIDE // 2, PITCH * i + PITCH // 2)
    return out


@lru_cache(maxsize=1)
def reels() -> tuple[Image.Image, Image.Image, Image.Image]:
    """The machine and both strips at GIF size, in one set of colors. After this a frame is only pasting."""
    sharp = strip()
    parts = [im.resize((im.width // 2, im.height // 2), Image.LANCZOS) for im in (machine(), sharp, sharp.filter(ImageFilter.BoxBlur((0, 34))))]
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
    pitch = PITCH // 2

    def draw(n: int) -> Image.Image:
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
        return frame
    times = [*[50] * (round((stops[-1] + .25) / .05) - 1), 1500]
    return gif(map(draw, range(len(times))), times), len(times) * .05 + .3


def spun(symbols: list[str], headline: str, won: bool, line: str) -> io.BytesIO:
    page, fruits = machine().copy(), strip()
    for i, symbol in enumerate(symbols):
        x, top = LEFT + i * STEP, SLOTS.index(symbol) * PITCH + PITCH // 2 - TALL // 2
        hit = won and symbols.count(symbol) > 1
        page.paste(GOLD if hit else INK, (x - 8, TOP - 8), rounded((WIDE + 16, TALL + 16), 26))
        window = fruits.crop((0, top + PITCH * 5, WIDE, top + PITCH * 5 + TALL))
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
    shakes, flashes, sizes = 30, (520, 900, 1500), (300, 400, 480, 440)

    def draw(i: int) -> Image.Image:
        page, after = rays(CALM if i < shakes else WIN).copy(), i - shakes
        if after < 0:  # shakes harder and harder
            power = i / shakes
            turned = closed.rotate(math.sin(i * 1.9) * 16 * power, Image.BICUBIC, expand=True)
            put(page, turned, W // 2 + math.sin(i * 2.7) * 22 * power, 330 - abs(math.sin(i * 1.3)) * 30 * power)
        elif after < len(flashes):  # a flash, then it's open
            half = flashes[after] // 2
            ImageDraw.Draw(page).ellipse((W // 2 - half, 320 - half, W // 2 + half, 320 + half), fill=(255, 250, 225))
        else:
            size = sizes[after - len(flashes)]
            put(page, opened.resize((size, size), Image.BILINEAR), W // 2, 320)
        return page.resize(SMALL, Image.LANCZOS)
    times = [*[50] * (shakes + len(flashes) + len(sizes) - 1), 1500]
    return animated(draw, times), len(times) * .05 + .5


def unboxed(headline: str, line: str) -> io.BytesIO:
    page = rays(WIN).copy()
    put(page, icon("games/open.png", 420), W // 2, 222)
    return result(page, headline, WHITE, line)


# --- coin drops ---
FLOOR = 400  # where a drop lands
SHOWN = 8  # how many of the people in on a group chest fit on the picture


def coins(page: Image.Image, t: float, start: float, many: int) -> None:
    """Coins thrown up and out, then down past the edge. t goes from 0 to 1."""
    coin = icon("games/qcoin.png", 84)
    for n in range(many):
        side = (2 * n + 1) / many - 1
        put(page, coin, W // 2 + side * (110 + 480 * t), start - (1000 + 170 * (n * 7 % 5)) * t + 1900 * t * t)


def standing(page: Image.Image, kind: str, squash: float = 1, hop: float = 0, lean: float = 0) -> None:
    """The closed drop on the floor."""
    art, shadow = icon(f"drops/{kind}.png", 330), round(170 - hop * .2)
    ImageDraw.Draw(page).ellipse(
        (W // 2 - shadow, FLOOR - 18, W // 2 + shadow, FLOOR + 22), fill=tuple(c // 2 for c in DROPS[kind][0]))
    if squash != 1:
        art = art.resize((round(330 / squash ** .5), round(330 * squash)), Image.BILINEAR)
    if lean:
        art = art.rotate(lean, Image.BICUBIC)
    put(page, art, W // 2, FLOOR + 5 - art.height / 2 - hop)


@lru_cache(maxsize=5)
def fall(kind: str, name: str) -> bytes:
    """It falls in, bounces, and coins fly off. The last frame stays up until someone grabs it.
    The first one shows it too, for people who have moving pictures turned off."""
    land = 7

    def draw(i: int) -> Image.Image:
        page, since = rays(DROPS[kind]).copy(), i - land
        if 0 <= since < 21:
            coins(page, since / 19, FLOOR - 90, 12)
        hop = 200 * (1 - (i / land) ** 2) if since < 0 else 90 * math.sin(math.pi * (since - 2) / 7) if 2 <= since <= 9 else 0
        standing(page, kind, {0: .72, 1: .84, 9: .88, 10: .95}.get(since, 1), hop)
        title = f"{name.capitalize()}!" if since >= 0 else "Coin drop!"
        words(page, title, GOLD, "Everyone who's in gets a share" if kind == "group" else "First to grab it keeps it", {0: 126, 1: 118, 2: 110}.get(since, 104))
        return page.reduce(2)
    return animated(draw, [40] * 30)


def winners(avatars: list[bytes]) -> list[Image.Image]:
    return [face(avatar, 170 if len(avatars) > 1 else 290, GOLD) for avatar in avatars]


def prize(kind: str, photos: list[Image.Image], line: str, amount: int, t: float = 1) -> Image.Image:
    """Who got it and how much. Before t is 1 it's still on its way there: the number counts up and the winners pop in.
    One winner is on the left of it. More are on both sides, over each other when there isn't room."""
    page = rays(WIN).copy()
    slide = min(1, max(0, (t - .55) / .3))
    slide = slide * slide * (3 - 2 * slide)
    if t < 1:
        coins(page, min(1, t * 1.15), 260, 16)
    many = len(photos) > 1
    if slide:
        half = (len(photos) + 1) // 2
        for i, photo in enumerate(photos):
            size, row = round(photo.width * slide), (half, len(photos) - half)[i >= half]
            x = (200 if i < half else W - 200) + (i % half - (row - 1) / 2) * min(206, 180 / max(1, row - 1)) if many else W // 2 - 190
            put(page, photo if slide == 1 else photo.resize((size, size), Image.BILINEAR), x, 215)
    pop = 1 + .35 * max(0, 1 - t * 6) - .1 * math.sin(math.pi * min(1, t * 5))  # bursts out too big, then settles
    size = round(380 * pop)
    put(page, icon(f"drops/{kind}-open.png", 380).resize((size, size), Image.BILINEAR) if size != 380 else
        icon(f"drops/{kind}-open.png", 380), W // 2 + (0 if many else 180 * slide), 215)
    counted = amount if t >= .8 else round(amount * (1 - (1 - t / .8) ** 2) / 50) * 50
    return words(page, f"+{counted:,}{' each' if many else ''}", WHITE, line if slide == 1 else "", 124 if .8 <= t < .9 else 104)


def opening(kind: str, avatars: list[bytes], line: str, amount: int) -> tuple[bytes, float]:
    """It rattles harder and harder, bursts open, and coins pour out while the number counts up."""
    photos, shakes, last = winners(avatars), 19, 28

    def rattle(i: int) -> Image.Image:
        page, power = rays(DROPS[kind]).copy(), i / (shakes - 1)
        glow = round(120 + 260 * power)  # light starts to come out
        if power > .35:
            draw = ImageDraw.Draw(page)
            for n in range(12):
                a = math.tau * (n + i * .12) / 12
                draw.polygon([(W // 2, 240), *((W // 2 + glow * math.cos(a + d), 240 + glow * math.sin(a + d)) for d in (-.1, .1))], fill=GOLD)
        standing(page, kind, 1, abs(math.sin(i * 1.4)) * 34 * power, math.sin(i * 2.1) * 13 * power)
        return page

    def draw(i: int) -> Image.Image:
        after = i - shakes
        if after < 0:
            page = rattle(i)
        elif after < 2:  # ducks before it jumps
            page = rays(DROPS[kind]).copy()
            standing(page, kind, (.8, .66)[after])
        elif after == 2:
            page = rays(WIN).copy()
            ImageDraw.Draw(page).ellipse((W // 2 - 560, 240 - 560, W // 2 + 560, 240 + 560), fill=(255, 250, 225))
        else:
            page = prize(kind, photos, line, amount, (after - 3) / last)
        return page.reduce(2)
    times = [*[40] * shakes, 60, 60, *[50] * (last + 1), 1500]
    return animated(draw, times, 256), (sum(times) - 1500) / 1000 + .4  # more colors, for the photo


def grabbed(kind: str, avatars: list[bytes], line: str, amount: int) -> io.BytesIO:
    return png(prize(kind, winners(avatars), line, amount))
