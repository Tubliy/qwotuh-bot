"""Pictures for the games: a GIF that plays once, then a still with the result, so nothing keeps looping.
Drawing is slow and needs memory, so call these through core.drawing."""
import copy
import io
import math
import struct
from functools import lru_cache

from PIL import GifImagePlugin, Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

from core import drawing
from core.cards import WHITE, jpeg
from core.shop_art import GOLD, INK, icon, rounded, text

W, H = 1120, 630  # everything is placed on a page this big. The GIFs are half that, and Discord shows both at the same size
SMALL = (W // 2, H // 2)
HALF = .5
STEP = 30  # milliseconds a frame stays, so things move smoothly
CALM, WIN, LOSE = ((76, 29, 149), (91, 33, 182)), ((217, 119, 6), (245, 158, 11)), ((44, 24, 84), (54, 30, 102))
SOFT, LOST, FLASH = (233, 224, 255), (248, 113, 113), (255, 250, 225)
SLOTS = ("cherry", "lemon", "grapes", "bell", "diamond")
DROPS = {
    "stack": CALM, "bag": ((29, 78, 216), (37, 99, 235)),
    "group": ((14, 116, 144), (8, 145, 178)), "rain": ((3, 105, 161), (2, 132, 199)), "chest": ((190, 24, 93), (219, 39, 119)), "vault": ((24, 10, 56), (120, 72, 8)),
}


def rays(colors: tuple, cx: int = W // 2, cy: int = 270) -> Image.Image:
    out = Image.new("RGB", (W, H), colors[0])
    draw = ImageDraw.Draw(out)
    for i in range(0, 32, 2):
        a, b = math.tau * i / 32, math.tau * (i + 1) / 32
        draw.polygon([(cx, cy), *((cx + 1200 * math.cos(t), cy + 1200 * math.sin(t)) for t in (a, b))], colors[1])
    return out


@lru_cache(maxsize=3)  # half a megabyte each, and an animation never needs more than two
def small_rays(colors: tuple, cx: int = W // 2, cy: int = 270) -> Image.Image:
    return rays(colors, cx, cy).reduce(2)


def put(page: Image.Image, art: Image.Image, x: float, y: float) -> None:
    """Centered on x, y."""
    page.paste(art, (round(x - art.width / 2), round(y - art.height / 2)), art)


def place(page: Image.Image, art: list[tuple]) -> Image.Image:
    """Everything on a still, from back to front, as (picture, x, y)."""
    for one in art:
        put(page, *one)
    return page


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


@lru_cache(maxsize=12)  # an animation says the same for many frames
def sign(words: str, size: int, width: int, color: tuple, edge: int, k: float = HALF, anchor: str = "mm", least: int = 20) -> Image.Image:
    """Words on their own, to put on a page. k is how big that page is."""
    finer = 2 if k < 1 and size <= 60 else 1  # small letters stand too far apart when drawn small, so a long line would shrink
    k *= finer
    beside = edge + 2 if anchor == "mm" else 3 * edge  # a j at the start reaches further left
    out = Image.new("RGBA", (round((width + 2 * beside) * k), round((size * 1.3 + 2 * edge) * k)), (*INK, 0))
    x = out.width // 2 if anchor == "mm" else round(beside * k)
    text(ImageDraw.Draw(out), x, out.height // 2, words, round(size * k), round(width * k), color, edge * k, round(least * k), anchor)
    return out.reduce(finer) if finer > 1 else out


@lru_cache(maxsize=32)
def oval(wide: int, tall: int, color: tuple) -> Image.Image:
    """For at half size."""
    out = Image.new("RGBA", (wide, tall), (*color, 0))
    ImageDraw.Draw(out).ellipse((0, 0, wide - 1, tall - 1), color)
    return out.reduce(2)


def between(t: float, *points: tuple[float, float]) -> float:
    """Straight from one point to the next, each a time and a value."""
    for (a, low), (b, high) in zip(points, points[1:]):
        if t < b:
            return low + (high - low) * max(0, t - a) / (b - a)
    return points[-1][1]


class Film:
    """An animation at half size of art moving over a background. Only where something moved gets drawn and packed, because
    hosts are slow and have little memory, and a phone has less to load. The colors are chosen before the first frame.
    `art` is what would lose its colors to the backgrounds, and `words` are colors that have to be exact."""
    SAME = 255  # the color that means: leave what was there

    def __init__(self, backs: list[Image.Image], art: list[Image.Image], words: list[tuple]):
        self.times, self.page, self.part, self.packed, self.back, self.on = [], None, None, [], None, {}
        backs = [back.reduce(4) for back in backs]
        wide, tall = backs[0].size
        rooms, things = Image.new("RGB", (wide, tall * len(backs))), Image.new("RGB", (50 * len(art), 100))
        for i, part in enumerate(backs):
            rooms.paste(part, (0, i * tall))
        for i, one in enumerate(art):
            one = one.resize((50, 50))
            put(things, one, 25 + i * 50, 25)
            put(things, dim(one), 25 + i * 50, 75)
        left = 165 - len(words)  # each gets its own share of the 255
        colors = [*rooms.quantize(90).getpalette()[:270], *things.quantize(left).getpalette()[:left * 3], *(c for color in words for c in color)]
        self.colors = Image.new("P", (1, 1))
        self.colors.putpalette(colors + colors[:3] * (256 - len(colors) // 3))  # the first one again, so SAME never gets picked

    def copy(self) -> "Film":
        """To go on from here in more than one way."""
        other = copy.copy(self)
        other.times, other.packed, other.page = [*self.times], [*self.packed], self.page and self.page.copy()
        return other

    def flat(self, page: Image.Image) -> Image.Image:
        """In the colors of this film."""
        return page.quantize(palette=self.colors, dither=Image.Dither.NONE)

    def move(self, back: Image.Image, art: list[tuple], time: int = STEP) -> None:
        """What's on the page now, from back to front, as (picture, x, y)."""
        on = {(id(one), round(x / 2 - one.width / 2), round(y / 2 - one.height / 2)): one for one, x, y in art}
        left, top, right, bottom = 0, 0, *back.size
        if back is self.back:
            every = on | self.on
            moved = [(x, y, x + every[n, x, y].width, y + every[n, x, y].height) for n, x, y in on.keys() ^ self.on.keys()]
            if moved:
                lefts, tops, rights, bottoms = zip(*moved)
                left, top, right, bottom = max(0, min(lefts)), max(0, min(tops)), min(right, max(rights)), min(bottom, max(bottoms))
            if not moved or left >= right or top >= bottom:
                self.times[-1] += time
                return
        piece = back.crop((left, top, right, bottom))
        for (_, x, y), one in on.items():
            if x < right and y < bottom and x + one.width > left and y + one.height > top:
                piece.paste(one, (x - left, y - top), one)
        self.back, self.on = back, on
        self.add(piece, time, left, top)

    def add(self, page: Image.Image, time: int = STEP, left: int = 0, top: int = 0) -> None:
        """A whole page, or only the piece of it that changed and where that goes."""
        drawing.give_way()
        part = page if page.mode == "P" else self.flat(page)
        if not self.page:
            self.page, self.part = part.copy(), (part.copy(), (0, 0), {})
        else:
            where = left, top, left + part.width, top + part.height
            changed = ImageChops.difference(part, self.page.crop(where))
            box = changed.getbbox()
            if not box:
                self.times[-1] += time
                return
            self.pack()
            self.page.paste(part, where)
            part = part.crop(box)
            part.paste(self.SAME, mask=changed.crop(box).point([255] + [0] * 255, "L"))
            self.part = part, (left + box[0], top + box[1]), {"transparency": self.SAME}
        self.times.append(time)

    def pack(self) -> None:
        """The newest frame, once its time can't change anymore."""
        part, where, clear = self.part
        self.packed += GifImagePlugin.getdata(part, where, duration=self.times[-1], disposal=1, **clear)

    def done(self, stay: float = 1.6) -> tuple[bytes, float]:
        """`stay` is how long people get to look at the last frame. Without a loop setting it plays once."""
        seconds, self.times[-1] = sum(self.times[:-1]) / 1000 + stay, 5000  # some apps play it again anyway, but not before the result is up
        self.pack()
        head = struct.pack("<6s2H3B", b"GIF89a", *self.page.size, 0xF7, 0, 0)  # one set of 256 colors for all frames
        film = b"".join([head, bytes(self.colors.getpalette()), *self.packed, b";"])
        return film, seconds + len(film) / 2_000_000  # a phone has to load it first


def words(headline: str, color: tuple, line: str, k: float, size: int = 104) -> list[tuple]:
    """Under everything."""
    return [(sign(headline, size, W - 80, color, 12, k), W // 2, 492), (sign(line, 40, W - 80, SOFT, 6, k), W // 2, 580)]


# --- coin flip ---
@lru_cache(maxsize=2)
def flip(won: bool) -> tuple[bytes, float]:
    back, (heads, tails) = small_rays(CALM), (icon(f"games/{name}.png", 150) for name in ("qcoin", "skull"))
    dark = 46, 16, 101
    film, last, first = Film([back], [heads, tails], [dark]), heads if won else tails, tails if won else heads
    up, turns = 32, 7  # frames and half turns in the air
    for i in range(up + 8):
        t = min(1, i / up)
        hop, angle = math.sin(math.pi * t) * 195 if i <= up else 34 * math.sin(math.pi * (i - up) / 7), math.pi * turns * t
        side = first if math.floor(angle / math.pi + .5) % 2 == 0 else last
        film.move(back, [
            (oval(round(380 - hop * .8), 40, dark), W // 2, 520),
            (side.resize((150, max(9, round(150 * abs(math.cos(angle))))), Image.BILINEAR) if t < 1 else side, W // 2, 352 - hop),
        ])
    return film.done(.5)


def flipped(won: bool, amount: int, line: str) -> bytes:
    page = rays(WIN if won else LOSE)
    put(page, icon("games/qcoin.png" if won else "games/skull.png", 350), W // 2, 220)
    return jpeg(place(page, words(f"+{amount:,}" if won else f"-{amount:,}", GOLD if won else LOST, line, 1)))


# --- slots ---
LEFT, TOP, WIDE, TALL, BESIDE, PITCH = 118, 112, 280, 330, 302, 250  # the three windows, and one symbol to the next


def machine() -> Image.Image:
    page = rays(CALM)
    page.paste(INK, (64, 30), rounded((W - 128, 470), 56))
    page.paste(GOLD, (72, 38), rounded((W - 144, 454), 50))
    page.paste((88, 28, 135), (86, 52), rounded((W - 172, 426), 40))
    draw = ImageDraw.Draw(page)
    for i in range(22):
        draw.ellipse((104 + i * 42, 66, 126 + i * 42, 88), fill=(255, 240, 170) if i % 2 else (244, 63, 148), outline=INK, width=4)
    for i in range(3):
        page.paste(INK, (LEFT + i * BESIDE - 8, TOP - 8), rounded((WIDE + 16, TALL + 16), 26))
    return page


def strip(k: float = 1) -> Image.Image:
    """All symbols under each other, twice, so any window fits in it."""
    wide, pitch = round(WIDE * k), round(PITCH * k)
    out = Image.new("RGB", (wide, pitch * 12), (250, 246, 255))
    for i in range(12):
        put(out, icon(f"games/{SLOTS[i % 5]}.png", round(210 * k)), wide / 2, pitch * (i + .5))
    return out


@lru_cache(maxsize=1)
def reels() -> tuple[Film, Image.Image, Image.Image, Image.Image]:
    """An empty film, the machine and both strips, all in its colors. After this a frame is only pasting."""
    page, sharp = machine().reduce(2), strip(HALF)
    smooth, one = sharp.filter(ImageFilter.BoxBlur((0, 17))), PITCH // 2
    film = Film([page], [part.crop((0, i * one, part.width, (i + 1) * one)).convert("RGBA") for part in (sharp, smooth) for i in range(5)],
                [(250, 246, 255), INK, GOLD])
    return film, film.flat(page), film.flat(sharp), film.flat(smooth)


def spin(symbols: list[str]) -> tuple[bytes, float]:
    """The reels stop one by one. The last one takes longer when the first two match."""
    start, empty, sharp, smooth = reels()
    film, page = start.copy(), empty.copy()
    stops = [.9, 1.5, 3.1 if symbols[0] == symbols[1] else 2.1]
    speed, brake = 15, .5  # symbols a second, and how long stopping takes
    pitch, wide, tall = PITCH // 2, WIDE // 2, TALL // 2
    for n in range(round((stops[-1] + .25) * 1000 / 40)):
        now = n * .04
        for i, symbol in enumerate(symbols):
            left = stops[i] - now
            if left >= brake:
                ahead = speed * (left - brake) + speed * brake / 3
            else:
                ahead = speed * brake / 3 * max(0, left / brake) ** 3
                if -.2 < left <= 0:  # a small bump when it stops
                    ahead = -.07 * math.sin(math.pi * -left / .2)
            at = (SLOTS.index(symbol) + ahead) % 5
            top = round((at + (5 if at < .5 else 0) + .5) * pitch - tall / 2)
            page.paste((smooth if left >= brake else sharp).crop((0, top, wide, top + tall)), ((LEFT + i * BESIDE) // 2, TOP // 2))
        film.add(page, 40)
    return film.done(.3)


def spun(symbols: list[str], headline: str, won: bool, line: str) -> bytes:
    page, fruits = machine(), strip()
    for i, symbol in enumerate(symbols):
        x, top = LEFT + i * BESIDE, SLOTS.index(symbol) * PITCH + PITCH // 2 - TALL // 2
        hit = won and symbols.count(symbol) > 1
        page.paste(GOLD if hit else INK, (x - 8, TOP - 8), rounded((WIDE + 16, TALL + 16), 26))
        window = fruits.crop((0, top + PITCH * 5, WIDE, top + PITCH * 5 + TALL))
        if won and not hit:
            window = ImageEnhance.Brightness(window).enhance(.45)
        page.paste(window, (x, TOP), rounded((WIDE, TALL), 20))
    draw = ImageDraw.Draw(page)
    text(draw, W // 2, 506, headline, 92, W - 80, GOLD if won else LOST, 12)
    text(draw, W // 2, 588, line, 38, W - 80, SOFT, 6)
    return jpeg(page)


# --- mystery box ---
@lru_cache(maxsize=1)
def unbox() -> tuple[bytes, float]:
    calm, win, closed, opened = small_rays(CALM), small_rays(WIN), icon("shop/box.png", 170), icon("games/open.png", 220)
    film, shakes = Film([calm, win], [closed, opened], [FLASH]), 48
    for i in range(shakes):  # harder and harder
        power, t = i / shakes, i * .6
        film.move(calm, [(closed.rotate(math.sin(t * 1.9) * 16 * power, Image.BILINEAR, expand=True),
                          W // 2 + math.sin(t * 2.7) * 22 * power, 330 - abs(math.sin(t * 1.3)) * 30 * power)])
    for size in (520, 900, 1500):  # a flash, then it's open
        film.move(win, [(oval(size, size, FLASH), W // 2, 320)], 50)
    for size in (300, 370, 440, 480, 465, 440):
        film.move(win, [(opened.resize((size // 2,) * 2, Image.BILINEAR), W // 2, 320)])
    return film.done(.5)


def unboxed(headline: str, line: str) -> bytes:
    page = rays(WIN)
    put(page, icon("games/open.png", 420), W // 2, 222)
    return jpeg(place(page, words(headline, WHITE, line, 1)))


# --- coin drops ---
FLOOR = 400  # where a drop lands
SHOWN = 8  # how many of the people in on a group chest fit on the picture


def coins(t: float, start: float, many: int) -> list[tuple]:
    """Coins thrown up and out, then down past the edge. t goes from 0 to 1."""
    coin, out = icon("games/qcoin.png", 42), []
    for n in range(many):
        side = (2 * n + 1) / many - 1
        out.append((coin, W // 2 + side * (110 + 480 * t), start - (1000 + 170 * (n * 7 % 5)) * t + 1900 * t * t))
    return out


def standing(kind: str, squash: float = 1, hop: float = 0, lean: float = 0) -> list[tuple]:
    """The closed drop on the floor, and its shadow. A cloud hangs in the air."""
    art = icon(f"drops/{kind}.png", 190 if kind == "rain" else 165)
    if squash != 1:
        art = art.resize((round(art.width / squash ** .5), round(art.height * squash)), Image.BILINEAR)
    if lean:
        art = art.rotate(lean, Image.BILINEAR)
    if kind == "rain":
        return [(art, W // 2, 225 - hop)]
    shadow = oval(round(340 - hop * .4), 40, tuple(c // 2 for c in DROPS[kind][0]))
    return [(shadow, W // 2, FLOOR + 2), (art, W // 2, FLOOR + 5 - art.height - hop)]


@lru_cache(maxsize=6)
def fall(kind: str, name: str) -> bytes:
    """It falls in, bounces, and coins fly off. The last frame stays up until someone grabs it.
    The first one shows it too, for people who have moving pictures turned off."""
    if kind == "rain":
        return rain(name)
    back = small_rays(DROPS[kind])
    film = Film([back], [icon(f"drops/{kind}.png", 165), icon("games/qcoin.png", 42)], [GOLD, SOFT, INK, tuple(c // 2 for c in DROPS[kind][0])])
    land, line = .28, "Everyone who's in gets a share" if kind == "group" else "First to grab it keeps it"
    for i in range(40):
        since = i * STEP / 1000 - land
        hop = 200 * (1 - ((since + land) / land) ** 2) if since < 0 else 90 * math.sin(math.pi * (since - .08) / .28) if .08 < since < .36 else 0
        squash = between(since, (-.001, 1), (0, .72), (.08, 1), (.34, 1), (.36, .88), (.44, 1))
        size = round(between(since, (-.001, 104), (0, 126), (.12, 104))) // 4 * 4
        film.move(back, [
            *(coins(since / .76, FLOOR - 90, 12) if 0 <= since < .84 else []), *standing(kind, squash, hop),
            *words(f"{name.capitalize()}!" if since >= 0 else "Coin drop!", GOLD, line, HALF, size),
        ])
    return film.done()[0]


def rain(name: str) -> bytes:
    """A cloud slides in, and the coins that fall out of it stay on the floor."""
    back, cloud, coin = small_rays(DROPS["rain"]), icon("drops/rain.png", 190), icon("games/qcoin.png", 46)
    film = Film([back], [cloud, coin], [GOLD, SOFT, INK])
    starts, many = .5, 30
    for i in range(62):
        t, fallen = i * STEP / 1000, []
        for n in range(many):
            since = t - starts - n * .035
            row = 0 if n < 14 else 1 if n < 24 else 2  # they pile up
            spot = (n * 5 % 14 - 6.5, (n - 14) * 3 % 10 - 4.5, (n - 24) * 5 % 6 - 2.5)[row]
            floor = FLOOR + 4 - row * 34
            if since > 0:
                y = min(floor, 230 + 1500 * since * since)
                fallen.append((coin, W // 2 + spot * (24 + 38 * min(1, (y - 230) / (floor - 230))), y))
        x = between(t, (0, W // 2 - 420), (.3, W // 2 + 34), (.42, W // 2))
        shake = 5 * math.sin(i * 1.7) if starts < t < starts + many * .035 else 0
        film.move(back, [*fallen, (cloud, x + shake, 150), *words(f"{name.capitalize()}!", GOLD, "Everyone who's in gets a share", HALF)])
    return film.done()[0]


def winners(avatars: list[bytes]) -> list[Image.Image]:
    return [face(avatar, 170 if len(avatars) > 1 else 290, GOLD) for avatar in avatars]


def prize(kind: str, photos: list[Image.Image], line: str, amount: int, k: float = 1, t: float = 1) -> list[tuple]:
    """Who got it and how much. Before t is 1 it's still on its way there: the number counts up and the winners pop in.
    One winner is on the left of it. More are on both sides, over each other when there isn't room. k is how big the page is."""
    slide = min(1, max(0, (t - .55) / .3))
    slide = slide * slide * (3 - 2 * slide)
    art, many = coins(min(1, t * 1.15), 260, 16) if t < 1 else [], len(photos) > 1
    if slide:
        half = (len(photos) + 1) // 2
        for i, photo in enumerate(photos):
            row = (half, len(photos) - half)[i >= half]
            x = (200 if i < half else W - 200) + (i % half - (row - 1) / 2) * min(206, 180 / max(1, row - 1)) if many else W // 2 - 190
            art.append((photo if slide == 1 else photo.resize((max(1, round(photo.width * slide)),) * 2, Image.BILINEAR), x, 215))
    pop = 1 + .35 * max(0, 1 - t * 6) - .1 * math.sin(math.pi * min(1, t * 5))  # bursts out too big, then settles
    opened = icon(f"drops/{kind}-open.png", round(380 * k))
    if (size := round(380 * k * pop)) != opened.width:
        opened = opened.resize((size, size), Image.BILINEAR)
    counted = amount if t >= .8 else round(amount * (1 - (1 - t / .8) ** 2) / 50) * 50
    return [*art, (opened, W // 2 + (0 if many else 180 * slide), 215),
            *words(f"+{counted:,}{' each' if many else ''}", WHITE, line if slide == 1 else "", k, 124 if .8 <= t < .9 else 104)]


def opening(kind: str, avatars: list[bytes], line: str, amount: int) -> tuple[bytes, float]:
    """It rattles harder and harder, bursts open, and coins pour out while the number counts up."""
    back, win, photos = small_rays(DROPS[kind]), small_rays(WIN), [photo.reduce(2) for photo in winners(avatars)]
    film = Film([back, win], [*photos, icon(f"drops/{kind}.png", 165), icon(f"drops/{kind}-open.png", 190), icon("games/qcoin.png", 42)],
                [WHITE, SOFT, GOLD, INK, FLASH])
    shakes, shows = 25, 36
    for i in range(shakes):
        power, t, light = i / (shakes - 1), i * .75, []
        if power > .35:  # light starts to come out
            glow, star = 60 + 130 * power, Image.new("RGBA", (382, 382), (*GOLD, 0))
            for n in range(12):
                a = math.tau * (n + t * .12) / 12
                ImageDraw.Draw(star).polygon([(191, 191), *((191 + glow * math.cos(a + d), 191 + glow * math.sin(a + d)) for d in (-.1, .1))], GOLD)
            light = [(star, W // 2, 240)]
        film.move(back, [*light, *standing(kind, 1, abs(math.sin(t * 1.4)) * 34 * power, math.sin(t * 2.1) * 13 * power)])
    for squash in (.8, .66):  # ducks before it jumps
        film.move(back, standing(kind, squash), 60)
    film.move(win, [(oval(1120, 1120, FLASH), W // 2, 240)], 50)
    for i in range(shows + 1):
        film.move(win, prize(kind, photos, line, amount, HALF, i / shows), 40)
    return film.done(.9)


def grabbed(kind: str, avatars: list[bytes], line: str, amount: int) -> bytes:
    return jpeg(place(rays(WIN), prize(kind, winners(avatars), line, amount)))
