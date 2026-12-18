"""Presentation operations shared by Telegram and HTTP; no transport objects."""
import hashlib
import json
from pathlib import Path

import asyncio
import logging
import shutil

from bot.llm import LLMError
from bot.source_images import MAX_PICTURES, Extracted, SourcePicture, extract_all, file_folder
from bot.user_images import UserImage
import dataclasses

from bot.plan import MAX_PHOTO_SLIDES, PHOTO_TYPE, photo_numbers, photo_problem, photo_slide, plan_slides, reorder, slide_fields
from bot.pipeline import (
    PLAN, SOURCE_PICTURES, SOURCE_PICTURES_CHOSEN, PICTURE_PLACEMENTS, SOURCE_PICTURES_FOR, SOURCE_PICTURES_HIDDEN,
    SOURCE_PICTURES_OFF, OWN_PICTURES, user_image_kind,
    ASKED_QUESTIONS, DESCRIPTION, SOURCES_NOTE, SOURCES, STEPS, DATA, TZ,
    RESEARCH_ANSWER_KEY, search_declined, BACKGROUND_FIELDS, STYLE_REF, BACKGROUND,
    BACKGROUND_ALT, BACKGROUND_ALT_FIELDS, BACKGROUND_ATTEMPT, BACKGROUND_COMMENT,
    ATTEMPT_EDIT, BackgroundFields, MAX_SLIDES, VOLUME_KEY, slide_ceiling, volume_choice, restrict_placements,
    PICTURE_MAX_WORDS, PICTURE_MAX_WORDS_READING, for_reading, USAGE_KEY, usage_choice,
    STYLE_PASSPORT, STYLE_PASSPORT_ALT, STYLE_SAMPLE, STYLE_SAMPLE_ALT,
    STYLE, BACKGROUND_CHOICE, STANDARD_ONLY,
)
from bot import background_spec, costs
from bot.llm import Image
from bot.runtime import load_image, save_image, session_ratio
from bot.editable.reference import prepare, refit_background, pdf_page_png

TITLE_FIELD = 'title_field'  # artifact: JSON [x, y, w, h] in % of the title holder on the main background, '' = none


async def analyze_survey(db, bank, pipeline, sid):
    artifacts = await db.get_artifacts(sid)
    if ASKED_QUESTIONS in artifacts:
        return await db.get_answers(sid), None
    found, model = await pipeline.analyze_survey(bank.load(), artifacts.get(DESCRIPTION, ''),
                                                 artifacts.get(SOURCES_NOTE), await db.get_source_files(sid))
    return volume_found(found), model


def volume_found(found: dict[str, str]) -> dict[str, str]:
    """The volume the analysis found becomes a button's text; one that is no button (minutes,
    more than MAX_SLIDES, words) is dropped, so the user is asked and chooses by a button."""
    if VOLUME_KEY in found:
        choice = volume_choice(found[VOLUME_KEY])
        found = {k: v for k, v in found.items() if k != VOLUME_KEY} | ({VOLUME_KEY: choice} if choice else {})
    if USAGE_KEY in found:  # the usage too: a button's text, or the user is asked
        choice = usage_choice(found[USAGE_KEY])
        found = {k: v for k, v in found.items() if k != USAGE_KEY} | ({USAGE_KEY: choice} if choice else {})
    return found


PLAN_STAGES = {TZ.kind: 'materials', DATA.kind: 'search', PLAN.kind: 'plan'}  # for the cost report


