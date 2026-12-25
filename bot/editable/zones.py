"""Busy places of a slide background (logos, footers, decor) and the free zones around them.

The background is cut into a GRID_W×GRID_H grid; a cell is busy when it differs from the
dominant colour or has a sharp light step inside. The rendered layout is checked against the
busy cells (text and text panels must not sit on them); a personal passport gets two zones
computed from them: a title strip beside the busy places and a full-width content zone below.
"""
import io
from collections import Counter

from PIL import Image

GRID_W, GRID_H = 160, 90  # 10 px cells on a 1600×900 slide (a card edge on a logo is a few px); 4:3 — 160×120
CELL = 5  # pixels per cell when measuring
# Over this share of busy cells the background is a pattern everywhere: zones and the overlap
# check say nothing useful, the passport puts text on dense panels instead.
PATTERN_SHARE = .35
# A busy place smaller than this (in %² of the slide, i.e. 3 % of its area) is a mark: a logo, a
# footer, a small figure. Nothing may cover a mark. A larger one is decor: a dense panel may lie
# on it, text may not.
MARK_AREA = 300
MARK_SIDE = 4  # % of the slide: thinner pieces are bits of decor lines


def busy_mask(data: bytes, ratio: float | None = None) -> list[str]:
    """Rows of characters, '1' for a busy cell: a grid of GRID_W square cells across the slide.
    ratio: the slide's; None — 4:3 for a picture of about 4:3, else 16:9."""
    im = Image.open(io.BytesIO(data)).convert('RGB')
    if ratio is None:
        ratio = 4 / 3 if abs(im.width / im.height * 3 / 4 - 1) < .05 else GRID_W / GRID_H
    gw, gh = GRID_W, max(1, round(GRID_W / ratio))
    # The slide shows the background with background-size: cover: crop it the same way.
    w = min(im.width, round(im.height * gw / gh))
    h = min(im.height, round(im.width * gh / gw))
    x, y = (im.width - w) // 2, (im.height - h) // 2
    im = im.crop((x, y, x + w, y + h)).resize((gw * CELL, gh * CELL))
    px = im.load()
    base = Counter(px[x, y] for x in range(0, im.width, 2) for y in range(0, im.height, 2)).most_common(1)[0][0]
    rows = []
    for gy in range(gh):
        row = []
        for gx in range(gw):
            vals = [px[x, y] for x in range(gx * CELL, gx * CELL + CELL) for y in range(gy * CELL, gy * CELL + CELL)]
            off = sum(1 for v in vals if sum(abs(a - b) for a, b in zip(v, base)) > 60)
            light = [sum(v) / 3 for v in vals]
            row.append('1' if off > len(vals) * .15 or max(light) - min(light) > 50 else '0')
        rows.append(''.join(row))
    return rows


def busy_share(rows) -> float:
    return sum(r.count('1') for r in rows) / (len(rows) * len(rows[0])) if rows else 0.


def check_mask(data: bytes, ratio=GRID_W / GRID_H) -> list[str]:
    """The mask the layout is checked against: empty for a calm or an all-over patterned background."""
    try:
        rows = busy_mask(data, ratio)
    except Exception:  # an unreadable background: the check is advisory, the deck is built without it
        return []
    share = busy_share(rows)
    return rows if 0 < share <= PATTERN_SHARE else []


