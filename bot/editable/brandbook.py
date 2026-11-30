"""A brand book (corporate identity guideline) sent as a PDF reference: the pages the models see.

The code reads the text of the pages (pikepdf, fontTools for glyph names) and the bookmarks. A short
prompt (04k) reads an excerpt and says whether it is a brand book, in what language, and which words
of that language name its sections. With these words the code picks the pages about slides, then
palette and fonts, then graphics — by the bookmarks first, else by the text — plus the logo pages and
calm text pages. Only the pages where something was found, MAX_PAGES at most. Contents and glossaries
are left out.
A PDF without readable text (only OCR would read it) or not a brand book: the usual way.
"""
import re
from dataclasses import dataclass, field

from pydantic import BaseModel

MAX_PAGES = 30  # pages the models see: a long brand book is an exception, its pages are worth it
CALM = 2  # calm text pages among MAX_PAGES: the background when the book has no slide sample
LOGOS = 2  # pages with the logo among MAX_PAGES: the code cuts it out where the model points
WEIGHTS = (3, 2, 1)  # slides, palette and fonts, graphics
SECTION = re.compile(r'(?<![\d.,])\d{1,2}\.\d{1,2}(?:\.\d{1,2})?(?![\d.,%])')  # «06.02.01», «2.3»
NUMBER = re.compile(r'(?<![\d.,-])\d{1,3}(?![\d.,%])')
# Scripts written without spaces between words: a term is found anywhere, not only at a word's start.
UNSPACED = re.compile(r'[฀-໿က-႟ក-៿぀-ヿ㐀-鿿豈-﫿]')
EXCERPT = 6000  # characters of the text the prompt reads


class Terms(BaseModel):
    """Answer of prompt 04k: words of the document's own language, lower case."""
    brandbook: bool
    language: str = ''
    slides: list[str] = []  # presentations, slides, PowerPoint templates
    style: list[str] = []  # brand colours, palette, fonts, typefaces
    graphics: list[str] = []  # supergraphics, patterns, graphic elements, grid
    logo: list[str] = []
    skip: list[str] = []  # headings of the contents and the glossary

    def groups(self) -> list[list[str]]:
        return [self.slides, self.style, self.graphics]


@dataclass
class Book:
    texts: list[str]  # lower case
    drawn: list[int]  # drawing operations besides text
    sections: list[tuple[str, int, int]] = field(default_factory=list)  # bookmark: title, first and last page


def size(text: str) -> int:
    """Words in any script: letters / 6 (Thai and Chinese have no spaces to count by)."""
    return sum(c.isalpha() for c in text) // 6


def has(text: str, terms: list[str]) -> bool:
    for term in terms:
        term = term.strip().lower()
        if len(term) < 2:
            continue
        if UNSPACED.search(term):
            if term in text:
                return True
        elif re.search(r'(?<![^\W\d_])' + re.escape(term), text):  # at a word's start: «slide», not «representation»
            return True
    return False


def contents(text: str, count: int, terms: list[str] = ()) -> bool:
    """A contents page: its heading at the top, or page numbers growing along it."""
    if terms and has(text[:40], terms):
        return True
    nums = [int(x) for x in NUMBER.findall(text) if 1 < int(x) <= count]
    return len(nums) >= 6 and sum(b > a for a, b in zip(nums, nums[1:])) >= .7 * (len(nums) - 1)


def _cmap(data: bytes) -> dict:
    m = {}
    for block in re.findall(rb'beginbfchar(.*?)endbfchar', data, re.S):
        for a, b in re.findall(rb'<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>', block):
            m[int(a, 16)] = bytes.fromhex(b.decode()).decode('utf-16-be', 'ignore')
    for block in re.findall(rb'beginbfrange(.*?)endbfrange', data, re.S):
        for a, b, rest in re.findall(rb'<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(\[[^\]]*\]|<[0-9A-Fa-f]+>)', block):
            lo, hi = int(a, 16), int(b, 16)
            if rest.startswith(b'['):
                for i, h in enumerate(re.findall(rb'<([0-9A-Fa-f]+)>', rest)):
                    m[lo + i] = bytes.fromhex(h.decode()).decode('utf-16-be', 'ignore')
            else:
                start = int(rest[1:-1], 16)
                for i in range(min(hi - lo + 1, 65536)):
                    try:
                        m[lo + i] = chr(start + i)
                    except ValueError:
                        pass
    return m