async def prepare_plan(db, bank, pipeline, sid, progress, files_dir=None):
    answers = await db.get_answers(sid)
    for step in STEPS:
        if await db.get_artifact(sid, step.kind) is not None:
            continue
        await progress(f'Готовлю: {step.title.lower()}…')
        async with costs.stage(PLAN_STAGES[step.kind]):
            if step is DATA and await db.get_artifact(sid, SOURCES) is None:
                sources = '' if search_declined(answers.get(RESEARCH_ANSWER_KEY)) else await pipeline.find_sources(await db.get_artifact(sid, TZ.kind))
                await db.save_artifact(sid, SOURCES, sources)
            artifacts = await db.get_artifacts(sid)
            result, model = await pipeline.run_step(step, bank.load(), answers, artifacts, await db.get_source_files(sid))
            await db.save_artifact(sid, step.kind, result, model)
    async with costs.stage('plan'):
        await place_source_pictures(db, pipeline, sid, progress)
    if files_dir is not None:  # photos from the internet on the slides still without a picture (bot.web_photos)
        from bot.web_photos import place_web_photos
        async with costs.stage('pictures'):
            await place_web_photos(db, pipeline, sid, progress, Path(files_dir) / str(sid) / 'web')


def load_pictures(text: str | None) -> list[SourcePicture]:
    return [SourcePicture(**item) for item in json.loads(text or '[]')]


def picture_set(artifacts) -> tuple[list[SourcePicture], list[SourcePicture]]:
    """(the user's own, found in the sources) pictures of step 1 that go to the model for the
    plan: at most MAX_PICTURES together, the user's own first. The found ones: chosen by meaning
    (choose_source_pictures), until then the largest of the candidates."""
    own = load_pictures(artifacts.get(OWN_PICTURES))[:MAX_PICTURES]
    candidates = load_pictures(artifacts.get(SOURCE_PICTURES))
    chosen = json.loads(artifacts.get(SOURCE_PICTURES_CHOSEN) or 'null')
    if chosen is not None:
        by_key = {p.key: p for p in candidates}
        candidates = [by_key[k] for k in chosen['keys'] if k in by_key]
    return own, candidates[:MAX_PICTURES - len(own)]


def all_pictures(artifacts) -> list[SourcePicture]:
    """Every picture that may be put on a slide by hand: the user's own and all the candidates."""
    return load_pictures(artifacts.get(OWN_PICTURES)) + load_pictures(artifacts.get(SOURCE_PICTURES))


def _choice_for(artifacts) -> str:
    """What a choice by meaning depends on: the files, the description and the user's own pictures."""
    own = ','.join(p.key for p in load_pictures(artifacts.get(OWN_PICTURES)))
    text = '\n'.join((artifacts.get(SOURCE_PICTURES_FOR) or '', artifacts.get(DESCRIPTION) or '',
                      artifacts.get(SOURCES_NOTE) or '', own))
    return hashlib.sha1(text.encode()).hexdigest()


async def choose_source_pictures(db, pipeline, sid) -> None:
    """The found pictures that fit the topic, chosen by the model from the candidates: as many as
    the user's own leave room for. Done again only if the files, the description or the user's
    own pictures changed. No description, or the model failed: the largest are kept."""
    artifacts = await db.get_artifacts(sid)
    candidates = load_pictures(artifacts.get(SOURCE_PICTURES))
    room = MAX_PICTURES - len(load_pictures(artifacts.get(OWN_PICTURES))[:MAX_PICTURES])
    done = json.loads(artifacts.get(SOURCE_PICTURES_CHOSEN) or 'null')
    if not candidates or (done and done['for'] == _choice_for(artifacts)):
        return
    keys = [p.key for p in candidates][:room]
    description = (artifacts.get(DESCRIPTION) or '').strip()
    choose = getattr(pipeline, 'choose_pictures', None)  # absent in some test stand-ins
    if len(candidates) > room > 0 and description and choose:
        try:
            ids = await choose(description, (artifacts.get(SOURCES_NOTE) or '').strip(), candidates, room)
            by_id = {p.id: p.key for p in candidates}
            keys = [by_id[i] for i in ids] or keys
        except (LLMError, OSError) as e:
            logging.getLogger(__name__).warning('Pictures not chosen by meaning in session %s: %s', sid, e)
    await db.save_artifact(sid, SOURCE_PICTURES_CHOSEN, json.dumps({'for': _choice_for(artifacts), 'keys': keys}), 'auto')


