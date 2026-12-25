"""Resumable visual plan -> per-slide HTML -> illustrations -> editable PPTX.

Every model answer is saved next to its request, so an interrupted or failed
generation resumes without repeating finished stages. Slides are laid out
independently and in parallel; shared design tokens and the deck frame come
from the code, and only slides that fail the rendered checks are redone.
"""
import asyncio
import hashlib
import io
import json
import logging
import mimetypes
import time
from pathlib import Path

from google.genai import types
from PIL import Image as PILImage

from bot import costs, i18n
from bot.llm import LLMError
from bot.pipeline import (PLAN, TZ, DATA, STYLE, STYLE_PRESET, slide_ceiling, UNIVERSAL_DIR, for_reading,
                          STYLE_PASSPORT, STYLE_PASSPORT_ALT, BACKGROUND_CHOICE)
from .passport import Passport
from .reference import add_slide_numbers
from bot.plan import photo_numbers, plan_slides, slide_fields
from bot.presets import PresetStore
from bot.runtime import chosen_background, load_user_images, session_ratio
from . import prompts
from .browser import chrome_path, render
from .html import (assemble, normalize_markup, package, photo_markup, photo_spec, slide_contract, text_fallback_markup,
                   text_fallback_spec, validate_markup, validate_plan)
from .layout import PHOTO_GAP
from .placement import SCHEME_SHARE, SCHEME_SHARE_TIGHT, scheme_box, with_photo
from .models import SlideMarkup, SlideReview, VisualPlan

log = logging.getLogger(__name__)

EXPORT_VERSION = 15
# A ceiling on waiting for illustrations (11.12.2026): Google's shared image quota answers 429 at times,
# and retries once took 19 minutes. A picture not ready in time is left out; the slide goes without it.
IMAGE_WAIT = 210  # seconds for one illustration, retries included
IMAGES_WAIT = 480  # seconds for all illustrations of a presentation
THINKING = {'low': types.ThinkingLevel.LOW, 'medium': types.ThinkingLevel.MEDIUM, 'high': types.ThinkingLevel.HIGH}
# Pro with deep reasoning spends a large part of the budget on thoughts.
MAX_OUTPUT_TOKENS = 65536
# Facts are checked when the visual plan is made; slide layout needs only the plan and the style.
LAYOUT_OMITS = ('technical_brief', 'factual_data')


SCHEME_TYPES = {'process', 'timeline', 'network'}
# The findings (layout.slide_issues) that mean a lack of room for the text.
TEXT_DOES_NOT_FIT = ('Кегль ниже минимума', 'не помещается', 'Текст выходит за край', 'Тексты наезжают')


def anchor_svg_layers(html):
    """ТЕСТ 25.11 (страховка): слой SVG (не иконка) прижат к левому верхнему углу блока, без центрирования."""
    import re

    def fix(m):
        tag = m.group(0)
        if 'data-icon' in tag or 'viewbox' not in tag.lower():
            return tag
        tag = re.sub(r'''\spreserveAspectRatio=(?:"[^"]*"|'[^']*')''', '', tag, flags=re.I)
        return tag[:-1] + ' preserveAspectRatio="xMinYMin meet">'
    return re.sub(r'<svg\b[^>]*>', fix, html)


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def write(path, value):
    """Atomic publication: a cancelled stage cannot leave a partial cached result."""
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2),
                    encoding='utf-8')
    temp.replace(path)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def image_data(path):
    p = Path(path)
    data = p.read_bytes()
    with PILImage.open(io.BytesIO(data)) as im:
        im.verify()
    mime = mimetypes.guess_type(p.name)[0]
    if mime not in {'image/png', 'image/jpeg'}:
        with PILImage.open(io.BytesIO(data)) as im:
            out = io.BytesIO()
            im.save(out, format='PNG')
            return out.getvalue(), 'image/png'
    return data, mime


def crop_to_slide(image, ratio: str):
    """The prepared backgrounds are 16:9: for another format the middle is cut out once, before anything else, so
    that the model, the checks and PowerPoint see one picture. A small difference is left to background-size: cover."""
    a, b = map(float, ratio.split(':'))
    with PILImage.open(io.BytesIO(image[0])) as im:
        if abs(im.width / im.height / (a / b) - 1) < .05:
            return image
        w, h = min(im.width, round(im.height * a / b)), min(im.height, round(im.width * b / a))
        x, y = (im.width - w) // 2, (im.height - h) // 2
        out, jpeg = io.BytesIO(), image[1] == 'image/jpeg'
        part = im.crop((x, y, x + w, y + h))
        part.convert('RGB').save(out, 'JPEG', quality=95) if jpeg else part.save(out, 'PNG')
    return out.getvalue(), image[1]


