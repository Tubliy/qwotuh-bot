"""Pictures for /heist: a still for every choice, and an animation for what comes of it.
Faces come in the order of the crew. Drawing is slow, so call these through core.drawing.

The animations are drawn at half size right away, with art that's half as big. Places, words and widths are the same on
both, as if every page was W wide."""
import math
import random
from functools import lru_cache

from PIL import Image, ImageDraw, ImageOps

from core import game_art, shop_art
from core.cards import WHITE, jpeg
from core.game_art import SMALL, SOFT, STEP, Film, W, coins, dim, face, sign
from core.shop_art import ART, GOLD, INK, icon

RED, VIOLET = (248, 80, 80), (168, 85, 247)
WIRES = {"red": (239, 68, 68), "blue": (59, 130, 246), "yellow": (250, 204, 21), "white": (241, 245, 249)}
SPOTS = {"locker": "Locker", "crate": "Crate", "trash": "Trash can", "curtain": "Curtain"}
PLACES = (170, 430, 690, 950)  # where the four wires and the four hiding spots are
FLOOR = 470


def load(name: str) -> Image.Image:
    with Image.open(ART / "heist" / f"{name}.png") as im:
        return im.convert("RGB")


@lru_cache(maxsize=1)
def scene(name: str) -> Image.Image:
    return load(name)


@lru_cache(maxsize=3)
def small(name: str) -> Image.Image:
    return load(name).resize(SMALL, Image.BOX)


def put(page: Image.Image, art: Image.Image, x: float, y: float) -> None:
    """Centered on x, y."""
    k = page.width / W
    game_art.put(page, art, x * k, y * k)


def text(page: Image.Image, x: float, y: float, words: str, size: int, width: int, color, edge: int) -> None:
    """Centered on x, y."""
    if page.width < W:
        put(page, sign(words, size, width, color, edge), x, y)
    else:
        shop_art.text(ImageDraw.Draw(page), round(x), round(y), words, size, width, color, edge)