def pool(artifacts) -> list[SourcePicture]:
    """The pictures of step 1 that may go on slides: the user's own, then the ones found in the sources."""
    own, found = picture_set(artifacts)
    return own + found


async def use_picture(db, sid, number: int, key: str, fit: str | None = None) -> int | None:
    """Picture `key` of step 1 on slide N; if it was on another slide, it moves here. fit=None: as the
    model chose it when placing, else "cover". Returns the slide it left, if any."""
    a = await db.get_artifacts(sid)
    if number not in plan_slides(a[PLAN.kind]):
        raise ValueError('Слайд не найден')
    picture = next((pic for pic in all_pictures(a) if pic.key == key), None)
    if picture is None:
        raise ValueError('Изображение не найдено')
    photos = photo_numbers(a[PLAN.kind])
    if number in photos and (problem := photo_problem(picture.width, picture.height)):
        raise ValueError(problem)
    if fit is None:
        placed = {p['picture']: p['fit'] for p in json.loads(a.get(PICTURE_PLACEMENTS) or '[]')}
        fit = placed.get(picture.id, 'cover')
    left = None
    for n in plan_slides(a[PLAN.kind]):  # one picture is on one slide: it moves here
        if n != number and user_image_kind(n) in a and UserImage.from_json(a[user_image_kind(n)]).path == picture.path:
            if n in photos:
                raise ValueError(f'Это изображение — на фото-слайде {n}. Сначала уберите фото-слайд.')
            await db.delete_artifact(sid, user_image_kind(n))
            left = n
    image = UserImage(picture.path, picture.width, picture.height, None, picture.source, fit)
    await db.save_artifact(sid, user_image_kind(number), image.to_json(), 'user')
    return left


def turned_off(artifacts) -> set[str]:
    return set(json.loads(artifacts.get(SOURCE_PICTURES_OFF) or '[]'))


def _signature(sources) -> str:
    return '|'.join(f'{s.position}:{s.path}' for s in sources)


def pictures_folder(session_dir: Path) -> Path:
    return session_dir / 'source-pictures'


_refreshing: dict[int, asyncio.Lock] = {}


async def refresh_source_pictures(db, sid, session_dir: Path) -> None:
    """Put the pictures of the source files together again if the files changed since the last
    time (one added or removed): the user sees them on step 1 and turns off what should not be used.
    Each file is scanned once into its own folder; a removed file's folder is removed."""
    async with _refreshing.setdefault(sid, asyncio.Lock()):  # two uploads at once: one after another
        sources = await db.get_source_files(sid)
        artifacts = await db.get_artifacts(sid)
        if SOURCE_PICTURES in artifacts and artifacts.get(SOURCE_PICTURES_FOR) == _signature(sources):
            return
        root = pictures_folder(session_dir)
        found = await asyncio.to_thread(extract_all, sources, root) if sources else Extracted([], 0, 0, 0)
        if _signature(await db.get_source_files(sid)) != _signature(sources):
            return  # the files changed meanwhile: the run for them saves its own list
        await db.save_artifact(sid, SOURCE_PICTURES, json.dumps([p.to_dict() for p in found.pictures], ensure_ascii=False), 'code')
        await db.save_artifact(sid, SOURCE_PICTURES_HIDDEN, json.dumps(
            {'dropped': found.dropped, 'over': found.over, 'unread': found.unread}), 'code')
        await db.save_artifact(sid, SOURCE_PICTURES_FOR, _signature(sources), 'code')
        keep = {file_folder(root, s.path) for s in sources if Path(s.path).is_file()}
        for old in root.iterdir() if root.is_dir() else ():
            if old.is_dir() and old not in keep:
                shutil.rmtree(old, ignore_errors=True)


