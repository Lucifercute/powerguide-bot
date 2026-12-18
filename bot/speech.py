"""The speech of the presentation (17.12.2026, decision of the user): a separate prompt (09_speech) writes
what the speaker says on each slide, from the texts of the finished slides, the brief and the data. The
speech goes into the PPTX as the speaker's notes and out as a Word document «Текст доклада».

The sources are gathered here and only here (no slide of sources): the model may cite only the numbered
sources the pipeline collected — [N] with a number not on the list is dropped by the code, the rest are
renumbered in the order they first appear, and the list at the end of the document is built by the code.

Made once per presentation (speech.json next to the PPTX); a failure leaves the presentation without it."""
import json
import logging
import re
from pathlib import Path

from google.genai import types
from pydantic import BaseModel, ValidationError

from bot import i18n
from bot.llm import LLMError

log = logging.getLogger(__name__)

SPEECH_PROMPT = '09_speech'
SPEECH_DOCX = 'editable_speech'  # artifact: the Word document with the speech
SPEECH_PPTX = 'presentation-notes.pptx'  # the PPTX with the notes; presentation.pptx stays as the layout made it
WORDS_PER_SLIDE = 130  # about a minute of speech
_SOURCE = re.compile(r'^\[(\d+)\]\s*(.*)\nURL:\s*(\S+)', re.MULTILINE)
_REF = re.compile(r'\s*\[(\d+(?:\s*[,;–-]\s*\d+)*)\]')


class SlideSpeech(BaseModel):
    number: int
    speech: str


class Speech(BaseModel):
    slides: list[SlideSpeech]


def parse_sources(text: str | None) -> list[tuple[str, str]]:
    """(title, URL) of the search results as the pipeline numbered them (pipeline.format_sources)."""
    return [(title.strip(), url) for _, title, url in _SOURCE.findall(text or '')]


def slide_texts(pptx: Path) -> dict[int, str]:
    """What the viewer reads on each slide of the finished PPTX."""
    from pptx import Presentation
    from bot.sources import _shape_lines
    return {n: '\n'.join(line for shape in slide.shapes for line in _shape_lines(shape))
            for n, slide in enumerate(Presentation(str(pptx)).slides, start=1)}


def renumber(speeches: dict[int, str], count: int) -> tuple[dict[int, str], list[int]]:
    """References [N] kept only for 1..count, renumbered by first appearance. Returns the speeches and the
    old numbers in the new order (the list of sources)."""
    order: list[int] = []

    def replace(match):
        numbers = []
        for part in re.split(r'\s*[,;]\s*', match.group(1)):
            bounds = [int(x) for x in re.split(r'\s*[–-]\s*', part) if x]
            span = range(bounds[0], bounds[-1] + 1) if len(bounds) == 2 and bounds[0] <= bounds[1] <= bounds[0] + 5 else bounds
            numbers += [n for n in span if 1 <= n <= count]
        new = []
        for n in dict.fromkeys(numbers):
            if n not in order:
                order.append(n)
            new.append(order.index(n) + 1)
        return ' [' + ', '.join(map(str, sorted(new))) + ']' if new else ''

    result = {k: re.sub(r'\s+([.,;:!?])', r'\1', _REF.sub(replace, v)).strip() for k, v in sorted(speeches.items())}
    return result, order


LABELS = {
    i18n.RU: {'speech': 'Текст доклада', 'slide': 'Слайд', 'sources': 'Источники', 'photo': 'Фото'},
    'en': {'speech': 'Speech', 'slide': 'Slide', 'sources': 'Sources', 'photo': 'Photo'},
}


def labels() -> dict[str, str]:
    return LABELS[i18n.RU] if i18n.deck() == i18n.RU else LABELS['en']


def source_line(title: str, url: str) -> str:
    return f'{title} — {url}' if title and url else title or url


def build_docx(path: Path, title: str, speeches: dict[int, str], titles: dict[int, str],
               sources: list[tuple[str, str]]) -> None:
    from docx import Document
    words = labels()
    document = Document()
    document.add_heading(title or words['speech'], level=0)
    document.add_paragraph(words['speech'])
    for n, text in speeches.items():
        heading = f"{words['slide']} {n}" + (f". {titles[n]}" if titles.get(n) else '')
        document.add_heading(heading, level=2)
        for paragraph in [p for p in text.split('\n') if p.strip()]:
            document.add_paragraph(paragraph.strip())
    if sources:
        document.add_heading(words['sources'], level=1)
        for i, (name, url) in enumerate(sources, start=1):
            document.add_paragraph(f'[{i}] {source_line(name, url)}')
    document.save(str(path))


def add_notes(source: Path, target: Path, speeches: dict[int, str], sources: list[tuple[str, str]],
              photos: dict[int, str] | None = None) -> None:
    """The PPTX with the speech in the speaker's notes, each slide's sources under its speech."""
    from pptx import Presentation
    presentation = Presentation(str(source))
    words = labels()
    for n, slide in enumerate(presentation.slides, start=1):
        text = speeches.get(n)
        if not text:
            continue
        cited = sorted({int(x) for group in _REF.findall(text) for x in re.findall(r'\d+', group)})
        cited = [i for i in cited if 0 < i <= len(sources)]
        if cited:
            text += f"\n\n{words['sources']}:" + ''.join(f"\n[{i}] {source_line(*sources[i - 1])}" for i in cited)
        if (photos or {}).get(n):  # a photo from the internet: where it is from
            text += f"\n\n{words['photo']}: {photos[n]}"
        slide.notes_slide.notes_text_frame.text = text
    presentation.save(str(target))


