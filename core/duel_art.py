"""Pictures for /duel: a small fighting game with the players' profile pictures as heads.
The fight is drawn at half size, the stills at full size. Drawing is slow, so call these through core.drawing."""
import io
import math
import random
from functools import lru_cache

from PIL import Image, ImageDraw

from core.cards import WHITE, fit, png
from core.game_art import Film, W, dim, face, put
from core.shop_art import ART, GOLD, INK, icon, rounded, shade, text

RINGS = ((217, 70, 239), (249, 115, 22))
SOFT = (233, 224, 255)
# Where each pose stands, where its head goes, and how far that leans. Counted from the left bottom, and the left top.
POSES = {
    "stance": (148, (152, -40), 0), "punch": (170, (176, -40), -6), "kick": (97, (112, -42), 8),
    "hit": (235, (96, -34), 24), "out": (135, (-38, 58), 90), "win": (139, (139, 44), 0),
}
REACH = {"punch": 128, "kick": 138}  # from one to the other when it lands
WORDS = ("POW!", "BAM!", "BONK!", "SMACK!", "WHAM!", "OOF!")
FLOOR, HOME = 292, (172, 388)  # in the fight


@lru_cache(maxsize=1)
def arena() -> Image.Image:
    with Image.open(ART / "duel" / "arena.png") as im:
        return im.convert("RGB")


def body(pose: str, side: int) -> Image.Image:
    """The second player wears orange."""
    with Image.open(ART / "duel" / f"{pose}.png") as im:
        art = im.convert("RGBA")
    if not side:
        return art
    h, s, v = art.convert("RGB").convert("HSV").split()
    out = Image.merge("HSV", (h.point(lambda n: (n + 55) % 256), s, v)).convert("RGB")
    out.putalpha(art.getchannel("A"))
    return out


def fighter(avatar: bytes, side: int, pose: str) -> Image.Image:
    """With the feet in the middle of the bottom. The second player looks the other way, but the photo isn't mirrored."""
    out, art, (feet, (x, y), lean) = Image.new("RGBA", (640, 560)), body(pose, side), POSES[pose]
    if side:
        art = art.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        feet, x, lean = art.width - feet, art.width - x, -lean
    left, top = 320 - feet, 560 - art.height
    out.alpha_composite(art, (left, top))
    head = face(avatar, 136, RINGS[side])
    put(out, (dim(head) if pose == "out" else head).rotate(lean, Image.BICUBIC), left + x, top + y)
    return out


def stand(page: Image.Image, art: Image.Image, x: float, floor: float, hop: float = 0, turn: float = 0) -> None:
    """Feet on the floor at x. Someone who's down turns around their own middle."""
    y = floor - hop - art.height / 2
    if turn and abs(turn) > 30:
        box = art.getbbox()
        y, art = floor - hop - (box[3] - box[1]) / 2, art.crop(box)
    put(page, art.rotate(turn, Image.BICUBIC, expand=True) if turn else art, x, y)


def burst(page: Image.Image, x: float, y: float, size: float, word: str, lean: float) -> None:
    """A comic book hit."""
    draw = ImageDraw.Draw(page)
    for r, color in ((1.12, INK), (1, (250, 130, 20)), (.8, GOLD), (.5, (255, 252, 235))):
        draw.polygon([(
            x + size * r * (1 if n % 2 else .58) * math.cos(math.tau * n / 22 + lean),
            y + size * r * (1 if n % 2 else .58) * math.sin(math.tau * n / 22 + lean)) for n in range(22)], color)
    if word:
        label = Image.new("RGBA", (260, 110))
        text(ImageDraw.Draw(label), 130, 55, word, round(size * .72), 250, WHITE, 6)
        put(page, label.rotate(12 * math.cos(lean * 7), Image.BICUBIC), x, y - size * .9)


