"""Draws what the wanted posters and the lottery are made of: python assets/make_props.py

Needs pillow and numpy. Writes assets/bounty/wall.png, board.png and paper.png, and assets/lottery/machine.png and glass.png.
"""
import math
import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).parent
INK = (16, 6, 40)
WOOD, GRAIN, GAP = ((146, 84, 42), (128, 71, 35), (160, 95, 50)), (104, 55, 27), (58, 28, 18)
PAPER, OLD = (250, 228, 178), (214, 168, 102)
GOLD, DEEP, VIOLET = (255, 205, 40), (240, 150, 12), (124, 58, 237)


def planks(wide: int, tall: int, each: int) -> Image.Image:
    """A wall of boards, drawn twice as big first."""
    dice = random.Random(7)
    big = Image.new("RGB", (wide * 2, tall * 2))
    draw = ImageDraw.Draw(big)
    for row, top in enumerate(range(0, tall * 2, each * 2)):
        seams = [0, dice.randint(wide // 2, wide * 3 // 2), wide * 2]
        for left, right in zip(seams, seams[1:]):
            draw.rectangle((left, top, right, top + each * 2), dice.choice(WOOD))
            for _ in range(9):  # the grain
                y, wave, at = top + dice.uniform(.08, .92) * each * 2, dice.uniform(2, 9), dice.uniform(0, 6)
                start = dice.randint(left, right)
                line = [(x, y + wave * math.sin(x / 130 + at)) for x in range(start, min(right, start + dice.randint(140, 900)), 12)]
                if len(line) > 1:
                    draw.line(line, GRAIN, dice.choice((4, 5, 7)), joint="curve")
            draw.line((left, top + 5, right, top + 5), tuple(min(255, c + 26) for c in WOOD[2]), 5)  # light on the upper edge
            for x in (left + 34, right - 34):
                draw.ellipse((x - 11, top + each - 11, x + 11, top + each + 11), GAP)
                draw.ellipse((x - 6, top + each - 8, x + 3, top + each + 1), (176, 150, 130))
            draw.line((right, top, right, top + each * 2), GAP, 9)
        draw.line((0, top, wide * 2, top), GAP, 11)
    out = big.reduce(2)
    dark = Image.radial_gradient("L").resize((round(wide * 1.5), round(tall * 1.5))).crop((wide // 4, tall // 4, wide // 4 + wide, tall // 4 + tall))
    return Image.composite(Image.new("RGB", (wide, tall), (40, 16, 22)), out, dark.point(lambda v: round(max(0, v - 60) * .85)))


def paper(wide: int, tall: int) -> Image.Image:
    """An old sheet with torn edges and a dark outline."""
    dice, big = random.Random(11), (wide * 2, tall * 2)
    edge, points = 26, []
    sides = (((edge, edge), (big[0] - edge, edge)), ((big[0] - edge, edge), (big[0] - edge, big[1] - edge)),
             ((big[0] - edge, big[1] - edge), (edge, big[1] - edge)), ((edge, big[1] - edge), (edge, edge)))
    for (x1, y1), (x2, y2) in sides:
        long = math.hypot(x2 - x1, y2 - y1)
        for at in np.arange(0, long, 46):
            t, dent = at / long, dice.choice((0, 0, 3, 6, 12)) + (dice.uniform(14, 26) if dice.random() < .09 else 0)
            nx, ny = (y1 - y2) / long, (x2 - x1) / long  # into the sheet
            points.append((x1 + (x2 - x1) * t + nx * dent + dice.uniform(-4, 4), y1 + (y2 - y1) * t + ny * dent + dice.uniform(-4, 4)))
    shape = Image.new("L", big)
    ImageDraw.Draw(shape).polygon(points, 255)
    outline = shape.filter(ImageFilter.MaxFilter(17)).filter(ImageFilter.GaussianBlur(2)).point(lambda v: 255 if v > 127 else 0)
    inner = shape.resize((wide // 4, tall // 4)).filter(ImageFilter.GaussianBlur(16)).resize(big, Image.BICUBIC)  # darker toward the edge
    face = Image.composite(Image.new("RGB", big, PAPER), Image.new("RGB", big, OLD), inner.point(lambda v: max(0, min(255, round((v - 120) * 2.1)))))
    marks = Image.new("L", big)
    draw = ImageDraw.Draw(marks)
    for _ in range(16):  # stains
        x, y, r = dice.randint(0, big[0]), dice.randint(0, big[1]), dice.randint(20, 90)
        draw.ellipse((x - r, y - r * .8, x + r, y + r * .8), dice.randint(20, 45))
    marks = marks.filter(ImageFilter.GaussianBlur(14))
    for y in (big[1] // 3, big[1] * 2 // 3):  # where it was folded
        ImageDraw.Draw(marks).line([(x, y + 5 * math.sin(x / 170)) for x in range(0, big[0], 20)], 60, 5)
    face = Image.composite(Image.new("RGB", big, OLD), face, marks)
    out = Image.new("RGBA", big, (*INK, 0))
    out.paste(INK, (0, 0), outline)
    out.paste(face, (0, 0), shape)
    return out.reduce(2)


def shade(size: tuple, top: tuple, bottom: tuple) -> Image.Image:
    return Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), Image.linear_gradient("L").resize(size))


def machine(size: int) -> tuple[Image.Image, Image.Image]:
    """The lottery machine: what's behind the balls, and the glass in front of them. The globe is the circle in the upper part."""
    s = size * 3
    back, front = (Image.new("RGBA", (s, s), (*INK, 0)) for _ in range(2))
    cx, cy, r, edge = s / 2, s * .41, s * .37, s * .016

    def part(page, box, radius, top, bottom, rim=edge):
        box = [round(v) for v in box]
        draw = ImageDraw.Draw(page)
        draw.rounded_rectangle((box[0] - rim, box[1] - rim, box[2] + rim, box[3] + rim), radius + rim, INK)
        mask = Image.new("L", (box[2] - box[0], box[3] - box[1]))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius, 255)
        page.paste(shade(mask.size, top, bottom), box[:2], mask)

    part(back, (s * .20, s * .74, s * .80, s * .955), s * .05, (150, 80, 250), (91, 33, 182))  # the box it stands on
    part(back, (s * .15, s * .915, s * .85, s * .975), s * .025, (255, 226, 110), DEEP)
    part(back, (s * .27, s * .705, s * .73, s * .765), s * .03, (255, 226, 110), DEEP)
    draw = ImageDraw.Draw(back)
    draw.rounded_rectangle((s * .40, s * .80, s * .60, s * .90), s * .05, INK)  # where the ball comes out
    draw.rounded_rectangle((s * .415, s * .815, s * .585, s * .90), s * .04, (40, 14, 92))
    for x in (.265, .325, .675, .735):  # little lights
        draw.ellipse((s * (x - .019), s * .831, s * (x + .019), s * .869), INK)
        draw.ellipse((s * (x - .012), s * .838, s * (x + .012), s * .862), (255, 240, 150))
    draw.ellipse((cx - r - edge, cy - r - edge, cx + r + edge, cy + r + edge), INK)
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), GOLD)
    inside = r - s * .022
    draw.ellipse((cx - inside - edge * .6, cy - inside - edge * .6, cx + inside + edge * .6, cy + inside + edge * .6), INK)
    glow = Image.radial_gradient("L").resize((round(inside * 2),) * 2)
    round_mask = Image.new("L", glow.size)
    ImageDraw.Draw(round_mask).ellipse((0, 0, glow.width - 1, glow.height - 1), 255)
    back.paste(Image.composite(Image.new("RGB", glow.size, (46, 22, 110)), Image.new("RGB", glow.size, (120, 84, 220)), glow),
               (round(cx - inside), round(cy - inside)), round_mask)

    shine = Image.new("L", (s, s))  # the light on the glass
    draw = ImageDraw.Draw(shine)
    draw.arc((cx - inside * .86, cy - inside * .86, cx + inside * .86, cy + inside * .86), 196, 258, 235, round(s * .026))
    draw.arc((cx - inside * .86, cy - inside * .86, cx + inside * .86, cy + inside * .86), 268, 278, 235, round(s * .026))
    draw.arc((cx - inside * .9, cy - inside * .9, cx + inside * .9, cy + inside * .9), 20, 70, 90, round(s * .018))
    front.paste((255, 255, 255), (0, 0), shine.filter(ImageFilter.GaussianBlur(s * .003)))
    return back.reduce(3), front.reduce(3)


if __name__ == "__main__":
    for folder in ("bounty", "lottery"):
        (HERE / folder).mkdir(exist_ok=True)
    planks(900, 1120, 140).quantize(96, dither=Image.Dither.NONE).save(HERE / "bounty" / "wall.png", optimize=True)
    planks(1120, 630, 105).quantize(96, dither=Image.Dither.NONE).save(HERE / "bounty" / "board.png", optimize=True)
    paper(810, 1030).save(HERE / "bounty" / "paper.png", optimize=True)
    for name, art in zip(("machine", "glass"), machine(600)):
        art.save(HERE / "lottery" / f"{name}.png", optimize=True)
    for file in sorted([*(HERE / "bounty").iterdir(), *(HERE / "lottery").iterdir()]):
        print(file.name, file.stat().st_size)
