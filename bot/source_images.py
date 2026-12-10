"""Pictures inside the customer's source files, for the slides.

The code takes them out of PDF, Word and PowerPoint files (and image files sent as sources),
and drops what is not a picture for a slide: small images, icons, thin lines and banners, flat
fills, duplicates, and anything repeated on many pages (logos, headers, page backgrounds).
Which of the remaining pictures go on which slides, the model decides after the plan.
A picture is only made smaller (shorter side MAX_SHORT_SIDE: enough for a full slide) and turned
upright by its EXIF tag; nothing else in it changes.

Each source file is scanned once: scan_file() keeps its result in the file's own folder, and
merge() puts the files together (duplicates across files, the limit) without opening a picture.
At most MAX_SCANNED pictures are looked at in all the files together. Only distinct large ones
count: a logo repeated on every page is the same bytes (counted once), and an icon is too small
(dropped by the size in its header, before it is decoded).
"""

import hashlib
import io
import json
import logging
import os
import re
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from PIL import Image as PILImage
from PIL import ImageOps, ImageStat

log = logging.getLogger(__name__)

MIN_SIDE = 300  # px, the longer side: smaller is an icon or a thumbnail (10.12.2026: a 500×289 scheme is a picture)
MIN_PIXELS = 100_000
MAX_RATIO = 4.0  # longer side / shorter side: past it a line, a strip or a banner
MIN_SPREAD = 12  # brightness standard deviation: below it a flat fill
REPEATED_ON = 3  # the same picture on this many pages or slides is a logo or a page decoration
MAX_PICTURES = 6  # standard version (27.11.2026): the user's own and the found ones together; the largest found are kept
MAX_PICTURES_EXTENDED = 20  # the extended version, when it comes
# Candidates the code keeps for the model to choose MAX_PICTURES from by meaning (27.11.2026);
# the user may also put any of them on a slide in the Mini App plan.
MAX_CANDIDATES = 24
PER_PAGE = 2  # candidates from one page or slide: variety over the largest
MAX_SCANNED = 300  # distinct large pictures looked at in all the files: bounds the time of a huge file
MAX_PIXELS = 40_000_000
MAX_SHORT_SIDE = 1000  # px: a larger picture is made smaller on extraction
_ZIP_MEDIA = re.compile(r"^(word|ppt|xl)/media/[^/]+\.(png|jpe?g|gif|bmp|tiff?|webp)$", re.IGNORECASE)
_SLIDE_RELS = re.compile(r"^ppt/slides/_rels/slide(\d+)\.xml\.rels$")
_TARGET = re.compile(r'Target="([^"]+)"')
_INDEX = "index.json"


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


_PLACE = re.compile(r"^(.*?)(, (?:стр|слайд)\.? \d+)?$", re.DOTALL)
_DATE = re.compile(r"^\d{4}[-_.]\d{1,2}[-_.]\d{1,2}[-_ ]*")
MAX_SHOWN_NAME = 40  # characters of a file name shown to the user