def check_zones(data: bytes, free=None, ratio=GRID_W / GRID_H) -> dict:
    """Export config for the render check: the fine mask and its busy places in %. free: a box
    (x, y, w, h in %) where text belongs although the background is busy (the title field)."""
    rows = check_mask(data, ratio)
    if rows and free:
        gw, gh = len(rows[0]), len(rows)
        x0, y0 = int(free[0] * gw / 100), int(free[1] * gh / 100)
        x1, y1 = -(-int((free[0] + free[2]) * gw) // 100), -(-int((free[1] + free[3]) * gh) // 100)
        rows = [r[:x0] + '0' * max(0, min(gw, x1) - x0) + r[min(gw, x1):] if y0 <= i < y1 else r for i, r in enumerate(rows)]
    boxes = busy_boxes(rows)
    return {'busy': rows, 'busyBoxes': [list(b) for b in boxes],
            'busyMarks': [list(b) for b in boxes if is_mark(b)]}


def is_mark(box) -> bool:
    """A logo, footer or small figure: compact, not a thin piece of a decor line."""
    w, h = box[1] - box[0], box[3] - box[2]
    return w * h < MARK_AREA and min(w, h) >= MARK_SIDE


def busy_boxes(rows, min_cells=2) -> list[tuple[int, int, int, int]]:
    """Connected busy places as boxes (x0, x1, y0, y1) in % of the slide, largest first."""
    if not rows:
        return []
    gw, gh = len(rows[0]), len(rows)
    # A band across the slide (a stripe along the top or bottom edge) is its own busy place: else
    # it glues the decor of both sides into one box over the whole slide.
    band = [r.count('1') > gw * .8 for r in rows]
    boxes = []
    y = 0
    while y < gh:
        if band[y]:
            y0 = y
            while y < gh and band[y]:
                y += 1
            boxes.append((gw * (y - y0), 0, 100, y0 * 100 // gh, -(-y * 100 // gh)))
        else:
            y += 1
    busy = {(x, y) for y, r in enumerate(rows) for x, c in enumerate(r) if c == '1' and not band[y]}
    seen = set()
    for start in sorted(busy):
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            x, y = stack.pop()
            comp.append((x, y))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    n = (x + dx, y + dy)
                    if n in busy and n not in seen:
                        seen.add(n)
                        stack.append(n)
        if len(comp) >= min_cells:
            xs = [x for x, _ in comp]
            ys = [y for _, y in comp]
            boxes.append((len(comp), min(xs) * 100 // gw, -(-(max(xs) + 1) * 100 // gw),
                          min(ys) * 100 // gh, -(-(max(ys) + 1) * 100 // gh)))
    return [b[1:] for b in sorted(boxes, reverse=True)]


def _grow(rows):
    gw, gh = len(rows[0]), len(rows)
    busy = lambda x, y: 0 <= x < gw and 0 <= y < gh and rows[y][x] == '1'
    near = range(-2, 3)
    return [''.join('1' if any(busy(x + dx, y + dy) for dx in near for dy in near) else '0'
                    for x in range(gw)) for y in range(gh)]


def _free(rows, x0, x1, y0, y1):
    return all(rows[y][x] == '0' for y in range(y0, y1) for x in range(x0, x1))


def free_zones(rows, margin=5, title_to=20, bottom=92) -> dict:
    """Two zones in % of the slide: {'title': (x0, x1, y0, y1), 'content': (...)}, either may be None.
    Content: the slide below the title strip within the margins, without bands of decor along the
    sides and the bottom. Title strip: rows margin..title_to from the content's left edge (one left
    edge for every slide, as in the prepared passports), cut on the right before the first busy
    place of the right half (a logo); busy corners on the left stay places without text."""
    if not rows or busy_share(rows) > PATTERN_SHARE:
        return {'title': None, 'content': None}
    rows = _grow(rows)  # 20 px of air between text and decor
    gw, gh = len(rows[0]), len(rows)
    cx = lambda p: round(p * gw / 100)
    cy = lambda p: round(p * gh / 100)
    pct = lambda c, total: round(c * 100 / total)
    top, strip = cy(margin), cy(title_to)
    ys = range(strip, cy(bottom))
    side = lambda x: sum(rows[y][x] == '1' for y in ys) > len(ys) * .5
    x0, x1 = cx(margin), cx(100 - margin)
    while x0 < x1 and side(x0):
        x0 += 1
    while x1 > x0 and side(x1 - 1):
        x1 -= 1
    if x1 - x0 <= gw * .3:
        return {'title': None, 'content': None}
    y1 = cy(bottom)
    while y1 > strip and sum(rows[y1 - 1][x] == '1' for x in range(x0, x1)) > (x1 - x0) * .5:
        y1 -= 1
    end = next((x for x in range(max(x0, gw // 2), x1) if not _free(rows, x, x + 1, top, strip)), x1)
    return {'title': (pct(x0, gw), pct(end, gw), margin, title_to),
            'content': (pct(x0, gw), pct(x1, gw), title_to, pct(y1, gh))}


def describe(rows) -> str:
    """Lines for a passport prompt: busy places and the computed zones (in %, ≈ px on 1600×900 or 1600×1200)."""
    share = busy_share(rows)
    if share > PATTERN_SHARE:
        return f'Фон пёстрый: занято {share:.0%} площади. Зоны не рассчитаны — весь мелкий текст на плотной подложке.'
    down = round(16 * len(rows) / len(rows[0]))  # px in 1 % of the height
    px = lambda z: f'≈ {z[0] * 16}–{z[1] * 16} × {z[2] * down}–{z[3] * down} px'
    zones = free_zones(rows)
    out = []
    for key, name in (('title', 'Зона заголовка'), ('content', 'Зона контента')):
        z = zones[key]
        out.append(f'{name}: x {z[0]}–{z[1]} %, y {z[2]}–{z[3]} % ({px(z)}).' if z else f'{name}: не найдена.')
    boxes = busy_boxes(rows)
    out.append('Зоны без текста: ' + ('; '.join(f'x {a}–{b} %, y {c}–{d} %' for a, b, c, d in boxes[:8]) if boxes else 'нет') + '.')
    return '\n'.join(out)
