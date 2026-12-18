"""Photos from the internet (17.12.2026, decision of the user): real objects — people, machines, places,
events — get a real photo instead of a drawn illustration, which would show a plausible thing that never
existed. The copyright risk is the user's (the user agreement says so).

After the plan, and after the user's own pictures and those of their materials are placed:
1. prompt 03-6 names the slides a photo would strengthen and what to search for (slides with a picture
   of the user are skipped; only slides a picture may go on — plan.picture_slides);
2. candidates: Tavily's images (the search the pipeline already pays for) and Wikimedia Commons (free,
   full-size, good for history); downloaded with a time limit, too small ones dropped;
3. prompt 03-7 looks at the candidates themselves (not their captions: «Blue Bird» also finds buses)
   and takes the one that shows the subject, or none;
4. the photo goes on the slide like a picture of the materials: the user sees it in the plan, marked as
   from the internet, and may replace or remove it.
Order of priority: the user's own → their materials → the internet → drawn (none beside photos, 29.11).
Done once per plan; any failure means only fewer photos. No search when the user declined web search."""
import asyncio
import io
import json
import logging
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from google.genai import types
from pydantic import BaseModel, ValidationError

from bot.llm import LLMError

log = logging.getLogger(__name__)

NEEDS_PROMPT = '03-6_photo_needs'
PICK_PROMPT = '03-7_pick_photo'
WEB_PHOTOS = 'web_photos'  # artifact: JSON {slide: {"url", "page", "subject"}}; its presence — done
MAX_WEB_PHOTOS = 3  # a 6-slide presentation; 4 for a longer one
CANDIDATES = 8  # per slide
MIN_SIDE = 500  # px, the shorter side of a candidate
MAX_BYTES = 12_000_000
STAGE_SECONDS = 75  # the whole stage; past it — what is found so far
USER_AGENT = 'PresentationBot/1.0 (https://t.me/powerguide_ai_bot)'  # Wikimedia refuses a client without a contact
WIKIMEDIA = 'https://commons.wikimedia.org/w/api.php'


class PhotoNeed(BaseModel):
    slide: int
    subject: str  # what the photo shows, for the check
    query: str  # search words, English


class PhotoNeeds(BaseModel):
    needs: list[PhotoNeed]


class PhotoPick(BaseModel):
    picture: str  # id of the fitting candidate, "" if none fits


class Candidate(BaseModel):
    url: str
    page: str = ''
    path: str = ''
    width: int = 0
    height: int = 0


def clean_url(url: str) -> str:
    """The link without tracking tails (?utm_…), for the notes."""
    from urllib.parse import parse_qsl, urlencode, urlunparse
    parts = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.startswith('utm_')]
    return urlunparse(parts._replace(query=urlencode(query))) if url else url


def source_label(url: str) -> str:
    """What the user sees as the picture's origin in the plan: the site, in any interface language."""
    return urlparse(url).netloc.removeprefix('www.')


async def find_needs(pipeline, plan: str, allowed: list[int], limit: int) -> list[PhotoNeed]:
    from bot.pipeline import load_prompt
    template = load_prompt(pipeline.prompts_dir, NEEDS_PROMPT)
    text, model = await pipeline.llm.generate(
        f"{template}\n\nНЕ БОЛЬШЕ: {limit}\nСЛАЙДЫ, НА КОТОРЫЕ МОЖНО ПОСТАВИТЬ ФОТО: {', '.join(map(str, allowed))}\n\n"
        f"ПОСЛАЙДОВЫЙ ПЛАН\n\n{plan}",
        config=types.GenerateContentConfig(response_mime_type='application/json', response_schema=PhotoNeeds))
    try:
        needs = PhotoNeeds.model_validate_json(text).needs
    except ValidationError as e:
        raise LLMError(f'malformed photo needs: {text[:200]}', quota_exceeded=False) from e
    seen, kept = set(), []
    for need in needs:
        if need.slide in allowed and need.slide not in seen and need.query.strip():
            seen.add(need.slide)
            kept.append(need)
    log.info('Photo needs by %s: %s', model, [(n.slide, n.query) for n in kept[:limit]])
    return kept[:limit]


