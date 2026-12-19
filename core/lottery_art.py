"""Pictures for the lottery: the machine with the pot next to it, and the draw, where everyone's profile picture is a ball.
Drawing is slow, so call these through core.drawing."""
import math
import random
from functools import lru_cache

from PIL import Image, ImageDraw

from core.cards import WHITE, font, jpeg
from core.game_art import CALM, FLASH, HALF, SOFT, WIN, Film, face, oval, place, rays, sign, small_rays
from core.shop_art import GOLD, INK, icon

MACHINE, AT = 580, (812, 312)  # how big it is, and where its middle goes
GLOBE, ROOM = (AT[0], AT[1] - round(.09 * MACHINE)), round(.344 * MACHINE)  # the middle of the glass, and how far it is to the edge
MOUTH = (AT[0], AT[1] + round(.355 * MACHINE))  # where the ball comes out
BALL, BALLS, LEFT = 82, 12, 300  # how big and how many, and the middle of the words
COLORS = ((239, 68, 68), (59, 130, 246), (34, 197, 94), (245, 158, 11), (236, 72, 153), (20, 184, 166), (168, 85, 247))
RING = (255, 236, 150)
FLY, DROP, OUT, REST = 46, 6, 13, 24  # frames: the balls fly around, the winner's drops out, rolls over, and the others lie down again