def hidden_pictures(artifacts) -> dict:
    """How many pictures of the sources are not shown, and why (a number alone before 26.11.2026)."""
    value = json.loads(artifacts.get(SOURCE_PICTURES_HIDDEN) or '0')
    value = value if isinstance(value, dict) else {'dropped': value, 'over': 0, 'unread': 0}
    cut = len(load_pictures(artifacts.get(SOURCE_PICTURES))) - len(picture_set(artifacts)[1])
    return value | {'over': value['over'] + cut}  # not chosen, or their places taken by the user's own


async def place_source_pictures(db, pipeline, sid, progress):
    """Pictures from the source files and the user's own pictures from step 1 put on plan slides,
    as if the user had attached them; the user sees them in the plan and may replace or remove
    them. Pictures the user turned off on step 1 are not offered. Done once per plan;
    a failure only means no pictures from the sources."""
    artifacts = await db.get_artifacts(sid)
    if PICTURE_PLACEMENTS in artifacts or PLAN.kind not in artifacts:
        return
    sources = await db.get_source_files(sid)
    if sources:  # the chat takes them out only now; the Mini App did it on step 1
        await refresh_source_pictures(db, sid, Path(sources[0].path).parent.parent)
    await choose_source_pictures(db, pipeline, sid)
    artifacts = await db.get_artifacts(sid)
    off = turned_off(artifacts)
    pictures = [p for p in pool(artifacts)
                if not (p.key and p.key in off)][:MAX_PICTURES]
    placements = []
    max_words = PICTURE_MAX_WORDS_READING if for_reading(await db.get_answers(sid)) else PICTURE_MAX_WORDS
    if pictures:
        await progress('Подбираю изображения из материалов…')
        try:
            placements = await pipeline.place_pictures(artifacts[PLAN.kind], pictures, max_words=max_words)
        except LLMError as e:
            logging.getLogger(__name__).warning('Source pictures not placed in session %s: %s', sid, e)
        placements = restrict_placements(placements, artifacts[PLAN.kind], max_words)
    by_id = {p.id: p for p in pictures}
    for p in placements:
        if user_image_kind(p.slide) in artifacts:  # the user's own picture stays
            continue
        picture = by_id[p.picture]
        image = UserImage(picture.path, picture.width, picture.height, None, picture.source, p.fit, p.reason.strip() or None)
        await db.save_artifact(sid, user_image_kind(p.slide), image.to_json(), 'auto')
    await db.save_artifact(sid, PICTURE_PLACEMENTS,
                           json.dumps([p.model_dump() for p in placements], ensure_ascii=False), 'auto')


def libreoffice():
    from bot.config import _find_libreoffice
    import os
    return os.getenv('LIBREOFFICE_PATH') or _find_libreoffice()


async def draw_background(db, pipeline, files_dir, sid, *, change=False, progress=None):
    """The background (or the second one), then its style passport and sample slide. Returns what
    the user sees: the sample slide (the background with a heading, cards and a chart in the
    passport's colours and fonts) and its path; the bare background if there is no passport."""
    a = await db.get_artifacts(sid)
    target = BACKGROUND_ALT if change else BACKGROUND
    ask = getattr(pipeline, 'brandbook_terms', None)  # prompt 04k: is a long PDF a brand book
    reference = await prepare(a[STYLE_REF], libreoffice(), ask) if a.get(STYLE_REF) else None
    if not (a.get(target) and Path(a[target]).is_file()):
        await _draw(db, pipeline, files_dir, sid, a, change, reference)
        a = await db.get_artifacts(sid)
    background = load_image(a[target])
    sample = await style_passport(db, pipeline, files_dir, sid, a, change, reference, background, progress)
    return sample or (background, Path(a[target]))