class _Font:
    def __init__(self, font):
        import pikepdf
        from fontTools import agl
        self.two = font.get('/Subtype') == '/Type0'
        self.map = _cmap(font['/ToUnicode'].read_bytes()) if '/ToUnicode' in font else {}
        if not self.map and not self.two:
            self.map = {i: bytes([i]).decode('cp1252', 'ignore') for i in range(32, 256)}
            enc = font.get('/Encoding')
            if isinstance(enc, pikepdf.Dictionary) and '/Differences' in enc:
                code = 0
                for x in enc['/Differences']:
                    if isinstance(x, int):
                        code = int(x)
                    else:
                        self.map[code] = agl.toUnicode(str(x)[1:])
                        code += 1

    def text(self, s) -> str:
        b = bytes(s)
        codes = [int.from_bytes(b[i:i + 2], 'big') for i in range(0, len(b) - 1, 2)] if self.two else list(b)
        return ''.join(self.map.get(c, '') for c in codes)


def page_info(page) -> tuple[str, int]:
    """The page's text (lower case) and how much it draws besides text: paths and pictures."""
    import pikepdf
    try:
        fonts = page.resources.get('/Font', {})
    except Exception:
        fonts = {}
    cache, out, font, drawn = {}, [], None, 0
    try:
        for operands, op in pikepdf.parse_content_stream(page):
            o = str(op)
            if o == 'Tf':
                key = str(operands[0])
                if key not in cache:
                    try:
                        cache[key] = _Font(fonts[key]) if key in fonts else None
                    except Exception:
                        cache[key] = None
                font = cache[key]
            elif font and o in ('Tj', "'", '"'):
                out.append(font.text(operands[-1]))
            elif font and o == 'TJ':
                out.append(''.join(font.text(x) if isinstance(x, pikepdf.String)
                                   else (' ' if float(x) < -200 else '') for x in operands[0]))
            elif o in ('ET', 'Td', 'TD', 'T*'):
                out.append(' ')
            elif o in ('f', 'F', 'f*', 'S', 's', 'B', 'B*', 'b', 'b*', 'Do', 'sh'):
                drawn += 1
    except Exception:
        pass
    return re.sub(r'\s+', ' ', ''.join(out)).strip().lower(), drawn


def _target(pdf, item, index: dict) -> int | None:
    """The 1-based page a bookmark points to."""
    import pikepdf
    dest = item.destination
    if dest is None and item.action is not None and item.action.get('/S') == '/GoTo':
        dest = item.action.get('/D')
    if isinstance(dest, (pikepdf.String, pikepdf.Name, str)):  # a named destination
        name = str(dest).lstrip('/')
        dest = None
        try:
            dest = pikepdf.NameTree(pdf.Root.Names.Dests).get(name)
        except Exception:
            pass
        if dest is None and '/Dests' in pdf.Root:
            dest = pdf.Root.Dests.get('/' + name)
    if isinstance(dest, pikepdf.Dictionary):
        dest = dest.get('/D')
    if isinstance(dest, pikepdf.Array) and len(dest):
        page = dest[0]
        if isinstance(page, int):
            return int(page) + 1
        return index.get(page.objgen)
    return None


def outline(pdf) -> list[tuple[str, int, int]]:
    """Bookmarks as (title, first page, last page): a section lasts until the next one of its level or higher."""
    items: list[tuple[str, int, int]] = []  # title, page, level
    index = {p.obj.objgen: n for n, p in enumerate(pdf.pages, 1)}
    try:
        with pdf.open_outline() as tree:
            def walk(children, level):
                for item in children:
                    n = _target(pdf, item, index)
                    if n:
                        items.append((str(item.title).strip().lower(), n, level))
                    walk(item.children, level + 1)
            walk(tree.root, 0)
    except Exception:
        return []
    items.sort(key=lambda x: x[1])
    count = len(pdf.pages)
    out = []
    for i, (title, start, level) in enumerate(items):
        end = next((s - 1 for _, s, lv in items[i + 1:] if lv <= level and s > start), count)
        out.append((title, start, max(start, end)))
    return out


