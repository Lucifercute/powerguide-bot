"""The background made from a reference page: which page to take, and the title holder on it.

The image model edits a real inner page of the reference into an empty background (prompt 04e);
a model picks the cleanest inner page (prompt 04l); on the finished background a model points
roughly at the title holder (prompt 04t) and the code finds its exact borders by the pixels.
A brand book: prompt 04lb picks its pages and the logo, the image model draws the slide's backing
by them without the logo (04eb), the code cuts the real logo from its page and puts it in place.
"""
import io
from collections import Counter

from PIL import Image
from pydantic import BaseModel, Field


class PageChoice(BaseModel):
    clean_page: int = Field(default=0, description='1-based number of the inner page with the least content; 0 if one picture')


class BrandbookChoice(PageChoice):
    """A brand book (prompt 04lb). Pages are 1-based among the pages the model saw, 0 — none.
    slide: clean_page shows a sample of an inner slide; rules_page — the slides' layout rules;
    without a sample: palette_page and example_page (a branded item) show the style. The logo: its
    main colour version on logo_page (x, y, w, h in % of that page), its corner and height on a slide."""
    slide: bool = False
    rules_page: int = 0
    palette_page: int = 0
    example_page: int = 0
    logo_page: int = 0
    logo_x: float = 0
    logo_y: float = 0
    logo_w: float = 0
    logo_h: float = 0
    logo_corner: str = 'top-right'
    logo_size: float = 6.0

    def style_pages(self) -> list[int]:
        """The pages the image model reads: the sample and its rules, or the palette and an example."""
        pages = [self.clean_page, self.rules_page] if self.slide else [self.palette_page, self.example_page]
        return [n for i, n in enumerate(pages) if n > 0 and n not in pages[:i]]


CORNERS = {'top-left': 'левый верхний', 'top-right': 'правый верхний',
           'bottom-left': 'левый нижний', 'bottom-right': 'правый нижний'}


def logo_cutout(page: bytes, box) -> bytes | None:
    """The logo from its page (box: x, y, w, h in %): the box with a margin, trimmed to what differs from
    the page's colour, that colour made transparent. PNG with alpha, or None when nothing is there."""
    x, y, w, h = box
    if w <= 0 or h <= 0:
        return None
    im = Image.open(io.BytesIO(page)).convert('RGB')
    W, H = im.size
    m = 1.5
    crop = im.crop((max(0, round((x - m) * W / 100)), max(0, round((y - m) * H / 100)),
                    min(W, round((x + w + m) * W / 100)), min(H, round((y + h + m) * H / 100))))
    cw, ch = crop.size
    px = crop.load()
    border = [px[i, 0] for i in range(cw)] + [px[i, ch - 1] for i in range(cw)] +              [px[0, j] for j in range(ch)] + [px[cw - 1, j] for j in range(ch)]
    paper = Counter(border).most_common(1)[0][0]
    far = lambda c: sum(abs(a - b) for a, b in zip(c, paper))
    alpha = Image.new('L', crop.size)
    alpha.putdata([min(255, far(c) * 4) for c in crop.getdata()])
    bbox = alpha.point(lambda v: 255 if v > 120 else 0).getbbox()
    if not bbox or bbox[2] - bbox[0] < 8 or bbox[3] - bbox[1] < 8:
        return None
    logo = crop.convert('RGBA')
    logo.putalpha(alpha)
    buf = io.BytesIO()
    logo.crop(bbox).save(buf, 'PNG')
    return buf.getvalue()


def place_logo(background: bytes, logo: bytes, corner: str, size: float) -> bytes:
    """The logo in a corner of the slide: its height size % of the slide (3–15), at most 30 % of the
    width, a margin of 4 % of the height from the edges."""
    bg = Image.open(io.BytesIO(background)).convert('RGBA')
    mark = Image.open(io.BytesIO(logo)).convert('RGBA')
    W, H = bg.size
    h = H * min(15.0, max(3.0, size)) / 100
    k = min(h / mark.height, W * .3 / mark.width)
    mark = mark.resize((max(1, round(mark.width * k)), max(1, round(mark.height * k))), Image.LANCZOS)
    margin = round(H * .04)
    left = margin if 'left' in corner else W - margin - mark.width
    top = margin if 'top' in corner else H - margin - mark.height
    bg.alpha_composite(mark, (left, top))
    buf = io.BytesIO()
    bg.convert('RGB').save(buf, 'PNG')
    return buf.getvalue()


def title_color(background: bytes, box) -> str:
    """White on a dark title holder, near-black on a light one, by its real pixels. box: x, y, w, h in %."""
    x, y, w, h = box
    im = Image.open(io.BytesIO(background)).convert('RGB')
    W, H = im.size
    crop = im.crop((round(x * W / 100), round(y * H / 100), round((x + w) * W / 100), round((y + h) * H / 100))).resize((64, 16))
    px = list(crop.getdata())
    lum = lambda c: (.2126 * c[0] + .7152 * c[1] + .0722 * c[2]) / 255
    mean = sum(lum(c) for c in px) / len(px)
    return '#FFFFFF' if mean < .55 else '#1A1A1A'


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
