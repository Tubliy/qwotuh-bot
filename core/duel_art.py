"""Pictures for /duel: a small fighting game with the players' profile pictures as heads.
In the fight everything is placed on a page half as big as the stills. Drawing is slow, so call these through core.drawing."""
import math
import random
from functools import lru_cache

from PIL import Image, ImageDraw

from core.cards import WHITE, jpeg
from core.game_art import FLASH, SMALL, SOFT, Film, W, dim, face, place, put, sign
from core.shop_art import ART, GOLD, INK, icon, rounded, shade, text

RINGS = ((217, 70, 239), (249, 115, 22))
DARK, FIRE = (24, 8, 52), (250, 130, 20)
# Where each pose stands, where its head goes, and how far that leans. Counted from the left bottom, and the left top.
POSES = {
    "stance": (148, (152, -40), 0), "punch": (170, (176, -40), -6), "kick": (97, (112, -42), 8),
    "hit": (235, (96, -34), 24), "out": (135, (-38, 58), 90), "win": (139, (139, 44), 0),
}
REACH = {"punch": 128, "kick": 138}  # from one to the other when it lands
WORDS = ("POW!", "BAM!", "BONK!", "SMACK!", "WHAM!", "OOF!")
WIDE, FLOOR, HOME = SMALL[0], 292, (172, 388)  # in the fight
BEAT = 40  # milliseconds for most frames. Both fighters are big, so more of them would take a phone too long to load


def arena() -> Image.Image:
    with Image.open(ART / "duel" / "arena.png") as im:
        return im.convert("RGB")


def body(pose: str, side: int, half: bool) -> Image.Image:
    """The second player wears orange. The small ones have few colors, which makes the fight a lot smaller."""
    with Image.open(ART / "duel" / f"{pose}.png") as im:
        art = im.convert("RGBA")
    if half:
        art = art.reduce(2)
    out = art.convert("RGB")
    if side:
        h, s, v = out.convert("HSV").split()
        out = Image.merge("HSV", (h.point(lambda n: (n + 55) % 256), s, v)).convert("RGB")
    if half:
        out = out.quantize(14, kmeans=1000, dither=Image.Dither.NONE).convert("RGB")  # kmeans keeps white the same white in every pose
    out.putalpha(art.getchannel("A"))
    return out.transpose(Image.Transpose.FLIP_LEFT_RIGHT) if side else out


@lru_cache(maxsize=12)  # 2 MB for all of them
def small_body(pose: str, side: int) -> Image.Image:
    return body(pose, side, True)


def fighter(head: Image.Image, side: int, pose: str, k: float = 1) -> tuple[Image.Image, float, float]:
    """The whole person, and where the middle of the picture is seen from between the feet. The photo isn't mirrored."""
    art, (feet, (x, y), lean) = body(pose, side, False) if k == 1 else small_body(pose, side), POSES[pose]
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


def burst(size: float, lean: float) -> Image.Image:
    """A comic book hit."""
    half = math.ceil(size * 1.12) + 1
    out = Image.new("RGBA", (half * 2, half * 2), (*INK, 0))
    for r, color in ((1.12, INK), (1, FIRE), (.8, GOLD), (.5, FLASH)):
        ImageDraw.Draw(out).polygon([(
            half + size * r * (1 if n % 2 else .58) * math.cos(math.tau * n / 22 + lean),
            half + size * r * (1 if n % 2 else .58) * math.sin(math.tau * n / 22 + lean)) for n in range(22)], color)
    return out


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

    def __init__(self, avatars: list[bytes], names: list[str], pot: int):
        self.names, self.pot, self.x, self.life, self.was = names, pot, list(map(float, HOME)), [1.0, 1.0], [1.0, 1.0]
        self.light = arena().reduce(2)
        self.dark = Image.blend(self.light, Image.new("RGB", SMALL, INK), .55)
        self.looks, self.hud = {}, None
        self.heads = [face(avatar, 136, ring).reduce(2) for avatar, ring in zip(avatars, RINGS)]
        paint = [tuple(colors[i:i + 3]) for side in (0, 1) if (colors := small_body("punch", side).convert("RGB").quantize(14).getpalette()) for i in range(0, 42, 3)]
        super().__init__([self.light, self.dark], [*self.heads, icon("games/swords.png", 62)], [WHITE, GOLD, INK, FIRE, FLASH, *paint])

    def look(self, side: int, pose: str, turn: int) -> tuple[Image.Image, float, float]:
        """Someone turned a lot goes around their own middle, and else around their feet."""
        if (side, pose, turn) not in self.looks:
            art, x, y = fighter(self.heads[side], side, pose, .5) if not turn else self.look(side, pose, 0)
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


