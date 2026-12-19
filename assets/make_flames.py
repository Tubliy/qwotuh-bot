"""Draws the flames for /streak and /rank: python assets/make_flames.py

Needs pillow and numpy. Writes assets/streak/spark.png and fire.png: the frames of a loop next to each other. They hold how hot
each spot is instead of a color, and core/streak_art.py gives them one. So the same flame can be orange, blue or purple.
"""
import math
from pathlib import Path

import numpy as np
from PIL import Image

OUT = Path(__file__).parent / "streak"
FRAMES, SIZE, FINER = 8, 400, 2  # drawn bigger first, so it's smooth
OUTLINE = .042
# How hot each layer is at its bottom and top, from the outside in. 0 is the dark outline
HEAT = ((78, 52), (128, 104), (186, 160), (252, 226))
# Tongues: where they stand, how wide, how tall, how far the tip leans, how much it sways, and where in the loop they are
SPARK = ((0, .25, .80, .05, .05, 0),)
FIRE = ((.02, .25, .83, .04, .055, 0), (-.215, .165, .60, -.09, .045, 2.1), (.225, .16, .52, .10, .045, 4.0))


def tongue(x, y, at: float, wide: float, tall: float, lean: float, sway: float, phase: float, turn: float, small: float):
    """How far each spot is from a drop that stands on the floor and licks upward. Below 0 is inside."""
    wide, out = wide * small, np.full_like(x, 9.0)
    foot, tip = wide * .86, tall * small ** .8
    for s in np.linspace(0, 1, 56):
        wave = sway * s ** 1.4 * math.sin(turn + phase - s * 3.4)
        middle = at * (1 - .25 * s) + lean * s * s + wave
        size = wide * (1 - s) ** .72 * (1 + .34 * math.sin(math.pi * min(1, s * 1.5)) * (1 - s))
        np.minimum(out, np.hypot(x - middle, y - foot - (tip - foot) * s) - size, out=out)
    return out


def frame(tongues: tuple, n: int) -> Image.Image:
    side = SIZE * FINER
    across, down = np.meshgrid((np.arange(side) + .5) / side, (np.arange(side) + .5) / side)
    x, y, turn = across - .5, .945 - down, math.tau * n / FRAMES
    heat, seen = np.zeros_like(x), np.zeros_like(x)
    for layer, small in enumerate((1, .78, .55, .32)):
        inside = np.full_like(x, 9.0)
        for at, wide, tall, lean, sway, phase in tongues:
            if layer > 1 and wide < .2:
                continue  # the small ones have no hot middle
            np.minimum(inside, tongue(
                x, y - OUTLINE - .028 * layer, at * small ** .5, wide, tall, lean, sway * (1 + .35 * layer), phase - .5 * layer, turn, small), out=inside)
        if not layer:
            seen = inside < OUTLINE
        low, high = HEAT[layer]
        glow = low + (high - low) * np.clip(y / (.95 * small), 0, 1)
        heat = np.where(inside < 0, glow, heat)
    big = Image.merge("LA", [Image.fromarray(a.astype("uint8")) for a in (heat, seen * 255.0)])
    return big.reduce(FINER)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for name, tongues in (("spark", SPARK), ("fire", FIRE)):
        strip = Image.new("LA", (SIZE * FRAMES, SIZE))
        for n in range(FRAMES):
            strip.paste(frame(tongues, n), (n * SIZE, 0))
        strip.save(OUT / f"{name}.png", optimize=True)
        print(name, (OUT / f"{name}.png").stat().st_size)
