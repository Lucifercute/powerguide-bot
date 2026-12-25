"""Where the scheme and the user's photo stand on a slide: the numbers come from the passport's content zone,
in % of the slide, so every style and both slide formats get their own size (25.12.2026)."""
from .passport import zone

ELONGATED, COMPACT = 3.0, 1.3  # width to height of a scheme that has all the room it wants
TITLE = .18  # of the slide's height: a two-line title at the top of the content zone
MAX_HEIGHT = .58
SCHEME_SHARE, SCHEME_SHARE_TIGHT = .5, .6  # of the zone beside a photo; the second — when the text did not fit
GAP = .02  # of the slide's width
TITLE_GAP = .03  # of its height: between the title and what is under it


def area(style: str, width: int, height: int) -> tuple[int, int, int, int]:
    """(left, top, width, height) in px of the place below the title; without zones in the passport —
    82 % × 58 % of the slide, as before."""
    z = zone(style or '', 'Зона контента')
    if not z or z[1] - z[0] < 30 or z[3] - z[2] < 30:
        z = (9, 91, 9, 90)
    x0, x1, y0, y1 = (v / 100 for v in z)
    # A personal passport has a title zone of its own above the content; in the prepared ones the title is inside.
    title = zone(style or '', 'Зона заголовка')
    top = y0 if title and title[3] / 100 <= y0 + .01 else y0 + TITLE
    return round(x0 * width), round(top * height), round((x1 - x0) * width), round((y1 - top) * height)


def scheme_box(style, width, height) -> tuple[int, int]:
    """The scheme alone: the width of the content zone, the height under the title."""
    _, _, w, h = area(style, width, height)
    return w, min(h, round(height * MAX_HEIGHT))


def with_photo(style, width, height, ratio, visual_type, share=SCHEME_SHARE, title_bottom=None) -> dict:
    """The scheme and the photo in the same place: {'photo': (left, top, w, h), 'scheme': (…), 'side': bool}.
    Beside each other or one above the other — whichever shows both larger, by the photo's proportions and the
    scheme's shape. title_bottom: px, measured on the rendered slide. The photo never takes more than 1 − share; what it leaves free goes to the scheme."""
    left, top, w, h = area(style, width, height)
    if title_bottom:  # as rendered: a long title takes more than the usual two lines
        lower = min(max(top, round(title_bottom + TITLE_GAP * height)), top + h // 2)
        top, h = lower, h - (lower - top)
    gap = round(width * GAP)
    wish = ELONGATED if visual_type in ('process', 'timeline') else COMPACT

    def shown(sw, sh):  # how large the scheme comes out
        scale = min(sw / wish, sh)
        return max(0, scale) ** 2 * wish
    found = []
    pw = min((w - gap) * (1 - share), h * ratio)
    ph = pw / ratio
    found.append((shown(w - gap - pw, h) * pw * ph, True, pw, ph))
    ph = min((h - gap) * (1 - share), w / ratio)
    pw = ph * ratio
    found.append((shown(w, h - gap - ph) * pw * ph, False, pw, ph))
    _, side, pw, ph = max(found)
    pw, ph = round(pw), round(ph)
    if side:
        return {'side': True, 'photo': (left, top + (h - ph) // 2, pw, ph), 'scheme': (left + pw + gap, top, w - pw - gap, h)}
    return {'side': False, 'photo': (left + (w - pw) // 2, top, pw, ph), 'scheme': (left, top + ph + gap, w, h - ph - gap)}