@lru_cache(maxsize=16)
def ball(n: int, size: int) -> Image.Image:
    """With a number, for when there are fewer people than balls."""
    s, color = size * 3, COLORS[n % len(COLORS)]
    out = Image.new("RGBA", (s, s), (*INK, 0))
    draw = ImageDraw.Draw(out)
    for inset, fill in ((0, INK), (.05, color), (.23, WHITE)):
        draw.ellipse((s * inset, s * inset, s * (1 - inset) - 1, s * (1 - inset) - 1), fill)
    draw.arc((s * .11, s * .11, s * .89, s * .89), 200, 250, tuple(c + (255 - c) * 2 // 3 for c in color), round(s * .055))
    draw.text((s / 2, s / 2), str(n), INK, font(round(s * .36)), anchor="mm")
    return out.reduce(3)


def numbered(size: int, first: int = 0) -> list[Image.Image]:
    return [ball(n * 11 % 50 + 1, size) for n in range(first, BALLS)]


@lru_cache(maxsize=1)
def tumble() -> list[list[tuple[float, float]]]:
    """Where every ball is, frame by frame, from the middle of the globe. They lie still at first and get blown around.
    It's the same every time, so the last picture has them where the animation left them. The first one is the winner's. On its
    way to the hole at the bottom it pushes the others aside."""
    dice, room, each, still = random.Random(4), ROOM - BALL / 2 - 2, BALL * .97, 120
    spots = [[(1.5 - i % 4) * each - 14 * (i // 4 % 2), room * .5 - i // 4 * each] for i in range(BALLS)]  # none under the shine
    speed, out = [[0.0, 0.0] for _ in range(BALLS)], []
    for n in range(still + FLY + DROP + OUT + REST):
        gone, falls = n >= still + FLY + DROP, still + FLY <= n < still + FLY + DROP
        if n == still + FLY:
            (x, y), low = spots[0], ROOM - BALL / 2
        for _ in range(3):  # small steps, or they'd jump through each other
            for spot, v in zip(spots[gone:], speed[gone:]):
                v[1] += 1
                if still <= n < still + FLY + DROP + OUT and spot[1] > room * .42 and dice.random() < .13:
                    v[0], v[1] = v[0] + dice.uniform(-14, 14), -dice.uniform(19, 33)
                v[0], v[1] = v[0] * .985, v[1] * .985
                spot[0], spot[1] = spot[0] + v[0], spot[1] + v[1]
            for _ in range(4):
                if falls:
                    t = (n - still - FLY + 1) / DROP
                    spots[0], speed[0] = [x * (1 - t), y + (low - y) * t], [0, 0]
                for i in range(gone, BALLS):
                    for j in range(gone, i):
                        dx, dy = spots[i][0] - spots[j][0], spots[i][1] - spots[j][1]
                        apart = math.hypot(dx, dy) or .01
                        if apart < each:
                            push, dx, dy = (each - apart) / 2, dx / apart, dy / apart
                            hit = (speed[i][0] - speed[j][0]) * dx + (speed[i][1] - speed[j][1]) * dy
                            for who, way in ((i, 1), (j, -1)):
                                spots[who][0], spots[who][1] = spots[who][0] + way * dx * push, spots[who][1] + way * dy * push
                                if hit < 0:
                                    speed[who][0], speed[who][1] = speed[who][0] - way * dx * hit * .85, speed[who][1] - way * dy * hit * .85
                for spot, v in zip(spots[gone:], speed[gone:]):
                    far = math.hypot(*spot)
                    if far > room:
                        dx, dy = spot[0] / far, spot[1] / far
                        spot[0], spot[1], out_ = dx * room, dy * room, v[0] * dx + v[1] * dy
                        if out_ > 0:
                            v[0], v[1] = v[0] - 1.5 * out_ * dx, v[1] - 1.5 * out_ * dy
        if falls:
            spots[0] = [x * (1 - t), y + (low - y) * t]
        if n >= still - 1:
            out.append([(left, top) for left, top in spots])
    return out


def machine(page: Image.Image, k: float) -> Image.Image:
    art = icon("lottery/machine.png", round(MACHINE * k))
    page.paste(art, (round(AT[0] * k - art.width / 2), round(AT[1] * k - art.height / 2)), art)
    return page


def inside(balls: list, spots: list, k: float) -> list[tuple]:
    """The balls, and the glass over them."""
    return [*((art, GLOBE[0] + x, GLOBE[1] + y) for art, (x, y) in zip(balls, spots)), (icon("lottery/glass.png", round(MACHINE * k)), *AT)]


def pot(coins: int, sold: str, rule: str) -> bytes:
    """What's in it now."""
    page = machine(rays(CALM, *GLOBE), 1)
    return jpeg(place(page, [
        *inside(numbered(BALL), tumble()[0], 1),
        (sign("LOTTERY", 92, 480, WHITE, 12, 1), LEFT, 84), (sign("Winner takes it all", 44, 520, SOFT, 6, 1), LEFT, 162),
        (sign(f"{coins:,}", 160, 500, GOLD, 14, 1), LEFT, 280), (sign("coins in the pot", 50, 500, WHITE, 7, 1), LEFT, 400),
        (sign(sold, 46, 520, WHITE, 7, 1), LEFT, 492), (sign(rule, 38, 520, SOFT, 6, 1), LEFT, 560),
    ]))


def won(name: str, coins: int, line: str, k: float) -> list[tuple]:
    return [(sign(name, 66, 520, WHITE, 9, k, least=36), LEFT, 388), (sign(f"+{coins:,}", 118, 540, GOLD, 13, k), LEFT, 484),
            (sign(line, 40, 540, SOFT, 6, k), LEFT, 592)]


def draw(avatar: bytes, others: list[bytes], name: str, coins: int, line: str) -> tuple[bytes, float]:
    """The balls fly around, one comes out, and it's the winner's."""
    calm, win = (machine(small_rays(colors, *GLOBE).copy(), HALF) for colors in (CALM, WIN))
    small = round(BALL * HALF)
    big = face(avatar, 250, GOLD).reduce(2)
    balls = [face(one, BALL - 24, RING).resize((small, small), Image.LANCZOS) for one in [avatar, *others[:BALLS - 1]]]
    balls += numbered(small, len(balls))
    film = Film([calm, win], [big, big, *balls, icon("lottery/machine.png", 290)], [WHITE, SOFT, GOLD, INK, FLASH, *COLORS])
    words = [(sign("LOTTERY", 92, 480, WHITE, 12, HALF), LEFT, 84), (sign("The pot", 44, 520, SOFT, 6, HALF), LEFT, 180),
             (sign(f"{coins:,}", 140, 500, GOLD, 13, HALF), LEFT, 292), (sign("And the winner is...", 46, 520, WHITE, 7, HALF), LEFT, 440)]
    spots = tumble()
    for i in range(FLY + DROP):
        film.move(calm, [*words, *inside(balls[::-1], spots[i][::-1], HALF)], 40)  # the winner's in front of the others
    for i in range(OUT):  # it comes out of the machine, and rolls over while it grows
        t = i / (OUT - 1)
        size = round(small + (big.width - small) * t)
        one = big.resize((size, size), Image.BILINEAR).rotate(360 * (1 - t), Image.BILINEAR) if t < 1 else big
        film.move(calm, [*words[:0 if t > .5 else 1 if t > .2 else 4], *inside(balls[1:], spots[FLY + DROP + i][1:], HALF), (
            one, MOUTH[0] + (LEFT - MOUTH[0]) * t, MOUTH[1] + (206 - MOUTH[1]) * t - 60 * math.sin(math.pi * t))], 40)
    coin = icon("games/qcoin.png", 37)
    for i in range(REST):
        rain = [(coin, 40 + n * 116, (i * 46 + n * 271) % 760 - 70) for n in (0, 1, 2, 3, 4, 9)]  # not over the machine
        film.move(win, [*(rain if i else [(oval(560, 560, FLASH), LEFT, 206)]), *inside(balls[1:], spots[FLY + DROP + OUT + i][1:], HALF),
                        (big, LEFT, 206), *won(name, coins, line, HALF)], 50)
    return film.done(.8)


def drawn(avatar: bytes, others: list[bytes], name: str, coins: int, line: str) -> bytes:
    balls = [face(one, BALL - 24, RING).resize((BALL, BALL), Image.LANCZOS) for one in others[:BALLS - 1]]
    balls += numbered(BALL, len(balls) + 1)
    return jpeg(place(machine(rays(WIN, *GLOBE), 1), [
        *inside(balls, tumble()[-1][1:], 1), (face(avatar, 250, GOLD), LEFT, 206), *won(name, coins, line, 1)]))