def short_name(name: str, limit: int = MAX_SHOWN_NAME) -> str:
    """A file name for the user to recognise. A long one: a leading date dropped, «_» as spaces,
    cut in the middle on word boundaries; the extension stays. A short one stays as it is."""
    stem, dot, suffix = name.rpartition(".")
    if not dot or len(suffix) > 5:
        stem, suffix = name, ""
    if len(stem) <= limit:  # a short name is shown as it is
        return name
    stem = _DATE.sub("", stem) or stem
    stem = " ".join(stem.replace("_", " ").split())
    ext = f".{suffix}" if suffix else ""
    if len(stem) > limit:
        words, head, tail = stem.split(" "), [], []
        while words and len(" ".join(head + words[:1])) <= limit * 3 // 5:
            head.append(words.pop(0))
        while words and len(" ".join(words[-1:] + tail)) <= limit - len(" ".join(head)) - 1:
            tail.insert(0, words.pop())
        if not head:  # one long word
            stem = stem[: limit * 3 // 5] + "…" + stem[-(limit * 2 // 5) :]
        else:
            stem = " ".join(head) + "…" + (" " + " ".join(tail) if tail else "")
    return stem + ext


def short_source(source: str | None) -> str | None:
    """SourcePicture.source for the user: the file name shortened, the page or slide kept;
    «ваше изображение «…»» keeps its words. The model gets the full one."""
    if not source:
        return source
    if source.startswith("ваше изображение «") and source.endswith("»"):
        return f"ваше изображение «{short_name(source[18:-1])}»"
    name, place = _PLACE.match(source).groups()
    return short_name(name) + (place or "")


@dataclass(frozen=True)
class Extracted:
    pictures: list[SourcePicture]
    dropped: int  # small, flat, thin or repeated: not for a slide
    over: int  # good for a slide but not kept: past MAX_CANDIDATES, or past PER_PAGE on its page
    unread: int  # large pictures not looked at: past MAX_SCANNED


def file_folder(root: Path, path) -> Path:
    """Folder of one source file's pictures: another file (or the same name uploaded again) gets another."""
    stat = os.stat(path)
    return root / hashlib.sha1(f"{path}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:16]


def extract(sources, folder: Path) -> list[SourcePicture]:
    """Pictures for slides from the source files, saved to folder. Never raises on a bad file."""
    return extract_all(sources, folder).pictures


def extract_all(sources, root: Path) -> Extracted:
    """All the source files in order, each kept in its own folder under root (scanned only once)."""
    scans, used = [], 0
    for source in sources:
        scan = scan_file(Path(source.path), source.name, file_folder(root, source.path), MAX_SCANNED - used)
        used += scan["scanned"]
        scans.append((source.name, scan))
    return merge(scans)


def scan_file(path: Path, name: str, folder: Path, budget: int = MAX_SCANNED) -> dict:
    """The pictures of one source file: the ones fit for a slide saved to folder (made smaller),
    the others only counted. Looks at no more than budget distinct large pictures.
    Kept in folder/index.json: the next call reads it unless it now may look at more."""
    index = folder / _INDEX
    try:
        kept = json.loads(index.read_text(encoding="utf-8"))
        if not kept["unread"] or budget <= kept["budget"]:
            return kept | {"folder": str(folder)}
    except (OSError, ValueError, KeyError):
        pass
    budget = max(budget, 0)
    by_bytes: dict[str, str | None] = {}  # the same bytes again (a logo on each page) are not decoded again
    seen: dict[str, dict] = {}  # by look: the same picture re-encoded is one picture
    small = unread = scanned = 0
    try:
        for data, page in _pictures_of(path):
            raw = hashlib.sha1(data).hexdigest()
            if raw in by_bytes:
                if by_bytes[raw]:
                    seen[by_bytes[raw]]["pages"].append(page)
                continue
            by_bytes[raw] = None
            if not _large(data):
                small += 1
                continue
            if scanned >= budget:
                unread += 1
                continue
            scanned += 1
            key = _fingerprint(data)
            if key is None:
                small += 1
            elif key in seen:
                seen[key]["pages"].append(page)
                by_bytes[raw] = key
            else:
                seen[key] = {"pages": [page], "data": data}
                by_bytes[raw] = key
    except Exception as error:  # a broken or unusual file only loses its pictures
        log.warning("No pictures taken from %s: %s", name, error)
    folder.mkdir(parents=True, exist_ok=True)
    items = []
    for i, (key, item) in enumerate(seen.items(), start=1):
        entry = {"key": key, "pages": item["pages"]}
        if len(set(item["pages"])) < REPEATED_ON:
            try:
                size = _usable(item["data"])
                if size:
                    data, suffix, width, height = for_slide(item["data"])
                    (folder / f"p{i}{suffix}").write_bytes(data)
                    entry.update(file=f"p{i}{suffix}", width=width, height=height, area=size[0] * size[1])
            except Exception as error:
                log.warning("Picture %d of %s skipped: %s", i, name, error)
        items.append(entry)
    result = {"items": items, "small": small, "scanned": scanned, "unread": unread, "budget": budget}
    temporary = folder / (_INDEX + ".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    temporary.replace(index)
    return result | {"folder": str(folder)}


def merge(scans) -> Extracted:
    """(file name, scan_file() result) of each source in order → the pictures for the slides."""
    found: dict[str, dict] = {}
    for name, scan in scans:
        for entry in scan["items"]:
            pages = {(name, page) for page in entry["pages"]}
            if entry["key"] not in found:
                found[entry["key"]] = {"pages": pages, "entry": entry, "name": name, "folder": scan["folder"]}
                continue
            item = found[entry["key"]]
            item["pages"] |= pages
            if "file" not in item["entry"] and "file" in entry:
                item.update(entry=entry, name=name, folder=scan["folder"])
    good = [item for item in found.values() if "file" in item["entry"] and len(item["pages"]) < REPEATED_ON]
    good.sort(key=lambda item: item["entry"]["area"], reverse=True)
    pictures, per_page = [], {}
    for item in good:
        entry = item["entry"]
        page = entry["pages"][0]
        where = (item["name"], page)
        if len(pictures) >= MAX_CANDIDATES or (page and per_page.get(where, 0) >= PER_PAGE):
            continue
        per_page[where] = per_page.get(where, 0) + 1
        i = len(pictures) + 1
        place = f"{item['name']}, {page}" if page else item["name"]
        pictures.append(SourcePicture(f"p{i}", str(Path(item["folder"]) / entry["file"]), entry["width"],
                                      entry["height"], place, entry["key"][:16]))
    dropped = len(found) - len(good) + sum(scan["small"] for _, scan in scans)
    unread = sum(scan["unread"] for _, scan in scans)
    log.info("Source pictures: %d kept, %d dropped, %d unread", len(pictures), dropped, unread)
    return Extracted(pictures, dropped, len(good) - len(pictures), unread)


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

    taken: dict = {}  # the same image object on many pages (a logo) is taken out once
    with pikepdf.open(path) as pdf:
        for number, page in enumerate(pdf.pages, start=1):
            for image in page.get_images().values():  # also images inside form XObjects
                try:
                    shared = image.objgen != (0, 0)  # (0, 0): an inline image, not shared
                    if shared and image.objgen in taken:
                        if taken[image.objgen] is not None:
                            yield taken[image.objgen], f"стр. {number}"
                        continue
                    if shared:
                        taken[image.objgen] = None
                    picture = pikepdf.PdfImage(image)
                    if picture.width * picture.height > MAX_PIXELS or max(picture.width, picture.height) < MIN_SIDE:
                        continue  # too large to open, or an icon: not taken out at all
                    out = io.BytesIO()
                    picture.extract_to(stream=out)  # JPEG stays the original JPEG
                    if shared:
                        taken[image.objgen] = out.getvalue()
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


def _large(data: bytes) -> bool:
    """Large enough for a slide by the size in the header (the picture is not decoded)."""
    try:
        with PILImage.open(io.BytesIO(data)) as image:
            width, height = image.size
    except Exception:
        return False
    return max(width, height) >= MIN_SIDE and width * height >= MIN_PIXELS and width * height <= MAX_PIXELS


def _fingerprint(data: bytes) -> str | None:
    """Hash of the picture's look (8×8 brightness), so the same picture re-encoded is one."""
    try:
        with PILImage.open(io.BytesIO(data)) as image:
            if image.width * image.height > MAX_PIXELS:
                return None
            image.draft("L", (64, 64))  # JPEG: decoded already small, much faster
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
        if max(width, height) < MIN_SIDE or width * height < MIN_PIXELS:
            return None
        if max(width, height) / min(width, height) > MAX_RATIO:
            return None
        image.draft("L", (128, 128))
        if ImageStat.Stat(image.convert("L").resize((64, 64))).stddev[0] < MIN_SPREAD:
            return None
    return width, height


def for_slide(data: bytes) -> tuple[bytes, str, int, int]:
    """(bytes, suffix, width, height) of the picture to keep: made upright and no larger than
    MAX_SHORT_SIDE on the shorter side. JPEG and PNG that need neither stay as they are;
    other formats (GIF, BMP, TIFF, WebP) become PNG losslessly."""
    with PILImage.open(io.BytesIO(data)) as image:
        kind = image.format
        upright = image.getexif().get(0x0112, 1) in (0, 1)
        if upright and min(image.size) <= MAX_SHORT_SIDE and kind in ("JPEG", "MPO", "PNG"):
            return data, ".png" if kind == "PNG" else ".jpg", *image.size
        if kind in ("JPEG", "MPO"):  # decoded at a reduced scale when the picture is much larger
            image.draft("RGB", (MAX_SHORT_SIDE * 2, MAX_SHORT_SIDE * 2))
        image = ImageOps.exif_transpose(image)
        scale = MAX_SHORT_SIDE / min(image.size)
        if scale < 1:
            image = image.resize((round(image.width * scale), round(image.height * scale)), PILImage.LANCZOS)
        out = io.BytesIO()
        if kind in ("JPEG", "MPO"):
            image.convert("RGB").save(out, format="JPEG", quality=90)
            return out.getvalue(), ".jpg", *image.size
        has_alpha = "A" in image.getbands() or "transparency" in image.info
        image.convert("RGBA" if has_alpha else "RGB").save(out, format="PNG")
        return out.getvalue(), ".png", *image.size
