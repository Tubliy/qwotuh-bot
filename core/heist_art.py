"""Pictures for /heist: a still for every choice, and an animation for what comes of it.
Faces come in the order of the crew. Drawing is slow, so call these through core.drawing."""
import io
import math
import random
from functools import lru_cache

from PIL import Image, ImageDraw, ImageOps

from core.cards import WHITE, png
from core.game_art import Film, W, coins, dim, face, put
from core.shop_art import ART, GOLD, INK, icon, text

RED, SOFT, VIOLET = (248, 80, 80), (233, 224, 255), (168, 85, 247)
WIRES = {"red": (239, 68, 68), "blue": (59, 130, 246), "yellow": (250, 204, 21), "white": (241, 245, 249)}
SPOTS = {"locker": "Locker", "crate": "Crate", "trash": "Trash can", "curtain": "Curtain"}
PLACES = (170, 430, 690, 950)  # where the four wires and the four hiding spots are
FLOOR = 470


@lru_cache(maxsize=1)
def scene(name: str) -> Image.Image:
    with Image.open(ART / "heist" / f"{name}.png") as im:
        return im.convert("RGB")


def robbers(avatars: list[bytes], size: int) -> list[Image.Image]:
    """Their profile pictures with a bandit mask on."""
    out, mask = [], icon("heist/mask.png", round(size * .96))
    for avatar in avatars:
        photo = face(avatar, size, VIOLET)
        photo.alpha_composite(mask, ((photo.width - mask.width) // 2, round(photo.height * .4 - mask.height / 2)))
        out.append(photo)
    return out


def gather(page: Image.Image, faces: list[Image.Image], x: float, y: float, width: int) -> None:
    """Side by side around x, over each other when there isn't room."""
    if faces:
        step = min(faces[0].width + 8, (width - faces[0].width) / max(1, len(faces) - 1))
        for i, one in enumerate(faces):
            put(page, one, x + (i - (len(faces) - 1) / 2) * step, y)


def say(page: Image.Image, headline: str, color, line: str, size: int = 84) -> Image.Image:
    """On the floor, under everything."""
    draw = ImageDraw.Draw(page)
    text(draw, W // 2, 530, headline, size, W - 60, color, 11)
    text(draw, W // 2, 596, line, 42, W - 60, SOFT, 6)
    return page


def lit(page: Image.Image, color, much: float) -> Image.Image:
    return Image.blend(page, Image.new("RGB", page.size, color), much)


NEAR = (220, 20, 40), .16  # they're on their way


def flash(i: int) -> tuple[tuple[int, int, int], float]:
    """Police lights."""
    return ((220, 20, 40), .38) if i // 2 % 2 == 0 else ((30, 60, 230), .3)


def film(place: str, *art: Image.Image) -> Film:
    back = scene(place).reduce(4)
    lights = [flash(0), flash(2)] + [NEAR] * (place == "vault")
    return Film([back, *(lit(back, *light) for light in lights)], list(art), [WHITE, SOFT, GOLD, RED, INK, *WIRES.values()])


# --- the crew ---
def lobby(avatars: list[bytes], bet: int) -> io.BytesIO:
    page = scene("street").copy()
    draw = ImageDraw.Draw(page)
    text(draw, W // 2, 84, "Bank heist!", 124, W - 60, GOLD, 13)
    gather(page, robbers(avatars, 170), W // 2, 430, W - 60)
    text(draw, W // 2, 578, f"{bet:,} each. Who's in?", 60, W - 60, WHITE, 8)
    return png(page)


# --- the wires ---
def wire(draw: ImageDraw.ImageDraw, x: int, color, cut: bool) -> None:
    def run(top: int, bottom: int) -> None:
        for r, shade in ((21, INK), (14, color)):
            for y in range(top, bottom + 1, 3):
                at = x + 13 * math.sin(y / 42 + x)
                draw.ellipse((at - r, y - r, at + r, y + r), shade)
    if cut:
        run(40, 150)
        run(250, FLOOR - 10)
    else:
        run(40, FLOOR - 10)


def panel(cut: tuple = ()) -> Image.Image:
    page = scene("hall").copy()
    draw = ImageDraw.Draw(page)
    for x, (name, color) in zip(PLACES, WIRES.items()):
        wire(draw, x, color, name in cut)
    return page


def wires() -> io.BytesIO:
    page = panel()
    put(page, icon("heist/cutters.png", 190), W // 2, 250)
    return png(say(page, "Cut a wire!", WHITE, "One of them sets off the alarm"))


def snip(avatars: list[bytes], picks: list[str], alarm: str, line: str) -> tuple[bytes, float]:
    """One wire after the other. The alarm is always the last one, if somebody picked it."""
    faces, cutters, siren = robbers(avatars, 120), icon("heist/cutters.png", 190), icon("heist/siren.png", 190)
    show = film("hall", *faces, cutters, siren)
    order = sorted(set(picks), key=lambda name: (name == alarm, random.random()))
    cut: list[str] = []

    def draw(headline: str, color, under: str, over: bool = False) -> Image.Image:
        page = panel(tuple(cut))
        for x, name in zip(PLACES, WIRES):
            gather(page, [dim(f) if over and name == alarm else f for f, p in zip(faces, picks) if p == name], x, 370, 245)
        return say(page, headline, color, under)
    for name in order:
        x, slow = PLACES[list(WIRES).index(name)], name == order[-1]
        before = draw("Snip...", WHITE, f"The {name} one")
        for i in range(6):
            page = before.copy()
            put(page, cutters, x, 200 + 170 * (1 - i / 5) ** 2)
            show.add(page, 900 if slow and i == 5 else 50)
        cut.append(name)
        if name != alarm:
            after = draw("Snip...", GOLD, f"The {name} one was fine")
            for i in range(5):
                page = after.copy()
                put(page, cutters, x, 200 - i * 10)
                show.add(page, 70)
    hit = alarm in picks
    end = draw("Alarm!" if hit else "Nice and quiet", RED if hit else GOLD, line, True)
    put(end, siren if hit else icon("heist/siren.png", 120), PLACES[list(WIRES).index(alarm)], 140)
    for i in range(14 if hit else 1):
        show.add(lit(end, *flash(i)) if hit else end, 80)
    show.add(end)
    return show.done()


# --- the guard ---
def spot(page: Image.Image, name: str, x: float, hop: float = 0) -> None:
    put(page, icon(f"heist/{name}.png", 250), x, FLOOR - 120 - hop)


def spots() -> io.BytesIO:
    page = scene("hall").copy()
    for x, name in zip(PLACES, SPOTS):
        spot(page, name, x)
    return png(say(page, "The guard is coming!", WHITE, "Quick, pick a place to hide"))


def search(avatars: list[bytes], picks: list[str], found: str, line: str) -> tuple[bytes, float]:
    """Everyone ducks. The guard stops somewhere else first, then at the place he opens."""
    faces, guard, beam = robbers(avatars, 130), icon("heist/guard.png", 300), Image.new("L", (300, 400))
    lamp = (255, 240, 150)
    show = film("hall", *faces, *faces, guard, lit(scene("hall"), lamp, .43).convert("RGBA"), *(icon(f"heist/{name}.png", 250) for name in SPOTS))
    ImageDraw.Draw(beam).pieslice((-300, -100, 300, 500), -32, 32, 110)
    guards, beams = {1: guard, -1: ImageOps.mirror(guard)}, {1: beam, -1: ImageOps.mirror(beam)}
    there = PLACES[list(SPOTS).index(found)]
    other = random.choice([x for x in PLACES if x < there or x > there + 300])  # right next to it he would have to walk backwards

    def draw(up: float, over: bool = False, hop: float = 0) -> Image.Image:
        """`up` is how far the faces still look out from behind."""
        page = scene("hall").copy()
        for x, name in zip(PLACES, SPOTS):
            caught = over and name == found
            who = [dim(f) if caught else f for f, p in zip(faces, picks) if p == name]
            if not caught and up:
                gather(page, who, x, FLOOR - 130 - 130 * up, 250)
            spot(page, name, x, hop if name == found else 0)
            if caught:
                gather(page, who, x, FLOOR - 130 - 130 * up, 250)
        return page

    def walk(page: Image.Image, x: float, step: float, light: bool = True) -> Image.Image:
        if light:  # from his flashlight, the way he's looking
            page.paste(Image.new("RGB", beam.size, lamp), (round(x + 110 * way) - (300 if way < 0 else 0), 95), beams[way])
        put(page, guards[way], x, 340 - abs(math.sin(step)) * 16)
        return page
    for i in range(8):
        show.add(say(draw(max(0, 1 - i / 6)), "Shhh...", WHITE, "Don't move"), 260 if not i else 50)
    hidden, at, step, way = say(draw(0), "Shhh...", WHITE, "Don't move"), -190.0, 0.0, 1
    for place in (other, there):
        way = 1 if place > at else -1
        goal = place - 235 * way
        count = max(6, round(abs(goal - at) / 42))
        for i in range(1, count + 1):
            step += .75
            show.add(walk(hidden.copy(), at + (goal - at) * i / count, step))
        show.times[-1], at = 650, goal
    for i in range(6):  # he rattles it
        show.add(walk(say(draw(0, hop=10 * (i % 2)), "Shhh...", WHITE, "Don't move"), at, 0), 70)
    hit = found in picks
    for i in range(10):
        page = walk(draw(min(1, i / 4), True, 6 * (i % 2) if hit and i < 8 else 0), at, 0, not hit or i < 4)
        show.add(say(page, "Found you!" if hit else "Nobody there", RED if hit else GOLD, line), 60)
    return show.done()


# --- the vault ---
def inside(faces: list[Image.Image], loot: str, color, line: str, size: int = 124, toss: float = 0) -> Image.Image:
    page = scene("vault").copy()
    if toss:
        coins(page, toss, 330, 8)
    draw = ImageDraw.Draw(page)
    text(draw, W // 2, 96, loot, size, W - 60, color, 13)
    text(draw, W // 2, 184, line, 48, W - 60, SOFT, 7)
    gather(page, faces, W // 2, 545, W - 60)
    return page


def each(loot: int, crew: list) -> str:
    return f"{loot:,} each" if len(crew) > 1 else f"{loot:,}"


def vault(avatars: list[bytes], loot: int, police: int) -> io.BytesIO:
    page = inside(robbers(avatars, 130), each(loot, avatars), GOLD, f"Grab more? {police}% chance the police come")
    put(page, icon("heist/bag.png", 230), W // 2, 360)
    return png(page)


def grab(avatars: list[bytes], stays: list[bool], loot: int, more: int, busted: bool, line: str) -> tuple[bytes, float]:
    """Whoever runs leaves first. The others fill the bag until it's done or the police come."""
    faces, bag = robbers(avatars, 130), icon("heist/bag.png", 230)
    show = film("vault", *faces, bag, bag, icon("heist/siren.png", 280))
    left = [f for f, stay in zip(faces, stays) if stay]
    if gone := [f for f, stay in zip(faces, stays) if not stay]:
        for i in range(9):
            page = inside(left, each(loot, avatars), GOLD, f"{'Some' if len(gone) > 1 else 'One'} had enough" if left else "Time to go")
            put(page, bag, W // 2, 360)
            gather(page, gone, W // 2 + 1250 * (i / 8) ** 2, 400, 500)
            show.add(page)
    if left:
        for i in range(22):  # the same either way, so nobody can tell yet
            t = i / 21
            page = inside(left, each(loot + round((more - loot) * t * .8), left), GOLD, "Keep going...", toss=1 - i % 11 / 11)
            fat = round(230 * (1 + .08 * math.sin(i * 1.6) + .12 * t))
            put(page, bag.resize((fat, fat), Image.BILINEAR), W // 2, 360)
            show.add(lit(page, *NEAR) if i > 9 and i % 4 < 2 else page, 60 + 4 * max(0, i - 14))
        show.times[-1] = 500
        if busted:
            end = inside([dim(f) for f in left], "Busted!", RED, line)
            put(end, icon("heist/siren.png", 280), W // 2, 350)
            for i in range(16):
                show.add(lit(end, *flash(i)), 80)
            show.add(end)
        else:
            for size in (170, 150, 132, 124):
                page = inside(left, each(more, left), GOLD, line, size)
                put(page, icon("heist/bag.png", 280), W // 2, 350)
                show.add(page, 60)
    return show.done()


# --- the end ---
def getaway(avatars: list[bytes], won: list[int], bet: int) -> io.BytesIO:
    """Everyone with what they got out, or lost."""
    page = lit(scene("street"), INK, .5)
    draw, many = ImageDraw.Draw(page), sum(w > 0 for w in won)
    title = "Caught!" if not many else "Clean getaway!" if many == len(won) else "Got away!" if many > 1 else "One got away!"
    text(draw, W // 2, 84, title, 112, W - 60, GOLD if many else RED, 12)
    faces, two = robbers(avatars, 190 if len(won) < 5 else 112), len(won) > 4  # a phone needs the numbers big, so two rows then
    for i, (photo, coins_) in enumerate(zip(faces, won)):
        row = won[i // 4 * 4:][:4]
        x, y = W // 2 + (i % 4 - (len(row) - 1) / 2) * 265, 226 + i // 4 * 208 if two else 258
        put(page, photo if coins_ else dim(photo), x, y)
        text(draw, round(x), y + photo.height // 2 + 32, f"+{coins_:,}" if coins_ else f"-{bet:,}", 56, 255, GOLD if coins_ else RED, 8)
    if not two:
        put(page, icon("heist/van.png" if many else "heist/guard.png", 190), W // 2, 532)
    return png(page)


def drive(avatars: list[bytes]) -> tuple[bytes, float]:
    """The van races off with whoever made it, coins flying out of the back."""
    van, faces, coin = ImageOps.mirror(icon("heist/van.png", 340)), robbers(avatars, 120), icon("games/qcoin.png", 70)
    show = film("street", *faces, van, coin)
    for i in range(30):
        page, x = scene("street").copy(), 20 + (W + 280) * (i / 29) ** 1.5
        for n in range(12):  # each leaves the van a bit later than the one before
            t = i - n * 2.4
            if t > 0:
                start = (W + 280) * (n * 2.4 / 29) ** 1.5 - 130
                put(page, coin, start - t * 9, 470 - 150 * math.sin(min(1, t / 8) * math.pi) + 60 * min(1, t / 8))
        gather(page, faces, x - 20, 330 + 8 * math.sin(i * 1.7), 330)
        put(page, van, x, 460 + 6 * math.sin(i * 1.7))
        show.add(page)
    return show.done(0)