async def wikimedia(client: httpx.AsyncClient, query: str, count: int = 5) -> list[Candidate]:
    """Commons finds nothing for a long exact query («Bluebird Proteus CN7 Lake Eyre»): the words are
    dropped from the end, down to two."""
    words = query.split()
    for size in range(len(words), 1, -1):
        found = await _wikimedia(client, ' '.join(words[:size]), count)
        if found or size <= max(2, len(words) - 2):
            return found
    return await _wikimedia(client, query, count) if len(words) < 2 else []


async def _wikimedia(client: httpx.AsyncClient, query: str, count: int) -> list[Candidate]:
    params = {'action': 'query', 'format': 'json', 'generator': 'search', 'gsrsearch': f'{query} filetype:bitmap',
              'gsrnamespace': 6, 'gsrlimit': count, 'prop': 'imageinfo', 'iiprop': 'url|size|mime', 'iiurlwidth': 1920}
    try:
        response = await client.get(WIKIMEDIA, params=params, timeout=15)
        pages = response.json().get('query', {}).get('pages', {})
    except (httpx.HTTPError, ValueError) as e:
        log.warning('Wikimedia search failed for %r: %r', query, e)
        return []
    found = []
    for page in sorted(pages.values(), key=lambda p: p.get('index', 0)):
        info = (page.get('imageinfo') or [{}])[0]
        if info.get('mime') in ('image/jpeg', 'image/png') and info.get('thumburl'):
            found.append(Candidate(url=info['thumburl'], page=info.get('descriptionurl', '')))
    return found


async def tavily(pipeline, query: str) -> list[Candidate]:
    search = getattr(pipeline, 'search', None)
    if search is None or not hasattr(search, 'images'):
        return []
    return [Candidate(url=url) for url in await search.images(query)
            if not urlparse(url).netloc.startswith('lookaside.')]  # Facebook/Instagram crawler pages, not pictures


_DOWNLOADS = asyncio.Semaphore(4)  # Commons answers 429 to many thumbnails at once


async def download(client: httpx.AsyncClient, candidate: Candidate, path: Path) -> Candidate | None:
    async with _DOWNLOADS:
        return await _download(client, candidate, path)


async def _download(client: httpx.AsyncClient, candidate: Candidate, path: Path) -> Candidate | None:
    from PIL import Image as PILImage
    try:
        async with client.stream('GET', candidate.url, timeout=15, follow_redirects=True) as response:
            if response.status_code != 200:
                log.info('Photo candidate skipped %s: HTTP %d', candidate.url[:120], response.status_code)
                return None
            data = b''
            async for chunk in response.aiter_bytes():
                data += chunk
                if len(data) > MAX_BYTES:
                    return None
        with PILImage.open(io.BytesIO(data)) as image:
            image.load()
            if min(image.size) < MIN_SIDE:
                return None
            image = image.convert('RGB')
            await asyncio.to_thread(image.save, path, 'JPEG', quality=90)
            return candidate.model_copy(update={'path': str(path), 'width': image.width, 'height': image.height})
    except Exception as e:  # noqa: BLE001 — a broken or blocked picture is just not a candidate
        log.info('Photo candidate skipped %s: %r', candidate.url[:120], e)
        return None


async def pick(pipeline, need: PhotoNeed, candidates: list[Candidate]) -> Candidate | None:
    from bot.pipeline import _preview, load_prompt
    template = load_prompt(pipeline.prompts_dir, PICK_PROMPT)
    parts = [f"{template}\n\nЧТО ДОЛЖНО БЫТЬ НА ФОТО: {need.subject}\n\nКАНДИДАТЫ"]
    for i, c in enumerate(candidates, start=1):
        parts += [f'Кандидат c{i}: {c.width}×{c.height} px', types.Part.from_bytes(data=_preview(c.path, 512), mime_type='image/jpeg')]
    text, model = await pipeline.llm.generate(parts, config=types.GenerateContentConfig(
        response_mime_type='application/json', response_schema=PhotoPick))
    try:
        chosen = PhotoPick.model_validate_json(text).picture.strip()
    except ValidationError as e:
        raise LLMError(f'malformed photo pick: {text[:200]}', quota_exceeded=False) from e
    ids = {f'c{i}': c for i, c in enumerate(candidates, start=1)}
    log.info('Photo for slide %d by %s: %s of %d', need.slide, model, chosen or 'none', len(candidates))
    return ids.get(chosen)