def health(page: Image.Image, names: list[str], life: list[float], was: list[float], pot: int) -> None:
    """The bars run empty towards the middle. White is what was just lost."""
    draw, wide = ImageDraw.Draw(page), 222
    for i in (0, 1):
        left = 12 if i == 0 else W // 2 - 12 - wide
        page.paste(INK, (left - 4, 10), rounded((wide + 8, 32), 12))
        page.paste((70, 30, 60), (left, 14), rounded((wide, 24), 9))
        for much, colors in ((was[i], (WHITE, WHITE)), (life[i], ((255, 226, 90), (250, 150, 20)) if life[i] > .3 else ((255, 110, 110), (220, 20, 40)))):
            if (long := round(wide * much)) > 3:
                page.paste(shade((long, 24), *colors), (left + wide - long if i == 0 else left, 14), rounded((long, 24), min(9, long // 2)))
        words, f = fit(draw, names[i], 25, wide - 10, least=18)
        draw.text((left if i == 0 else left + wide, 59), words, WHITE, f, anchor="lm" if i == 0 else "rm", stroke_width=4, stroke_fill=INK)
    swords = icon("games/swords.png", 62)
    put(page, swords, W // 4, 28)
    text(draw, W // 4, 74, f"{pot:,}", 27, 110, GOLD, 4)


def fight(avatars: list[bytes], names: list[str], pot: int, winner: int) -> tuple[bytes, float]:
    """Three hits each, in any order, and then the winner's knockout. Who's ahead until then is luck too."""
    looks = [{pose: fighter(a, side, pose).reduce(2) for pose in POSES} for side, a in enumerate(avatars)]
    back, heads = arena().reduce(2), [face(a, 136, RINGS[i]) for i, a in enumerate(avatars)]
    paint = [tuple(colors[i:i + 3]) for side in (0, 1) if (colors := body("punch", side).convert("RGB").quantize(14).getpalette()) for i in range(0, 42, 3)]
    film = Film([back.reduce(2)], [*heads, icon("games/swords.png", 62)], [WHITE, GOLD, INK, (250, 130, 20), *paint])
    x, life, was, loser = list(map(float, HOME)), [1.0, 1.0], [1.0, 1.0], 1 - winner

    def frame(poses: tuple = ("stance", "stance"), hop: tuple = (0, 0), time: int = 50, turn: tuple = (0, 0), front: int = 0,
              shake: float = 0, over=None, bars: bool = True, dark: float = 0) -> None:
        page = back.copy()
        if dark:
            page = Image.blend(page, Image.new("RGB", page.size, INK), dark)
        draw = ImageDraw.Draw(page)
        for i in (1 - front, front):
            wide = 58 - hop[i] * .2
            draw.ellipse((x[i] - wide, FLOOR - 9, x[i] + wide, FLOOR + 7), fill=(24, 8, 52))
        for i in (1 - front, front):
            stand(page, looks[i][poses[i]], x[i], FLOOR, hop[i], turn[i])
        if shake:
            moved = page.copy()
            page.paste(moved, (round(shake), round(-shake / 2)))
        if bars:
            health(page, names, life, was, pot)
        if over:
            over(page)
        film.add(page, time)

    def both(who: int, mine, other) -> tuple:
        return (mine, other) if who == 0 else (other, mine)

    def title(words: str, size: int, y: int = 236):
        return lambda page: text(ImageDraw.Draw(page), W // 4, y, words, size, W // 2 - 20, GOLD, 8)

    def step_in(who: int, gap: float, steps: int = 3) -> None:
        way = 1 if who == 0 else -1
        goal, start = min(max(x[1 - who] - gap * way, 70), 490), x[who]
        for i in range(1, steps + 1):
            x[who] = start + (goal - start) * i / steps
            frame(hop=both(who, 14 * math.sin(math.pi * i / steps), 0), turn=both(who, -5 * way, 0), front=who, time=40)

    def land(who: int, move: str, loss: float) -> None:
        """One hit: a flash, the bang, and the other one slides back."""
        way, word, spin = 1 if who == 0 else -1, random.choice(WORDS), random.random() * 6
        was[1 - who], life[1 - who] = life[1 - who], max(0, life[1 - who] - loss)
        at = x[who] + (98 if move == "punch" else 112) * way, FLOOR - (130 if move == "punch" else 124)
        for i, (size, shake) in enumerate(((46, 7), (62, -5), (56, 0), (40, 0))):
            x[1 - who] = min(max(x[1 - who] + (12 - 3 * i) * way, 118), 442)  # or they'd slide out of the picture
            frame(both(who, move, "hit"), front=who, shake=shake, time=45 if i else 70,
                  over=lambda page, size=size: burst(page, *at, size, word, spin))
        was[1 - who] = life[1 - who]

    def settle(steps: int = 3) -> None:
        start = list(x)
        for i in range(1, steps + 1):
            for n in (0, 1):
                x[n] = start[n] + (HOME[n] - start[n]) * .6 * i / steps
            frame(hop=(5 * (i % 2), 5 * (1 - i % 2)))

    for i, size in enumerate((150, 110, 88, 80, 80, 80, 80)):
        frame(hop=(6 * (i % 2), 6 * (1 - i % 2)), over=title("FIGHT!", size), time=70)
    turns = [winner] * 3 + [loser] * 3
    random.shuffle(turns)
    for n, who in enumerate(turns):
        move = random.choice(("punch", "kick"))
        if n and turns[n - 1] == who:  # a combo: no step back first
            step_in(who, REACH[move], 1)
        else:
            settle()
            if random.random() < .3:  # the other one swings first and misses
                miss = 1 - who
                step_in(miss, REACH["kick"] + 14)
                way = 1 if who == 1 else -1
                for i in range(4):
                    x[who] += 11 * way
                    frame(both(miss, "kick", "stance"), hop=both(miss, 0, 46 * math.sin(math.pi * (i + 1) / 5)), front=miss)
            step_in(who, REACH[move])
        land(who, move, random.uniform(.2, .27))
    settle(4)

    way = 1 if winner == 0 else -1  # the knockout
    for i in range(4):  # the lights go down and everything slows
        frame(hop=both(winner, -4 * i, 0), turn=both(winner, 4 * i * way, 0), front=winner, dark=.15 * (i + 1), time=70 if i < 3 else 380)
    start = x[winner]
    for i in range(1, 5):
        x[winner] = start + (x[loser] - REACH["kick"] * way - start) * i / 4
        frame(both(winner, "kick" if i > 2 else "stance", "stance"), hop=both(winner, 70 * math.sin(math.pi * i / 4.6), 0), front=winner, dark=.6, time=45)
    was[loser], life[loser] = life[loser], 0
    at = x[winner] + 112 * way, FLOOR - 140
    film.add(Image.new("RGB", back.size, (255, 252, 235)), 60)
    for i, size in enumerate((104, 122, 112)):
        frame(both(winner, "kick", "hit"), hop=both(winner, 22, 10 * i), front=winner, shake=(14, -12, 9)[i], dark=.6, time=110 if i == 0 else 60,
              over=lambda page, size=size: burst(page, *at, size, "", i))
    was[loser] = 0
    start, goal = x[loser], 426 if winner == 0 else 134
    for i in range(1, 10):  # flies off spinning
        t = i / 9
        x[loser] = start + (goal - start) * t
        x[winner] += (HOME[winner] + 30 * way - x[winner]) * .25
        frame(both(winner, "stance", "out"), hop=both(winner, 0, 150 * math.sin(math.pi * min(1, t * .92 + .08))), turn=both(winner, 0, (1 - t) * 340 * way), front=loser, dark=.3, time=45)
    for i, size in enumerate((210, 150, 118, 126, 120, 120)):
        frame(both(winner, "stance", "out"), hop=both(winner, 0, (0, 16, 20, 8, 0, 0)[i]), shake=(10, -8, 5, 0, 0, 0)[i], time=50 if i < 5 else 420, front=loser,
              over=title("K.O.!", size, 200))
    start, coin = x[winner], icon("games/qcoin.png", 34)
    for i in range(18):  # takes the middle, with coins raining down
        x[winner] = start + (W // 4 - 62 * way - start) * min(1, i / 5)

        def rain(page: Image.Image) -> None:
            for n in range(11):
                put(page, coin, 26 + n * 51, (i * 21 + n * 97) % 360 - 30)
            title(f"{names[winner]} wins!", 54, 42)(page)
        frame(both(winner, "win", "out"), hop=both(winner, 22 * abs(math.sin(i * .8)), 0), front=winner, over=rain, time=60, bars=False)
    return film.done(.6)


def challenge(avatars: list[bytes], names: list[str], line: str) -> io.BytesIO:
    """Both ready, until the other one answers."""
    page = arena().copy()
    draw = ImageDraw.Draw(page)
    for i, x in enumerate((245, W - 245)):
        draw.ellipse((x - 130, 482, x + 130, 518), fill=(24, 8, 52))
        stand(page, fighter(avatars[i], i, "stance"), x, 500)
        text(draw, x, 42, names[i], 54, 470, WHITE, 8)
    put(page, icon("games/swords.png", 250), W // 2, 270)
    text(draw, W // 2, 574, line, 62, W - 60, GOLD, 9)
    return png(page)


def fought(avatars: list[bytes], names: list[str], prize: int, winner: int) -> io.BytesIO:
    page, x = arena().copy(), W // 2 + (-120 if winner == 0 else 120)
    page.paste(page.crop((0, 45, *page.size)), (0, 0))  # higher, to make room for the prize. The old floor fills the gap
    draw, away = ImageDraw.Draw(page), W - 262 if winner == 0 else 262
    for at, wide in ((x, 130), (away, 220)):
        draw.ellipse((at - wide, 438, at + wide, 474), fill=(24, 8, 52))
    stand(page, fighter(avatars[1 - winner], 1 - winner, "out"), away, 462)
    stand(page, fighter(avatars[winner], winner, "win"), x, 460)
    put(page, icon("games/trophy.png", 200), 170 if winner == 0 else W - 170, 200)
    text(draw, W // 2, 528, f"+{prize:,}", 112, W - 80, GOLD, 12)
    text(draw, W // 2, 600, f"{fit(draw, names[winner], 40, 560, least=36)[0]} wins the duel", 40, W - 80, SOFT, 6)
    return png(page)
