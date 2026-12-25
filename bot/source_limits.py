"""How much source material the regular version takes (29.11, by the statistics of 671 projects
2016–2026: 30 000 words and 100 scanned pages let through about 90 % of them).

Words come from what is at hand: the text the bot extracted, the word count Office keeps in
docProps/app.xml, or the characters of a PDF's text layer / 6. A PDF page without a text layer, and
a picture file, is a scanned page (400 words). Spreadsheets do not count
in words: a table of thousands of rows is mostly numbers the slides summarise.
"""
import re
import zipfile
from functools import lru_cache
from pathlib import Path

MAX_WORDS = 30_000
MAX_SCAN_PAGES = 100
SCAN_WORDS = 400  # a scanned page counts towards the words like a page of plain text
CHARS_PER_WORD = 6  # with the space
TEXT_PAGE_CHARS = 50  # fewer characters in the text layer: a scanned page
TABLES = {'.xlsx', '.xls', '.csv'}
PICTURES = {'.jpg', '.jpeg', '.png', '.webp', '.mpo'}


def measure(path: Path, text: str | None) -> tuple[int, int]:
    """(words, scanned pages) of one source file."""
    suffix = path.suffix.lower()
    if suffix in TABLES:
        return 0, 0
    if text is not None:
        return len(text.split()), 0
    if suffix in PICTURES:
        return 0, 1
    if suffix == '.pdf':
        try:
            stat = path.stat()
        except OSError:
            return 0, 0
        return _pdf_words_once(str(path), stat.st_size, stat.st_mtime_ns)
    if suffix in ('.docx', '.pptx'):
        try:
            with zipfile.ZipFile(path) as z:
                words = re.search(r'<Words>(\d+)</Words>', z.read('docProps/app.xml').decode('utf-8', 'replace'))
            return int(words.group(1)) if words else 0, 0
        except Exception:
            return 0, 0
    return 0, 0


def pdf_words(path: Path) -> tuple[int, int]:
    """(words, scanned pages) of a PDF from its text layer: characters shown by the text operators
    of each page / CHARS_PER_WORD; a page with almost no text layer is a scan."""
    try:
        import pikepdf
        pdf = pikepdf.open(path)
    except Exception:
        return 0, 0
    chars = scans = 0
    with pdf:
        for page in pdf.pages:
            n, width = 0, 1
            try:
                fonts = page.resources.get('/Font', {})
                for operands, op in pikepdf.parse_content_stream(page):
                    if op == pikepdf.Operator('Tf'):  # a composite (Type0) font codes a glyph in two bytes
                        font = fonts.get(str(operands[0]))
                        width = 2 if font is not None and font.get('/Subtype') == pikepdf.Name.Type0 else 1
                    elif op in (pikepdf.Operator('Tj'), pikepdf.Operator("'"), pikepdf.Operator('"')):
                        n += len(bytes(operands[-1])) / width
                    elif op == pikepdf.Operator('TJ'):
                        n += sum(len(bytes(x)) for x in operands[0] if isinstance(x, pikepdf.String)) / width
            except Exception:
                pass
            if n >= TEXT_PAGE_CHARS:
                chars += n
            else:
                scans += 1
    return round(chars / CHARS_PER_WORD), scans


@lru_cache(maxsize=512)
def _pdf_words_once(path: str, size: int, changed: int) -> tuple[int, int]:
    """Seconds on a long PDF: a file is counted once, not at every new upload."""
    return pdf_words(Path(path))


def over_limit(files) -> str | None:
    """Why the material is too much for the regular version, or None. files: (path, text) pairs."""
    words = scans = 0
    for path, text in files:
        w, s = measure(Path(path), text)
        words, scans = words + w, scans + s
    if scans > MAX_SCAN_PAGES:
        return f'сканов и картинок ≈ {scans} страниц (в обычной версии — до {MAX_SCAN_PAGES})'
    total = words + scans * SCAN_WORDS
    if total > MAX_WORDS:
        return f'материалов ≈ {total:,} слов (в обычной версии — до {MAX_WORDS:,})'.replace(',', ' ')
    return None