def fight(avatars: list[bytes], names: list[str], pot: int, winner: int) -> tuple[bytes, float]:
    """Three hits each, in any order, and then the winner's knockout. Who's ahead until then is luck too."""
    film, loser, way = Fight(avatars, names, pot), 1 - winner, (1, -1)  # which way they look
    x = film.x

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
        film.was[other], film.life[other] = film.life[other], max(0, film.life[other] - loss)
        at, word = x[who] + (98 if move == "punch" else 112) * way[who], sign(random.choice(WORDS), 92, 500, WHITE, 12).rotate(12 * math.cos(spin * 7), Image.BICUBIC, expand=True)
        high = FLOOR - (130 if move == "punch" else 124)
        for i, size in enumerate((46, 66, 64, 54, 38)):
            if i:
                x[other] = min(max(x[other] + (15 - 3 * i) * way[who], 138), 422)  # or they'd slide out of the picture
            film.show(both(who, move, "hit"), front=who, turn=both(who, 0, -way[who] * (10, 8, 5, 2, 0)[i]), time=80 if i == 1 else BEAT, over=[
                (burst(size, spin), at, high), (word, at, high - 52 - min(i, 3) * 3)])
        film.was[other] = film.life[other]

    def settle(steps: int = 5) -> None:
        start = list(x)
        for i in range(1, steps + 1):
            t = 1 - (1 - i / steps) ** 2
            for n in (0, 1):
                x[n] = start[n] + (HOME[n] - start[n]) * .6 * t
            film.show()

    for size in (150, 120, 96, 80):
        film.show(over=[title("FIGHT!", size)])
    for i in range(6):  # both bounce on their feet
        film.show(hop=(4 * (i % 2), 4 * (1 - i % 2)), over=[title("FIGHT!", 80)], time=90)
    turns = [winner] * 3 + [loser] * 3
    random.shuffle(turns)
    for n, who in enumerate(turns):
        move = random.choice(("punch", "kick"))
        if n and turns[n - 1] == who:  # a combo: no step back first
            step_in(who, REACH[move], 2)
        else:
            settle()
            if random.random() < .3:  # the other one swings first and misses
                miss = 1 - who
                step_in(miss, REACH["kick"] + 14)
                for i in range(6):
                    x[who] -= 7.5 * way[who]
                    film.show(both(miss, "kick", "stance"), hop=both(miss, 0, 46 * math.sin(math.pi * (i + 1) / 7)), front=miss)
            step_in(who, REACH[move])
        land(who, move, random.uniform(.2, .27))
    settle()

    ahead = way[winner]  # the knockout. The lights go down and everything slows
    for i in range(5):
        film.show(turn=both(winner, i * 3 * ahead, 0), hop=both(winner, -i, 0), front=winner, dark=True, time=60 if i < 4 else 300)
    start, goal = x[winner], x[loser] - REACH["kick"] * ahead
    for i in range(1, 6):
        x[winner] = start + (goal - start) * i / 5
        film.show(both(winner, "kick" if i > 2 else "stance", "stance"), hop=both(winner, 56 * math.sin(math.pi * i / 6), 0), front=winner, dark=True)
    film.was[loser], film.life[loser] = film.life[loser], 0
    at, high, flash = x[winner] + 112 * ahead, FLOOR - 140, Image.new("RGB", SMALL, FLASH)
    film.move(flash, [], 50)
    for i, size in enumerate((100, 124, 128, 112, 80)):
        x[loser] += 2 * ahead
        film.show(both(winner, "kick", "hit"), hop=both(winner, 22, 4 * i), front=winner, time=90 if i == 1 else BEAT, over=[
            (burst(size, i * .4), at + (0, 5, -4, 3, 0)[i], high)])
    film.was[loser] = 0
    start, goal, back = x[loser], 426 if winner == 0 else 134, x[winner]
    for i in range(1, 13):  # flies off spinning
        t = i / 12
        x[loser], x[winner] = start + (goal - start) * t, back + (HOME[winner] + 30 * ahead - back) * min(1, t * 1.4)
        film.show(both(winner, "kick" if i < 3 else "stance", "out"), front=loser, turn=both(winner, 0, (1 - t) * 330 * ahead),
                  hop=both(winner, 22 * max(0, 1 - i / 3), 24 + 84 * math.sin(math.pi * min(1, .12 + t * .88)) - 24 * t))
    for size, hop, time in ((210, 12, BEAT), (160, 18, BEAT), (130, 13, BEAT), (114, 0, BEAT), (120, 7, BEAT), (120, 0, 600)):  # bounces
        film.show(both(winner, "stance", "out"), hop=both(winner, 0, hop), front=loser, over=[title("K.O.!", size, 200)], time=time)
    start, coin = x[winner], icon("games/qcoin.png", 34)
    for i in range(26):  # takes the middle, with coins raining down
        x[winner] = start + (WIDE // 2 - 62 * ahead - start) * min(1, i / 6)
        film.show(both(winner, "win", "out"), hop=both(winner, 22 * abs(math.sin(i * .6)) * (i < 16), 0), front=winner, hud=False, over=[
            *((coin, 34 + n * 70, (i * 15 + n * 97) % 360 - 30) for n in range(8)), title(f"{names[winner]} wins!", 54, 42)])
    return film.done(1)


def stand(page: Image.Image, avatar: bytes, side: int, pose: str, x: float, floor: float, wide: int) -> None:
    ImageDraw.Draw(page).ellipse((x - wide, floor - 18, x + wide, floor + 18), DARK)
    art, dx, dy = fighter(face(avatar, 136, RINGS[side]), side, pose)
    put(page, art, x + (0 if pose == "out" else dx), floor + dy)


def challenge(avatars: list[bytes], names: list[str], line: str) -> bytes:
    """Both ready, until the other one answers."""
    page = arena()
    for i, x in enumerate((245, W - 245)):
        stand(page, avatars[i], i, "stance", x, 500, 130)
    return jpeg(place(page, [
        *((sign(names[i], 54, 470, WHITE, 8, 1), x, 42) for i, x in enumerate((245, W - 245))),
        (icon("games/swords.png", 250), W // 2, 270), (sign(line, 62, W - 60, GOLD, 9, 1), W // 2, 574)]))


def fought(avatars: list[bytes], names: list[str], prize: int, winner: int) -> bytes:
    page, x = arena(), W // 2 + (-120 if winner == 0 else 120)
    page.paste(page.crop((0, 45, *page.size)), (0, 0))  # higher, to make room for the prize. The old floor fills the gap
    stand(page, avatars[1 - winner], 1 - winner, "out", W - 262 if winner == 0 else 262, 460, 220)
    stand(page, avatars[winner], winner, "win", x, 458, 130)
    return jpeg(place(page, [
        (icon("games/trophy.png", 200), 170 if winner == 0 else W - 170, 200), (sign(f"+{prize:,}", 112, W - 80, GOLD, 12, 1), W // 2, 528),
        (sign(f"{names[winner]} wins the duel", 40, W - 80, SOFT, 6, 1, least=24), W // 2, 600)]))
