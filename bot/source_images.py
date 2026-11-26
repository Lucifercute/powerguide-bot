"""Pictures inside the customer's source files, for the slides.

The code takes them out of PDF, Word and PowerPoint files (and image files sent as sources),
and drops what is not a picture for a slide: small images, icons, thin lines and banners, flat
fills, duplicates, and anything repeated on many pages (logos, headers, page backgrounds).
Which of the remaining pictures go on which slides, the model decides after the plan; the
pictures themselves are never changed.
"""

import hashlib
import io
import logging
import re
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from PIL import Image as PILImage
from PIL import ImageStat

log = logging.getLogger(__name__)

MIN_SIDE = 300  # px: smaller is an icon or a thumbnail
MIN_PIXELS = 150_000
MAX_RATIO = 4.0  # longer side / shorter side: past it a line, a strip or a banner
MIN_SPREAD = 12  # brightness standard deviation: below it a flat fill
REPEATED_ON = 3  # the same picture on this many pages or slides is a logo or a page decoration
MAX_PICTURES = 20  # the model looks at all of them: the largest are kept
MAX_PIXELS = 40_000_000
_ZIP_MEDIA = re.compile(r"^(word|ppt|xl)/media/[^/]+\.(png|jpe?g|gif|bmp|tiff?|webp)$", re.IGNORECASE)
_SLIDE_RELS = re.compile(r"^ppt/slides/_rels/slide(\d+)\.xml\.rels$")
_TARGET = re.compile(r'Target="([^"]+)"')


@dataclass(frozen=True)
class SourcePicture:
    id: str  # "p1", "p2"…: how the model and the plan refer to it
    path: str
    width: int
    height: int
    source: str  # where it came from, for the user: "Каталог.pdf, стр. 3"
    # Stays the same when the pictures are taken out again (another file added): the user's
    # «don't use» choice is kept by it. "" in sessions saved before 26.11.2026.
    key: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class _Found:
    data: bytes
    place: str  # "стр. 3", "слайд 2" or ""
    pages: set
    key: str


def extract(sources, folder: Path) -> list[SourcePicture]:
    """Pictures for slides from the source files, saved to folder. Never raises on a bad file."""
    return extract_counted(sources, folder)[0]


def extract_counted(sources, folder: Path) -> tuple[list[SourcePicture], int]:
    """extract(), and how many pictures were dropped as small, repeated or decorative
    (the user sees the number: nothing is lost without a word)."""
    found: dict[str, _Found] = {}  # by content hash: the same picture twice is one picture
    for source in sources:
        try:
            for data, page in _pictures_of(Path(source.path)):
                key = _fingerprint(data)
                if key is None:
                    continue
                place = f"{source.name}, {page}" if page else source.name
                if key in found:
                    found[key].pages.add((source.name, page))
                else:
                    found[key] = _Found(data, place, {(source.name, page)}, key)
        except Exception as error:  # a broken or unusual file only loses its pictures
            log.warning("No pictures taken from %s: %s", source.name, error)
    kept = []
    for item in found.values():
        if len(item.pages) >= REPEATED_ON:
            continue
        size = _usable(item.data)
        if size:
            kept.append((size, item))
    kept.sort(key=lambda pair: pair[0][0] * pair[0][1], reverse=True)
    folder.mkdir(parents=True, exist_ok=True)
    pictures = []
    for i, ((width, height), item) in enumerate(kept[:MAX_PICTURES], start=1):
        data, suffix = _as_jpeg_or_png(item.data)
        path = folder / f"p{i}{suffix}"
        path.write_bytes(data)
        pictures.append(SourcePicture(f"p{i}", str(path), width, height, item.place, item.key[:16]))
    log.info("Source pictures: %d found, %d kept", len(found), len(pictures))
    return pictures, len(found) - len(pictures)


def _pictures_of(path: Path):
    """(bytes, page label) of every embedded picture."""
    suffix = path.suffix.lower()
    if suffix in (".jpg", ".jpeg", ".png", ".webp"):
        yield path.read_bytes(), ""
    elif suffix == ".pdf":
        yield from _pdf(path)
    elif suffix in (".docx", ".pptx", ".xlsx"):
        yield from _office(path)


def _pdf(path: Path):
    import pikepdf  # comes with img2pdf

    with pikepdf.open(path) as pdf:
        for number, page in enumerate(pdf.pages, start=1):
            for image in page.get_images().values():  # also images inside form XObjects
                try:
                    picture = pikepdf.PdfImage(image)
                    if picture.width * picture.height > MAX_PIXELS:
                        continue
                    out = io.BytesIO()
                    picture.extract_to(stream=out)  # JPEG stays the original JPEG
                    yield out.getvalue(), f"стр. {number}"
                except Exception:  # masks, unusual color spaces: skipped
                    continue


def _office(path: Path):
    with zipfile.ZipFile(path) as archive:
        slides = {}  # media name -> slide numbers, for PowerPoint
        for name in archive.namelist():
            match = _SLIDE_RELS.match(name)
            if match:
                for target in _TARGET.findall(archive.read(name).decode("utf-8", "replace")):
                    slides.setdefault(PurePosixPath(target).name, set()).add(int(match.group(1)))
        for info in archive.infolist():
            if not _ZIP_MEDIA.match(info.filename) or info.file_size > 30_000_000:
                continue
            numbers = sorted(slides.get(PurePosixPath(info.filename).name, ()))
            data = archive.read(info)
            if not numbers:
                yield data, ""
            for n in numbers:  # one entry per slide: a picture on many slides is a decoration
                yield data, f"слайд {n}"


def _fingerprint(data: bytes) -> str | None:
    """Hash of the picture's look (8×8 brightness), so the same picture re-encoded is one."""
    try:
        with PILImage.open(io.BytesIO(data)) as image:
            if image.width * image.height > MAX_PIXELS:
                return None
            small = image.convert("L").resize((8, 8), PILImage.BILINEAR)
            values = list(small.tobytes())
    except Exception:
        return None
    mean = sum(values) / len(values)
    bits = "".join("1" if v > mean else "0" for v in values)
    return hashlib.sha1((bits + str(round(mean / 16))).encode()).hexdigest()


def _usable(data: bytes) -> tuple[int, int] | None:
    """(width, height) of a picture worth a slide, or None."""
    with PILImage.open(io.BytesIO(data)) as image:
        width, height = image.size
        if min(width, height) < MIN_SIDE or width * height < MIN_PIXELS:
            return None
        if max(width, height) / min(width, height) > MAX_RATIO:
            return None
        if ImageStat.Stat(image.convert("L").resize((64, 64))).stddev[0] < MIN_SPREAD:
            return None
    return width, height


def _as_jpeg_or_png(data: bytes) -> tuple[bytes, str]:
    """JPEG and PNG as they are; other formats (GIF, BMP, TIFF, WebP) converted to PNG losslessly."""
    with PILImage.open(io.BytesIO(data)) as image:
        if image.format in ("JPEG", "MPO"):
            return data, ".jpg"
        if image.format == "PNG":
            return data, ".png"
        out = io.BytesIO()
        image.convert("RGBA" if "A" in image.getbands() else "RGB").save(out, format="PNG")
        return out.getvalue(), ".png"
