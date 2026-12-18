"""Builds the animated live alert and the stream-ended picture from the layers in assets/source: python assets/make_live.py

Needs pillow, numpy and ffmpeg. Writes assets/live/live.gif and assets/live/ended.gif. They play once and stay on the last picture.
Give it a folder as the first argument to keep the frames there as pictures, for checking by eye.
"""
import math
import random
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).parent
SRC, OUT = HERE / "source", HERE / "live"
W, H, FPS = 1120, 630, 20  # drawn at this size, and the GIF is half of it
SMALL = (W // 2, H // 2)
INK = (16, 6, 40)
CROP = 90  # how far down the square room picture the page starts
HIM, PILL = 640, (450, 165)
STAY = 5.0  # seconds the last picture stays up. Without a loop setting a GIF plays once, but some apps play it again after this


def clamp(t: float) -> float:
    return min(1.0, max(0.0, t))


def ease_out(t: float) -> float:
    return 1 - (1 - clamp(t)) ** 3


def ease_back(t: float, s: float = 1.9) -> float:
    """Goes past 1 and comes back."""
    t = clamp(t) - 1
    return 1 + t * t * ((s + 1) * t + s)


def bounce(t: float) -> float:
    """Falls and bounces a few times."""
    t = clamp(t)
    if t < 1 / 2.75:
        return 7.5625 * t * t
    if t < 2 / 2.75:
        t -= 1.5 / 2.75
        return 7.5625 * t * t + .75
    if t < 2.5 / 2.75:
        t -= 2.25 / 2.75
        return 7.5625 * t * t + .9375
    t -= 2.625 / 2.75
    return 7.5625 * t * t + .984375


@lru_cache(maxsize=40)
def font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(HERE / "fonts" / "FredokaOne-Regular.ttf", size)


def blur(a: np.ndarray, r: float) -> np.ndarray:
    return np.asarray(Image.fromarray(a.clip(0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(r))).astype(np.float32)


def screen(base: np.ndarray, light: np.ndarray) -> np.ndarray:
    return 255 - (255 - base) * (255 - light.clip(0, 255)) / 255


@lru_cache(maxsize=1)
def backdrop() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The room, the glow of its lamps, and a purple haze behind him."""
    room = np.asarray(Image.open(SRC / "room.png").convert("RGB")).astype(np.float32)
    neon = room * np.clip((room.min(-1) - 90) / 60, 0, 1)[..., None]  # only the lamps and tubes

    def page(a: np.ndarray) -> np.ndarray:
        big = Image.fromarray(a.clip(0, 255).astype(np.uint8)).resize((W, W), Image.LANCZOS)
        return np.asarray(big)[CROP:CROP + H].astype(np.float32)

    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    haze = np.exp(-(((xx - 830) / 380) ** 2 + ((yy - 330) / 330) ** 2))[..., None]
    return page(room), page(blur(neon, 26) * 1.5), haze


@lru_cache(maxsize=1)
def layers() -> dict[str, Image.Image]:
    def him(name: str) -> Image.Image:
        return Image.open(SRC / name).convert("RGBA").resize((HIM, HIM), Image.LANCZOS)

    word = Image.open(SRC / "word.png").convert("RGBA")
    return {"him": him("him.png"), "wink": him("him_wink.png"), "word": word.resize((450, round(word.height * 450 / word.width)), Image.LANCZOS)}


def lit(layer: Image.Image, k: float) -> Image.Image:
    """Darker or lighter, with the same see-through parts."""
    rgb = np.asarray(layer.convert("RGB")).astype(np.float32) * k
    out = Image.fromarray(rgb.clip(0, 255).astype(np.uint8))
    out.putalpha(layer.getchannel("A"))
    return out


def room_page(glow: float, dark: float) -> Image.Image:
    """glow is how bright the lamps are, and dark how much of the light has gone."""
    room, halo, haze = backdrop()
    pic = screen(room + halo * (.15 + .5 * glow), haze * np.array([120, 30, 190.]) * (.15 + .5 * glow))
    pic = pic * (1 - dark * np.array([.62, .72, .40]))
    return Image.fromarray(pic.clip(0, 255).astype(np.uint8))


def put(page: Image.Image, art: Image.Image, x: float, y: float, alpha: float = 1) -> None:
    """Centered on x, y."""
    mask = art.getchannel("A") if alpha >= 1 else art.getchannel("A").point(lambda v: round(v * alpha))
    page.paste(art, (round(x - art.width / 2), round(y - art.height / 2)), mask)


def words(text: str, size: int, color: tuple, edge: int = 7) -> Image.Image:
    f = font(size)
    box = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, f, stroke_width=edge)
    out = Image.new("RGBA", (box[2] + 2 * edge, size * 3 // 2 + 2 * edge), (*INK, 0))
    ImageDraw.Draw(out).text((out.width // 2, out.height // 2), text, color, f, anchor="mm", stroke_width=edge, stroke_fill=INK)
    return out


def gradient(size: tuple[int, int], top: tuple, bottom: tuple) -> Image.Image:
    return Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), Image.linear_gradient("L").resize(size))


def pill(label: str, top: tuple, bottom: tuple, text_size: int, dot: float, color: tuple = (255, 255, 255)) -> Image.Image:
    """A sign with a dot. dot is how bright the dot is, from 0 to 1."""
    s, (w, h) = 3, PILL
    out = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
    edge = 9 * s
    mask = Image.new("L", out.size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * s - 1, h * s - 1), h * s // 2, fill=255)
    inner = Image.new("L", out.size)
    ImageDraw.Draw(inner).rounded_rectangle((edge, edge, w * s - 1 - edge, h * s - 1 - edge), (h * s - 2 * edge) // 2, fill=255)
    out.paste(INK, (0, 0), mask)
    body = gradient(out.size, top, bottom)
    out.paste(body, (0, 0), inner)
    shine = Image.new("L", out.size)  # a light band across the top half
    ImageDraw.Draw(shine).rounded_rectangle((edge * 2, edge * 1.6, w * s - edge * 2, h * s * .46), h * s // 5, fill=60)
    out.paste((255, 255, 255), (0, 0), Image.composite(shine, Image.new("L", out.size), inner))
    draw = ImageDraw.Draw(out)
    cx, cy, r = 78 * s, h * s // 2, 27 * s
    ring = (round(255 * (.35 + .65 * dot)),) * 3
    draw.ellipse((cx - r - 7 * s, cy - r - 7 * s, cx + r + 7 * s, cy + r + 7 * s), fill=INK)
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=ring)
    draw.text(((w * s + 130 * s) // 2 + 4 * s, cy + 3 * s), label, color, font(text_size * s), anchor="mm", stroke_width=6 * s, stroke_fill=INK)
    return out.resize((w, h), Image.LANCZOS)


@lru_cache(maxsize=60)
def star(size: int, color: tuple) -> Image.Image:
    """A sparkle with a soft light around it."""
    s = 4
    n = size * s
    glow = Image.new("RGBA", (n, n), (*color, 0))
    ImageDraw.Draw(glow).ellipse((n * .3, n * .3, n * .7, n * .7), (*color, 150))
    out = Image.alpha_composite(Image.new("RGBA", (n, n), (*color, 0)), glow.filter(ImageFilter.GaussianBlur(n / 9)))
    c = n / 2
    ImageDraw.Draw(out).polygon([(c + (c if i % 2 == 0 else c * .24) * math.cos(i * math.pi / 4), c + (c if i % 2 == 0 else c * .24) * math.sin(i * math.pi / 4)) for i in range(8)], (255, 255, 255, 255))
    return out.resize((size, size), Image.LANCZOS)


def twinkle(page: Image.Image, spots: list[tuple], t: float, colors: tuple, size: int = 70) -> None:
    """spots: x, y, when it starts, how big. Each goes up and down once a second."""
    for n, (x, y, start, big) in enumerate(spots):
        life = ((t - start) % 1.0) / .55
        if t >= start and life < 1:
            k = math.sin(math.pi * life)
            put(page, star(max(8, round(size * big * k) // 2 * 2), colors[n % len(colors)]).rotate(life * 40, Image.BICUBIC), x, y)


PIECES = [  # confetti, made once so every run gives the same one
    (random.Random(n).uniform(-math.pi * .95, -math.pi * .05), random.Random(n + 99).uniform(300, 720), random.Random(n + 5).choice(
        [(255, 205, 40), (255, 90, 140), (34, 211, 238), (255, 255, 255), (167, 139, 250), (255, 122, 80)]),
     random.Random(n + 7).uniform(14, 26), random.Random(n + 3).uniform(-9, 9)) for n in range(24)
]


def confetti(page: Image.Image, t: float, x: float, y: float) -> None:
    """A burst from x, y. t is the time since it started."""
    if not 0 <= t < 1.25:
        return
    for angle, speed, color, size, spin in PIECES:
        px, py = x + math.cos(angle) * speed * t * .8, y + math.sin(angle) * speed * t + 900 * t * t
        piece = Image.new("RGBA", (round(size), round(size * .55)), (*color, 255)).rotate(math.degrees(spin * t), expand=True)
        put(page, piece, px, py, clamp((1.25 - t) / .45))


def shine(word: Image.Image, at: float) -> Image.Image:
    """A band of light across the letters. at goes from 0 to 1."""
    a = np.asarray(word).astype(np.float32)
    yy, xx = np.mgrid[0:word.height, 0:word.width].astype(np.float32)
    band = np.clip(1 - np.abs(xx + yy * .5 - (at * 1.6 - .3) * word.width) / 50, 0, 1) * (a[..., 3] / 255) * .7
    a[..., :3] += (255 - a[..., :3]) * band[..., None]
    return Image.fromarray(a.clip(0, 255).astype(np.uint8), "RGBA")


HIM_AT = (W - HIM + 30 + HIM // 2, H - HIM // 2)  # where his picture sits when he's settled
WORD_AT, PILL_AT, LINE_AT = (270, 142), (270, 340), (270, 506)
RED, GREY = ((255, 84, 112), (222, 28, 72)), ((98, 90, 128), (58, 50, 86))


def him_at(page: Image.Image, wink: bool, dark: float, punch: float = 0) -> None:
    """He's there from the first picture, which is the one that shows when a GIF doesn't play. Only his eye moves, and he
    gets a little bigger for a moment when punch is up, so the GIF stays small."""
    pic = layers()["wink" if wink else "him"]
    if dark:
        pic = lit(pic, 1 - .3 * dark)
    if punch:
        pic = pic.resize((round(HIM * (1 + punch)),) * 2, Image.LANCZOS)
    put(page, pic, *HIM_AT)


def lamps(t: float) -> float:
    """They pulse while it starts, then stay bright, because a GIF is smaller when the room stands still."""
    if t < 1.3:
        return .6 - .4 * math.cos(2 * math.pi * t / 1.3)
    return .2 + .4 * ease_out((t - 1.3) / .3)


def live_page(t: float) -> Image.Image:
    page = room_page(lamps(t), 0)
    him_at(page, 1.45 <= t < 1.62, 0, .05 * math.sin(math.pi * clamp((t - .8) / .35)))  # a little punch as the sign pops up
    drop = (t - .25) / .55
    if drop > 0:
        word = layers()["word"]
        if 1.0 < t < 1.7:
            word = shine(word, (t - 1.0) / .7)
        put(page, word, WORD_AT[0], -150 + (WORD_AT[1] + 150) * bounce(drop))
    pop = (t - .8) / .35
    if pop > 0:
        dot = .55 + .45 * math.cos(2 * math.pi * max(0, t - 1.1) / .8)
        sign = pill("LIVE", *RED, 120, dot)
        k = max(.05, ease_back(pop))
        sign = sign.resize((round(sign.width * k), round(sign.height * k)), Image.LANCZOS)
        if pop < 1:
            sign = sign.rotate(5 * math.sin(pop * 13) * (1 - pop), Image.BICUBIC, expand=True)
        put(page, sign, *PILL_AT)
    if .9 < t < 1.2:  # a soft flash as it appears. A strong one turns blotchy in 256 colors
        flash = Image.new("RGBA", (900, 900), (255, 255, 255, 0))
        ImageDraw.Draw(flash).ellipse((60, 60, 840, 840), (255, 250, 235, 255))
        flash = flash.filter(ImageFilter.GaussianBlur(120))
        put(page, flash, *PILL_AT, alpha=.5 * min(1, (t - .9) / .1) * (1 - (t - .9) / .3) ** 2)
    confetti(page, t - .95, *PILL_AT)
    say = (t - 1.15) / .35
    if say > 0:
        put(page, words("Come hang out!", 56, (255, 255, 255)), LINE_AT[0], LINE_AT[1] + (1 - ease_out(say)) * 26, ease_out(say))
    twinkle(page, [(60, 250, 1.0, 1.0), (500, 215, 1.2, .8), (470, 430, 1.35, 1.0), (40, 420, 1.55, .7), (560, 120, 1.1, .8), (330, 230, 1.7, .6)], t,
            ((255, 205, 40), (255, 140, 190), (140, 230, 255)))
    return page


def ended_page(t: float) -> Image.Image:
    flicker = [(.45, .55, .35), (.65, .75, .5)]  # when the lights blink off, and how far
    dark = ease_out((t - .75) / .6) * .8
    for a, b, level in flicker:
        if a <= t < b:
            dark = max(dark, level)
    page = room_page(lamps(99) * (1 - dark), dark)
    him_at(page, 1.6 <= t < 1.8, dark)
    word = layers()["word"]
    put(page, word if dark < .5 else lit(word, 1 - .25 * dark), *WORD_AT)
    flip = clamp((t - .9) / .3)
    if flip < .5:
        sign, k = pill("LIVE", *RED, 120, 1), 1 - flip * 2
    else:
        sign, k = pill("OFFLINE", *GREY, 66, 0, (225, 218, 245)), ease_back((flip - .5) * 2, 2.6)
    sign = sign.resize((sign.width, max(2, round(sign.height * k))), Image.LANCZOS)
    put(page, sign, *PILL_AT)
    if t < .75:
        put(page, words("Come hang out!", 56, (255, 255, 255)), *LINE_AT, clamp((.75 - t) / .2))
    elif (say := (t - 1.4) / .35) > 0:
        for i, line in enumerate(("Thanks for", "pulling up!")):
            put(page, words(line, 54, (221, 206, 255)), LINE_AT[0], LINE_AT[1] - 22 + i * 58 + (1 - ease_out(say)) * 26, ease_out(say))
    if t > 1.3:
        twinkle(page, [(70, 230, 1.3, .7), (520, 250, 1.5, .55), (450, 440, 1.75, .6), (40, 410, 1.45, .5), (300, 60, 1.9, .5), (560, 90, 1.65, .45)], t,
                ((221, 206, 255), (190, 180, 255), (255, 255, 255)), 56)
    return page


def hold_last(film: bytes, seconds: float) -> bytes:
    """The last picture's time on screen, in the GIF itself. ffmpeg can't set that one without adding a picture."""
    out, at, last = bytearray(film), 13, 0
    if out[10] & 0x80:
        at += 3 * 2 ** ((out[10] & 7) + 1)  # the colors every picture shares
    while out[at] != 0x3B:
        if out[at] == 0x21:  # an extension. The one with label F9 holds the time
            if out[at + 1] == 0xF9:
                last = at + 4
            at += 2
        elif out[at] == 0x2C:  # a picture
            flags, at = out[at + 9], at + 10
            if flags & 0x80:
                at += 3 * 2 ** ((flags & 7) + 1)
            at += 1
        else:
            raise ValueError("not a GIF this can read")
        while out[at]:  # blocks of data, each with its length first
            at += out[at] + 1
        at += 1
    out[last:last + 2] = round(seconds * 100).to_bytes(2, "little")
    return bytes(out)


def make(name: str, page, seconds: float, keep: Path | None) -> None:
    frames = round(seconds * FPS) + 1
    with tempfile.TemporaryDirectory() as tmp:
        for n in range(frames):
            frame = page(n / FPS).resize(SMALL, Image.LANCZOS)
            frame.save(f"{tmp}/{n:03}.png")
            if keep:
                frame.save(keep / f"{name}{n:03}.png")
        chain = (
            "split[a][b];[a]palettegen=max_colors=256:stats_mode=full[p];"
            "[b][p]paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle"
        )
        OUT.mkdir(exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-framerate", str(FPS), "-i", f"{tmp}/%03d.png", "-filter_complex", chain,
                        "-loop", "-1", f"{tmp}/{name}.gif"], check=True)  # -1: no loop setting, so it plays once
        (OUT / f"{name}.gif").write_bytes(hold_last((Path(tmp) / f"{name}.gif").read_bytes(), STAY))
    print(f"{name}.gif", (OUT / f"{name}.gif").stat().st_size // 1024, "KB,", frames, "frames")


def main() -> None:
    keep = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    make("live", live_page, 2.7, keep)
    make("ended", ended_page, 2.7, keep)


if __name__ == "__main__":
    main()
