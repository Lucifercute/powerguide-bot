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
# The smallest picture for a photo slide: the 16:9 part of it shown on the whole slide (1920×1080)
# is stretched at most 1.5 times, otherwise it looks blurred.
PHOTO_MIN_WIDTH, PHOTO_MIN_HEIGHT = 1280, 720
PHOTO_NOT_WIDE = "На весь слайд можно поставить только горизонтальное изображение"
PHOTO_TOO_SMALL = (f"Изображение мелкое для всего слайда — будет нечётким "
                   f"(нужно от {PHOTO_MIN_WIDTH}×{PHOTO_MIN_HEIGHT})")


def photo_problem(width: int, height: int) -> str | None:
    """Why a picture of this size cannot be a photo slide; None if it can."""
    if width <= height:
        return PHOTO_NOT_WIDE
    if width < PHOTO_MIN_WIDTH or height < PHOTO_MIN_HEIGHT:
        return PHOTO_TOO_SMALL
    return None
FIELDS = ("ЗАГОЛОВОК", "ТИП", "СОДЕРЖАНИЕ")

_SLIDE_HEADER = re.compile(r"^[ \t#*_]*СЛАЙД[ \t]+(\d+)[^\n]*$", re.MULTILINE | re.IGNORECASE)
_SECTION_HEADER = re.compile(
    r"^[ \t#*_]*(НЕ ХВАТАЕТ ДАННЫХ|ОПОРА НА СТРУКТУРУ)[ \t#*_:]*(.*)$", re.MULTILINE | re.IGNORECASE
)
_FIRST_SLIDE = re.compile(r"^[ \t#*_]*СЛАЙД[ \t]+1\b[^\n]*\n\s*[*_]*ЗАГОЛОВОК[ \t*_]*:", re.MULTILINE | re.IGNORECASE)
_REQUEST_NOTE = re.compile(r"^[ \t#*_]*(ОБЪЁМ|ЯЗЫК ПРЕЗЕНТАЦИИ|LANGUAGE OF THE PRESENTATION|ОГРАНИЧЕНИЕ)[^\n:]*:", re.MULTILINE)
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


def only_plan(answer: str) -> str:
    """The plan out of a model's answer that repeats its input: the brief and the data (their «НЕ ХВАТАЕТ
    ДАННЫХ» would end the slides before the first one) come before the plan, the notes about the volume and
    the language after it. The last «СЛАЙД 1» with a title starts the plan; without one the answer is returned as is."""
    starts = [m.start() for m in _FIRST_SLIDE.finditer(answer)]
    if not starts:
        return answer
    plan = answer[starts[-1]:]
    sections = list(_SECTION_HEADER.finditer(plan))
    note = _REQUEST_NOTE.search(plan, sections[-1].end()) if sections else None
    return (plan[:note.start()] if note else plan).rstrip()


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
    return " ".join(raw.lower().replace("+", " + ").split()).strip(".*_ «»\"'")


# The same types as the model may write them otherwise: in English, by a synonym, by a word stem.
_TYPE_ALIASES = {
    "text": "текст", "title": "титульный", "title slide": "титульный", "cover": "титульный",
    "титул": "титульный", "обложка": "титульный", "table": "таблица", "chart": "диаграмма",
    "graph": "диаграмма", "график": "диаграмма", "diagram": "схема", "scheme": "схема", "schema": "схема",
    "infographic": "схема", "инфографика": "схема", "photo": "фото",
}
_TYPE_STEMS = (("титул", "титульный"), ("таблиц", "таблица"), ("диаграм", "диаграмма"), ("схем", "схема"))
_PICTURE_WORDS = ("иллюстрац", "изображ", "картин", "фото", "image", "illustration", "picture")


def known_type(raw: str) -> str | None:
    """The slide type the model meant, one of SLIDE_TYPES (or PHOTO_TYPE); None if it cannot be told."""
    kind = _slide_type(raw)
    if kind in SLIDE_TYPES or kind == PHOTO_TYPE:
        return kind
    if kind in _TYPE_ALIASES:
        return _TYPE_ALIASES[kind]
    if any(word in kind for word in ("текст", "text")) and any(word in kind for word in _PICTURE_WORDS):
        return "текст + иллюстрация"
    for stem, value in _TYPE_STEMS:
        if stem in kind:
            return value
    if kind.startswith("текст") or kind.startswith("text"):
        return "текст"
    return None


