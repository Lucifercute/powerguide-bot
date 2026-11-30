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


# The layout of a reference's background: a plain field and areas of decoration, each with the
# way it meets the field. Areas of a colour or a gradient are drawn by code; areas with graphics
# are cut from a background the image model draws, through a mask with the seam's edge.

class Seam(BaseModel):
    kind: Literal['hard', 'soft', 'line'] = Field(description='hard: a straight cut; soft: fades into the field; line: a divider line on the border')
    width: float = Field(default=0, description='soft: width of the fade, % of the slide width; line: thickness in px on a 1600 px slide')
    color: str | None = Field(default=None, description='line: #RRGGBB of the divider')


class Area(BaseModel):
    kind: Literal['band', 'column', 'corner', 'frame', 'plate']
    role: Literal['decor', 'title'] = Field(default='decor', description='title: the field the slide titles stand in')
    x: float
    y: float
    w: float
    h: float
    content: Literal['solid', 'gradient', 'graphic']
    color: str = Field(description='#RRGGBB: the colour, the gradient start or the main colour of the graphics')
    color2: str | None = Field(default=None, description='gradient end, #RRGGBB')
    direction: Literal['horizontal', 'vertical'] = 'horizontal'
    graphic: str = Field(default='', description='graphic: what is drawn in the area (pattern, grid, photo, shapes), in English')
    shape: Literal['straight', 'rounded', 'diagonal'] = 'straight'
    seam: Seam


class Layout(BaseModel):
    plain_field: bool = Field(description='the inner pages have a plain field of one colour under the content')
    field: str = Field(description='#RRGGBB of the field')
    areas: list[Area] = Field(default_factory=list)
    section_colors: list[str] = Field(default_factory=list, description='colours that change by section on purpose, #RRGGBB')
    clean_page: int = Field(default=0, description='1-based number of the inner page with the least content and content decoration; 0 if one picture')
    notes: str = ''


def _inner_edges(a: Area):
    """Edges of an area that face the field (not lying on the slide's border)."""
    eps = .5
    return [e for e, on_border in (('left', a.x <= eps), ('top', a.y <= eps),
                                   ('right', a.x + a.w >= 100 - eps), ('bottom', a.y + a.h >= 100 - eps)) if not on_border]


