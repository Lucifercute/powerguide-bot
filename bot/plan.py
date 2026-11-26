"""The slide plan (prompt 03-1) split into parts for showing it slide by slide and editing one slide.

The plan stays one text in the DB (prompt 06 gets it whole): slides «СЛАЙД N» first, then the
sections «НЕ ХВАТАЕТ ДАННЫХ» and «ОПОРА НА СТРУКТУРУ». Only the slides and the missing-data
notes are shown to the user; the other section is kept for the model.
"""

import re
from dataclasses import dataclass

SLIDE_TYPES = ("титульный", "текст", "таблица", "диаграмма", "схема", "текст + иллюстрация")
# A photo on the whole slide with a caption: added by the user in the plan (Mini App), laid out by the code.
# Not one of SLIDE_TYPES: the plan model never writes it and the user does not pick it from the list.
PHOTO_TYPE = "фото"
MAX_PHOTO_SLIDES = 2
FIELDS = ("ЗАГОЛОВОК", "ТИП", "СОДЕРЖАНИЕ")

_SLIDE_HEADER = re.compile(r"^[ \t#*_]*СЛАЙД[ \t]+(\d+)[^\n]*$", re.MULTILINE | re.IGNORECASE)
_SECTION_HEADER = re.compile(
    r"^[ \t#*_]*(НЕ ХВАТАЕТ ДАННЫХ|ОПОРА НА СТРУКТУРУ)[ \t#*_:]*(.*)$", re.MULTILINE | re.IGNORECASE
)
_MISSING_SECTION = "НЕ ХВАТАЕТ ДАННЫХ"
_MISSING_SLIDE = re.compile(r"^Слайд\s+(\d+)\s*[,:.—–-]?\s*(.*)$", re.IGNORECASE)
_STRUCTURE_SLIDE = re.compile(r"^([ \t\-•*\[]*Слайд[ \t]+)(\d+)", re.IGNORECASE)
_SEPARATOR = re.compile(r"^[ \t]*[-—–_*=]{3,}[ \t]*$", re.MULTILINE)  # «---» the model may put between slides
_FIELD = re.compile(r"^[ \t*_]*(ЗАГОЛОВОК|ТИП|СОДЕРЖАНИЕ)[ \t*_]*:[ \t*_]*(.*)$", re.MULTILINE | re.IGNORECASE)


class SlideFormatError(ValueError):
    """The edited slide lost its structure; the message says what to fix."""


@dataclass
class _Block:
    start: int
    end: int
    text: str  # without the header line


def _slide_blocks(plan: str) -> dict[int, _Block]:
    """Slides by number. Only lines before the first section count: «ОПОРА НА СТРУКТУРУ» has
    lines like "Слайд 3: 1.1", which are not slides."""
    sections = list(_SECTION_HEADER.finditer(plan))
    slides_end = sections[0].start() if sections else len(plan)
    headers = list(_SLIDE_HEADER.finditer(plan, 0, slides_end))
    blocks: dict[int, _Block] = {}
    for i, header in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else slides_end
        text = _SEPARATOR.sub("", plan[header.end() : end]).strip()
        blocks.setdefault(int(header.group(1)), _Block(header.start(), end, text))
    return blocks


def _missing_block(plan: str) -> _Block | None:
    """The «НЕ ХВАТАЕТ ДАННЫХ» section; its text includes what the model put on the header line."""
    sections = list(_SECTION_HEADER.finditer(plan))
    for i, header in enumerate(sections):
        if header.group(1).upper() == _MISSING_SECTION:
            end = sections[i + 1].start() if i + 1 < len(sections) else len(plan)
            return _Block(header.start(), end, f"{header.group(2)}\n{plan[header.end() : end]}".strip())
    return None


def _missing_lines(text: str) -> list[str]:
    """Notes of the section without brackets and bullets; «нет» means no notes."""
    lines = []
    for line in text.splitlines():
        line = line.strip().lstrip("-•*").strip().strip("[]").strip()
        if line and line.strip('."«»').lower() != "нет":
            lines.append(line)
    return lines


def plan_slides(plan: str) -> dict[int, str]:
    """Slide texts (ЗАГОЛОВОК / ТИП / СОДЕРЖАНИЕ, without «СЛАЙД N») by number, in plan order."""
    return {number: block.text for number, block in _slide_blocks(plan).items()}