_EN_FIELD = re.compile(r"^([ \t*_]*)(TITLE|TYPE|CONTENT)([ \t*_]*:)", re.MULTILINE | re.IGNORECASE)
_EN_NAMES = {"TITLE": "ЗАГОЛОВОК", "TYPE": "ТИП", "CONTENT": "СОДЕРЖАНИЕ"}
DEFAULT_TYPE = "текст"  # an unknown type: the visual plan chooses the real form of the slide anyway


def _normal_slide(text: str) -> tuple[str, list[str]]:
    """One slide of the model's plan brought to the format; returns (text, what was fixed)."""
    fixes = []
    if _EN_FIELD.search(text):
        text = _EN_FIELD.sub(lambda m: m.group(1) + _EN_NAMES[m.group(2).upper()] + m.group(3), text)
        fixes.append("названия полей по-английски")
    fields: dict[str, re.Match] = {}
    for match in _FIELD.finditer(text):
        fields.setdefault(match.group(1).upper(), match)
    if "ЗАГОЛОВОК" in fields and "СОДЕРЖАНИЕ" in fields and "ТИП" not in fields \
            and fields["ЗАГОЛОВОК"].start() < fields["СОДЕРЖАНИЕ"].start():
        at = fields["СОДЕРЖАНИЕ"].start()
        text = text[:at] + f"ТИП: {DEFAULT_TYPE}\n" + text[at:]
        fixes.append(f"нет типа → «{DEFAULT_TYPE}»")
    elif not fields:
        lines = [line.strip().strip("#*_ ") for line in text.strip().splitlines() if line.strip()]
        if lines:
            content = "\n".join(lines[1:]) or lines[0]
            text = f"ЗАГОЛОВОК: {lines[0]}\nТИП: {DEFAULT_TYPE}\nСОДЕРЖАНИЕ:\n{content}"
            fixes.append("нет полей → первая строка заголовком")
        return text, fixes
    match = next((m for m in _FIELD.finditer(text) if m.group(1).upper() == "ТИП"), None)
    if match:
        raw = match.group(2).strip()
        kind = known_type(raw) or DEFAULT_TYPE
        if raw != kind:
            text = text[: match.start(2)] + kind + text[match.end(2) :]
            fixes.append(f"тип «{raw}» → «{kind}»")
    return text, fixes


_LABELS = ("СЛАЙД", *FIELDS)
_LABEL_LIKE = re.compile(r"^([ \t#*_]*)(\S{4,14}?)(?=[ \t*_]*(?::|[ \t]+\d))", re.MULTILINE)


def _repair_labels(plan: str) -> tuple[str, list[str]]:
    """A label with a letter of another script that looks the same («СОдЕРЖАНИЕ» with the Thai «ด»,
    a Latin «C»): written over with the label, so the slide is read. Only at a line's start, only
    one or two letters off a known label of the same length."""
    fixes = []

    def fix(match):
        word = match.group(2)
        # Only a word of mixed scripts: a Russian word near a label («Заголовки») stays as it is.
        if word.upper() in _LABELS or not re.search(r"[А-ЯЁа-яё]", word) or not re.search(r"[^\W\dА-ЯЁа-яё_]", word):
            return match.group(0)
        for label in _LABELS:
            if len(word) == len(label) and sum(a != b for a, b in zip(word.upper(), label)) <= 2:
                fixes.append(f"метка «{word}» → «{label}»")
                return match.group(1) + label
        return match.group(0)
    return _LABEL_LIKE.sub(fix, plan), fixes