async def style_passport(db, pipeline, files_dir, sid, a, change, reference, background, progress=None):
    """Prompt 05h for this background → the passport and the sample slide (artifacts). None
    without the editable service (the raster-only setup)."""
    service = getattr(pipeline, 'editable_service', None)
    if service is None or not hasattr(service, 'passport'):
        return None
    key, sample_key = (STYLE_PASSPORT_ALT, STYLE_SAMPLE_ALT) if change else (STYLE_PASSPORT, STYLE_SAMPLE)
    if a.get(key) and a.get(sample_key) and Path(a[sample_key]).is_file():
        return load_image(a[sample_key]), Path(a[sample_key])
    comment = a.get(BACKGROUND_COMMENT, '') if change else ''
    if progress:
        await progress('Подбираю цвета, шрифты и элементы слайдов под этот фон…')
    box = json.loads(a[TITLE_FIELD]) if a.get(TITLE_FIELD) and not change else None  # measured on this background
    title_field = (tuple(box), background_spec.title_color(background.data, box)) if box else None
    result = await service.passport(reference.parts if reference else [], background,
                                    reference.fonts if reference else [], comment, title_field)
    result.slide_number = reference.slide_number if reference else None
    await db.save_artifact(sid, key, result.to_json(), 'passport')
    sample = Image(await service.sample(result, background), 'image/png')
    path = save_image(files_dir, sid, 'Образец_2' if change else 'Образец', sample)
    await db.save_artifact(sid, sample_key, str(path), 'code')
    return sample, path


async def _draw(db, pipeline, files_dir, sid, a, change, ref):
    target = BACKGROUND_ALT if change else BACKGROUND
    if not change and TITLE_FIELD in a:  # measured on the previous background
        await db.delete_artifact(sid, TITLE_FIELD)
    ratio = await session_ratio(db, sid)
    if ref is not None and ref.kind == 'pptx':
        # The user's own layout is the background: logos and footers stay as they are.
        a_, b_ = map(float, ratio.split(':'))
        width = 1600 if a_ >= b_ else 900
        image = Image(refit_background(ref.layout, width, round(width * b_ / a_)), 'image/png')
        path = save_image(files_dir, sid, 'Фон_2' if change else 'Фон', image)
        await db.save_artifact(sid, target, str(path), 'layout')
        return
    reference = ref.parts[0] if ref else None
    if reference is not None and not change and hasattr(pipeline, 'background_from_page'):
        # A real inner page of the reference edited into an empty background: closest to the reference.
        choice = await pipeline.background_layout(reference, ref.brandbook)  # the cleanest inner page
        page_png = lambda n: asyncio.to_thread(pdf_page_png, Path(a[STYLE_REF]), libreoffice(), n)
        if isinstance(choice, background_spec.BrandbookChoice) and choice.slide and choice.clean_page not in ref.slide_pages:
            # The page's text (and its neighbours') never speaks of slides: not a slide sample, the brand's style instead.
            logging.getLogger(__name__).info('page %s is not a slide sample: the palette and an example', choice.clean_page)
            choice.slide = False
        if isinstance(choice, background_spec.BrandbookChoice):
            if not choice.slide and not choice.example_page:  # no branded item named: the page with the most graphics
                taken = {choice.palette_page, choice.logo_page, choice.clean_page}
                choice.example_page = next((n for n in ref.graphic_pages if n not in taken), 0)
            if choice.logo_size <= 0:
                choice.logo_size = 6.0
        if ref.kind == 'pdf':
            page = Image(await page_png(choice.clean_page if choice else 0), 'image/png')
        else:
            page = reference
        drawn, logo = None, None
        if isinstance(choice, background_spec.BrandbookChoice) and choice.style_pages() \
                and hasattr(pipeline, 'background_from_sample'):
            # A brand book: the model draws the slide's backing by its pages, the code puts the real logo.
            pages = [Image(await page_png(n), 'image/png') for n in choice.style_pages()]
            corner = choice.logo_corner if choice.logo_corner in background_spec.CORNERS else 'top-right'
            try:
                drawn = await pipeline.background_from_sample(pages, ratio, choice.slide, background_spec.CORNERS[corner])
                page = pages[0]
            except LLMError as e:  # e.g. the image model declines to reproduce a known brand: the page edited
                logging.getLogger(__name__).warning('brand book backing failed, the page is edited instead: %s', e)
            if drawn and choice.logo_page:
                logo = background_spec.logo_cutout(await page_png(choice.logo_page),
                                                   (choice.logo_x, choice.logo_y, choice.logo_w, choice.logo_h))
        image, model = drawn or await pipeline.background_from_page(page, ratio)
        cleaned = await pipeline.background_cleanup(image, ratio)  # what is left of the page's content, removed once
        if cleaned is not None:
            image, model = cleaned
        if logo:
            image = Image(background_spec.place_logo(image.data, logo, corner, choice.logo_size), 'image/png')
        # The title holder: a model points roughly, the code finds its exact borders by the pixels.
        rough = await pipeline.background_title(page, image)
        box = background_spec.holder_box(image.data, rough) if rough else None
        await db.save_artifact(sid, TITLE_FIELD, json.dumps(box) if box else '', 'code')
        path = save_image(files_dir, sid, 'Фон', image)
        await db.save_artifact(sid, target, str(path), model)
        return
    if BACKGROUND_FIELDS in a:
        fields = BackgroundFields.model_validate_json(a[BACKGROUND_FIELDS])
    else:
        fields = await pipeline.background_fields(a[TZ.kind], has_reference=reference is not None)
        await db.save_artifact(sid, BACKGROUND_FIELDS, fields.model_dump_json())
    if reference is not None:
        fields = fields.model_copy(update={'mood': 'как на приложенном референсе'})
    if change:
        first = load_image(a[BACKGROUND])
        if a[BACKGROUND_ATTEMPT] == ATTEMPT_EDIT:
            image, model = await pipeline.edit_background(first, a[BACKGROUND_COMMENT], ratio)
        else:
            if reference is None:
                if BACKGROUND_ALT_FIELDS in a:
                    fields = BackgroundFields.model_validate_json(a[BACKGROUND_ALT_FIELDS])
                else:
                    fields = await pipeline.background_fields(a[TZ.kind], False, previous=fields)
                    await db.save_artifact(sid, BACKGROUND_ALT_FIELDS, fields.model_dump_json())
            image, model = await pipeline.background(fields, ratio, reference, previous=first)
    else:
        image, model = await pipeline.background(fields, ratio, reference)
    path = save_image(files_dir, sid, 'Фон_2' if change else 'Фон', image)
    await db.save_artifact(sid, target, str(path), model)
    return image, path


