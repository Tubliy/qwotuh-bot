"""Wanted posters: the one for /bounty that gets nailed to the wall, what it looks like once someone beat them, and the board for /wanted.
Drawing is slow, so call these through core.drawing."""
import io
import math
from functools import lru_cache

from PIL import Image, ImageDraw, ImageOps

from core.cards import WHITE, fit, font, jpeg
from core.game_art import Film, between, place, sign
from core.shop_art import ART, GOLD, INK, icon

W, H = 900, 1120  # a poster stands up. The GIF is half of this
BROWN, BARS, RED, GREEN = (74, 32, 18), (71, 72, 94), (200, 24, 36), (22, 128, 61)
CREAM, STEEL = (255, 238, 214), (148, 150, 170)
PHOTO, TOP = 410, 246  # how big the photo is, and where it starts
X, Y = 450, 565  # the middle of the paper
REWARD = 896  # where on the paper the reward goes
SHOWN = 3  # posters on the board
STAMPS = {True: ("CAUGHT!", RED, 112), False: ("GOT AWAY!", GREEN, 96)}  # jail or not


@lru_cache(maxsize=2)
def wall(name: str, half: bool) -> Image.Image:
    with Image.open(ART / "bounty" / f"{name}.png") as im:
        out = im.convert("RGB")
    return out.reduce(2) if half else out


def ink(draw, x: float, y: float, words: str, size: int, width: int, color: tuple = BROWN, least: int = 32, edge: int = 0) -> None:
    """Printed on the paper, centered."""
    words, f = fit(draw, words, size, width, least)
    draw.text((x, y), words, color, f, anchor="mm", stroke_width=edge, stroke_fill=INK)


def old_photo(avatar: bytes, size: int) -> Image.Image:
    """Their profile picture, as if it was taken a long time ago."""
    with Image.open(io.BytesIO(avatar)) as im:
        photo = Image.new("RGBA", (size, size), (224, 196, 150, 255))
        photo.alpha_composite(im.convert("RGBA").resize((size, size), Image.LANCZOS))
    gray = ImageOps.autocontrast(photo.convert("L"), 1)
    old = ImageOps.colorize(gray, (52, 24, 18), (255, 240, 205), (176, 122, 74))
    return Image.blend(old, photo.convert("RGB"), .22)  # a bit of their own colors, so friends still know them


def bars(size: int) -> Image.Image:
    """For in front of the photo."""
    out, each = Image.new("RGBA", (size, size), (*INK, 0)), size / 5
    draw = ImageDraw.Draw(out)
    for i in range(5):
        x, half = each * (i + .5), size * .026
        draw.rectangle((x - half - 5, 0, x + half + 5, size), INK)
        draw.rectangle((x - half, 0, x + half, size), BARS)
        draw.rectangle((x - half * .55, 0, x - half * .1, size), (150, 152, 178))
    for y in (size * .12, size * .88):
        draw.rectangle((0, y - size * .03 - 5, size, y + size * .03 + 5), INK)
        draw.rectangle((0, y - size * .03, size, y + size * .03), BARS)
    return out


