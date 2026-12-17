"""The picture for /coins: the more someone has, the better the thing it's kept in. Counting up, it gets upgraded step by step.
Drawing is slow, so call these through core.drawing."""
import io
import math
from functools import lru_cache

from PIL import Image, ImageDraw

from core.cards import WHITE, fit, png
from core.game_art import CALM, LOSE, WIN, W, Film, face, put, rays
from core.shop_art import GOLD, INK, icon, rounded, shade, text

SOFT, BAR = (233, 224, 255), ((255, 222, 89), (250, 165, 15), (60, 26, 120))
STASHES = (  # from how many coins, name, picture, colors behind it
    (0, "Empty wallet", "stash/wallet", LOSE),
    (1, "Piggy bank", "stash/piggy", CALM),
    (1_000, "Coin stack", "drops/stack-open", CALM),
    (5_000, "Money bag", "drops/bag-open", ((29, 78, 216), (37, 99, 235))),
    (15_000, "Treasure chest", "drops/chest-open", ((190, 24, 93), (219, 39, 119))),
    (50_000, "Bank vault", "drops/vault-open", ((14, 116, 144), (8, 145, 178))),
    (150_000, "Gold mountain", "stash/mountain", ((107, 33, 168), (126, 34, 206))),
    (500_000, "Golden throne", "stash/throne", WIN),
)
X, Y = 812, 232  # the middle of the stash


def level(coins: int) -> int:
    return max(i for i, (least, *_) in enumerate(STASHES) if coins >= least)


@lru_cache(maxsize=8)
def shadow(path: str, size: int) -> Image.Image:
    """The next one, but only its shape."""
    out = Image.new("RGBA", (size, size), (*INK, 0))
    out.putalpha(icon(path, size).getchannel("A"))
    return out


def bar(page: Image.Image, at: int, full: float, missing: int) -> None:
    """How far it is to the next stash."""
    left, top, wide, tall = 50, 488, W - 220, 46
    page.paste(INK, (left - 6, top - 6), rounded((wide + 12, tall + 12), 29))
    page.paste(BAR[2], (left, top), rounded((wide, tall), 23))
    if full > 0:
        long = max(tall, round(wide * full))
        page.paste(shade((long, tall), *BAR[:2]), (left, top), rounded((long, tall), 23))
    if at + 1 < len(STASHES):
        if at:
            text(ImageDraw.Draw(page), left + wide // 2, top + tall // 2, f"{missing:,} more", 36, wide, WHITE, 6)
        put(page, shadow(f"{STASHES[at + 1][2]}.png", 130), W - 92, top + 18)
    else:
        put(page, icon("stash/throne.png", 130), W - 92, top + 18)


def stash(who: Image.Image, name: str, coins: int, total: int, line: str, size: float = 1, lean: float = 0, rain: float | None = None) -> Image.Image:
    """coins is what it shows, total what they really have. They differ while it's counting."""
    at, home = level(coins), STASHES[level(total)]
    page = rays(home[3], X, Y).copy()
    if rain is not None:
        coin = icon("games/qcoin.png", 74)
        for n in range(9):
            put(page, coin, X + (n * 5 % 9 - 4) * 66, (rain * 900 + n * 271) % 700 - 60)
    art = icon(f"{STASHES[at][2]}.png", 400)
    if size != 1:
        art = art.resize((round(400 * size),) * 2, Image.BILINEAR)
    put(page, art.rotate(lean, Image.BICUBIC) if lean else art, X, Y)
    draw = ImageDraw.Draw(page)
    put(page, who, 116, 104)
    words, f = fit(draw, name, 58, 350, least=36)
    draw.text((212, 104), words, WHITE, f, anchor="lm", stroke_width=7, stroke_fill=INK)
    text(draw, 300, 278, f"{coins:,}", 150, 490, GOLD if total else (248, 113, 113), 14)
    text(draw, 300, 388, STASHES[at][1], 58, 490, WHITE, 8)
    least, top = STASHES[at][0], STASHES[at + 1][0] if at + 1 < len(STASHES) else 0
    bar(page, at, (coins - least) / (top - least) if top else 1, top - coins)
    text(draw, W // 2, 586, line, 40, W - 60, SOFT, 6)
    return page


def count(avatar: bytes, name: str, total: int, line: str) -> tuple[bytes, float]:
    who, best = face(avatar, 150, GOLD), level(total)
    art = [icon(f"{s[2]}.png", 400) for s in STASHES[:best + 1]]
    film = Film([rays(STASHES[best][3], X, Y).reduce(4)], [who, who, *art, icon("games/qcoin.png", 74)], [WHITE, SOFT, GOLD, INK, (248, 113, 113), *BAR])
    if not total:  # nothing to count, so it only sobs
        for i in range(16):
            film.add(stash(who, name, 0, 0, line, size=1 - .03 * abs(math.sin(i * .8)), lean=4 * math.sin(i * .8)))
        return film.done(.3)
    for at in range(best + 1):
        least, steps = STASHES[at][0], 10 if at == best else 5
        most = total if at == best else STASHES[at + 1][0] - 1
        for i in range(steps):
            done = (i + 1) / steps if at < best else 1 - (1 - (i + 1) / steps) ** 2  # slows down at the end
            film.add(stash(
                who, name, round(least + (most - least) * done), total, line if at == best and i > 5 else "",
                size={0: 1.22, 1: 1.1}.get(i, 1) if at else 1, rain=len(film.frames) / 22))
    return film.done(.3)


def counted(avatar: bytes, name: str, total: int, line: str) -> io.BytesIO:
    return png(stash(face(avatar, 150, GOLD), name, total, total, line))
