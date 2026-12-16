"""Builds the server icon from the layers in assets/source: python assets/make_icon.py

Needs pillow, numpy and ffmpeg. Writes logo.gif (animated), logo.png (still) and mascot.png (for the cards).
"""
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

HERE = Path(__file__).parent
SRC = HERE / "source"
S, OUT = 1254, 512
FRAMES, FPS = 72, 24
DROP = 52  # moves him down, so the hair clears Discord's round crop
WORD_Y = 968  # middle of QWOTUH
WINK = range(38, 54)


def blur(a: np.ndarray, r: float) -> np.ndarray:
    return np.asarray(Image.fromarray(a.clip(0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(r))).astype(np.float32)


def screen(base: np.ndarray, light: np.ndarray) -> np.ndarray:
    return 255 - (255 - base) * (255 - light.clip(0, 255)) / 255


def sample(a: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Smooth lookup at fractional positions."""
    x, y = x.clip(0, a.shape[1] - 1.001), y.clip(0, a.shape[0] - 1.001)
    x0, y0 = x.astype(np.int32), y.astype(np.int32)
    fx, fy = (x - x0)[..., None], (y - y0)[..., None]
    top = a[y0, x0] * (1 - fx) + a[y0, x0 + 1] * fx
    low = a[y0 + 1, x0] * (1 - fx) + a[y0 + 1, x0 + 1] * fx
    return top * (1 - fy) + low * fy


def load(name: str) -> np.ndarray:
    """Colours are multiplied by alpha, so moving the layer never leaves a halo."""
    a = np.asarray(Image.open(SRC / name).convert("RGBA")).astype(np.float32)
    a[..., :3] *= a[..., 3:] / 255
    return a


def fit_word() -> Image.Image:
    """The widest QWOTUH that stays inside the circle, even at the top of its bounce."""
    word = Image.open(SRC / "word.png").convert("RGBA")
    for width in range(1100, 600, -6):
        w = word.resize((width, round(word.height * width / word.width)), Image.LANCZOS)
        ys, xs = np.nonzero(np.asarray(w.getchannel("A")) > 60)
        reach = np.hypot((xs - w.width / 2) * 1.02, (ys - w.height / 2) * 1.02 + WORD_Y - S / 2).max()
        if reach < S / 2 - 14:
            return w
    raise SystemExit("QWOTUH doesn't fit the circle")


def frames():
    yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
    room = np.asarray(Image.open(SRC / "room.png").convert("RGB")).astype(np.float32)
    neon = room * np.clip((room.min(-1) - 90) / 60, 0, 1)[..., None]  # only the lamps and tubes
    halo = blur(neon, 26) * 1.5
    face, wink = load("him.png"), load("him_wink.png")

    # The purple light on the headphones, blurred into a glow.
    rgb = face[..., :3]
    ring = np.clip((rgb[..., 2] - rgb[..., 1] - 60) / 60, 0, 1) * (rgb[..., 2] > 170)
    ring = ring * (np.abs(yy - 420) < 190) * (np.abs(xx - 620) > 225)
    ring = blur(rgb * ring[..., None], 16) * 1.9

    word = fit_word()
    pad = 90
    sheet = Image.new("RGBA", (word.width + 2 * pad, word.height + 2 * pad))
    sheet.paste(word, (pad, pad))
    print("word width", word.width, "of", S)
    w = np.asarray(sheet).astype(np.float32)
    w[..., :3] *= w[..., 3:] / 255
    shadow = blur(w[..., 3], 18)[..., None]
    letters = np.clip((w[..., :3].min(-1) - 120) / 60, 0, 1)  # the light fronts
    wy, wx = np.mgrid[0:w.shape[0], 0:w.shape[1]].astype(np.float32)

    # 1 on the head, easing to 0 at the collar, so the neck bends instead of sliding.
    hold = np.clip((800 - yy) / 190, 0, 1)
    hold = hold * hold * (3 - 2 * hold)
    middle = np.exp(-(((xx - 627) / 430) ** 2 + ((yy - 620) / 430) ** 2))[..., None]

    dusk = np.clip((yy - 800) / 260, 0, 1)[..., None]
    dusk = dusk * dusk * (3 - 2 * dusk)

    for n in range(FRAMES):
        turn = n / FRAMES * 2 * math.pi
        beat = (1 - math.cos(turn * 2)) / 2  # two nods per loop

        pic = screen(room + halo * (.15 + .5 * beat), middle * np.array([120, 30, 190.]) * (.15 + .5 * beat))

        angle = math.radians(2.1 * math.sin(turn)) * hold
        dx, dy = xx - 590, yy - DROP - 760
        sx = 590 + dx * np.cos(angle) + dy * np.sin(angle)
        sy = 760 - dx * np.sin(angle) + dy * np.cos(angle) - 15 * beat * hold
        him = sample(wink if n in WINK else face, sx, sy) * (sy > 0)[..., None]
        pic = pic * (1 - him[..., 3:] / 255) + him[..., :3]
        pic = screen(pic.clip(0, 255), sample(ring, sx, sy) * (.1 + .75 * beat))

        pic *= 1 - dusk * np.array([.74, .88, .48])  # a violet shadow, so the white letters stand out

        scale = 1 + .02 * beat
        ux, uy = (xx - S / 2) / scale + w.shape[1] / 2, (yy - WORD_Y) / scale + w.shape[0] / 2
        inside = ((ux > 1) & (uy > 1) & (ux < w.shape[1] - 2) & (uy < w.shape[0] - 2))[..., None]
        pic += (np.array([18, 4, 48.]) - pic) * (sample(shadow, ux, uy - 14) / 255 * .75 * inside)
        shine = np.clip(1 - np.abs(wx + wy * .5 - (n / FRAMES * 2.1 - .5) * w.shape[1]) / 60, 0, 1)
        lit = w.copy()
        lit[..., :3] += (w[..., 3:] - w[..., :3]) * (shine * (.25 + .75 * letters) * .9)[..., None]
        label = sample(lit, ux, uy) * inside
        pic = pic * (1 - label[..., 3:] / 255) + label[..., :3]
        yield Image.fromarray(pic.clip(0, 255).astype(np.uint8), "RGB")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        for n, frame in enumerate(frames()):
            if n == FRAMES // 4:
                frame.resize((1024, 1024), Image.LANCZOS).save(HERE / "logo.png", optimize=True)
            frame.resize((OUT, OUT), Image.LANCZOS).save(f"{tmp}/{n:03}.png")
        # A palette built from every frame plus fine dithering keeps the purple smooth.
        chain = (
            "split[a][b];[a]palettegen=max_colors=256:stats_mode=full[p];"
            "[b][p]paletteuse=dither=sierra2_4a:diff_mode=rectangle"
        )
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-framerate", str(FPS), "-i", f"{tmp}/%03d.png", "-filter_complex", chain,
             "-loop", "0", str(HERE / "logo.gif")], check=True,
        )
        if len(sys.argv) > 1:  # keeps the clean frames for checking by eye
            for file in Path(tmp).glob("*.png"):
                (Path(sys.argv[1]) / file.name).write_bytes(file.read_bytes())
    Image.open(SRC / "him.png").resize((700, 700), Image.LANCZOS).save(HERE / "mascot.png", optimize=True)
    print("logo.gif", (HERE / "logo.gif").stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