def missing_data(plan: str) -> tuple[dict[int, list[str]], list[str]]:
    """Missing-data notes: those starting with «Слайд N» by slide (without that prefix),
    and the rest — notes about the whole plan."""
    block = _missing_block(plan)
    by_slide: dict[int, list[str]] = {}
    general = []
    for line in _missing_lines(block.text) if block else []:
        match = _MISSING_SLIDE.match(line)
        if match:
            by_slide.setdefault(int(match.group(1)), []).append(match.group(2) or line)
        else:
            general.append(line)
    return by_slide, general


def replace_slide(plan: str, number: int, text: str) -> str:
    """Plan with slide N replaced by the user's text; slide N's missing-data notes are dropped:
    the user has seen them and edited the slide."""
    missing = _missing_block(plan)
    if missing:
        kept = [
            line
            for line in _missing_lines(missing.text)
            if not ((m := _MISSING_SLIDE.match(line)) and int(m.group(1)) == number)
        ]
        section = f"{_MISSING_SECTION}\n" + ("\n".join(f"[{line}]" for line in kept) or "нет") + "\n\n"
        plan = plan[: missing.start] + section + plan[missing.end :]
    slide = _slide_blocks(plan)[number]
    return plan[: slide.start] + f"СЛАЙД {number}\n{text}\n\n" + plan[slide.end :]


def _slide_type(raw: str) -> str:
    """«Текст+иллюстрация.» → «текст + иллюстрация»."""
    return " ".join(raw.lower().replace("+", " + ").split()).strip(".")


@dataclass
class SlideFields:
    title: str
    type: str  # one of SLIDE_TYPES or PHOTO_TYPE, or "" when the model wrote an unknown type
    content: str


def slide_fields(text: str) -> SlideFields:
    """Slide text split for the form: the field names stay out of the user's reach."""
    fields: dict[str, re.Match] = {}
    for match in _FIELD.finditer(text):
        fields.setdefault(match.group(1).upper(), match)
    if not all(name in fields for name in FIELDS) or not (
        fields["ЗАГОЛОВОК"].start() < fields["ТИП"].start() < fields["СОДЕРЖАНИЕ"].start()
    ):
        # A slide the parser cannot split: everything goes to the content, the user fills the rest.
        return SlideFields("", "", text.strip())
    title = text[fields["ЗАГОЛОВОК"].start(2) : fields["ТИП"].start()].strip()
    kind = _slide_type(fields["ТИП"].group(2))
    return SlideFields(" ".join(title.split()), kind if kind in SLIDE_TYPES or kind == PHOTO_TYPE else "",
                       text[fields["СОДЕРЖАНИЕ"].start(2) :].strip())


def compose_slide(title: str, kind: str, content: str, number: int, photo: bool = False) -> str:
    """Slide text from the form fields, checked like a hand-edited slide.
    photo: the slide is a photo slide; its type stays PHOTO_TYPE."""
    title = " ".join(title.split())
    content = content.strip()
    if not title:
        raise SlideFormatError("заголовок пустой.")
    if kind not in ((PHOTO_TYPE,) if photo else SLIDE_TYPES):
        raise SlideFormatError("выберите тип слайда из списка.")
    if not content:
        raise SlideFormatError("содержание пустое.")
    body = f"\n{content}" if "\n" in content else f" {content}"
    return parse_slide_edit(f"ЗАГОЛОВОК: {title}\nТИП: {kind}\nСОДЕРЖАНИЕ:{body}", number, photo)


def photo_slide(caption: str) -> str:
    """Text of a photo slide: the caption is its title and its content (the code shows it once)."""
    caption = " ".join(caption.split()) or "Фото"
    return f"ЗАГОЛОВОК: {caption}\nТИП: {PHOTO_TYPE}\nСОДЕРЖАНИЕ: {caption}"