# The plan's composition (Mini App, step 3): slides moved, photo slides added and removed.
# A slide's picture follows the slide; the missing-data notes follow it too (bot.plan.reorder).

async def change_slides(db, sid, order) -> dict[int, int]:
    """The plan in a new order (old slide numbers, or a new slide's text); returns {old: new}."""
    a = await db.get_artifacts(sid)
    plan, moved = reorder(a[PLAN.kind], order)
    images = {n: a[user_image_kind(n)] for n in plan_slides(a[PLAN.kind]) if user_image_kind(n) in a}
    for n in images:
        await db.delete_artifact(sid, user_image_kind(n))
    for old, value in images.items():
        if old in moved:
            await db.save_artifact(sid, user_image_kind(moved[old]), value, 'user')
    await db.save_artifact(sid, PLAN.kind, plan, 'user')
    return moved


async def move_slide(db, sid, number: int, to: int) -> None:
    order = list(plan_slides(await db.get_artifact(sid, PLAN.kind)))
    if number not in order or not 1 <= to <= len(order):
        raise ValueError('Слайд не найден')
    order.remove(number)
    order.insert(to - 1, number)
    await change_slides(db, sid, order)


# What was drawn for the background and its style: dropped by «Выбрать стандартный».
DRAWN_STYLE = (STYLE_REF, 'style_ref_name', BACKGROUND, BACKGROUND_FIELDS, STYLE, BACKGROUND_ATTEMPT,
               BACKGROUND_COMMENT, BACKGROUND_ALT, BACKGROUND_ALT_FIELDS, BACKGROUND_CHOICE,
               STYLE_PASSPORT, STYLE_PASSPORT_ALT, STYLE_SAMPLE, STYLE_SAMPLE_ALT, TITLE_FIELD)