def read(path) -> Book | None:
    import pikepdf
    try:
        with pikepdf.open(path) as pdf:
            info = [page_info(p) for p in pdf.pages]
            sections = outline(pdf)
    except Exception:
        return None
    return Book([t for t, _ in info], [d for _, d in info], sections)


def readable(book: Book) -> bool:
    """The PDF has a text layer to search: else only OCR would read it, and it goes the usual way."""
    return sum(size(t) for t in book.texts) >= 100 and sum(size(t) >= 10 for t in book.texts) >= 3


def excerpt(book: Book) -> str:
    """What prompt 04k reads: the bookmarks and the start of every page, EXCERPT characters at most."""
    head = ''
    if book.sections:
        head = 'Закладки:\n' + '\n'.join(f'- {t[:80]} (с. {a})' for t, a, _ in book.sections[:60]) + '\n\n'
    share = max(60, (EXCERPT - len(head)) // max(1, len(book.texts)))
    body = '\n'.join(f'[{n}] {t[:share]}' for n, t in enumerate(book.texts, 1) if t)
    return (head + 'Страницы:\n' + body)[:EXCERPT]


def pick(book: Book, terms: Terms) -> list[int] | None:
    """1-based pages for the models, in document order; None when it is not a brand book."""
    if not terms.brandbook:
        return None
    texts, drawn = book.texts, book.drawn
    count = len(texts)
    words = [size(t) for t in texts]
    skip = {n for n, t in enumerate(texts, 1) if len(SECTION.findall(t)) >= 8 or contents(t, count, terms.skip)}

    def found(group: list[str], text_ok) -> list[int]:
        """The pages of the sections named so (bookmarks), else the pages that say so."""
        named = [n for title, a, b in book.sections if has(title, group) for n in range(a, b + 1)]
        pages = named or [n for n, t in enumerate(texts, 1) if has(t, group)]
        return [n for n in dict.fromkeys(pages) if n not in skip and text_ok(n)]

    # Section title pages say nothing: a page needs some text.
    tiers = [found(group, lambda n: words[n - 1] >= 10) for group in terms.groups()]
    score = {}
    for weight, tier in zip(WEIGHTS, tiers):
        for n in tier:
            score[n] = score.get(n, 0) + weight
    if not score:
        return None
    # The logo pages: the model picks the logo there; the fewer words, the larger the logo is shown.
    logos = sorted(found(terms.logo, lambda n: drawn[n - 1] > 0), key=lambda n: words[n - 1])[:LOGOS]
    room = MAX_PAGES - CALM - len(logos)
    chosen = list(tiers[0])  # the slides section in document order: the format, the samples
    for tier in tiers[1:]:
        chosen += [n for n in sorted(tier, key=lambda n: -score[n]) if n not in chosen]
    chosen = [n for n in chosen if n not in logos][:room] + logos
    # Calm pages: the most running text and the least drawing; not the cover nor the last page.
    calm = [n for n in range(2, count) if n not in skip and n not in chosen and words[n - 1] >= 40]
    calm.sort(key=lambda n: drawn[n - 1] - words[n - 1] / 5)
    return sorted(chosen + calm[:CALM])


def pages(book: Book, terms: Terms) -> tuple[list[int], list[int], list[int]] | None:
    """The brand book's pages for the models and, among them (1-based positions), those that may show
    a slide sample: the page or a page next to it speaks of slides. None: not a brand book.
    A book that never speaks of slides has no slide sample. Third: the positions by the amount of
    drawing, most first — a branded item when the model names none."""
    chosen = pick(book, terms)
    if chosen is None:
        return None
    texts, drawn = book.texts, book.drawn
    slides = {n for n, t in enumerate(texts, 1) if has(t, terms.slides)}
    # A branded item, not a page about the logo, colours or fonts: its heading (the text's start) names none.
    items = [i for i, n in enumerate(chosen, 1) if drawn[n - 1] >= 30  # graphics, not a text page
             and not (has(texts[n - 1][:120], terms.logo) or has(texts[n - 1][:120], terms.style))]
    return (chosen, [i for i, n in enumerate(chosen, 1) if slides & {n - 1, n, n + 1}],
            sorted(items, key=lambda i: -drawn[chosen[i - 1] - 1]))