def reorder(plan: str, order: list) -> tuple[str, dict[int, int]]:
    """The plan with its slides in a new order: order holds old slide numbers, or the text of a
    new slide (str). Slides not in order are removed. Slides are numbered from 1 again, and the
    missing-data notes «Слайд N» follow their slides (a removed slide's notes go).
    Returns the plan and {old number: new number}."""
    blocks = _slide_blocks(plan)
    if not blocks:
        raise ValueError("В плане нет слайдов")
    first, last = min(b.start for b in blocks.values()), max(b.end for b in blocks.values())
    moved, parts = {}, []
    for new, item in enumerate(order, start=1):
        if not isinstance(item, str):
            moved[item] = new
        parts.append(f"СЛАЙД {new}\n{item if isinstance(item, str) else blocks[item].text}\n\n")
    plan = plan[:first] + "".join(parts) + plan[last:]
    missing = _missing_block(plan)
    if missing:
        kept = []
        for line in _missing_lines(missing.text):
            match = _MISSING_SLIDE.match(line)
            if match:
                if int(match.group(1)) not in moved:
                    continue
                line = line[: match.start(1)] + str(moved[int(match.group(1))]) + line[match.end(1) :]
            kept.append(line)
        section = f"{_MISSING_SECTION}\n" + ("\n".join(f"[{line}]" for line in kept) or "нет") + "\n\n"
        plan = plan[: missing.start] + section + plan[missing.end :]
    # «ОПОРА НА СТРУКТУРУ» (for the model): its lines «Слайд N: …» follow their slides too.
    sections = list(_SECTION_HEADER.finditer(plan))
    for i, header in enumerate(sections):
        if header.group(1).upper() == _MISSING_SECTION:
            continue
        end = sections[i + 1].start() if i + 1 < len(sections) else len(plan)
        lines = []
        for line in plan[header.end() : end].split("\n"):
            match = _STRUCTURE_SLIDE.match(line)
            if match and int(match.group(2)) not in moved:
                continue
            lines.append(line[: match.start(2)] + str(moved[int(match.group(2))]) + line[match.end(2) :] if match else line)
        plan = plan[: header.end()] + "\n".join(lines) + plan[end:]
        break
    return plan, moved


def parse_slide_edit(text: str, number: int, photo: bool = False) -> str:
    """The user's edited slide N, checked: ЗАГОЛОВОК, ТИП and СОДЕРЖАНИЕ in this order, a known
    type and nonempty content. Schemes may use ordinary prose: visual structure is
    developed by the generation stage. The «СЛАЙД N» line may be kept or removed.
    Returns the text without that line; raises SlideFormatError."""
    text = text.strip()
    header = _SLIDE_HEADER.match(text)
    if header:
        if int(header.group(1)) != number:
            raise SlideFormatError(
                f"в тексте указан слайд {header.group(1)}, а исправляется слайд {number}. "
                f"Напишите «СЛАЙД {number}» или уберите эту строку."
            )
        text = text[header.end() :].strip()
    fields: dict[str, re.Match] = {}
    for match in _FIELD.finditer(text):
        fields.setdefault(match.group(1).upper(), match)  # «Тип: …» inside the content is not the field
    absent = [name for name in FIELDS if name not in fields]
    if absent:
        raise SlideFormatError("не найдены строки " + ", ".join(f"«{name}:»" for name in absent) + ".")
    if not fields["ЗАГОЛОВОК"].start() < fields["ТИП"].start() < fields["СОДЕРЖАНИЕ"].start():
        raise SlideFormatError("сохраните порядок строк: ЗАГОЛОВОК, ТИП, СОДЕРЖАНИЕ.")
    if not fields["ЗАГОЛОВОК"].group(2).strip():
        raise SlideFormatError("заголовок пустой.")
    kind = _slide_type(fields["ТИП"].group(2))
    if photo and kind != PHOTO_TYPE:
        raise SlideFormatError(f"у фото-слайда тип «{PHOTO_TYPE}».")
    if not photo and kind not in SLIDE_TYPES:
        raise SlideFormatError(
            f"тип «{fields['ТИП'].group(2).strip()}» не подходит. Возможные типы: " + ", ".join(SLIDE_TYPES) + "."
        )
    content = text[fields["СОДЕРЖАНИЕ"].start(2) :].strip()
    if not content:
        raise SlideFormatError("содержание пустое.")
    return text


def photo_numbers(plan: str) -> set[int]:
    """Numbers of the photo slides."""
    return {n for n, text in plan_slides(plan).items() if slide_fields(text).type == PHOTO_TYPE}


def keep_slides(plan: str, count: int) -> str:
    """The plan without slides past the first count; the sections after the slides stay."""
    extra = [block for number, block in _slide_blocks(plan).items() if number > count]
    for block in sorted(extra, key=lambda b: b.start, reverse=True):
        plan = plan[: block.start] + plan[block.end :]
    return plan