async def write_speech(pipeline, brief: str, data: str, slides: dict[int, str], sources: list[str]) -> dict[int, str]:
    """Prompt 09_speech: the speaker's text of every slide. Raises LLMError or OSError (no prompt)."""
    from bot.pipeline import language_note, load_prompt
    template = load_prompt(pipeline.prompts_dir, SPEECH_PROMPT)
    listing = '\n'.join(f'[{i}] {s}' for i, s in enumerate(sources, start=1)) or '—'
    if i18n.deck() == i18n.RU:
        heads = ('СЛАЙД', f'ОБЪЁМ: около {WORDS_PER_SLIDE} слов на слайд; титульный — 2–4 предложения.',
                 'ТЕХНИЧЕСКОЕ ЗАДАНИЕ НА ПРЕЗЕНТАЦИЮ', 'СТРУКТУРА ДАННЫХ', 'ИСТОЧНИКИ', 'ТЕКСТЫ ГОТОВЫХ СЛАЙДОВ')
    else:
        heads = ('SLIDE', f'LENGTH: about {WORDS_PER_SLIDE} words per slide; the title slide — 2–4 sentences.',
                 'PRESENTATION BRIEF', 'DATA STRUCTURE', 'SOURCES', 'TEXTS OF THE FINISHED SLIDES')
    shown = '\n\n'.join(f'{heads[0]} {n}\n{text}' for n, text in slides.items())
    prompt = (f"{template}\n\n{heads[1]}\n\n{heads[2]}\n\n{brief}\n\n{heads[3]}\n\n{data}\n\n"
              f"{heads[4]}\n\n{listing}\n\n{heads[5]}\n\n{shown}{language_note()}")
    text, model = await pipeline.llm.generate(prompt, config=types.GenerateContentConfig(
        response_mime_type='application/json', response_schema=Speech))
    try:
        speech = Speech.model_validate_json(text)
    except ValidationError as e:
        raise LLMError(f'malformed speech: {text[:200]}', quota_exceeded=False) from e
    result = {s.number: s.speech.strip() for s in speech.slides if s.number in slides and s.speech.strip()}
    log.info('Speech by %s: %d of %d slides', model, len(result), len(slides))
    return result


async def prepare_speech(db, pipeline, sid) -> None:
    """The speech of a finished editable presentation, once: speech.json, the PPTX with notes (it becomes
    the artifact editable_pptx) and the Word document. Any failure: the presentation stays as it is."""
    from bot.pipeline import DATA, PLAN, SOURCES, TZ
    from bot.plan import plan_slides, slide_fields
    if pipeline is None or not hasattr(pipeline, 'llm'):
        return
    a = await db.get_artifacts(sid)
    if not a.get('editable_pptx'):
        return
    folder = Path(a['editable_pptx']).parent
    layout_pptx, notes_pptx, saved = folder / 'presentation.pptx', folder / SPEECH_PPTX, folder / 'speech.json'
    docx = folder / ('Текст доклада.docx' if i18n.deck() == i18n.RU else 'Speech.docx')
    try:
        if not layout_pptx.is_file():
            return
        web = parse_sources(a.get(SOURCES))
        files = [f.name for f in await db.get_source_files(sid)]
        sources = web + [(name, '') for name in files]
        if saved.is_file():
            speeches = {int(k): v for k, v in json.loads(saved.read_text(encoding='utf-8')).items()}
        else:
            listing = [f'{t} — {u}' for t, u in web] + [f"{'материалы заказчика' if i18n.deck() == i18n.RU else 'customer materials'}: {n}" for n in files]
            async with _stage():
                raw = await write_speech(pipeline, a.get(TZ.kind) or '', a.get(DATA.kind) or '',
                                         slide_texts(layout_pptx), listing)
            if not raw:
                return
            speeches = raw
            saved.write_text(json.dumps(speeches, ensure_ascii=False), encoding='utf-8')
        speeches, order = renumber(speeches, len(sources))
        cited = [sources[i - 1] for i in order]
        titles = {n: slide_fields(text).title for n, text in plan_slides(a.get(PLAN.kind) or '').items()}
        found_photos = json.loads(a.get('web_photos') or '{}')
        photos = {int(k): v.get('page') or v.get('url') for k, v in found_photos.items() if isinstance(v, dict)}
        add_notes(layout_pptx, notes_pptx, speeches, cited, photos)
        build_docx(docx, titles.get(1, ''), speeches, titles, cited)
    except Exception as e:  # noqa: BLE001 — the speech must never stop the presentation from going out
        log.warning('No speech for session %s: %r', sid, e)
        return
    await db.save_artifact(sid, 'editable_pptx', str(notes_pptx), 'auto')
    await db.save_artifact(sid, SPEECH_DOCX, str(docx), 'auto')


def _stage():
    from bot import costs
    return costs.stage('speech')
