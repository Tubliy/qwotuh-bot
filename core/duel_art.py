"""Pictures for /duel: a small fighting game with the players' profile pictures as heads. Each theme has its own bodies, place and moves.
In the fight everything is placed on a page half as big as the stills. Drawing is slow, so call these through core.drawing."""
import math
import random
from functools import lru_cache
from typing import NamedTuple

from PIL import Image, ImageDraw

from core.cards import WHITE, jpeg
from core.game_art import FLASH, SMALL, SOFT, Film, W, dim, face, place, put, sign
from core.shop_art import ART, GOLD, INK, icon, rounded, shade, text

RINGS = ((217, 70, 239), (249, 115, 22))
DARK, FIRE = (24, 8, 52), (250, 130, 20)
PAINTS = 24  # colors of each fighter in the animation


class Theme(NamedTuple):
    """The pictures are in assets/duel, in a folder with its name. Distances are on the small page, seen from between the feet."""
    poses: dict[str, tuple]  # where each stands, where its head goes, and how far that leans. From the left bottom, and the left top
    words: tuple[str, ...]  # when a punch lands, or whatever they use for it
    kicks: tuple[str, ...] = ("POW!", "BAM!", "BONK!", "WHAM!", "OOF!")
    reach: dict[str, int] = {"punch": 128, "kick": 138}  # from one to the other when it lands
    bang: dict[str, tuple] = {"punch": (98, 130), "kick": (112, 124)}  # how far ahead and how high that is
    start: str = "FIGHT!"
    over: str = "K.O.!"
    shoots: tuple[int, int] | None = None  # the punch goes off from a distance, and this is where the shot comes out
    shot: str = ""  # one of these, or three bullets
    clash: str = ""  # both swing at the same time, and their swords meet
    last: str = ""  # what falls on the loser in the end, if it isn't a flying kick
    glow: tuple[tuple, tuple] = (FIRE, GOLD)  # of hits and shots, from the outside in


THEMES = {
    "ring": Theme({
        "stance": (148, (152, -40), 0), "punch": (170, (176, -40), -6), "kick": (97, (112, -42), 8),
        "hit": (235, (96, -34), 24), "out": (135, (-38, 58), 90), "win": (139, (139, 44), 0),
    }, ("POW!", "BAM!", "BONK!", "SMACK!", "WHAM!")),
    "space": Theme({
        "stance": (135, (124, 41), 0), "punch": (158, (152, -40), -4), "kick": (48, (118, -20), 8),
        "hit": (240, (100, 42), 22), "out": (145, (-30, 62), 90), "win": (135, (139, 152), 0),
    }, ("VWOOM!", "ZAP!", "SLASH!", "BZZT!", "WHOOSH!"), reach={"punch": 166, "kick": 176}, bang={"punch": (150, 128), "kick": (160, 140)},
        over="DEFEATED!", clash="CLASH!", glow=((14, 165, 233), (125, 226, 252))),
    "army": Theme({
        "stance": (132, (122, -28), 0), "punch": (155, (143, -38), 0), "kick": (48, (118, -15), 8),
        "hit": (240, (98, 40), 22), "out": (140, (-32, 55), 90), "win": (133, (137, 127), 0),
    }, ("RATATA!", "BOOM!", "PEW PEW!", "DIRECT HIT!"), reach={"punch": 216, "kick": 132}, bang={"punch": (206, 124), "kick": (112, 110)},
        start="GO GO GO!", over="ELIMINATED!", shoots=(119, 128), last="missile"),
    "dino": Theme({
        "stance": (215, (240, -30), 0), "punch": (232, (345, -28), -8), "kick": (143, (250, -28), 4),
        "hit": (250, (112, -16), 14), "out": (170, (-28, 92), 90), "win": (165, (170, 4), 0),
    }, ("CHOMP!", "CRUNCH!", "SLASH!", "RAWR!"), ("STOMP!", "BOOM!", "THUD!", "RAWR!"), {"punch": 144, "kick": 162}, {"punch": (124, 108), "kick": (142, 98)},
        start="RAWR!", over="EXTINCT!", last="meteor"),
    "pirate": Theme({
        "stance": (170, (186, 18), 0), "punch": (180, (234, -36), -4), "kick": (115, (221, 24), 4),
        "hit": (258, (130, 58), 12), "out": (150, (-30, 84), 90), "win": (160, (160, 86), 0),
    }, ("SLASH!", "SWISH!", "YARR!", "CLANG!"), reach={"punch": 172, "kick": 154}, bang={"punch": (152, 106), "kick": (136, 92)},
        start="ARRR!", over="SUNK!", clash="CLANG!", last="cannonball"),
    "magic": Theme({
        "stance": (165, (183, 12), 0), "punch": (185, (236, -36), -4), "kick": (118, (219, 4), 4),
        "hit": (255, (128, 52), 14), "out": (150, (-30, 82), 90), "win": (155, (157, 72), 0),
    }, ("POOF!", "ALAKAZAM!", "SPARKLE!", "ZAP!"), reach={"punch": 244, "kick": 152}, bang={"punch": (234, 110), "kick": (134, 88)},
        over="VANQUISHED!", shoots=(152, 110), shot="orb", last="fireball", glow=((147, 51, 234), (233, 168, 255))),
}
WIDE, FLOOR, HOME = SMALL[0], 292, (172, 388)  # in the fight
BEAT = 40  # milliseconds for most frames. Both fighters are big, so more of them would take a phone too long to load


