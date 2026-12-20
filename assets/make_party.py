"""Draws the animations for hot potato, the boss fights and trivia: python assets/make_party.py

Needs pillow. Writes assets/party/*.gif from the art in assets/party and assets/boss. They're always the same, so the bot only has to send them.
"""
import math
import struct
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import party_art  # noqa: E402
from core.cards import WHITE  # noqa: E402
from core.game_art import CALM, FLASH, SOFT, W, Film, between, coins, oval, sign, small_rays  # noqa: E402
from core.shop_art import GOLD, INK, icon  # noqa: E402

RED, FLOOR = (248, 80, 80), 590


def save(name: str, film: Film, loop: bool) -> None:
    if loop:
        film.pack()
        head = struct.pack("<6s2H3B", b"GIF89a", *film.page.size, 0xF7, 0, 0) + bytes(film.colors.getpalette())
        data = b"".join([head, b"!\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00", *film.packed, b";"])
    else:
        data, _ = film.done()
    (party_art.MADE / f"{name}.gif").write_bytes(data)
    print(f"{name}.gif {len(data) // 1024} KB, {sum(film.times[:-1]) / 1000:.1f} s")


def title(words: str, size: int = 112, color: tuple = GOLD, y: int = 84) -> tuple:
    return sign(words, size, W - 60, color, size // 9), W // 2, y


def pop(words: str, t: float, y: int, size: int = 112, color: tuple = GOLD) -> list[tuple]:
    """Words that jump in too big and settle. t goes from 0 to 1."""
    if t <= 0:
        return []
    return [title(words, round(size * between(t, (0, .4), (.45, 1.25), (.75, .95), (1, 1))) // 4 * 4, color, y)]


def stand(art: Image.Image, squash: float = 1, hop: float = 0, lean: float = 0, x: float = W // 2, floor: int = FLOOR) -> tuple:
    """Feet on the floor. Squashed things get wider."""
    if squash != 1:
        art = art.resize((round(art.width / squash ** .5), round(art.height * squash)), Image.BILINEAR)
    tall = art.height
    if lean:
        art = art.rotate(lean, Image.BICUBIC, center=(art.width / 2, art.height))
    return art, x, floor - tall - hop


def shadow(wide: int) -> tuple:
    return oval(wide, 44, (20, 10, 30)), W // 2, FLOOR - 8


# --- hot potato ---
def tick() -> None:
    """It ticks for as long as someone is holding it."""
    back, calm, hot = party_art.kitchen().reduce(2), icon("party/potato.png", 165), icon("party/hot.png", 178)
    spark = icon("party/star.png", 34)
    film = Film([back], [calm, hot, spark], [GOLD, WHITE, RED, INK])
    for beat, (words, way) in enumerate((("Tick...", 1), ("Tock...", -1), ("Tick...", 1), ("TOCK!", -1))):
        for i in range(9):
            t = i / 9
            swing = math.sin(math.pi * t)
            glows = i < 3 if beat < 3 else i < 6  # it lights up with every beat
            squash = between(t, (0, .88), (.25, 1.06), (.5, .98), (.8, 1))
            size = round(124 * between(t, (0, 1.12), (.3, 1))) // 4 * 4
            jitter = 5 * math.sin(i * 2.6) if beat == 3 else 0
            art = [shadow(380), stand(hot if glows else calm, squash, 16 * swing, 7 * way * swing, W // 2 + jitter), title(words, size, RED if glows else WHITE)]
            if not glows:
                art.append((spark.rotate(i * 37, Image.BICUBIC), W // 2 + 92 - 34 * way * swing, FLOOR - 300 - 16 * swing + 6 * math.sin(i * 2)))
            film.move(back, art, 60)
    save("tick", film, True)


def boom() -> None:
    back, hot, blast, smoke = party_art.kitchen().reduce(2), icon("party/hot.png", 178), icon("party/boom.png", 300), icon("party/smoke.png", 150)
    film = Film([back], [hot, blast, smoke], [GOLD, RED, FLASH, INK, WHITE])
    for i in range(11):  # it swells
        size = round(178 * (1 + .5 * (i / 10) ** 2))
        film.move(back, [shadow(380), stand(hot.resize((size, size), Image.BILINEAR), 1, 0, 5 * math.sin(i * 2.4), W // 2 + 9 * math.sin(i * 3))], 50)
    for size in (500, 1300):
        film.move(back, [(oval(size, size, FLASH), W // 2, 380)], 50)
    for i in range(20):
        t = i / 19
        size = round(300 * between(t, (0, .7), (.15, 1.35), (.3, 1.15), (.55, 1), (.75, 0)))
        art = [(smoke.resize((round(150 * g),) * 2, Image.BILINEAR), W // 2 + dx * (.5 + t), 400 + dy - 150 * t)
               for dx, dy, late in ((-260, 30, .2), (240, 0, .25), (-60, 80, .3), (120, 90, .35))
               if (g := between(t, (late, 0), (late + .25, 1.1), (1, .9))) > .05]
        if size > 8:
            art.append((blast.resize((size, size), Image.BILINEAR), W // 2, 360))
        film.move(back, [*art, *pop("BOOM!", t / .4, 300 if t < .5 else round(between(t, (.5, 300), (.7, 260))), 190, GOLD)], 50)
    save("boom", film, False)


# --- trivia ---
def trivia() -> None:
    back, mark, coin = small_rays(CALM), icon("party/question.png", 190), icon("games/qcoin.png", 44)
    film = Film([back], [mark, coin], [GOLD, WHITE, SOFT, INK])
    line = sign("5 questions, 15 seconds each", 52, W - 60, SOFT, 6)
    turned = {lean: mark.resize((size, size), Image.BILINEAR).rotate(lean, Image.BICUBIC, expand=True) for lean, size in ((18, 110), (-18, 110))}
    for i in range(44):
        t = i / 43
        fall = between(t, (0, -200), (.16, 240), (.24, 190), (.32, 240), (1, 240))
        squash = between(t, (.15, 1), (.18, .8), (.26, 1.05), (.32, .94), (.4, 1))
        art = [(one, x, between(t, (late, -150), (late + .12, 260), (late + .2, 235), (1, 235)) + 8 * math.sin(i / 3 + x))
               for (one, x, late) in ((turned[18], 190, .22), (turned[-18], W - 190, .3)) if t > late]
        wobble = mark.resize((round(190 / squash ** .5), round(190 * squash)), Image.BILINEAR) if squash != 1 else mark
        size = round(132 * between(t, (.15, 1), (.2, 1.16), (.3, 1))) // 4 * 4  # there from the start, and jumps when the big one lands
        film.move(back, [*art, (wobble, W // 2, fall), title("Trivia time!", size, GOLD, 480), (line, W // 2, 580)], 50 if i else 400)
    save("trivia", film, False)


# --- the bosses ---
def poses(boss: str) -> tuple[Image.Image, ...]:
    return tuple(icon(f"boss/{boss}-{pose}.png", 228) for pose in ("mean", "rage", "out"))


def arrive(boss: str) -> None:
    back, (mean, rage, _), smoke = party_art.arena(boss).reduce(2), poses(boss), icon("party/smoke.png", 110)
    film, land = Film([back], [mean, rage, smoke], [GOLD, WHITE, SOFT, RED, INK]), 10
    for i in range(38):
        if i < land:
            film.move(back, [shadow(60 + 38 * i), *([stand(mean, 1.12, 900 * (1 - ((i + 1) / land) ** 2))] if i > 2 else []),
                             title("Boss fight!", 124, RED)], 50 if i else 500)
            continue
        t = (i - land) / 27
        squash = between(t, (0, .62), (.1, 1.12), (.2, .94), (.3, 1))
        dust = [(smoke.resize((round(110 * g),) * 2, Image.BILINEAR), W // 2 + way * (170 + 420 * t), FLOOR - 60 - 60 * t)
                for way in (-1, 1) if (g := between(t, (0, .7), (.15, 1.15), (.45, 0))) > .05]
        roars = .42 < t < .8
        film.move(back, [shadow(440), stand(rage if roars else mean, squash, 0, 2.5 * math.sin(i * 2.2) if roars else 0), *dust,
                         *pop(party_art.BOSSES[boss].name, (t - .4) / .25, 76, 112)], 50)
    save(f"{boss}-arrive", film, False)


def fight(boss: str) -> None:
    """People punch it from both sides."""
    back, (mean, _, _) = party_art.arena(boss).reduce(2), poses(boss)
    right, star = icon("party/glove.png", 105), icon("party/star.png", 110)
    left = right.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    film = Film([back], [mean, right, star], [GOLD, WHITE, INK])
    name = title(party_art.BOSSES[boss].name, 72, GOLD, 56)
    for way, glove, y in ((1, right, 400), (-1, left, 320)):
        for i in range(13):
            t = i / 13
            hit = between(t, (0, 0), (.3, 1), (.45, 1), (.8, 0))
            hurt = between(t, (.28, 0), (.38, 1), (.8, 0))
            art = [shadow(440), stand(mean, 1 - .06 * hurt + .015 * math.sin(t * math.tau), 0, -5 * way * hurt, W // 2 + 26 * way * hurt), name]
            if hit > 0:
                art.append((glove, W // 2 - way * (620 - 400 * hit), y))
            if .28 < t < .6:
                art.append((star.rotate(i * 20, Image.BICUBIC), W // 2 - way * 130, y))
            film.move(back, art, 60)
    save(f"{boss}-fight", film, True)


def rage(boss: str) -> None:
    """About to smash everyone who doesn't block."""
    page = party_art.arena(boss).reduce(2)
    back, (_, mad, _), shield = Image.blend(page, Image.new("RGB", page.size, (200, 16, 30)), .5), poses(boss), icon("party/shield.png", 105)
    film = Film([back], [mad, shield], [GOLD, WHITE, RED, INK])
    for i in range(14):
        beat = math.sin(math.tau * i / 7)
        film.move(back, [
            shadow(440), stand(mad, 1.03 + .04 * math.sin(math.tau * i / 14), 0, 2 * math.sin(i * 2.7), W // 2 + 8 * math.sin(i * 2.7)),
            *((shield, x, 400 + 12 * beat) for x in (150, W - 150)), title("BLOCK!", round(150 + 14 * beat) // 4 * 4, WHITE, 84)], 60)
    save(f"{boss}-rage", film, True)


def down(boss: str) -> None:
    back, (mean, _, out), star = party_art.arena(boss).reduce(2), poses(boss), icon("party/star.png", 56)
    big = icon("party/star.png", 300)
    film = Film([back], [mean, out, star, icon("games/qcoin.png", 42)], [GOLD, WHITE, FLASH, INK])
    for i in range(5):
        film.move(back, [shadow(440), stand(mean, 1, 0, 4 * math.sin(i * 3), W // 2 + 10 * math.sin(i * 3))], 60)
    for size in (200, 300):
        film.move(back, [shadow(440), stand(mean, .85), (big.resize((size, size), Image.BILINEAR), W // 2, 330)], 60)
    for i in range(42):
        t = i / 41
        hop = between(t, (0, 60), (.1, 190), (.24, 0), (.31, 40), (.38, 0), (1, 0))
        squash = between(t, (.23, 1), (.26, .72), (.32, 1.04), (.38, .95), (.45, 1))
        spun = out.rotate(300 * (.24 - t), Image.BICUBIC, expand=True) if t < .24 else out  # it flies over once
        art = [shadow(440), stand(spun, squash, hop - (spun.height - out.height) / 2)]
        if t > .4:  # it sees stars
            art += [(star, W // 2 + 150 * math.cos(a), FLOOR - 330 + 34 * math.sin(a)) for n in range(4) if (a := math.tau * (n / 4 + t * 1.6)) or True]
        if .24 < t < .95:
            art += coins((t - .24) / .7, FLOOR - 120, 14)
        film.move(back, [*art, *pop("KNOCKED OUT!", (t - .28) / .2, 90, 124)], 50)
    save(f"{boss}-down", film, False)


def away(boss: str) -> None:
    back, (mean, mad, _), smoke = party_art.arena(boss).reduce(2), poses(boss), icon("party/smoke.png", 110)
    film = Film([back], [mean, mad, smoke], [GOLD, WHITE, RED, SOFT, INK])
    for i in range(12):  # it laughs at them
        film.move(back, [shadow(440), stand(mad, 1 + .05 * math.sin(i * 1.6), 10 * abs(math.sin(i * .8)))], 60)
    for i in range(26):
        t = i / 25
        up = between(t, (0, 0), (.15, 0), (.5, 900))
        dust = [(smoke.resize((round(110 * g),) * 2, Image.BILINEAR), W // 2 + way * (60 + 300 * t), FLOOR - 50 - 60 * t)
                for way in (-1, 1) if (g := between(t, (.15, 0), (.35, 1.2), (.8, 0))) > .05]
        art = [stand(mean, between(t, (0, 1), (.12, .68), (.2, 1.15)), up)] if up < 890 else []
        film.move(back, [*([shadow(round(440 * (1 - up / 900)) + 8)] if up < 890 else []), *art, *dust, *pop("Got away!", (t - .45) / .3, 320, 150, RED)], 50)
    save(f"{boss}-away", film, False)


if __name__ == "__main__":
    tick()
    boom()
    trivia()
    for one in party_art.BOSSES:
        for make in (arrive, fight, rage, down, away):
            make(one)