@lru_cache(maxsize=16)  # a whole crew in both sizes, because the same ones are on every picture
def robber(avatar: bytes, size: int, half: bool) -> Image.Image:
    """Their profile picture with a bandit mask on."""
    photo, mask = face(avatar, size, VIOLET), icon("heist/mask.png", round(size * .96))
    photo.alpha_composite(mask, ((photo.width - mask.width) // 2, round(photo.height * .4 - mask.height / 2)))
    return photo.reduce(2) if half else photo


def robbers(avatars: list[bytes], size: int = 130, half: bool = False) -> list[Image.Image]:
    return [robber(avatar, size, half) for avatar in avatars]


def row(faces: list[Image.Image], x: float, y: float, width: int, k: float = .5) -> list[tuple]:
    """Where everyone goes: side by side around x, over each other when there isn't room."""
    if not faces:
        return []
    wide = faces[0].width / k
    step = min(wide + 8, (width - wide) / max(1, len(faces) - 1))
    return [(one, x + (i - (len(faces) - 1) / 2) * step, y) for i, one in enumerate(faces)]


def gather(page: Image.Image, faces: list[Image.Image], x: float, y: float, width: int) -> None:
    for one in row(faces, x, y, width, page.width / W):
        put(page, *one)


def say(page: Image.Image, headline: str, color, line: str) -> Image.Image:
    """On the floor, under everything."""
    text(page, W // 2, 530, headline, 84, W - 60, color, 11)
    text(page, W // 2, 596, line, 42, W - 60, SOFT, 6)
    return page


def lit(page: Image.Image, color, much: float) -> Image.Image:
    return Image.blend(page, Image.new("RGB", page.size, color), much)


NEAR = (220, 20, 40), .16  # they're on their way
POLICE = ((220, 20, 40), .38), ((30, 60, 230), .3)


class Show(Film):
    """The film of one place, with the lights of the police."""

    def __init__(self, place: str, *art: Image.Image):
        back = small(place)
        lights = [] if place == "street" else [*POLICE, *[NEAR] * (place == "vault")]  # no sirens there
        super().__init__([back, *(lit(back, *light) for light in lights)], list(art), [WHITE, SOFT, GOLD, RED, INK, *WIRES.values()])

    def sirens(self, page: Image.Image) -> None:
        lights = [lit(page, *light) for light in POLICE]
        for i in range(7):
            self.add(lights[i % 2], 160)
        self.add(page)


# --- the crew ---
def lobby(avatars: list[bytes], bet: int) -> bytes:
    page = scene("street").copy()
    text(page, W // 2, 84, "Bank heist!", 124, W - 60, GOLD, 13)
    gather(page, robbers(avatars, 170), W // 2, 430, W - 60)
    text(page, W // 2, 578, f"{bet:,} each. Who's in?", 60, W - 60, WHITE, 8)
    return jpeg(page)


# --- the wires ---
@lru_cache(maxsize=8)
def wire(name: str, cut: bool, half: bool) -> Image.Image:
    out = Image.new("RGBA", (80, FLOOR + 20), (*INK, 0))
    draw = ImageDraw.Draw(out)
    for top, bottom in ((40, 150), (250, FLOOR - 10)) if cut else ((40, FLOOR - 10),):
        for r, shade in ((21, INK), (14, WIRES[name])):
            for y in range(top, bottom + 1, 3):
                at = 40 + 13 * math.sin(y / 42 + PLACES[list(WIRES).index(name)])
                draw.ellipse((at - r, y - r, at + r, y + r), shade)
    return out.reduce(2) if half else out


def panel(hall: Image.Image, cut: list[str]) -> Image.Image:
    page = hall.copy()
    for x, name in zip(PLACES, WIRES):
        put(page, wire(name, name in cut, page.width < W), x, FLOOR / 2 + 10)
    return page


@lru_cache(maxsize=1)
def wires() -> bytes:
    page = panel(scene("hall"), [])
    put(page, icon("heist/cutters.png", 190), W // 2, 250)
    return jpeg(say(page, "Cut a wire!", WHITE, "One of them sets off the alarm"))


def snip(avatars: list[bytes], picks: list[str], alarm: str, line: str) -> tuple[bytes, float]:
    """One wire after the other. The alarm is always the last one, if somebody picked it."""
    faces, cutters, siren = robbers(avatars, half=True), icon("heist/cutters.png", 95), icon("heist/siren.png", 95)
    show = Show("hall", *faces, cutters, siren)
    order = sorted(set(picks), key=lambda name: (name == alarm, random.random()))
    cut: list[str] = []

    def draw(headline: str, color, under: str, over: bool = False) -> Image.Image:
        page = panel(small("hall"), cut)
        for x, name in zip(PLACES, WIRES):
            gather(page, [dim(f) if over and name == alarm else f for f, p in zip(faces, picks) if p == name], x, 370, 245)
        return say(page, headline, color, under)
    for name in order:
        x, slow = PLACES[list(WIRES).index(name)], name == order[-1]
        before = draw("Snip...", WHITE, f"The {name} one")
        for i in range(10):
            show.move(before, [(cutters, x, 200 + 170 * (1 - i / 9) ** 2)], 900 if slow and i == 9 else STEP)
        cut.append(name)
        if name != alarm:
            after = draw("Snip...", GOLD, f"The {name} one was fine")
            for i in range(10):
                show.move(after, [(cutters, x, 200 - i * 4.5)], 100 if i == 9 else STEP)
    hit = alarm in picks
    end = draw("Alarm!" if hit else "Nice and quiet", RED if hit else GOLD, line, True)
    put(end, siren if hit else icon("heist/siren.png", 60), PLACES[list(WIRES).index(alarm)], 140)
    if hit:
        show.sirens(end)
    else:
        show.add(end)
    return show.done()


# --- the guard ---
@lru_cache(maxsize=1)
def spots() -> bytes:
    page = scene("hall").copy()
    for x, name in zip(PLACES, SPOTS):
        put(page, icon(f"heist/{name}.png", 250), x, FLOOR - 120)
    return jpeg(say(page, "The guard is coming!", WHITE, "Quick, pick a place to hide"))


def search(avatars: list[bytes], picks: list[str], found: str, line: str) -> tuple[bytes, float]:
    """Everyone ducks. The guard stops somewhere else first, then at the place he opens."""
    faces, guard, hall, hit = robbers(avatars, half=True), icon("heist/guard.png", 150), small("hall"), found in picks
    places = {name: icon(f"heist/{name}.png", 125) for name in SPOTS}
    lamp, beam = Image.new("RGBA", (300, 400), (255, 240, 150, 0)), Image.new("L", (300, 400))
    ImageDraw.Draw(beam).pieslice((-300, -100, 300, 500), -32, 32, 110)
    lamp.putalpha(beam)
    lamp = lamp.reduce(2)
    show = Show("hall", *faces, *faces, guard, lit(hall, (255, 240, 150), .43).convert("RGBA"), *places.values())
    guards, lamps = {1: guard, -1: ImageOps.mirror(guard)}, {1: lamp, -1: ImageOps.mirror(lamp)}
    there = PLACES[list(SPOTS).index(found)]
    other = random.choice([x for x in PLACES if x < there or x > there + 300])  # right next to it he would have to walk backwards
    hush = say(hall.copy(), "Shhh...", WHITE, "Don't move")
    over = say(hall.copy(), "Found you!" if hit else "Nobody there", RED if hit else GOLD, line)
    caught = [dim(f) for f, p in zip(faces, picks) if p == found]

    def hiding(up: float, hop: float = 0, opened: bool = False) -> list[tuple]:
        """`up` is how far the faces still look out from behind."""
        art = []
        for x, name in zip(PLACES, SPOTS):
            mine, jump = opened and name == found, hop if name == found else 0
            if up and not mine:
                art += row([f for f, p in zip(faces, picks) if p == name], x, FLOOR - 130 - 130 * up, 250)
            art.append((places[name], x, FLOOR - 120 - jump))
            if mine:
                art += row(caught, x, FLOOR - 130 - 130 * up, 250)
        return art

    def him(x: float, step: float = 0, light: bool = True) -> list[tuple]:
        """With his flashlight, the way he's looking."""
        return [(lamps[way], x + 260 * way, 294)] * light + [(guards[way], x, 340 - abs(math.sin(step)) * 16)]
    for i in range(12):
        show.move(hush, hiding(max(0, 1 - i / 10)), 260 if not i else STEP)
    hidden, at, step, way = hiding(0), -190.0, 0.0, 1
    for place in (other, there):
        way = 1 if place > at else -1
        goal = place - 235 * way
        count = max(10, round(abs(goal - at) / 25))
        for i in range(1, count + 1):
            step += .45
            show.move(hush, hidden + him(at + (goal - at) * i / count, step), 650 if i == count else STEP)
        at = goal
    for i in range(6):  # he rattles it
        show.move(hush, hiding(0, 10 * (i % 2)) + him(at), 70)
    for i in range(10):
        show.move(over, hiding(min(1, i / 8), 6 * (i // 2 % 2) if hit else 0, True) + him(at, 0, not hit or i < 8))
    for i in range(6 * hit):
        show.move(over, hiding(1, 6 * (i % 2), True) + him(at, 0, False), 60)
    return show.done()


# --- the vault ---
def each(loot: int, crew: list) -> str:
    return f"{loot:,} each" if len(crew) > 1 else f"{loot:,}"


def vault(avatars: list[bytes], loot: int, police: int) -> bytes:
    page = scene("vault").copy()
    text(page, W // 2, 96, each(loot, avatars), 124, W - 60, GOLD, 13)
    text(page, W // 2, 184, f"Grab more? {police}% chance the police come", 48, W - 60, SOFT, 7)
    gather(page, robbers(avatars), W // 2, 545, W - 60)
    put(page, icon("heist/bag.png", 230), W // 2, 360)
    return jpeg(page)


def grab(avatars: list[bytes], stays: list[bool], loot: int, more: int, busted: bool, line: str) -> tuple[bytes, float]:
    """Whoever runs leaves first. The others fill the bag until it's done or the police come."""
    faces, bag, full, siren = robbers(avatars, half=True), icon("heist/bag.png", 115), icon("heist/bag.png", 140), icon("heist/siren.png", 140)
    show, room = Show("vault", *faces, bag, bag, siren), small("vault")
    red, left = lit(room, *NEAR), [f for f, stay in zip(faces, stays) if stay]

    def inside(crew: list[Image.Image], words: str, color, under: str, size: int = 124) -> list[tuple]:
        return [(sign(words, size, W - 60, color, 13), W // 2, 96), (sign(under, 48, W - 60, SOFT, 7), W // 2, 184), *row(crew, W // 2, 545, W - 60)]
    if gone := [f for f, stay in zip(faces, stays) if not stay]:
        rest = inside(left, each(loot, avatars), GOLD, f"{'Some' if len(gone) > 1 else 'One'} had enough" if left else "Time to go")
        for i in range(15):
            show.move(room, [*rest, (bag, W // 2, 360), *row(gone, W // 2 + 1250 * (i / 14) ** 2, 400, 500)])
    if left:
        for i in range(34):  # the same either way, so nobody can tell yet
            t = i // 2 / 16
            fat = round(115 * (1 + .08 * math.sin(i) + .12 * t))
            show.move(red if i > 15 and i // 4 % 2 else room, [
                *coins(1 - i % 17 / 17, 330, 8), *inside(left, each(loot + round((more - loot) * t * .8), left), GOLD, "Keep going..."),
                (bag.resize((fat, fat), Image.BILINEAR), W // 2, 360)], 500 if i == 33 else 40 + 10 * (i > 24))
        if busted:
            end = room.copy()
            for one in [*inside([dim(f) for f in left], "Busted!", RED, line), (siren, W // 2, 350)]:
                put(end, *one)
            show.sirens(end)
        else:
            for size in (170, 158, 146, 135, 128, 124):
                show.move(room, [*inside(left, each(more, left), GOLD, line, size), (full, W // 2, 350)], 40)
    return show.done()


# --- the end ---
def getaway(avatars: list[bytes], won: list[int], bet: int) -> bytes:
    """Everyone with what they got out, or lost."""
    page = lit(scene("street"), INK, .5)
    many = sum(w > 0 for w in won)
    title = "Caught!" if not many else "Clean getaway!" if many == len(won) else "Got away!" if many > 1 else "One got away!"
    text(page, W // 2, 84, title, 112, W - 60, GOLD if many else RED, 12)
    faces, two = robbers(avatars, 190 if len(won) < 5 else 112), len(won) > 4  # a phone needs the numbers big, so two rows then
    for i, (photo, coins_) in enumerate(zip(faces, won)):
        row = won[i // 4 * 4:][:4]
        x, y = W // 2 + (i % 4 - (len(row) - 1) / 2) * 265, 226 + i // 4 * 208 if two else 258
        put(page, photo if coins_ else dim(photo), x, y)
        text(page, x, y + photo.height // 2 + 32, f"+{coins_:,}" if coins_ else f"-{bet:,}", 56, 255, GOLD if coins_ else RED, 8)
    if not two:
        put(page, icon("heist/van.png" if many else "heist/guard.png", 190), W // 2, 532)
    return jpeg(page)


def drive(avatars: list[bytes]) -> tuple[bytes, float]:
    """The van races off with whoever made it, coins flying out of the back."""
    van, faces, coin = ImageOps.mirror(icon("heist/van.png", 170)), robbers(avatars, half=True), icon("games/qcoin.png", 35)
    show, street = Show("street", *faces, van, coin), small("street")
    for i in range(50):
        x, out = 20 + (W + 280) * (i / 49) ** 1.5, []
        for n in range(12):  # each leaves the van a bit later than the one before
            t = i * .6 - n * 2.4
            if t > 0:
                start = (W + 280) * (n * 2.4 / 29) ** 1.5 - 130
                out.append((coin, start - t * 9, 470 - 150 * math.sin(min(1, t / 8) * math.pi) + 60 * min(1, t / 8)))
        show.move(street, [*out, *row(faces, x - 20, 330 + 8 * math.sin(i), 330), (van, x, 460 + 6 * math.sin(i))])
    return show.done(0)