def arena(theme: str) -> Image.Image:
    with Image.open(ART / "duel" / theme / "arena.png") as im:
        return im.convert("RGB")


def body(theme: str, pose: str, side: int, half: bool = False) -> Image.Image:
    """The second player wears orange."""
    with Image.open(ART / "duel" / theme / f"{pose}.png") as im:
        art = im.convert("RGBA")
    if half:
        art = art.reduce(2)
    out = art.convert("RGB")
    if side:
        h, s, v = out.convert("HSV").split()
        out = Image.merge("HSV", (h.point(lambda n: (n + 55) % 256), s, v)).convert("RGB")
    out.putalpha(art.getchannel("A"))
    return out.transpose(Image.Transpose.FLIP_LEFT_RIGHT) if side else out


@lru_cache(maxsize=2)
def paint(theme: str, side: int) -> Image.Image:
    """The few colors of the small ones, which make the fight a lot smaller. They're the same in every pose, or the clothes would flicker."""
    sheet = Image.new("RGB", (600, 100), INK)
    for i, pose in enumerate(THEMES[theme].poses):
        one = body(theme, pose, side, True).resize((100, 100), Image.NEAREST)
        sheet.paste(one, (i * 100, 0), one.getchannel("A").point(lambda n: 255 * (n > 200)))
    return sheet.quantize(PAINTS, kmeans=1000, dither=Image.Dither.NONE)


@lru_cache(maxsize=12)  # 2 MB for all of one theme
def small_body(theme: str, pose: str, side: int) -> Image.Image:
    art = body(theme, pose, side, True)
    out = art.convert("RGB").quantize(palette=paint(theme, side), dither=Image.Dither.NONE).convert("RGB")
    out.putalpha(art.getchannel("A"))
    return out


def fighter(head: Image.Image, theme: str, side: int, pose: str, k: float = 1) -> tuple[Image.Image, float, float]:
    """The whole person, and where the middle of the picture is seen from between the feet. The photo isn't mirrored."""
    art, (feet, (x, y), lean) = body(theme, pose, side, False) if k == 1 else small_body(theme, pose, side), THEMES[theme].poses[pose]
    feet, x, y = feet * k, x * k, y * k
    if side:
        feet, x, lean = art.width - feet, art.width - x, -lean
    room = round(150 * k)  # for the head, which sticks out
    out = Image.new("RGBA", (art.width + 2 * room, art.height + 2 * room))
    out.paste(art, (room, room))
    head = (dim(head) if pose == "out" else head).rotate(lean, Image.BICUBIC)
    out.alpha_composite(head, (round(room + x - head.width / 2), round(room + y - head.height / 2)))
    box = out.getbbox()
    return out.crop(box), (box[0] + box[2]) / 2 - room - feet, (box[1] + box[3]) / 2 - room - art.height