async def to_standard_styles(db, sid) -> None:
    """«Выбрать стандартный»: the drawn background, its passport and the reference are dropped, and
    only the prepared styles stay on offer — a new reference or «Пропустить» would draw again, and
    again, at our expense."""
    for kind in DRAWN_STYLE:
        await db.delete_artifact(sid, kind)
    await db.save_artifact(sid, STANDARD_ONLY, '', 'user')


# Until the Pro version is ready, every offer of it shows this (Mini App, chat): one place to change.
PRO_STUB = 'Для доступа к pro-версии напишите нам на t.me/PowerGuide_ru'
def pro_limit(ceiling: int = MAX_SLIDES) -> str:
    return (f'В обычной версии — до {ceiling} слайдов. Чтобы добавить фото-слайд, '
            'удалите один из слайдов или перейдите на Pro-версию.')


PRO_LIMIT = pro_limit()


def _deletable(slides: dict[int, str], number: int) -> None:
    """A slide the user may delete: any but the title slide and the last one left."""
    if number not in slides:
        raise ValueError('Слайд не найден')
    if slide_fields(slides[number]).type == 'титульный':
        raise ValueError('Титульный слайд удалить нельзя')
    if len(slides) <= 1:
        raise ValueError('В плане должен остаться хотя бы один слайд')


async def delete_slide(db, sid, number: int) -> None:
    """Slide N goes with its picture; the slides after it move up. A picture found in the sources
    stays among them («Не использованы», «Заменить»). A photo slide goes by remove_photo_slide
    (its picture returns to the slide before it)."""
    slides = plan_slides(await db.get_artifact(sid, PLAN.kind))
    if number in slides and slide_fields(slides[number]).type == PHOTO_TYPE:
        await remove_photo_slide(db, sid, number)
        return
    _deletable(slides, number)
    await change_slides(db, sid, [n for n in slides if n != number])


def _photo_check(a, number: int, full_ok: bool = False, ceiling: int = MAX_SLIDES) -> UserImage:
    """Slide N's picture if a photo slide can be made of it; otherwise ValueError with the reason.
    full_ok: the plan is full, but a slide will be deleted first."""
    slides = plan_slides(a[PLAN.kind])
    if number not in slides:
        raise ValueError('Слайд не найден')
    if slide_fields(slides[number]).type == PHOTO_TYPE:
        raise ValueError('Это уже фото-слайд')
    if user_image_kind(number) not in a:
        raise ValueError('У слайда нет изображения')
    image = UserImage.from_json(a[user_image_kind(number)])
    if problem := photo_problem(image.width, image.height):
        raise ValueError(problem)
    if len(photo_numbers(a[PLAN.kind])) >= MAX_PHOTO_SLIDES:
        raise ValueError(f'Фото-слайдов может быть не больше {MAX_PHOTO_SLIDES}')
    if not full_ok and len(slides) >= ceiling:
        raise ValueError(pro_limit(ceiling))
    return image