def stamp(words: str, color: tuple, size: int) -> Image.Image:
    """Letters in a frame, a bit crooked."""
    f = font(size)
    wide, tall = round(f.getlength(words)) + size, round(size * 1.5)
    out = Image.new("RGBA", (wide, tall), (*color, 0))
    draw = ImageDraw.Draw(out)
    draw.rounded_rectangle((4, 4, wide - 5, tall - 5), size // 4, (*CREAM, 255), color, size // 9)
    draw.text((wide / 2, tall / 2), words, color, f, anchor="mm")
    return out.rotate(13, Image.BICUBIC, expand=True)


def poster(photo: Image.Image, name: str, crime: str, reward: str) -> Image.Image:
    """The sheet itself. A small one for on the board has no crime and no small words, because nobody could read them."""
    with Image.open(ART / "bounty" / "paper.png") as im:
        out = im.convert("RGBA")
    draw, x = ImageDraw.Draw(out), out.width // 2
    ink(draw, x, 106 if crime else 134, "WANTED", 150 if crime else 162, 640 if crime else 690)
    if crime:
        for left in (80, out.width - 200):
            draw.rectangle((left, 200, left + 120, 206), BROWN)
        ink(draw, x, 203, "DEAD OR ALIVE", 48, 400)
    side, low = (out.width - PHOTO) // 2, TOP + PHOTO
    draw.rectangle((side - 14, TOP - 14, side + PHOTO + 13, low + 13), BROWN)
    draw.rectangle((side - 5, TOP - 5, side + PHOTO + 4, low + 4), (255, 240, 205))
    out.paste(photo, (side, TOP))
    ink(draw, x, low + (66 if crime else 88), name, 88 if crime else 116, 690, least=44 if crime else 72)
    if crime:
        ink(draw, x, low + 146, crime, 44, 690)
    if reward:
        money(out, reward)
    return out


def money(sheet: Image.Image, reward: str, size: int = 118, y: int = REWARD) -> Image.Image:
    words, f = fit(ImageDraw.Draw(sheet), reward, size, 500)
    left = (sheet.width - round(f.getlength(words)) - f.size - 18) // 2
    coin = icon("games/qcoin.png", f.size)
    sheet.paste(coin, (left, y - f.size // 2), coin)
    ImageDraw.Draw(sheet).text((left + f.size + 18, y), words, RED, f, anchor="lm")
    return sheet


def nails(page: Image.Image, k: float) -> Image.Image:
    draw = ImageDraw.Draw(page)
    for x in (104, W - 104):
        for r, color, off in ((17, INK, 0), (12, STEEL, 0), (5, (226, 228, 240), 3)):
            cx, cy = (x - off) * k, (90 - off) * k
            draw.ellipse((cx - r * k, cy - r * k, cx + r * k, cy + r * k), color)
    return page


def hang(page: Image.Image, sheet: Image.Image, x: float, y: float, size: float = 1, lean: float = 0) -> Image.Image:
    """The sheet on the wall with its middle at x, y, and a shadow under it. The bigger it is, the closer to us."""
    left, top, off = round(x - sheet.width / 2), round(y - sheet.height / 2), round(page.height * (.009 + .05 * max(0, size - 1)))
    if size != 1 or lean:  # in one go, and only what's on the page
        cos, sin = math.cos(math.radians(lean)) / size, math.sin(math.radians(lean)) / size
        sheet = sheet.transform(page.size, Image.AFFINE, (
            cos, -sin, sheet.width / 2 - cos * x + sin * y, sin, cos, sheet.height / 2 - sin * x - cos * y), Image.BILINEAR)
        left = top = 0
    page.paste((24, 10, 22), (left + off, top + off), sheet.getchannel("A").point(lambda v: v * 120 // 255))
    page.paste(sheet, (left, top), sheet)
    return page


def film_of(sheet: Image.Image) -> Film:
    """For at half size. The photo and the darkest corner of the paper are in there by themselves, or they'd lose their colors."""
    side = (sheet.width - PHOTO) // 2
    photo, corner = sheet.crop((side, TOP, side + PHOTO, TOP + PHOTO)), sheet.crop((sheet.width - 150, sheet.height - 150, *sheet.size))
    return Film([wall("wall", True)], [sheet, photo, photo, photo, corner, corner, corner, icon("games/qcoin.png", 59)],
                [BROWN, RED, GREEN, CREAM, STEEL, INK, BARS, WHITE])


def up(sheet: Image.Image, dx: float = 0, dy: float = 0) -> Image.Image:
    """Nailed to the small wall."""
    return nails(hang(wall("wall", True).copy(), sheet, X / 2 + dx, Y / 2 + dy), .5)


def nail_up(avatar: bytes, name: str, crime: str, coins: int) -> tuple[bytes, float]:
    """The poster flies to the wall, gets nailed down, and the reward counts up."""
    empty, back = poster(old_photo(avatar, PHOTO), name, crime, ""), wall("wall", True)
    strip = empty.crop((60, REWARD - 66, empty.width - 60, REWARD + 66))  # the part with the reward
    sheet, film = empty.reduce(2), film_of(money(empty, f"{coins:,}"))
    film.add(back, 250)
    for size, lean, time in ((1.9, 16, 40), (1.55, 11, 40), (1.28, 6, 40), (1.1, 2, 40), (.97, -2, 60), (1.02, 1, 60), (1, 0, 160)):
        film.add(hang(back.copy(), sheet, X / 2, Y / 2, size, lean), time)
    for shake, time in ((5, 50), (-4, 50), (2, 50), (0, 250)):
        film.add(up(sheet, shake, -shake), time)
    left, top = round(X / 2 - sheet.width / 2) + 30, round(Y / 2 - sheet.height / 2) + REWARD // 2 - 33
    for i in range(14):
        now = f"{round(coins * (1 - (1 - (i + 1) / 14) ** 2)):,}"
        film.add(money(strip.copy(), now, round(118 * between(i, (0, 1), (11, 1), (12, 1.1), (13, 1))), 66).reduce(2).convert("RGB"), 50, left, top)
    return film.done(.6)


def nailed(avatar: bytes, name: str, crime: str, coins: int) -> bytes:
    return jpeg(nails(hang(wall("wall", False).copy(), poster(old_photo(avatar, PHOTO), name, crime, f"{coins:,}"), X, Y), 1))


# --- once it's over: either they were caught, or they got away with the coins ---
def stamped(page: Image.Image, mark: Image.Image, size: float = 1) -> Image.Image:
    """Under the face, so people still see who it is."""
    if size != 1:
        mark = mark.resize((round(mark.width * size), round(mark.height * size)), Image.BILINEAR)
    page.paste(mark, (round((page.width - mark.width) / 2), round(page.height * .545 - mark.height / 2)), mark)
    return page


def close(avatar: bytes, name: str, line: str, coins: int, jail: bool) -> tuple[bytes, float]:
    """The bars come down if they were caught, and then the stamp."""
    full = poster(old_photo(avatar, PHOTO), name, line, f"{coins:,}")
    film, sheet, cell, side = film_of(full), full.reduce(2), bars(PHOTO).reduce(2), (full.width - PHOTO) // 4
    page, size = up(sheet), PHOTO // 2
    film.add(page, 500)
    if jail:
        for down, time in ((.2, 40), (.5, 40), (.85, 40), (1, 40), (.94, 50), (1, 300)):
            now, photo = sheet.copy(), sheet.crop((side, TOP // 2, side + size, TOP // 2 + size))
            photo.paste(cell, (0, round(size * (down - 1))), cell)
            now.paste(photo, (side, TOP // 2))
            page = up(now, 0, 4 if time == 50 else 0)
            film.add(page, time)
    mark = stamp(*STAMPS[jail]).reduce(2)
    for size, time in ((2.4, 40), (1.7, 40), (1.2, 40), (.92, 60), (1.04, 60), (1, 500)):
        film.add(stamped(page.copy(), mark, size), time)
    return film.done(.8)


def closed(avatar: bytes, name: str, line: str, coins: int, jail: bool) -> bytes:
    photo = old_photo(avatar, PHOTO)
    if jail:
        photo.paste(cell := bars(PHOTO), (0, 0), cell)
    page = nails(hang(wall("wall", False).copy(), poster(photo, name, line, f"{coins:,}"), X, Y), 1)
    return jpeg(stamped(page, stamp(*STAMPS[jail])))


# --- the board ---
def board(people: list[tuple[bytes, str, int]]) -> bytes:
    """The most wanted, with the highest reward first."""
    page, tilt = wall("board", False).copy(), (2, -1.5, 1)
    for i, (avatar, name, coins) in enumerate(people[:SHOWN]):
        sheet = poster(old_photo(avatar, PHOTO), name, "", f"{coins:,}")
        hang(page, sheet.resize((362, 460), Image.LANCZOS), 560 + (i - (min(len(people), SHOWN) - 1) / 2) * 366, 376, 1, tilt[i])
    return jpeg(place(page, [(sign("MOST WANTED", 84, 900, GOLD, 12, 1), 560, 72)]))
