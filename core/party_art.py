"""Pictures for hot potato, the boss fights and trivia. What moves is always the same, so those are files that assets/make_party.py
made, and nobody waits for them. Only the pictures with people on them get drawn here, through core.drawing."""
from functools import lru_cache
from typing import NamedTuple

from PIL import Image, ImageDraw

from core.cards import WHITE, font, jpeg
from core.game_art import CALM, SOFT, W, WIN, dim, face, put, rays, sign
from core.shop_art import ART, GOLD, INK, icon, rounded, shade, text

RED, VIOLET, GREEN = (248, 80, 80), (168, 85, 247), (34, 197, 94)
MADE = ART / "party"


class Boss(NamedTuple):
    name: str
    place: str  # one of the places people duel in
    line: str


BOSSES = {
    "goose": Boss("Gary the Goose", "dino", "wants all of your bread"),
    "slime": Boss("King Goop", "magic", "is here to eat the server"),
    "robot": Boss("Crusher 3000", "army", "forgot what friendship is"),
}
# How long until something else comes after one that plays once
SECONDS = {"boom": 2.2, "trivia": 5, "down": 3.2}


def film(name: str) -> bytes:
    return (MADE / f"{name}.gif").read_bytes()


def kitchen() -> Image.Image:
    with Image.open(MADE / "kitchen.png") as im:
        return im.convert("RGB")


def arena(boss: str) -> Image.Image:
    with Image.open(ART / "duel" / BOSSES[boss].place / "arena.png") as im:
        return im.convert("RGB")


def row(page: Image.Image, faces: list[Image.Image], x: float, y: float, width: int) -> None:
    """Side by side around x, over each other when there isn't room."""
    step = min(faces[0].width + 8, (width - faces[0].width) / max(1, len(faces) - 1)) if faces else 0
    for i, one in enumerate(faces):
        put(page, one, x + (i - (len(faces) - 1) / 2) * step, y)