async def add_photo_slide(db, sid, number: int, remove: int | None = None) -> int:
    """A photo slide right after slide N with N's picture on the whole slide; slide N stays, without
    the picture. Only a horizontal picture; at most MAX_PHOTO_SLIDES, and the presentation's ceiling in all.
    remove: the plan is full and the user chose to delete this slide for the photo slide (the other
    choice is the Pro version); nothing is deleted if the photo slide can't be made.
    Returns the new slide's number."""
    ceiling = slide_ceiling(await db.get_answers(sid))
    if remove is not None:
        slides = plan_slides(await db.get_artifact(sid, PLAN.kind))
        if remove == number:
            raise ValueError('Нельзя удалить слайд, с которого берётся фото')
        _deletable(slides, remove)
        if slide_fields(slides[remove]).type == PHOTO_TYPE:
            raise ValueError('Удалите обычный слайд, а не фото-слайд')
        _photo_check(await db.get_artifacts(sid), number, full_ok=True, ceiling=ceiling)
        await delete_slide(db, sid, remove)
        number = number - 1 if remove < number else number
    a = await db.get_artifacts(sid)
    slides = plan_slides(a[PLAN.kind])
    image = _photo_check(a, number, ceiling=ceiling)
    order = list(slides)
    order.insert(order.index(number) + 1, photo_slide(image.caption or slide_fields(slides[number]).title))
    moved = await change_slides(db, sid, order)
    new = moved[number] + 1
    await db.delete_artifact(sid, user_image_kind(moved[number]))
    await db.save_artifact(sid, user_image_kind(new), dataclasses.replace(image, fit='cover').to_json(), 'user')
    return new


async def remove_photo_slide(db, sid, number: int) -> None:
    """The photo slide goes; its picture returns to the slide before it if that one has none."""
    a = await db.get_artifacts(sid)
    slides = plan_slides(a[PLAN.kind])
    if number not in slides or slide_fields(slides[number]).type != PHOTO_TYPE:
        raise ValueError('Фото-слайд не найден')
    image = a.get(user_image_kind(number))
    moved = await change_slides(db, sid, [n for n in slides if n != number])
    before = number - 1
    if (image and before in moved and slide_fields(slides[before]).type != PHOTO_TYPE
            and await db.get_artifact(sid, user_image_kind(moved[before])) is None):
        await db.save_artifact(sid, user_image_kind(moved[before]), image, 'user')


async def autopilot_design(db, pipeline, presets, files_dir, sid):
    """«Сделать презентацию без вопросов»: after the plan the bot takes the choices itself — the plan
    as it is, the prepared style closest to the materials by colour and meaning (the model picks
    by the previews; it fails — the first style), its background, the editable mode when it is on.
    Returns the preset, or None when there are no prepared styles (the steps are then asked)."""
    from bot.pipeline import STYLE_PRESET, BACKGROUND_ACCEPTED
    styles = presets.load()
    if not styles:
        return None
    artifacts = await db.get_artifacts(sid)
    preset = styles[0]
    choose = getattr(pipeline, 'choose_style', None)  # absent in some test stand-ins
    if choose and len(styles) > 1:
        answers = [a for a in (await db.get_answers(sid)).values() if a and a.strip() and a != 'Не указано']
        about = '\n'.join(filter(None, [(artifacts.get(DESCRIPTION) or '').strip(),
                                        (artifacts.get(SOURCES_NOTE) or '').strip(), *answers]))
        pictures = [Path(p.path) for p in pool(artifacts) if Path(p.path).is_file()][:4]
        try:
            number = await choose(about, [(s.number, s.preview) for s in styles], pictures)
            preset = next((s for s in styles if s.number == number), preset)
        except (LLMError, OSError) as e:
            logging.getLogger(__name__).warning('Style not chosen by the model in session %s: %s', sid, e)
    path = save_image(files_dir, sid, 'Фон', load_image(str(preset.background)))
    await db.save_artifact(sid, 'slide_images_done', '', 'auto')
    await db.save_artifact(sid, STYLE, preset.style, f'preset:{preset.number}')
    await db.save_artifact(sid, BACKGROUND, str(path), f'preset:{preset.number}')
    await db.save_artifact(sid, STYLE_REF, '', 'auto')
    await db.save_artifact(sid, STYLE_PRESET, str(preset.number), 'auto')
    await db.save_artifact(sid, 'generation_mode', 'editable' if getattr(pipeline, 'editable_enabled', False) else 'standard', 'auto')
    await db.save_artifact(sid, BACKGROUND_ACCEPTED, '', 'auto')
    return preset


async def is_autopilot(db, sid) -> bool:
    from bot.pipeline import AUTOPILOT
    return await db.get_artifact(sid, AUTOPILOT) is not None