def _area_mask(a: Area, width, height):
    """White inside the area (with its shape), black outside; the seam's fade on the inner edges."""
    from PIL import ImageFilter
    k = 4  # drawn 4 times larger and scaled down: smooth slanted and rounded edges
    mask = Image.new('L', (width * k, height * k), 0)
    d = ImageDraw.Draw(mask)
    X0, Y0 = clamp(a.x, 100) * width / 100, clamp(a.y, 100) * height / 100
    X1, Y1 = X0 + clamp(a.w, 100) * width / 100, Y0 + clamp(a.h, 100) * height / 100
    x0, y0, x1, y1 = X0 * k, Y0 * k, X1 * k, Y1 * k
    width, height = width * k, height * k
    if a.shape == 'rounded':
        d.rounded_rectangle([x0, y0, x1, y1], radius=min(x1 - x0, y1 - y0, width * .04) / 2, fill=255)
    elif a.shape == 'diagonal':
        inner = _inner_edges(a)
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        if 'bottom' in inner:
            pts[2] = (x1, y0 + (y1 - y0) * .45)
        elif 'top' in inner:
            pts[1] = (x1, y0 + (y1 - y0) * .55)
        elif 'right' in inner:
            pts[2] = (x0 + (x1 - x0) * .45, y1)
        elif 'left' in inner:
            pts[3] = (x0 + (x1 - x0) * .55, y1)
        d.polygon(pts, fill=255)
    else:
        # Edges on the slide's border reach past it, so a soft seam fades only towards the field.
        r = width * .2
        inner = _inner_edges(a)
        d.rectangle([x0 - (r if 'left' not in inner else 0), y0 - (r if 'top' not in inner else 0),
                     x1 + (r if 'right' not in inner else 0), y1 + (r if 'bottom' not in inner else 0)], fill=255)
    mask = mask.resize((width // k, height // k), Image.LANCZOS)
    width, height = width // k, height // k
    if a.seam.kind == 'soft' and a.seam.width > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(clamp(a.seam.width, 20) * width / 100 / 2))
    return mask, (X0, Y0, X1, Y1)


def compose(layout: Layout, generated: bytes | None = None, width=1600, height=900) -> bytes:
    """The background from the layout: the field, the areas through their masks, divider lines."""
    field = rgb(layout.field)
    out = Image.new('RGB', (width, height), field)
    art = None
    if generated:
        art = Image.open(io.BytesIO(generated)).convert('RGB')
        k = max(width / art.width, height / art.height)  # cover, like the slide shows a background
        art = art.resize((round(art.width * k), round(art.height * k)), Image.LANCZOS)
        art = art.crop(((art.width - width) // 2, (art.height - height) // 2,
                        (art.width - width) // 2 + width, (art.height - height) // 2 + height))
    for a in layout.areas[:6]:
        mask, (x0, y0, x1, y1) = _area_mask(a, width, height)
        if a.content == 'graphic' and art is not None:
            layer = art
        else:
            layer = Image.new('RGB', (width, height), field)
            fill = Fill(color=a.color, color2=a.color2 if a.content == 'gradient' else None)
            m = clamp(a.seam.width, 20) * width / 100 if a.seam.kind == 'soft' else 0  # paint past the edge under the fade
            _paint(ImageDraw.Draw(layer), (x0 - m, y0 - m, x1 + m, y1 + m), fill, 'x' if a.direction == 'horizontal' else 'y')
        out = Image.composite(layer, out, mask)
        if a.seam.kind == 'line':
            d = ImageDraw.Draw(out)
            t = max(1, round(clamp(a.seam.width or 2, 20) * width / 1600))
            c = rgb(a.seam.color, (255, 255, 255))
            for e in _inner_edges(a):
                line = {'top': [(x0, y0), (x1, y0)], 'bottom': [(x0, y1), (x1, y1)],
                        'left': [(x0, y0), (x0, y1)], 'right': [(x1, y0), (x1, y1)]}[e]
                d.line(line, fill=c, width=t)
    buf = io.BytesIO()
    out.save(buf, 'PNG')
    return buf.getvalue()


def title_area(layout: Layout | None) -> Area | None:
    return next((a for a in (layout.areas if layout else [])[:6] if a.role == 'title'), None)


def title_color(background: bytes, area: Area) -> str:
    """White on a dark title field, near-black on a light one, by the field's real pixels."""
    im = Image.open(io.BytesIO(background)).convert('RGB')
    W, H = im.size
    box = (round(area.x * W / 100), round(area.y * H / 100), round((area.x + area.w) * W / 100), round((area.y + area.h) * H / 100))
    crop = im.crop(box).resize((64, 16))
    px = list(crop.getdata())
    lum = lambda c: (.2126 * c[0] + .7152 * c[1] + .0722 * c[2]) / 255
    mean = sum(lum(c) for c in px) / len(px)
    return '#FFFFFF' if mean < .55 else '#1A1A1A'


def needs_graphics(layout: Layout) -> bool:
    return any(a.content == 'graphic' for a in layout.areas[:6])


def overlay(background: bytes, layout: Layout) -> bytes:
    """The areas outlined over the background, for checking a layout by eye."""
    im = Image.open(io.BytesIO(background)).convert('RGB')
    d = ImageDraw.Draw(im)
    W, H = im.size
    for i, a in enumerate(layout.areas[:6], 1):
        box = [a.x * W / 100, a.y * H / 100, (a.x + a.w) * W / 100, (a.y + a.h) * H / 100]
        d.rectangle(box, outline=(255, 0, 255), width=3)
        d.text((box[0] + 6, box[1] + 6), f'{i} {a.kind} {a.content} {a.seam.kind}', fill=(255, 0, 255))
    buf = io.BytesIO()
    im.save(buf, 'PNG')
    return buf.getvalue()


# The title holder on a finished background: a model points roughly where it is, the code finds
# its exact borders by the pixels, so the title zone matches the holder.

MIN_HOLDER_H = 5.0  # % of the slide height: one line of a slide title fits
MIN_HOLDER_W = 25.0  # % of the slide width


def holder_box(background: bytes, rough) -> tuple[float, float, float, float] | None:
    """(x, y, w, h) in % of the holder found around rough (x, y, w, h in %): the connected area that
    differs from the field (the most common colour) and overlaps rough most. None: not found, or too
    small for a title (then the title stands on the field and the holder stays decor)."""
    from collections import Counter
    im = Image.open(io.BytesIO(background)).convert('RGB').resize((320, 180))
    W, H = im.size
    px = im.load()
    field = Counter(px[x, y] for x in range(0, W, 2) for y in range(0, H, 2)).most_common(1)[0][0]
    rx, ry, rw, rh = rough
    pad_x, pad_y = rw * .3 + 2, rh * .3 + 2
    x0, y0 = max(0, int((rx - pad_x) * W / 100)), max(0, int((ry - pad_y) * H / 100))
    x1, y1 = min(W, int((rx + rw + pad_x) * W / 100) + 1), min(H, int((ry + rh + pad_y) * H / 100) + 1)
    on = {(x, y) for y in range(y0, y1) for x in range(x0, x1)
          if sum(abs(a - b) for a, b in zip(px[x, y], field)) > 60}
    best, best_score = None, 0
    seen = set()
    inside = lambda x, y: rx * W / 100 <= x < (rx + rw) * W / 100 and ry * H / 100 <= y < (ry + rh) * H / 100
    for start in on:
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            x, y = stack.pop()
            comp.append((x, y))
            for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if n in on and n not in seen:
                    seen.add(n)
                    stack.append(n)
        score = sum(inside(x, y) for x, y in comp)
        if score > best_score:
            best, best_score = comp, score
    if not best:
        return None
    xs = [x for x, _ in best]
    ys = [y for _, y in best]
    box = (min(xs) * 100 / W, min(ys) * 100 / H, (max(xs) + 1 - min(xs)) * 100 / W, (max(ys) + 1 - min(ys)) * 100 / H)
    if box[3] < MIN_HOLDER_H or box[2] < MIN_HOLDER_W:
        return None
    return tuple(round(v, 1) for v in box)