async def photo_for(pipeline, client, need: PhotoNeed, folder: Path) -> Candidate | None:
    commons, web = await asyncio.gather(wikimedia(client, need.query), tavily(pipeline, need.query))
    mixed = [c for i in range(max(len(commons), len(web))) for c in (commons[i:i + 1] + web[i:i + 1])]
    seen, candidates = set(), []
    for c in mixed:
        if c.url not in seen:
            seen.add(c.url)
            candidates.append(c)
    candidates = candidates[:CANDIDATES]
    loaded = await asyncio.gather(*(download(client, c, folder / f'slide{need.slide}-{i}.jpg')
                                    for i, c in enumerate(candidates, start=1)))
    loaded = [c for c in loaded if c]
    if not loaded:
        return None
    return await pick(pipeline, need, loaded)


async def place_web_photos(db, pipeline, sid, progress, folder: Path) -> None:
    """Photos from the internet on the plan's slides that have no picture yet; once per plan."""
    from bot.pipeline import PLAN, RESEARCH_ANSWER_KEY, for_reading, user_image_kind, web_pictures_declined
    from bot.plan import picture_slides
    from bot.pipeline import PICTURE_MAX_WORDS, PICTURE_MAX_WORDS_READING
    from bot.user_images import UserImage
    a = await db.get_artifacts(sid)
    if WEB_PHOTOS in a or PLAN.kind not in a or not hasattr(pipeline, 'llm'):
        return
    answers = await db.get_answers(sid)
    if web_pictures_declined(answers.get(RESEARCH_ANSWER_KEY)) or a.get('web_photos_off'):
        await db.save_artifact(sid, WEB_PHOTOS, '{}', 'auto')
        return
    plan = a[PLAN.kind]
    max_words = PICTURE_MAX_WORDS_READING if for_reading(answers) else PICTURE_MAX_WORDS
    allowed = [n for n in picture_slides(plan, max_words) if user_image_kind(n) not in a]
    placed: dict[int, dict] = {}
    if allowed:
        await progress('Ищу фотографии в интернете…')
        started = time.monotonic()
        try:
            needs = await find_needs(pipeline, plan, allowed, MAX_WEB_PHOTOS if len(allowed) <= 6 else MAX_WEB_PHOTOS + 1)
            folder.mkdir(parents=True, exist_ok=True)
            async with httpx.AsyncClient(headers={'User-Agent': USER_AGENT}) as client:
                tasks = [asyncio.create_task(photo_for(pipeline, client, need, folder)) for need in needs]
                done, pending = await asyncio.wait(tasks, timeout=STAGE_SECONDS) if tasks else (set(), set())
                for task in pending:
                    task.cancel()
            for need, task in zip(needs, tasks):
                if task in done and not task.cancelled() and task.exception() is None and task.result():
                    photo = task.result()
                    image = UserImage(photo.path, photo.width, photo.height, None, source_label(photo.page or photo.url),
                                      'cover', need.subject)
                    await db.save_artifact(sid, user_image_kind(need.slide), image.to_json(), 'auto')
                    placed[need.slide] = {'url': clean_url(photo.url), 'page': clean_url(photo.page), 'subject': need.subject}
                elif task in done and not task.cancelled() and task.exception() is not None:
                    log.warning('Photo for slide %d failed in session %s: %r', need.slide, sid, task.exception())
            log.info('Web photos for session %s: %d of %d in %.0f s', sid, len(placed), len(needs), time.monotonic() - started)
        except (LLMError, OSError) as e:
            log.warning('No web photos for session %s: %s', sid, e)
    await db.save_artifact(sid, WEB_PHOTOS, json.dumps(placed, ensure_ascii=False), 'auto')
