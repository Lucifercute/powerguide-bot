"""How much source material the regular version takes (29.11, by the statistics of 671 projects
2016–2026: 30 000 words and 100 scanned pages let through about 90 % of them).

Words are estimated from what is at hand without reading the documents again: the text the bot
extracted, the word count Office keeps in docProps/app.xml, or PDF text pages × 300. A PDF page
heavier than SCAN_BYTES_PER_PAGE, and a picture file, is a scanned page. Spreadsheets do not count
in words: a table of thousands of rows is mostly numbers the slides summarise.
"""
import re
import zipfile
from pathlib import Path

MAX_WORDS = 30_000
MAX_SCAN_PAGES = 100
WORDS_PER_PAGE = 300  # a text PDF page; a scanned page counts the same towards the words
SCAN_BYTES_PER_PAGE = 150_000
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
            import pikepdf
            with pikepdf.open(path) as pdf:
                pages = len(pdf.pages)
        except Exception:
            return 0, 0
        if pages and path.stat().st_size / pages > SCAN_BYTES_PER_PAGE:
            return 0, pages
        return pages * WORDS_PER_PAGE, 0
    if suffix in ('.docx', '.pptx'):
        try:
            with zipfile.ZipFile(path) as z:
                words = re.search(r'<Words>(\d+)</Words>', z.read('docProps/app.xml').decode('utf-8', 'replace'))
            return int(words.group(1)) if words else 0, 0
        except Exception:
            return 0, 0
    return 0, 0


def over_limit(files) -> str | None:
    """Why the material is too much for the regular version, or None. files: (path, text) pairs."""
    words = scans = 0
    for path, text in files:
        w, s = measure(Path(path), text)
        words, scans = words + w, scans + s
    if scans > MAX_SCAN_PAGES:
        return f'сканов и картинок ≈ {scans} страниц (в обычной версии — до {MAX_SCAN_PAGES})'
    total = words + scans * WORDS_PER_PAGE
    if total > MAX_WORDS:
        return f'материалов ≈ {total:,} слов (в обычной версии — до {MAX_WORDS:,})'.replace(',', ' ')
    return None