def say(page: Image.Image, y: int, words: str, size: int, color=WHITE, width: int = W - 60, x: int = W // 2) -> None:
    put(page, sign(words, size, width, color, max(6, size // 9), 1, least=34), x, y)


# --- hot potato ---
def table(avatars: list[bytes], bet: int) -> bytes:
    page = kitchen()
    put(page, icon("party/potato.png", 250), W // 2, 265)
    say(page, 84, "Hot potato!", 124, GOLD)
    row(page, [face(a, 130, VIOLET) for a in avatars], W // 2, 466, W - 60)
    say(page, 585, f"{bet:,} each. Who's in?", 60)
    return jpeg(page)


def burnt(avatar: bytes, name: str, left: list[bytes], pot: int) -> bytes:
    """Who had it when it blew up, and who's still in."""
    page = kitchen()
    put(page, icon("party/boom.png", 470), W // 2, 250)
    put(page, dim(face(avatar, 200, RED)), W // 2, 250)
    put(page, icon("party/smoke.png", 150), W // 2 + 110, 150)
    put(page, icon("party/smoke.png", 110), W // 2 - 120, 330)
    say(page, 70, f"{name} is out!", 96, RED)
    row(page, [face(a, 96, VIOLET) for a in left], W // 2, 480, W - 60)
    say(page, 585, f"{len(left)} left, playing for {pot:,}", 52, SOFT)
    return jpeg(page)


def crowned(avatar: bytes, name: str, pot: int) -> bytes:
    page = rays(WIN)
    put(page, face(avatar, 270, GOLD), W // 2, 290)
    put(page, icon("party/crown.png", 190), W // 2, 100)
    put(page, icon("party/potato.png", 190), 190, 330)
    put(page, icon("party/potato.png", 190).transpose(Image.Transpose.FLIP_LEFT_RIGHT), W - 190, 330)
    say(page, 498, f"+{pot:,}", 112, GOLD)
    say(page, 590, f"{name} is the last one standing", 46, SOFT)
    return jpeg(page)


# --- the boss ---
def beaten(boss: str, people: list[tuple[bytes, str, int]]) -> bytes:
    """The three who hit hardest, with what they got for it."""
    page = arena(boss)
    put(page, icon(f"boss/{boss}-out.png", 250), W // 2, 490)
    say(page, 54, f"{BOSSES[boss].name} is down!", 80, GOLD)
    for (avatar, name, coins), (x, size) in zip(people, ((W // 2, 160), (205, 150), (W - 205, 150))):
        y = 262
        put(page, face(avatar, size, GOLD if x == W // 2 else VIOLET), x, y)
        if x == W // 2:
            put(page, icon("party/crown.png", 92), x, y - size // 2 - 34)
        else:  # the one in the middle has the boss under it
            say(page, y + size // 2 + 44, name, 44, width=370, x=x)
        say(page, y + size // 2 + (34 if x == W // 2 else 106), f"+{coins:,}", 64, GOLD, 370, x)
    return jpeg(page)


# --- trivia ---
PANELS = ((219, 39, 119), (37, 99, 235), (217, 119, 6), (124, 58, 237))  # A to D


def wrap(words: str, size: int, width: int, most: int, least: int = 34) -> tuple[list[str], int]:
    """Broken into lines that fit, smaller if it takes more than `most` of them."""
    while True:
        f, lines = font(size), [""]
        for word in words.split():
            longer = f"{lines[-1]} {word}".strip()
            if f.getlength(longer) <= width or not lines[-1]:
                lines[-1] = longer
            else:
                lines.append(word)
        if size <= least or len(lines) <= most and max(map(f.getlength, lines)) <= width:
            return lines, size
        size -= 2


def block(page: Image.Image, x: int, y: int, words: str, size: int, width: int, most: int, color=WHITE, edge: int = 6) -> None:
    """Centered on x, y, in as many lines as it needs."""
    lines, size = wrap(words, size, width, most)
    for i, line in enumerate(lines):
        text(ImageDraw.Draw(page), x, round(y + (i - (len(lines) - 1) / 2) * size * 1.12), line, size, width, color, edge)


@lru_cache(maxsize=1)
def studio() -> Image.Image:
    return rays(CALM, W // 2, 160)


def question(asked: str, answers: list[str], number: int, many: int, right: int | None = None, faces: list[bytes] = ()) -> bytes:
    """The question with its four answers. With `right` it's over: that one lights up, and `faces` are the people who had it."""
    page = studio().copy()
    page.paste(INK, (30, 26), rounded((W - 60, 268), 44))
    page.paste(shade((W - 76, 252), (76, 29, 149), (46, 16, 101)), (38, 34), rounded((W - 76, 252), 38))
    over = right is not None
    say(page, 66, f"Question {number} of {many}", 36, GOLD)
    block(page, W // 2, 186, asked, 56, W - 150, 2)
    for i, answer in enumerate(answers):
        x, y, wide, tall = 30 + i % 2 * 535, 316 + i // 2 * 152, 525, 138
        lit = not over or i == right
        color = GREEN if over and lit else PANELS[i]
        panel = Image.new("RGB", (wide - 16, tall - 16), color if lit else tuple(c // 4 for c in color))
        page.paste(WHITE if over and lit else INK, (x, y), rounded((wide, tall), 36))
        page.paste(panel, (x + 8, y + 8), rounded(panel.size, 30))
        page.paste(INK, (x + 24, y + 27), rounded((84, 84), 42))
        block(page, x + 66, y + 69, "ABCD"[i], 56, 80, 1, GOLD if lit else (110, 100, 140), 0)
        block(page, x + 312, y + 69, answer, 50, 372, 2, WHITE if lit else (150, 140, 170))
    if faces:  # on the edge of the question, so nothing gets covered
        row(page, [face(a, 62, GREEN) for a in faces], W // 2, 298, W - 300)
    return jpeg(page)


def podium(people: list[tuple[bytes, str, int]]) -> bytes:
    """The best three, with what they won."""
    page = rays(WIN)
    say(page, 66, "That's the game!", 92, GOLD)
    colors = ((255, 205, 40), (203, 213, 225), (217, 137, 72))
    for place, ((avatar, name, coins), x, top) in enumerate(zip(people, (W // 2, 215, W - 215), (372, 428, 468))):
        wide = 320
        page.paste(INK, (x - wide // 2 - 8, top - 8), rounded((wide + 16, 400), 34))
        page.paste(colors[place], (x - wide // 2, top), rounded((wide, 400), 28))
        size = 190 if not place else 150
        put(page, face(avatar, size, WHITE), x, top - size // 2 - 4)
        if not place:
            put(page, icon("party/crown.png", 100), x + 78, top - size - 8)
        say(page, top + 48, name, 46, width=wide - 30, x=x)
        say(page, top + 118, f"+{coins:,}", 62, WHITE, wide - 30, x)
    return jpeg(page)
