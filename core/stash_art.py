"""The picture for /coins: the more someone has, the better the thing it's kept in. Counting up, it gets upgraded step by step.
Drawing is slow, so call these through core.drawing."""
import math
from functools import lru_cache

from PIL import Image

from core.cards import WHITE, jpeg
from core.game_art import CALM, HALF, LOSE, LOST, SOFT, WIN, W, Film, between, face, place, rays, sign, small_rays
from core.shop_art import GOLD, INK, icon, rounded, shade

BAR = (255, 222, 89), (250, 165, 15), (60, 26, 120)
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


@lru_cache(maxsize=2)
def filling(wide: int, tall: int) -> Image.Image:
    return shade((wide, tall), *BAR[:2])


def bar(full: float, k: float) -> Image.Image:
    """How far it is to the next stash."""
    wide, tall, edge = round((W - 220) * k), round(46 * k), round(6 * k)
    out = Image.new("RGBA", (wide + 2 * edge, tall + 2 * edge), (*INK, 0))
    out.paste(INK, (0, 0), rounded(out.size, out.height // 2))
    out.paste(BAR[2], (edge, edge), rounded((wide, tall), tall // 2))
    if full > 0:
        long = max(tall, round(wide * full))
        out.paste(filling(wide, tall).crop((0, 0, long, tall)), (edge, edge), rounded((long, tall), tall // 2))
    return out


def shape(path: str, size: int) -> Image.Image:
    """The next one, but only its shape."""
    out = Image.new("RGBA", (size, size), (*INK, 0))
    out.putalpha(icon(path, size).getchannel("A"))
    return out


def around(who: Image.Image, name: str, at: int, k: float) -> list[tuple]:
    """What stays the same while it's counting."""
    size = round(130 * k)
    after = shape(f"{STASHES[at + 1][2]}.png", size) if at + 1 < len(STASHES) else icon("stash/throne.png", size)
    return [(who, 116, 104), (sign(name, 58, 350, WHITE, 7, k, "lm", 36), 387, 104), (after, W - 92, 506)]


def stash(coins: int, total: int, line: str, k: float, size: float = 1, lean: float = 0) -> list[tuple]:
    """coins is what it shows, total what they really have. They differ while it's counting."""
    at = level(coins)
    art = icon(f"{STASHES[at][2]}.png", round(400 * k))
    if size != 1:
        art = art.resize((round(art.width * size),) * 2, Image.BILINEAR)
    least, top = STASHES[at][0], STASHES[at + 1][0] if at + 1 < len(STASHES) else 0
    return [
        (art.rotate(lean, Image.BILINEAR) if lean else art, X, Y), (sign(f"{coins:,}", 150, 490, GOLD if total else LOST, 14, k), 300, 278),
        (sign(STASHES[at][1], 58, 490, WHITE, 8, k), 300, 388), (bar((coins - least) / (top - least) if top else 1, k), W // 2 - 60, 511),
        *([(sign(f"{top - coins:,} more", 36, W - 220, WHITE, 6, k), W // 2 - 60, 511)] if at and top and line else []),
        *([(sign(line, 40, W - 60, SOFT, 6, k), W // 2, 586)] if line else []),
    ]


def count(avatar: bytes, name: str, total: int, line: str) -> tuple[bytes, float]:
    best, who = level(total), face(avatar, 150, GOLD).reduce(2)
    back, coin, still = small_rays(STASHES[best][3], X, Y), icon("games/qcoin.png", 37), [around(who, name, at, HALF) for at in range(best + 1)]
    film = Film([back], [who, who, *(icon(f"{s[2]}.png", 200) for s in STASHES[:best + 1]), coin], [WHITE, SOFT, GOLD, INK, LOST, *BAR])
    if not total:  # nothing to count, so it only sobs
        for i in range(27):
            film.move(back, [*stash(0, 0, line, HALF, 1 - .03 * abs(math.sin(i * .48)), 4 * math.sin(i * .48)), *still[0]])
        return film.done(.3)
    shown = 0
    for at in range(best + 1):
        least, steps = STASHES[at][0], 13 if at == best else 3
        most = total if at == best else STASHES[at + 1][0] - 1
        for i in range(steps):
            done, shown = (i + 1) / steps, shown + 1
            done = done if at < best else 1 - (1 - done) ** 2  # slows down at the end
            rain = [(coin, X + (n * 5 % 9 - 4) * 66, (shown * 44 + n * 271) % 700 - 60) for n in range(9)]
            film.move(back, [*rain, *stash(
                round(least + (most - least) * done), total, line if at == best and i > 7 else "", HALF, between(i, (0, 1.22), (3, 1)) if at else 1), *still[at]], 50)
    return film.done(.5)


def counted(avatar: bytes, name: str, total: int, line: str) -> bytes:
    at = level(total)
    return jpeg(place(rays(STASHES[at][3], X, Y), [*stash(total, total, line, 1), *around(face(avatar, 150, GOLD), name, at, 1)]))