def burst(size: float, lean: float, glow: tuple = (FIRE, GOLD)) -> Image.Image:
    """A comic book hit."""
    half = math.ceil(size * 1.12) + 1
    out = Image.new("RGBA", (half * 2, half * 2), (*INK, 0))
    for r, color in ((1.12, INK), (1, glow[0]), (.8, glow[1]), (.5, FLASH)):
        ImageDraw.Draw(out).polygon([(
            half + size * r * (1 if n % 2 else .58) * math.cos(math.tau * n / 22 + lean),
            half + size * r * (1 if n % 2 else .58) * math.sin(math.tau * n / 22 + lean)) for n in range(22)], color)
    return out


@lru_cache(maxsize=4)
def prop(name: str, size: int, way: int) -> Image.Image:
    """Something that flies to the right, or to the left."""
    art = icon(f"duel/{name}.png", size)
    return art if way > 0 else art.transpose(Image.Transpose.FLIP_LEFT_RIGHT)


def shot(way: int, glow: tuple) -> Image.Image:
    """One bullet with its trail."""
    out = Image.new("RGBA", (116, 20), (*INK, 0))
    draw = ImageDraw.Draw(out)
    draw.polygon([(0, 10), (70, 1), (70, 19)], glow[0])
    draw.rounded_rectangle((58, 0, 114, 19), 9, INK)
    draw.rounded_rectangle((62, 4, 110, 15), 5, glow[1])
    return (out if way > 0 else out.transpose(Image.Transpose.FLIP_LEFT_RIGHT)).reduce(2)