PHOTO_PREVIEW_SIDE = 1024


def photo_preview(path):
    """A copy of the user's photo for the model to look at: at most PHOTO_PREVIEW_SIDE px, JPEG.
    Only the model sees it; the slide gets the original file."""
    with PILImage.open(path) as im:
        im = im.convert('RGB')
        im.thumbnail((PHOTO_PREVIEW_SIDE, PHOTO_PREVIEW_SIDE))
        out = io.BytesIO()
        im.save(out, format='JPEG', quality=85)
    return out.getvalue(), 'image/jpeg'


def bounds_report(result) -> str:
    """What the person should look at: the slides with the font made smaller, the slides with text still cut off."""
    cut = [str(s['slide']) for s in result.get('textBounds', []) if s['issues']]
    small = [str(s['slide']) for s in result.get('shrunk', []) if s['items'] and str(s['slide']) not in cut]
    lines = []
    if small:
        lines.append(f'Проверьте слайды {", ".join(small)}: текст не помещался, шрифт уменьшен. '
                     'Если убрать лишний текст, шрифт можно увеличить.')
    if cut:
        lines.append(f'Проверьте слайды {", ".join(cut)}: часть текста выходит за край слайда. Поправьте их в PowerPoint.')
    return '\n'.join(lines)


class EditableService:
    def __init__(self, llm, images, prompts_dir=Path('prompts'), *, prompt_set=None, presets_dir=Path('presets'),
                 thinking='low', parallel=6, reviewer=None, planner=None, plan_thinking=None,
                 review_thinking='low'):
        self.llm, self.images = llm, images
        # The visual plan decides the whole deck: it may use a stronger model and deeper reasoning
        # than the per-slide layout and repairs.
        self.planner = planner or llm
        self.plan_thinking = plan_thinking or thinking
        self.review_thinking = review_thinking
        # Optional cheap vision model that looks at each rendered slide for visible defects.
        self.reviewer = reviewer
        self.prompts_dir = Path(prompts_dir)
        self.prompt_set = prompt_set
        self.presets = PresetStore(Path(presets_dir))
        self.thinking = thinking
        self.parallel = parallel

    def _config(self, schema, thinking):
        return types.GenerateContentConfig(
            response_mime_type='application/json', response_schema=schema, max_output_tokens=MAX_OUTPUT_TOKENS,
            thinking_config=types.ThinkingConfig(thinking_level=THINKING[thinking]))

    async def _json_stage(self, folder, name, prompt, schema, validate, background, *, normalize=None, extra=(),
                          planning=False):
        """Request, validate and cache one structured answer; up to two corrective retries.
        extra: (caption, bytes, mime) images sent after the background."""
        final = folder / f'{name}.json'
        if final.exists():
            value = schema.model_validate_json(final.read_text(encoding='utf-8'))
            if normalize:
                value = normalize(value)
            validate(value)
            return value
        llm, thinking = (self.planner, self.plan_thinking) if planning else (self.llm, self.thinking)
        feedback = ''
        # Revalidate saved responses first; each explicit retry may make at most
        # two additional requests if earlier responses still violate the contract.
        existing = len(list(folder.glob(f'{name}-attempt-*.response.json')))
        for attempt in range(existing + 2):
            prefix = folder / f'{name}-attempt-{attempt + 1}'
            actual = prompt + feedback
            raw = prefix.with_suffix('.response.json')
            if not raw.exists():
                write(prefix.with_suffix('.request.json'), {
                    'prompt': actual, 'background_sha256': sha(background[0]), 'schema': schema.model_json_schema(),
                    'images': [{'caption': c, 'sha256': sha(d)} for c, d, _ in extra],
                    'config': {'thinking_level': thinking, 'max_output_tokens': MAX_OUTPUT_TOKENS}})
                usage = {}
                parts = [actual, 'Image 1: exact background.', types.Part.from_bytes(data=background[0], mime_type=background[1])]
                for caption, data, mime in extra:
                    parts += [caption, types.Part.from_bytes(data=data, mime_type=mime)]
                text, model = await llm.generate(parts, self._config(schema, thinking), usage=usage)
                write(raw, {'model': model, 'text': text, 'usage': usage})
            saved = read_json(raw)
            try:
                value = schema.model_validate_json(saved['text'])
                if normalize:
                    value = normalize(value)
                validate(value)
            except ValueError as error:
                feedback = ('\nИсправь предыдущий ответ. Ошибка проверки: ' + str(error)[:3000]
                            + '\nПРЕДЫДУЩИЙ ОТВЕТ:\n' + saved['text'])
                write(prefix.with_suffix('.validation.txt'), str(error))
                continue
            write(final, value.model_dump(mode='json'))
            return value
        raise ValueError(f'Не удалось проверить этап {name}; сохранены запросы и ответы')

    async def _slides(self, folder, plan, numbers, prompt_for, pictures, background, suffix='', extra_for=None,
                      simplify=True):
        """Lay out the given slides in parallel; returns {number: SlideMarkup}.
        A slide the model cannot lay out does not stop the deck: on the first layout (simplify) it becomes a plain
        text slide and its plan entry is replaced; a failed repair is left out, so the previous version stays."""
        gate = asyncio.Semaphore(self.parallel)
        specs = {s.number: s for s in plan.slides}

        async def stage(spec, name, prompt, extra):
            n = spec.number
            # The model sees the user's photo to know what is on it; the code inserts the file itself.
            if n in pictures:
                extra = (*extra, (f'Фото пользователя для слайда {n} (вставит код как есть).',
                                  *photo_preview(pictures[n].path)))
            return await self._json_stage(
                folder, name, prompt, SlideMarkup, lambda m: validate_markup(m, spec, n in pictures), background,
                normalize=lambda m: normalize_markup(m, spec), extra=extra)

        async def one(n):
            spec = specs[n]
            async with gate:
                try:
                    return n, await stage(spec, f'slide-{n}{suffix}', prompt_for(spec), extra_for(n) if extra_for else ())
                except ValueError as error:
                    log.warning('Slide %s%s failed: %s', n, suffix, error)
                    if not simplify:
                        return n, None
                    text = text_fallback_spec(spec)
                    plan.slides[[s.number for s in plan.slides].index(n)] = text
                    self.simplified.add(n)
                    try:
                        return n, await stage(text, f'slide-{n}-text', prompt_for(text, '\nСХЕМУ ЭТОГО СЛАЙДА СВЕРСТАТЬ '
                                              'НЕ УДАЛОСЬ: сверстай его как простой текстовый слайд — заголовок и пункты '
                                              'из nodes списком, без схемы, иконок и иллюстрации.'), ())
                    except ValueError as error:
                        log.warning('Text fallback of slide %s failed: %s', n, error)
                        return n, text_fallback_markup(text, n in pictures, pictures.get(n))
        return {n: m for n, m in await asyncio.gather(*(one(n) for n in numbers)) if m is not None}

    async def _review(self, folder, plan, numbers, instructions, round_):
        """A vision model looks at each rendered slide; returns {number: [problems]}. Cached per render."""
        if not self.reviewer or not instructions.REVIEW.strip():
            return {}
        specs = {s.number: s for s in plan.slides}
        gate = asyncio.Semaphore(self.parallel)
        config = types.GenerateContentConfig(
            response_mime_type='application/json', response_schema=SlideReview, max_output_tokens=16384,
            thinking_config=types.ThinkingConfig(thinking_level=THINKING[self.review_thinking]))

        async def one(n):
            path = folder / f'review-{n}-r{round_ + 1}.json'
            picture = (folder / f'preview-slide-{n}.png').read_bytes()
            if path.exists() and read_json(path).get('render_sha256') == sha(picture):
                return n, read_json(path)['problems']
            spec = specs[n]
            slide = {'title': spec.title, 'visual_type': spec.visual_type, 'form': spec.form,
                     'nodes': [node.label for node in spec.nodes],
                     'links': [f'{e.source} → {e.target}' for e in spec.edges]}
            async with gate:
                usage = {}
                try:
                    text, model = await self.reviewer.generate(
                        [instructions.REVIEW + '\nSLIDE\n' + json.dumps(slide, ensure_ascii=False),
                         'Image 1: the rendered slide.', types.Part.from_bytes(data=picture, mime_type='image/png')],
                        config, usage=usage)
                    problems = SlideReview.model_validate_json(text).problems
                except Exception as error:  # the review only adds hints; a failure must not stop the export
                    write(path.with_suffix('.error.txt'), f'{type(error).__name__}: {error}')
                    return n, []
            write(path, {'render_sha256': sha(picture), 'model': model, 'usage': usage, 'problems': problems})
            return n, problems
        return {n: p for n, p in await asyncio.gather(*(one(n) for n in numbers)) if p}

    async def _illustrations(self, folder, deck, instructions, context, background, status, deadline=None):
        """Pictures by id; one not made within IMAGE_WAIT (or past the deadline) is left out."""
        assets = {}
        deadline = deadline or time.monotonic() + IMAGES_WAIT
        for i, spec in enumerate(deck.images, 1):
            image_prompt = (instructions.IMAGE + '\nSTYLE_PASSPORT\n' + context.get('style_description', '')
                            + '\nILLUSTRATION\n' + spec.prompt)
            image_hash = sha(image_prompt + spec.aspect_ratio + sha(background[0]))
            meta_path = folder / f'image-{spec.id}.json'
            meta = read_json(meta_path) if meta_path.exists() else {}
            path = folder / meta.get('file', '__missing__')
            if path.is_file() and meta.get('fingerprint') == image_hash:
                assets[spec.id] = image_data(path)
                continue
            await status(f'Создаю иллюстрации: {i} из {len(deck.images)}…')
            write(folder / f'image-{spec.id}.request.json', {'prompt': image_prompt,
                  'aspect_ratio': spec.aspect_ratio, 'background_sha256': sha(background[0])})
            usage = {}
            wait = min(IMAGE_WAIT, deadline - time.monotonic())
            try:
                if wait <= 0:
                    raise TimeoutError
                image, model = await asyncio.wait_for(self.images.generate(
                    [image_prompt, types.Part.from_bytes(data=background[0], mime_type=background[1])],
                    spec.aspect_ratio, usage=usage), wait)
            except (TimeoutError, asyncio.TimeoutError, LLMError) as error:
                log.warning('Illustration %s left out: %r', spec.id, error)
                await status(f'Иллюстрация {i} из {len(deck.images)} не готова вовремя — слайд {spec.slide} будет без неё.')
                continue
            path = folder / f'image-{spec.id}{mimetypes.guess_extension(image.mime_type) or ".png"}'
            temp = path.with_suffix(path.suffix + '.tmp')
            temp.write_bytes(image.data)
            temp.replace(path)
            assets[spec.id] = image_data(path)
            write(meta_path, {'file': path.name, 'fingerprint': image_hash, 'model': model,
                              'prompt': image_prompt, 'usage': usage})
        return assets

    async def _context(self, db, session_id, folder, numbers, background):
        artifacts = await db.get_artifacts(session_id)
        ratio = await session_ratio(db, session_id)
        a, b = map(float, ratio.split(':'))
        width = 1600 if a >= b else 900
        height = round(width * b / a)
        pictures = {n: v for n, v in (await load_user_images(db, session_id)).items() if n in numbers}
        user_assets = {n: image_data(v.path) for n, v in pictures.items()}
        context = {'slide_count': len(numbers), 'canvas': {'width': width, 'height': height},
                   'APPROVED_PLAN': artifacts[PLAN.kind],
                   'technical_brief': artifacts.get(TZ.kind, ''), 'factual_data': artifacts.get(DATA.kind, ''),
                   'style_description': artifacts.get(STYLE, ''), 'style_preset': artifacts.get(STYLE_PRESET),
                   'user_images': {str(n): {'caption': v.caption, 'width': v.width, 'height': v.height,
                                            'sha256': sha(user_assets[n][0])} for n, v in pictures.items()}}
        fingerprint = sha(json.dumps(context, ensure_ascii=False) + sha(background[0]))
        request = folder / 'input.json'
        if request.exists():
            saved = read_json(request)
            if saved['source_fingerprint'] != fingerprint:
                raise ValueError('Исходные материалы изменились после начала генерации')
            # Resume with the passport/font policy of the initial request,
            # even if the preset files have since been updated.
            return saved['context'], pictures, user_assets
        preset = context.get('style_preset')
        if preset and str(preset).isdigit():
            context.update(self.presets.html_options(int(preset)))
            details = self.presets.path / str(int(preset)) / 'style_html_details.md'
            if for_reading(await db.get_answers(session_id)) and details.is_file() and context.get('style_description'):
                # A presentation also read on a computer: the passport's addition for the details floor.
                context['style_description'] += '\n\n' + i18n.read(details).strip()
        elif (chosen := artifacts.get(STYLE_PASSPORT_ALT if artifacts.get(BACKGROUND_CHOICE) == '2' else STYLE_PASSPORT)):
            # The personal style made from the user's reference (or from the background alone).
            own = Passport.from_json(chosen)
            context['style_description'] = own.passport
            context['font_policy'] = own.fonts
            if for_reading(await db.get_answers(session_id)):
                context['style_description'] += '\n\n' + own.details
            if own.slide_number:
                context['slide_number'] = own.slide_number
            if own.title_field:
                context['title_field'] = own.title_field
        write(request, {'source_fingerprint': fingerprint, 'context': context, 'background_sha256': sha(background[0])})
        return context, pictures, user_assets

    async def passport(self, references, background, reference_fonts=(), comment='', title_field=None) -> Passport:
        """The personal style passport (prompt 05h on the planner model) and the code's checks.
        title_field: ((x, y, w, h) in %, title colour) of the background's field for slide titles."""
        from . import passport
        return await passport.build(self.planner, self.prompts_dir, self.presets.path, references, background,
                                    reference_fonts, comment, title_field)

    async def sample(self, style: Passport, background) -> bytes:
        """The sample slide of the passport over the background, PNG, drawn without the model."""
        from . import passport
        return await passport.sample_png(style, background)

    async def generate(self, db, session_id, files_dir, status):
        chrome_path()  # check the local dependency before spending API quota
        folder = files_dir / str(session_id) / 'editable'
        folder.mkdir(parents=True, exist_ok=True)
        saved_prompts = folder / 'prompt-set.json'
        if saved_prompts.exists():
            instructions = prompts.PromptSet(**read_json(saved_prompts))
        else:
            instructions = self.prompt_set or prompts.load(self.prompts_dir)
            if self.prompt_set is None and for_reading(await db.get_answers(session_id)):
                # The corridor for reading: its own visual plan and HTML prompts, if they are there.
                instructions = prompts.with_overrides(instructions, self.prompts_dir / UNIVERSAL_DIR)
            write(saved_prompts, vars(instructions))
        artifacts = await db.get_artifacts(session_id)
        numbers = list(plan_slides(artifacts[PLAN.kind]))
        if not 1 <= len(numbers) <= slide_ceiling(await db.get_answers(session_id)) or numbers != list(range(1, len(numbers) + 1)):
            raise ValueError('Неверные номера или количество слайдов согласованного плана')
        ratio = await session_ratio(db, session_id)
        background = crop_to_slide(image_data(chosen_background(artifacts)), ratio)
        context, pictures, user_assets = await self._context(db, session_id, folder, numbers, background)
        width, height = context['canvas']['width'], context['canvas']['height']
        bgfile = folder / ('background.png' if background[1] == 'image/png' else 'background.jpg')
        if not bgfile.exists():
            bgfile.write_bytes(background[0])

        final_html, final_pptx = folder / 'presentation.html', folder / 'presentation.pptx'
        completed = folder / 'completed.json'
        if completed.exists() and final_html.exists() and final_pptx.exists():
            meta = read_json(completed)
            if (meta.get('export_version') == EXPORT_VERSION
                    and meta.get('html_sha256') == sha(final_html.read_bytes())
                    and meta.get('pptx_sha256') == sha(final_pptx.read_bytes())):
                await db.save_artifact(session_id, 'editable_html', str(final_html))
                await db.save_artifact(session_id, 'editable_pptx', str(final_pptx))
                return final_html, final_pptx

        await status('Проектирую слайды для редактируемой презентации…')
        # Photo slides (a photo on the whole slide with a caption) are laid out by the code.
        photos = {n for n in photo_numbers(artifacts[PLAN.kind]) if n in pictures}
        photo_note = (f'\nФОТО-СЛАЙДЫ {sorted(photos)}: фото на весь слайд с подписью, их сверстает код. '
                      'Для них visual_type "text", без узлов, связей, метрик и иллюстрации.' if photos else '')
        if pictures:  # the user's own or their materials' pictures: no generated ones beside them
            photo_note += ('\nВ ПРЕЗЕНТАЦИИ ЕСТЬ ИЗОБРАЖЕНИЯ ПОЛЬЗОВАТЕЛЯ: иллюстраций нет ни на одном слайде '
                           '(illustration = "" везде); обложка и завершающий — без иллюстрации, если на них нет фото пользователя.')
        plan = await self._json_stage(folder, 'visual-plan', instructions.PLAN + photo_note + '\nINPUT\n' + json.dumps(context, ensure_ascii=False),
                                      VisualPlan, lambda p: validate_plan(p, len(numbers)), background,
                                      planning=True,
                                      extra=[(f'Фото пользователя для слайда {n}.', *photo_preview(v.path))
                                             for n, v in sorted(pictures.items()) if n not in photos])
        plan.slides = [photo_spec(s) if s.number in photos else s for s in plan.slides]
        if pictures:
            plan.slides = [s.model_copy(update={'illustration': ''}) for s in plan.slides]
        captions = {n: slide_fields(text).content for n, text in plan_slides(artifacts[PLAN.kind]).items() if n in photos}

        await status('Верстаю слайды…')
        layout_input = {k: v for k, v in context.items() if k not in LAYOUT_OMITS}
        base = (instructions.HTML + '\nINPUT\n' + json.dumps(layout_input, ensure_ascii=False)
                + '\nVISUAL_PLAN\n' + plan.model_dump_json())

        # ТЕСТ 25.11: схемы — одна система координат для узлов и связей; размер зоны задаёт код —
        # по зоне контента паспорта (25.12), а с фото пользователя место делится между ними (placement).
        style = context.get('style_description', '')

        def scheme_zone(spec, tight=False, title_bottom=None):
            if spec.visual_type not in SCHEME_TYPES:
                return ''
            place, (zone_w, zone_h) = '', scheme_box(style, width, height)
            if (photo := pictures.get(spec.number)):
                boxes = with_photo(style, width, height, photo.width / photo.height, spec.visual_type,
                                   SCHEME_SHARE_TIGHT if tight else SCHEME_SHARE, title_bottom)
                (px, py, pw, ph), (sx, sy, zone_w, zone_h) = boxes['photo'], boxes['scheme']
                place = (f'\nМЕСТО СХЕМЫ И ФОТО рассчитано кодом, от левого верхнего угла слайда: фото — left {px}, top {py}, '
                         f'width {pw}, height {ph} px; блок схемы — left {sx}, top {sy}, width {zone_w}, height {zone_h} px. '
                         f'Заголовок — над ними, не ниже {min(py, sy) - 16} px. Эти числа важнее расположения из composition.')
            return place + (f'\nСИСТЕМА КООРДИНАТ СХЕМЫ: вся схема — один блок ровно {zone_w}×{zone_h} px (width и height в px, '
                    'position: relative, без flex-растяжения). Узлы — position: absolute с left, top, width, height в px '
                    f'этого блока. Связи — один SVG на весь блок: width {zone_w}, height {zone_h}, viewBox="0 0 {zone_w} {zone_h}". '
                    'Концы линий и наконечники вычисляй из тех же чисел, что заданы узлам: линия начинается и кончается '
                    'на краю узла, наконечник направлен по линии. Фигуры постоянной формы (круг, шестиугольник) — в px '
                    'с пропорциями самой фигуры, блок их не растягивает. Текст внутри узла переносится в его ширине.')

        def prompt_for(spec, extra='', tight=False, title_bottom=None):
            return (base + slide_contract(spec, spec.number in pictures, pictures.get(spec.number), spec.visual_type in SCHEME_TYPES)
                    + scheme_zone(spec, tight, title_bottom) + extra)

        self.simplified = set()
        markups = await self._slides(folder, plan, [n for n in numbers if n not in photos], prompt_for, pictures, background)
        markups.update({n: photo_markup(n, captions[n]) for n in photos})
        if self.simplified:
            await status(f'Слайды {", ".join(map(str, sorted(self.simplified)))}: схему сверстать не удалось — '
                         'они упрощены до текстовых.')
        result = None
        images_deadline = time.monotonic() + IMAGES_WAIT
        for round_ in range(2):
            deck = assemble(plan, markups, context.get('style_description', ''))
            async with costs.stage('pictures'):
                assets = await self._illustrations(folder, deck, instructions, context, background, status, images_deadline)
            write(final_html, anchor_svg_layers(await asyncio.to_thread(package, deck, plan, assets, user_assets, background,
                                                     width, height, session_id, context.get('font_policy'),
                                                     {n for n, v in pictures.items() if v.fit == 'whole' and n not in photos},
                                                     (context.get('title_field') or [None])[0])))
            await status('Собираю PowerPoint и проверяю вёрстку…')
            async with costs.stage('files'):
                result = await render(final_html, final_pptx, len(numbers), width, height, previews=True)
            # A photo slide is the code's: nothing there for the model to repair.
            issues = {int(k): list(v) for k, v in result['issues'].items() if int(k) not in photos}
            # First round: every slide; second: only the redone ones (the rest did not change).
            async with costs.stage('review'):
                review = await self._review(folder, plan, sorted(repaired) if round_ else [n for n in numbers if n not in photos],
                                            instructions, round_)
            for n, problems in review.items():
                issues.setdefault(n, []).extend('Визуальная проверка: ' + p for p in problems)
            result['review'], result['issues'] = review, issues
            if not issues or round_:
                break
            await status(f'Дорабатываю слайды: {", ".join(map(str, sorted(issues)))}…')
            repaired = sorted(issues)
            under_title = {i['slide']: i['title_bottom'] for i in result.get('layoutIssues', []) if i['reason'] == PHOTO_GAP}

            def repair_prompt(spec, issues=issues, under_title=under_title):
                return prompt_for(spec, '\nИСПРАВЬ ВЁРСТКУ ЭТОГО СЛАЙДА по замечаниям проверки готового рендера. '
                                  'Image 2 — рендер твоей текущей версии, как его видит зритель: найди на нём '
                                  'каждое замечание и другие видимые дефекты. '
                                  'Сохрани тексты, форму, иконки и иллюстрацию.\nЗАМЕЧАНИЯ:\n- '
                                  + '\n- '.join(issues[spec.number])
                                  + '\nPREVIOUS_SLIDE\n' + markups[spec.number].model_dump_json(),
                                  # the text did not fit beside the photo: more room for the scheme
                                  tight=any(word in i for i in issues[spec.number] for word in TEXT_DOES_NOT_FIT),
                                  title_bottom=under_title.get(spec.number))

            def render_of(n):
                return [('Image 2: current render of this slide.',
                         (folder / f'preview-slide-{n}.png').read_bytes(), 'image/png')]
            async with costs.stage('review'):
                redone = await self._slides(folder, plan, repaired, repair_prompt, pictures,
                                            background, suffix='-repair', extra_for=render_of, simplify=False)
            # A layout repair keeps the illustration: same prompt, so the cached picture is reused
            # (only its box on the slide may change).
            for n, markup in redone.items():
                old = markups[n]
                if old.image_prompt.strip() and markup.image_prompt.strip():
                    redone[n] = markup.model_copy(update={'image_prompt': old.image_prompt, 'image_alt': old.image_alt,
                                                          'image_aspect_ratio': old.image_aspect_ratio})
            markups.update(redone)
        if any(s['issues'] for s in result['textBounds']):
            # The repair did not help: a smaller font in the block that runs out, and the deck is given anyway.
            kept = {k: result[k] for k in ('review', 'issues') if k in result}
            async with costs.stage('files'):
                result = {**await render(final_html, final_pptx, len(numbers), width, height, previews=True, shrink=True), **kept}
        report = bounds_report(result)
        if report:
            await db.save_artifact(session_id, 'text_report', report, 'auto')
        else:
            await db.delete_artifact(session_id, 'text_report')
        if context.get('slide_number'):  # the user's deck numbers its slides: same place and look
            add_slide_numbers(final_pptx, context['slide_number'], (context.get('font_policy') or {}).get('body'))
        write(completed, {'html_sha256': sha(final_html.read_bytes()), 'pptx_sha256': sha(final_pptx.read_bytes()),
                          'slides': len(numbers), 'width': width, 'height': height, 'export_version': EXPORT_VERSION,
                          'unresolved_issues': result['issues'], 'simplified_slides': sorted(self.simplified)})
        await db.save_artifact(session_id, 'editable_html', str(final_html))
        await db.save_artifact(session_id, 'editable_pptx', str(final_pptx))
        return final_html, final_pptx