def normalize_plan(plan: str) -> tuple[str, list[str]]:
    """The model's plan brought to the format by the code, without the model: slides numbered
    1…N in order, field names in Russian, a known slide type («text» → «текст», unknown → «текст»),
    fields of a slide without them. Returns the plan and the list of fixes (for the log: how often
    the model breaks the format). Empty fields are not filled: that is the plan check's job."""
    plan, fixes = _repair_labels(plan)
    sections = list(_SECTION_HEADER.finditer(plan))
    slides_end = sections[0].start() if sections else len(plan)
    headers = list(_SLIDE_HEADER.finditer(plan, 0, slides_end))
    if [int(h.group(1)) for h in headers] != list(range(1, len(headers) + 1)):
        fixes.append("нумерация слайдов: " + ", ".join(h.group(1) for h in headers))
        for new, header in reversed(list(enumerate(headers, start=1))):
            plan = plan[: header.start()] + f"СЛАЙД {new}" + plan[header.end() :]
    for number, block in sorted(_slide_blocks(plan).items(), key=lambda item: item[1].start, reverse=True):
        text, slide_fixes = _normal_slide(block.text)
        if slide_fixes:
            plan = plan[: block.start] + f"СЛАЙД {number}\n{text}\n\n" + plan[block.end :]
            fixes += [f"слайд {number}: {fix}" for fix in slide_fixes]
        fields = slide_fields(text)
        if not fields.title or not fields.content:
            fixes.append(f"слайд {number}: пустой заголовок или содержание (не исправлено)")
    return plan, fixes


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
    kind = known_type(fields["ТИП"].group(2)) or ""
    return SlideFields(" ".join(title.split()), kind,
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
    Returns the text without that line; raises SlideFormatError. The English interface shows the slide
    with TITLE / TYPE / CONTENT and English types (bot.i18n): they are taken as the Russian ones."""
    text = _EN_FIELD.sub(lambda m: m.group(1) + _EN_NAMES[m.group(2).upper()] + m.group(3), text.strip())
    text = re.sub(r"^[ \t#*_]*SLIDE[ \t]+(\d+)", r"СЛАЙД \1", text, count=1, flags=re.IGNORECASE)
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
    kind = known_type(fields["ТИП"].group(2)) if re.search("[a-z]", fields["ТИП"].group(2), re.I) \
        else _slide_type(fields["ТИП"].group(2))
    kind = kind or _slide_type(fields["ТИП"].group(2))
    if photo and kind != PHOTO_TYPE:
        raise SlideFormatError(f"у фото-слайда тип «{PHOTO_TYPE}».")
    if not photo and kind not in SLIDE_TYPES:
        raise SlideFormatError(
            f"тип «{fields['ТИП'].group(2).strip()}» не подходит. Возможные типы: " + ", ".join(SLIDE_TYPES) + "."
        )
    content = text[fields["СОДЕРЖАНИЕ"].start(2) :].strip()
    if not content:
        raise SlideFormatError("содержание пустое.")
    if kind != _slide_type(fields["ТИП"].group(2)):  # an English type: saved in Russian, as the plan has it
        text = text[:fields["ТИП"].start(2)] + kind + text[fields["ТИП"].end(2):]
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


# A picture from the sources goes, unasked, only where the slide will not be dense infographics
# (decision 28.11.2026; on the plans of sessions 9–14 every slide with 5 points and a picture came
# out cramped or with remarks). The user may still put a picture on any slide by hand.
PICTURE_MAX_POINTS, PICTURE_MAX_WORDS = 4, 45
PICTURE_MAX_WORDS_READING = 70  # a presentation also read on a computer: main points and «Детали:»
_ALWAYS_PICTURE = ("титульный", "текст + иллюстрация")


def picture_slides(plan: str, max_words: int = PICTURE_MAX_WORDS) -> list[int]:
    """Plan slides a picture from the sources may be put on by the model: the title, «текст +
    иллюстрация» and a short «текст» (at most PICTURE_MAX_POINTS lines and PICTURE_MAX_WORDS words).
    Not a table, chart, scheme or photo slide: they are infographics or a picture already."""
    allowed = []
    for number, text in plan_slides(plan).items():
        fields = slide_fields(text)
        if fields.type in _ALWAYS_PICTURE:
            allowed.append(number)
        elif fields.type in ("текст", ""):
            points = [line for line in fields.content.splitlines()  # «Детали:» lines are no points
                      if line.strip() and not line.strip().lower().startswith("детали:")]
            if len(points) <= PICTURE_MAX_POINTS and len(re.findall(r"\w+", fields.content)) <= max_words:
                allowed.append(number)
    return allowed


def title_slide(plan: str) -> int | None:
    """The plan's title slide: the first of type «титульный», else the first slide."""
    slides = plan_slides(plan)
    return next((n for n, text in slides.items() if slide_fields(text).type == "титульный"), min(slides, default=None))