def bars(names: list[str], life: list[float], was: list[float], pot: int) -> Image.Image:
    """The bars run empty towards the middle. White is what was just lost."""
    page, wide = Image.new("RGBA", (WIDE, 92), (*INK, 0)), 222
    for i in (0, 1):
        left = 12 if i == 0 else WIDE - 12 - wide
        page.paste(INK, (left - 4, 10), rounded((wide + 8, 32), 12))
        page.paste((70, 30, 60), (left, 14), rounded((wide, 24), 9))
        for much, colors in ((was[i], (WHITE, WHITE)), (life[i], ((255, 226, 90), (250, 150, 20)) if life[i] > .3 else ((255, 110, 110), (220, 20, 40)))):
            if (long := round(wide * much)) > 3:
                page.paste(shade((long, 24), *colors), (left + wide - long if i == 0 else left, 14), rounded((long, 24), 9))
        text(ImageDraw.Draw(page), left if i == 0 else left + wide, 59, names[i], 25, wide - 10, WHITE, 4, 18, "lm" if i == 0 else "rm")
    put(page, icon("games/swords.png", 62), WIDE // 2, 31)
    text(ImageDraw.Draw(page), WIDE // 2, 74, f"{pot:,}", 27, 110, GOLD, 4)
    return page


class Fight(Film):
    """Both fighters, and what happens to them. x is where they stand, from the left."""

    def __init__(self, avatars: list[bytes], names: list[str], pot: int, theme: str = "ring"):
        self.theme = theme
        self.names, self.pot, self.x, self.life, self.was = names, pot, list(map(float, HOME)), [1.0, 1.0], [1.0, 1.0]
        self.light = arena(theme).reduce(2)
        self.dark = Image.blend(self.light, Image.new("RGB", SMALL, INK), .55)
        self.looks, self.hud = {}, None
        self.heads = [face(avatar, 136, ring).reduce(2) for avatar, ring in zip(avatars, RINGS)]
        clothes = [tuple(colors[i:i + 3]) for side in (0, 1) if (colors := paint(theme, side).getpalette()) for i in range(0, 3 * PAINTS, 3)]
        flying = [prop(name, 50, 1) for name in (THEMES[theme].shot, THEMES[theme].last) if name]
        super().__init__([self.light, self.dark], [*self.heads, icon("games/swords.png", 62), *flying], [WHITE, GOLD, INK, FLASH, *THEMES[theme].glow, *clothes])

    def look(self, side: int, pose: str, turn: int) -> tuple[Image.Image, float, float]:
        """Someone turned a lot goes around their own middle, and else around their feet."""
        if (side, pose, turn) not in self.looks:
            art, x, y = fighter(self.heads[side], self.theme, side, pose, .5) if not turn else self.look(side, pose, 0)
            if turn:
                art, a = art.rotate(turn, Image.BILINEAR, expand=True), math.radians(turn)
                if abs(turn) <= 30:
                    x, y = x * math.cos(a) + y * math.sin(a), y * math.cos(a) - x * math.sin(a)
            self.looks[side, pose, turn] = art, x, y
        return self.looks[side, pose, turn]

    def show(
        self, poses: tuple = ("stance", "stance"), hop: tuple = (0, 0), turn: tuple = (0, 0), front: int = 0,
        over: list[tuple] = (), time: int = BEAT, dark: bool = False, hud: bool = True,
    ) -> None:
        """One frame. `over` goes on top, as (picture, x, y)."""
        key, shadows, people = (*self.life, *self.was), [], []
        if not self.hud or self.hud[0] != key:
            self.hud = key, bars(self.names, self.life, self.was, self.pot)
        for i in (1 - front, front):
            art, x, y = self.look(i, poses[i], round(turn[i]))
            shadows.append((shadow(round(58 - hop[i] * .2)), self.x[i], FLOOR - 1))
            people.append((art, self.x[i] + x, FLOOR - hop[i] + y))
        everything = [*([(self.hud[1], WIDE // 2, 46)] if hud else []), *shadows, *people, *over]
        self.move(self.dark if dark else self.light, [(art, x * 2, y * 2) for art, x, y in everything], time)


@lru_cache(maxsize=40)
def shadow(half: int) -> Image.Image:
    out = Image.new("RGBA", (half * 4, 32), (*DARK, 0))
    ImageDraw.Draw(out).ellipse((0, 0, half * 4 - 1, 31), DARK)
    return out.reduce(2)


def both(who: int, mine, other) -> tuple:
    return (mine, other) if who == 0 else (other, mine)


def title(words: str, size: int, y: int = 236) -> tuple:
    return sign(words, size * 2, W - 40, GOLD, 16), WIDE // 2, y


def fight(avatars: list[bytes], names: list[str], pot: int, winner: int, theme: str = "ring") -> tuple[bytes, float]:
    """Three hits each, in any order, and then the winner's knockout. Who's ahead until then is luck too."""
    film, loser, way = Fight(avatars, names, pot, theme), 1 - winner, (1, -1)  # which way they look
    x, has = film.x, THEMES[theme]

    def word(words: str, lean: float = 0) -> Image.Image:
        return sign(words, 92, 500, WHITE, 12).rotate(lean, Image.BICUBIC, expand=True)

    def step_in(who: int, gap: float, steps: int = 5) -> None:
        goal, start = min(max(x[1 - who] - gap * way[who], 70), 490), x[who]
        for i in range(1, steps + 1):
            t = i / steps
            x[who] = start + (goal - start) * t * t * (3 - 2 * t)
            film.show(hop=both(who, 14 * math.sin(math.pi * t), 0), turn=both(who, -6 * way[who] if t < 1 else 0, 0), front=who)
        film.show(turn=both(who, 8 * way[who], 0), front=who, time=60)  # winds up

    def land(who: int, move: str, loss: float) -> None:
        """One hit: a bang that stands still for a moment, and the other one slides back."""
        other, spin = 1 - who, random.random() * 6
        ahead, high = has.bang[move]
        at, high, says = x[who] + ahead * way[who], FLOOR - high, word(random.choice(has.words if move == "punch" else has.kicks), 12 * math.cos(spin * 7))
        if move == "punch" and has.shoots:
            fire(who, at)
        film.was[other], film.life[other] = film.life[other], max(0, film.life[other] - loss)
        for i, size in enumerate((46, 66, 64, 54, 38)):
            if i:
                x[other] = min(max(x[other] + (15 - 3 * i) * way[who], 146), 414)  # or they'd slide out of the picture
            film.show(both(who, move, "hit"), front=who, turn=both(who, 0, -way[who] * (10, 8, 5, 2, 0)[i]), time=80 if i == 1 else BEAT, over=[
                (burst(size, spin, has.glow), at, high), (says, min(max(at, says.width / 4), WIDE - says.width / 4), high - 52 - min(i, 3) * 3)])
        film.was[other] = film.life[other]

    def fire(who: int, to: float) -> None:
        """Three shots. The other one sees them coming."""
        ahead, high = has.shoots
        muzzle, far, bullet = x[who] + ahead * way[who], abs(to - x[who]) - ahead, prop(has.shot, 52, way[who]) if has.shot else shot(way[who], has.glow)
        for i in range(6):
            film.show(both(who, "punch", "stance"), front=who, turn=both(who, -3 * way[who] * (i % 2), 0), over=[
                *((bullet, muzzle + t * far * way[who], FLOOR - high + n * 3) for n in range(1 if has.shot else 3) if 0 < (t := (i - n * 1.4) / 3) <= 1),
                *([(burst(17, i, has.glow), muzzle + 8 * way[who], FLOOR - high)] if i % 2 == 0 and i < 5 else [])])

    def meet() -> None:
        """Both swing, and the swords stop each other."""
        middle, gap = (x[0] + x[1]) / 2, has.reach["punch"] + 44
        for i in range(1, 5):
            for n in (0, 1):
                x[n] += (middle - way[n] * gap / 2 - x[n]) * i / 4
            film.show(("punch", "punch") if i > 2 else ("stance", "stance"), turn=(-5 * (i < 3), 5 * (i < 3)))
        high, says = FLOOR - has.bang["punch"][1], word(has.clash)
        for i, size in enumerate((30, 48, 40, 52, 34)):
            film.show(("punch", "punch"), turn=(3 * (i % 2), -3 * (i % 2)), over=[(burst(size, i * .7, has.glow), middle, high), (says, middle, high - 56)], time=60)

    def settle(steps: int = 5) -> None:
        start = list(x)
        for i in range(1, steps + 1):
            t = 1 - (1 - i / steps) ** 2
            for n in (0, 1):
                x[n] = start[n] + (HOME[n] - start[n]) * .6 * t
            film.show()

    for size in (150, 120, 96, 80):
        film.show(over=[title(has.start, size)])
    for i in range(6):  # both bounce on their feet
        film.show(hop=(4 * (i % 2), 4 * (1 - i % 2)), over=[title(has.start, 80)], time=90)
    turns, misses = [winner] * 3 + [loser] * 3, 2  # with more of them it gets long, and slow to load
    random.shuffle(turns)
    for n, who in enumerate(turns):
        move = random.choice(("punch", "kick"))
        if n and turns[n - 1] == who:  # a combo: no step back first
            step_in(who, has.reach[move], 2)
        else:
            settle()
            if misses and random.random() < .3:  # the other one swings first and misses
                miss, misses = 1 - who, misses - 1
                if has.clash:
                    meet()
                    settle(3)
                else:
                    step_in(miss, has.reach["kick"] + 14)
                    for i in range(6):
                        x[who] -= 7.5 * way[who]
                        film.show(both(miss, "kick", "stance"), hop=both(miss, 0, 46 * math.sin(math.pi * (i + 1) / 7)), front=miss)
            step_in(who, has.reach[move])
        land(who, move, random.uniform(.2, .27))
    settle()

    ahead, (far, up) = way[winner], has.bang["kick"]  # the knockout. The lights go down and everything slows
    pose = "win" if has.last else "kick"
    if has.last:  # called down from the sky
        for i in range(5):
            film.show(both(winner, "win", "stance"), hop=both(winner, 10 * (i % 2), 0), front=winner, dark=True, time=90)
        falls = prop(has.last, 150, ahead)
        for i in range(1, 9):
            t = i / 8
            film.show(both(winner, "win", "stance"), turn=both(winner, 0, ahead * 3 * (i % 2)), front=winner, dark=True, over=[
                (falls, x[loser] - (1 - t) * 260 * ahead, -90 + t * (FLOOR - 40))])
        at, high = x[loser], FLOOR - 100
    else:
        for i in range(5):
            film.show(turn=both(winner, i * 3 * ahead, 0), hop=both(winner, -i, 0), front=winner, dark=True, time=60 if i < 4 else 300)
        start, goal = x[winner], x[loser] - has.reach["kick"] * ahead
        for i in range(1, 6):
            x[winner] = start + (goal - start) * i / 5
            film.show(both(winner, "kick" if i > 2 else "stance", "stance"), hop=both(winner, 56 * math.sin(math.pi * i / 6), 0), front=winner, dark=True)
        at, high = x[winner] + far * ahead, FLOOR - up - 16
    film.was[loser], film.life[loser] = film.life[loser], 0
    flash = Image.new("RGB", SMALL, FLASH)
    film.move(flash, [], 50)
    for i, size in enumerate((100, 124, 128, 112, 80)):
        x[loser] += 2 * ahead
        film.show(both(winner, pose, "hit"), hop=both(winner, 0 if has.last else 22, 4 * i), front=winner, time=90 if i == 1 else BEAT, over=[
            (burst(size, i * .4, has.glow), at + (0, 5, -4, 3, 0)[i], high)])
    film.was[loser] = 0
    start, goal, back = x[loser], 426 if winner == 0 else 134, x[winner]
    for i in range(1, 13):  # flies off spinning
        t = i / 12
        x[loser], x[winner] = start + (goal - start) * t, back + (HOME[winner] + 30 * ahead - back) * min(1, t * 1.4)
        film.show(both(winner, pose if i < 3 else "stance", "out"), front=loser, turn=both(winner, 0, (1 - t) * 330 * ahead),
                  hop=both(winner, 0 if has.last else 22 * max(0, 1 - i / 3), 24 + 84 * math.sin(math.pi * min(1, .12 + t * .88)) - 24 * t))
    for size, hop, time in ((210, 12, BEAT), (160, 18, BEAT), (130, 13, BEAT), (114, 0, BEAT), (120, 7, BEAT), (120, 0, 600)):  # bounces
        film.show(both(winner, "stance", "out"), hop=both(winner, 0, hop), front=loser, over=[title(has.over, size, 200)], time=time)
    start, coin = x[winner], icon("games/qcoin.png", 34)
    for i in range(26):  # takes the middle, with coins raining down
        x[winner] = start + (WIDE // 2 - 62 * ahead - start) * min(1, i / 6)
        film.show(both(winner, "win", "out"), hop=both(winner, 22 * abs(math.sin(i * .6)) * (i < 16), 0), front=winner, hud=False, over=[
            *((coin, 34 + n * 70, (i * 15 + n * 97) % 360 - 30) for n in range(8)), title(f"{names[winner]} wins!", 54, 42)])
    return film.done(1)


def stand(page: Image.Image, avatar: bytes, theme: str, side: int, pose: str, x: float, floor: float, wide: int) -> None:
    ImageDraw.Draw(page).ellipse((x - wide, floor - 18, x + wide, floor + 18), DARK)
    art, dx, dy = fighter(face(avatar, 136, RINGS[side]), theme, side, pose)
    if pose == "out":  # all of it in the picture, however long they are
        x, dx = min(max(x, art.width / 2 + 6), W - art.width / 2 - 6), 0
    k = min(1, (floor - 4) / art.height)  # a sword held up stays in the picture
    put(page, art.resize((round(art.width * k), round(art.height * k))), x + dx * k, floor + dy * k)


def challenge(avatars: list[bytes], names: list[str], line: str, theme: str = "ring") -> bytes:
    """Both ready, until the other one answers."""
    page = arena(theme)
    for i, x in enumerate((245, W - 245)):
        stand(page, avatars[i], theme, i, "stance", x, 500, 130)
    return jpeg(place(page, [
        *((sign(names[i], 54, 470, WHITE, 8, 1), x, 42) for i, x in enumerate((245, W - 245))),
        (icon("games/swords.png", 250), W // 2, 270), (sign(line, 62, W - 60, GOLD, 9, 1), W // 2, 574)]))


def fought(avatars: list[bytes], names: list[str], prize: int, winner: int, theme: str = "ring") -> bytes:
    page, x = arena(theme), W // 2 + (-120 if winner == 0 else 120)
    page.paste(page.crop((0, 45, *page.size)), (0, 0))  # higher, to make room for the prize. The old floor fills the gap
    stand(page, avatars[1 - winner], theme, 1 - winner, "out", W - 262 if winner == 0 else 262, 460, 220)
    stand(page, avatars[winner], theme, winner, "win", x, 458, 130)
    return jpeg(place(page, [
        (icon("games/trophy.png", 200), 170 if winner == 0 else W - 170, 200), (sign(f"+{prize:,}", 112, W - 80, GOLD, 12, 1), W // 2, 528),
        (sign(f"{names[winner]} wins the duel", 40, W - 80, SOFT, 6, 1, least=24), W // 2, 600)]))
