"""The background of a reference's inner pages as numbers, and its drawing by code.

Corporate decks and documents mostly lay their inner pages on a plain field with a stripe or a
frame. A model reads the reference and fills BackgroundSpec from a fixed set of elements; when the
background fits it (simple=True), the code draws it exactly, with no invented decor. Anything else
(pictures, textures, waves, photos) goes to the image model as before.
"""
import io
import re
from typing import Literal

from PIL import Image, ImageDraw
from pydantic import BaseModel, Field

HEX = r'^#[0-9A-Fa-f]{6}$'


class Fill(BaseModel):
    color: str = Field(description='#RRGGBB')
    color2: str | None = Field(default=None, description='second colour of a smooth gradient, else null')


class Band(BaseModel):
    """A stripe along an edge of the page, across its whole width or height."""
    edge: Literal['top', 'bottom', 'left', 'right']
    offset: float = Field(description='distance from the edge, % of the page height (top/bottom) or width (left/right)')
    size: float = Field(description='thickness, % of the page height (top/bottom) or width (left/right)')
    fill: Fill


class Plate(BaseModel):
    """A rectangle of the background itself (not a text label), in % of the page."""
    x: float
    y: float
    w: float
    h: float
    fill: Fill


class BackgroundSpec(BaseModel):
    simple: bool = Field(description='true: the inner pages background is fully described by field, bands and plates')
    other: str = Field(description='what else is on the background of the inner pages (pictures, texture, waves, photo); empty if nothing')
    field: Fill
    bands: list[Band] = Field(default_factory=list)
    plates: list[Plate] = Field(default_factory=list)


def rgb(value: str | None, default=(255, 255, 255)) -> tuple[int, int, int]:
    if not value or not re.match(HEX, value.strip()):
        return default
    value = value.strip().lstrip('#')
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


clamp = lambda v, hi: max(0., min(float(v), hi))


def _paint(draw, box, fill: Fill, along: str):
    """A rectangle filled with one colour or a gradient (along 'x' or 'y')."""
    x0, y0, x1, y1 = (round(v) for v in box)
    if x1 <= x0 or y1 <= y0:
        return
    a = rgb(fill.color)
    b = rgb(fill.color2, a)
    if a == b:
        draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=a)
        return
    steps = (x1 - x0) if along == 'x' else (y1 - y0)
    for i in range(steps):
        t = i / max(1, steps - 1)
        c = tuple(round(p + (q - p) * t) for p, q in zip(a, b))
        if along == 'x':
            draw.line([(x0 + i, y0), (x0 + i, y1 - 1)], fill=c)
        else:
            draw.line([(x0, y0 + i), (x1 - 1, y0 + i)], fill=c)


def render(spec: BackgroundSpec, width=1600, height=900) -> bytes:
    im = Image.new('RGB', (width, height), rgb(spec.field.color))
    draw = ImageDraw.Draw(im)
    _paint(draw, (0, 0, width, height), spec.field, 'y')
    for band in spec.bands[:6]:
        offset, size = clamp(band.offset, 30), clamp(band.size, 30)
        if band.edge in ('top', 'bottom'):
            o, s = offset * height / 100, size * height / 100
            y0 = o if band.edge == 'top' else height - o - s
            _paint(draw, (0, y0, width, y0 + s), band.fill, 'x')
        else:
            o, s = offset * width / 100, size * width / 100
            x0 = o if band.edge == 'left' else width - o - s
            _paint(draw, (x0, 0, x0 + s, height), band.fill, 'y')
    for p in spec.plates[:6]:
        x, y = clamp(p.x, 100), clamp(p.y, 100)
        w, h = clamp(p.w, 100 - x), clamp(p.h, 100 - y)
        _paint(draw, (x * width / 100, y * height / 100, (x + w) * width / 100, (y + h) * height / 100), p.fill, 'x')
    buf = io.BytesIO()
    im.save(buf, 'PNG')
    return buf.getvalue()


def drawable(spec: BackgroundSpec | None) -> bool:
    """The code draws it: the model said simple (field, bands and plates make the background; small
    things in other are left out) and gave a real colour for the field."""
    return bool(spec and spec.simple and re.match(HEX, spec.field.color.strip()))
