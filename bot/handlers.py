import dataclasses
import asyncio
import io
import json
import logging
import os
import re
from contextlib import suppress
from html import escape
from pathlib import Path

from aiogram import F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    CopyTextButton,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
    WebAppInfo,
)

from bot.db import Database
from bot import chat_feed, i18n, presentation
from bot.llm import Image, LLMError
from bot.pipeline import (
    ASKED_QUESTIONS,
    AUTOPILOT,
    BACKGROUND,
    ATTEMPT_EDIT,
    ATTEMPT_REDRAW,
    BACKGROUND_ACCEPTED,
    BACKGROUND_ALT,
    BACKGROUND_ALT_FIELDS,
    BACKGROUND_ATTEMPT,
    BACKGROUND_CHOICE,
    BACKGROUND_COMMENT,
    BACKGROUND_FIELDS,
    DATA,
    DESCRIPTION,
    MAX_SLIDES,
    MAX_SLIDES_LARGE,
    PLAN,
    RESEARCH_ANSWER_KEY,
    SKIPPED_ANSWER,
    SOURCES,
    SOURCES_NOTE,
    SOURCE_PICTURES,
    SOURCE_PICTURES_OFF,
    STEPS,
    STYLE,
    STYLE_PRESET,
    STYLE_REF,
    SURVEY_CONFIRMED,
    TZ,
    USAGE_CHOICES,
    USAGE_KEY,
    VOLUME_KEY,
    BackgroundFields,
    Pipeline,
    search_declined,
    user_image_kind,
    usage_choice,
    volume_choice,
    volume_choices,
    volume_pro,
)
from bot.plan import (
    PHOTO_TYPE,
    SLIDE_TYPES,
    SlideFormatError,
    compose_slide,
    missing_data,
    parse_slide_edit,
    photo_numbers,
    photo_problem,
    plan_slides,
    replace_slide,
    slide_fields,
)
from bot.presets import Preset, PresetStore
from bot.sources import (
    BINARY_TYPES,
    OLD_FORMATS,
    PDF_CONVERTIBLE,
    TEXT_TYPES,
    SourceFile,
    UnreadableFile,
    convert_to_pdf,
    extract_text,
)
from bot.questions import Question, QuestionBank, Survey
from bot.source_images import MAX_PICTURES, short_source
from bot.user_images import MAX_CAPTION_CHARS, UserImage

from bot.runtime import _running, load_user_images, save_image, load_image, session_ratio
from bot.generation_modes import continue_generation, router as generation_modes_router
from bot.jobs import session_locks

log = logging.getLogger(__name__)
router = Router()
router.include_router(generation_modes_router)

NEW_PRESENTATION = "new_presentation"
RETRY_STEP = "retry_step"
PLAN_ACCEPT = "plan_accept"
WAIT_DESCRIPTION = "description"  # sessions.waiting_for while the bot waits for the free-form description
WAIT_SOURCES = "source_files"  # sessions.waiting_for while the bot collects source files
SOURCES_DONE = "sources_done"  # callback, and the artifact kind that marks the files step as done
MAX_SOURCE_FILES = 10
MAX_SOURCE_FILE_BYTES = 20_000_000  # Telegram doesn't let bots download bigger files
SURVEY_CONFIRM = "survey_confirm"  # also sessions.waiting_for while the summary waits for a button
SURVEY_AUTOPILOT = "survey_autopilot"  # «Сделать презентацию без вопросов»: the brief confirmed, the rest goes by itself
SURVEY_EDIT = "survey_edit"
SURVEY_SHOW = "survey_show"
DECK_PREFIX = "deck:"  # «Изменить язык» under the brief: deck:menu, deck:more, deck:<code> (i18n.NAMES or auto)
SKIP_QUESTION_PREFIX = "skip_question:"  # + question key: «Пропустить / Не знаю» under a question
EDIT_QUESTION_PREFIX = "edit_question:"  # + question key: re-ask this question from the summary
USAGE_PREFIX = "usage:"  # + 0/1/2: a usage button (USAGE_CHOICES)
VOLUME_PREFIX = "volume:"  # + 0/1/2: a volume button (volume_choices); + "pro": «6+ слайдов в Pro-версии»
BRIEF_TITLE = "Проверьте бриф на презентацию ⬇️"
STYLE_REF_SKIP = "style_ref_skip"
STYLE_PRESET_PREFIX = "style_preset:"  # + N: the «Стиль N» button
WAIT_STYLE_REF = "style_ref"  # sessions.waiting_for while the bot waits for a reference image
BACKGROUND_ACCEPT = "background_accept"  # accept the first background
BACKGROUND_EDIT = "background_edit"
# Same value as the old «Перегенерировать» button, so buttons sent before the update still work.
BACKGROUND_REDRAW = "background_regenerate"
BACKGROUND_PICK_PREFIX = "background_pick:"  # + "1" or "2": the background chosen after the change
BACKGROUND_STANDARD = "background_standard"  # «Выбрать стандартный»: back to the prepared styles only
WAIT_STYLE_PRESET = "style_preset"  # sessions.waiting_for after «Выбрать стандартный»: only «Стиль N» is accepted
WAIT_BACKGROUND_COMMENT = "background_comment"  # sessions.waiting_for while the bot waits for the comment
MAX_IMAGE_BYTES = 10_000_000
MAX_PRESETS_SHOWN = 10  # one photo message each: more would flood the chat
IMAGE_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
TELEGRAM_LIMIT = 4096

start_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[[InlineKeyboardButton(text="Новая презентация", callback_data=NEW_PRESENTATION)]]
)
retry_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[[InlineKeyboardButton(text="Повторить", callback_data=RETRY_STEP)]]
)

plan_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[[InlineKeyboardButton(text="Принять план", callback_data=PLAN_ACCEPT)]]
)

summary_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="Сделать презентацию без вопросов", callback_data=SURVEY_AUTOPILOT)],
        [InlineKeyboardButton(text="Согласовывать ход работы", callback_data=SURVEY_CONFIRM)],
        [InlineKeyboardButton(text="Исправить", callback_data=SURVEY_EDIT)],
        [InlineKeyboardButton(text="Изменить язык", callback_data=f"{DECK_PREFIX}menu")],
    ]
)


def deck_name(code: str) -> str:
    """«Язык презентации» in the interface's language; AUTO — a Latin-script one the code does not name."""
    if code == i18n.AUTO:
        return "As in the description" if i18n.current() == i18n.EN else "Как в описании"
    return (i18n.NAMES if i18n.current() == i18n.EN else i18n.RU_NAMES).get(code, code)


def deck_keyboard(chosen: str, detected: str, more: bool = False) -> InlineKeyboardMarkup:
    """The brief's language buttons: the detected language and the interface's; the rest under «Другие…»."""
    first = [detected] + ([i18n.current()] if i18n.current() != detected else [])
    mark = lambda code: deck_name(code) + (" ✓" if code == chosen else "")
    if not more:
        rows = [[InlineKeyboardButton(text=mark(c), callback_data=f"{DECK_PREFIX}{c}")] for c in first]
        rows.append([InlineKeyboardButton(text="Другие…", callback_data=f"{DECK_PREFIX}more")])
        rows.append([InlineKeyboardButton(text="Назад", callback_data=SURVEY_SHOW)])
        return InlineKeyboardMarkup(inline_keyboard=rows)
    rest = sorted((c for c in i18n.NAMES if c not in first), key=deck_name)
    buttons = [InlineKeyboardButton(text=mark(c), callback_data=f"{DECK_PREFIX}{c}") for c in rest]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(text="← Назад", callback_data=f"{DECK_PREFIX}menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def deck_languages(db: Database, session_id: int) -> tuple[str, str]:
    """(the presentation's language, the detected one): chosen in the brief, else that of the request."""
    description = await db.get_artifact(session_id, DESCRIPTION)
    chosen = await db.get_artifact(session_id, i18n.DECK_CHOICE)
    detected = i18n.request_language(description, i18n.current())
    return i18n.presentation_language(description, chosen, i18n.current()), detected


def skip_keyboard(question: Question) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Пропустить / Не знаю", callback_data=f"{SKIP_QUESTION_PREFIX}{question.key}"
                )
            ]
        ]
    )


def volume_keyboard(limit: int = MAX_SLIDES) -> InlineKeyboardMarkup:
    """The volume question is answered by a button («7–10 слайдов» — only with the limit 10); more
    slides is the Pro version."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=f"{VOLUME_PREFIX}{i}")
         for i, text in enumerate(volume_choices(limit))],
        [InlineKeyboardButton(text=volume_pro(limit), callback_data=f"{VOLUME_PREFIX}pro")],
    ])


async def slide_limit(db: Database, session_id: int) -> int:
    """The slide limit of the presentation's account (bot.web.access.slide_limit): 6, or 10 by a code
    marked -10; the test bot without the pilot — 10."""
    settings = getattr(db, "queue_settings", None)
    if settings is None:
        return MAX_SLIDES_LARGE
    from bot.web.access import slide_limit as account_limit
    async with db.conn.execute("SELECT user_id FROM sessions WHERE id=?", (session_id,)) as cur:
        found = await cur.fetchone()
    return await account_limit(db, settings, found[0]) if found else MAX_SLIDES


def usage_keyboard(question: Question) -> InlineKeyboardMarkup:
    """How the presentation is used: a button (it chooses the corridor of the prompts) or skip (a talk)."""
    rows = [[InlineKeyboardButton(text=text, callback_data=f"{USAGE_PREFIX}{i}")] for i, text in enumerate(USAGE_CHOICES)]
    return InlineKeyboardMarkup(inline_keyboard=rows + skip_keyboard(question).inline_keyboard)


def edit_question_keyboard(questions: list[Question]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"{i}. {q.label}", callback_data=f"{EDIT_QUESTION_PREFIX}{q.key}")]
        for i, q in enumerate(questions, start=1)
    ]
    rows.append([InlineKeyboardButton(text="Назад", callback_data=SURVEY_SHOW)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


sources_skip_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[[InlineKeyboardButton(text="Пропустить", callback_data=SOURCES_DONE)]]
)
sources_done_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[[InlineKeyboardButton(text="Готово", callback_data=SOURCES_DONE)]]
)

DESCRIPTION_REQUEST = "О чём будет ваша презентация? Опишите в свободной форме."
SOURCES_REQUEST = (
    "Есть ли у вас исходные данные для презентации? Пришлите файлы — PDF, Word, Excel, PowerPoint, "
    f"TXT, CSV или картинки, до {MAX_SOURCE_FILES} файлов, каждый до 20 МБ, — и/или опишите данные текстом. "
    "Когда закончите — нажмите «Готово». Если данных нет — «Пропустить»."
)
LINKS_NOTICE = (
    "Мы пока не поддерживаем поиск по ссылкам: что находится по ссылке, я не увижу. "
    "Если там файл — скачайте его и пришлите мне."
)
# The survey analysis failed: there is no retry button on purpose, the cause is to be found in the logs.
ANALYSIS_FAILED = "Возникли неполадки при анализе ответа. Мы уже разбираемся — попробуйте, пожалуйста, позже."
OUTDATED_SESSION = "Эта презентация начата в старой версии бота. Начните, пожалуйста, новую."
# A link with or without the scheme: «https://…», «www.…», «disk.yandex.ru/…».
_LINK = re.compile(r"https?://|www\.|\b[\w-]+\.[^\W\d_]{2,}/", re.IGNORECASE)

# Pictures found in the source files (27.11.2026): after «Готово» on the files step the bot sends them
# as an album with numbers and waits for «Все / Никакие / Выбрать по номерам»; the rest of the survey
# goes on after that. The choice is the same list as the Mini App's «использовать» switch.
WAIT_PICTURES = "pictures"  # sessions.waiting_for while the album waits for a button
WAIT_PICTURE_NUMBERS = "picture_numbers"  # «Выбрать по номерам» pressed: waiting for the numbers
PICTURES_ALL = "pictures_all"
PICTURES_NONE = "pictures_none"
PICTURES_PICK = "pictures_pick"
CHAT_PICTURES = "chat_pictures"  # artifact: JSON list of SourcePicture.key in the album's order (number = index + 1)
PICTURE_NUMBERS_REQUEST = "Пришлите номера изображений, которые использовать, например: 1 3 5"
# Pilot with the Mini App: the chat's presentation moves to the app (one way) from the album or the plan,
# where every found picture can be put on a slide.
TO_MINIAPP = "to_miniapp"
SOURCES_CONFIRMED_KIND = "sources_confirmed"  # = bot.web.api.SOURCES_CONFIRMED: the Mini App's «files are all here»

# Where the survey of a session stands (see survey_stage).
STAGE_DESCRIPTION = WAIT_DESCRIPTION
STAGE_SOURCES = WAIT_SOURCES
STAGE_ANALYSIS = "analysis"  # files sent, but the analysis is running or has failed
STAGE_QUESTION = "question"  # asking the questions the analysis found no answer to
STAGE_SUMMARY = SURVEY_CONFIRM
STAGE_DONE = "done"  # answers confirmed: the pipeline can run
STAGE_OUTDATED = "outdated"  # started before the survey was reworked: can't be continued

style_ref_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[[InlineKeyboardButton(text="Пропустить", callback_data=STYLE_REF_SKIP)]]
)
# One set of buttons with a reference and without (also for the user's own PPTX layout).
standard_button = InlineKeyboardButton(text="Выбрать стандартный", callback_data=BACKGROUND_STANDARD)
background_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="Принять", callback_data=BACKGROUND_ACCEPT)],
        [InlineKeyboardButton(text="Доработать по комментарию", callback_data=BACKGROUND_EDIT)],
        [standard_button],
    ]
)
# After the change: «Нарисовать заново» is the Pro version (nothing is drawn).
background_choice_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(text="Вариант 1", callback_data=f"{BACKGROUND_PICK_PREFIX}1"),
            InlineKeyboardButton(text="Вариант 2", callback_data=f"{BACKGROUND_PICK_PREFIX}2"),
        ],
        [InlineKeyboardButton(text="Нарисовать заново", callback_data=BACKGROUND_REDRAW)],
        [standard_button],
    ]
)
# The second background failed: try again, keep the first one, or take a prepared style.
background_retry_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(text="Повторить", callback_data=RETRY_STEP),
            InlineKeyboardButton(text="Принять первый фон", callback_data=BACKGROUND_ACCEPT),
        ],
        [standard_button],
    ]
)
BACKGROUND_CAPTION = (
    "Фон для слайдов. Если нравится — «Принять». Чтобы поправить — «Доработать по комментарию» "
    "и опишите своими словами, изменить можно один раз. «Выбрать стандартный» — готовые стили."
)
STANDARD_INTRO = "Выберите готовый стиль кнопкой под картинкой."


def own_layout(artifacts) -> bool:
    """The background is the layout of the user's PPTX: it is kept, only the style is redone."""
    from bot.editable.reference import kind_of
    return bool(artifacts.get(STYLE_REF)) and kind_of(artifacts[STYLE_REF]) == 'pptx'


def background_offer(artifacts) -> tuple:
    """What the chat shows for the first background: (image path, caption, keyboard)."""
    return artifacts[BACKGROUND], BACKGROUND_CAPTION, background_keyboard


def background_pair(artifacts) -> tuple:
    """The two variants as the user sees them: sample slides if there are, else the backgrounds."""
    first, second = artifacts[BACKGROUND], artifacts[BACKGROUND_ALT]
    return load_image(first), load_image(second)


BACKGROUND_COMMENT_REQUEST = "В свободной форме укажите, что в фоне понравилось и что не понравилось."

# Where the background of a session stands (see background_stage).
BG_OFFERED = "offered"  # the first background waits for «Принять» / «Доработать» / «Выбрать стандартный»
BG_COMMENT = "comment"  # «Доработать» pressed, waiting for the comment
BG_PENDING = "pending"  # the second background is being drawn, or drawing it failed
BG_CHOICE = "choice"  # both backgrounds shown, waiting for «Вариант 1» / «Вариант 2»
BG_ACCEPTED = "accepted"
# The plan is shown slide by slide; under each slide its text can be edited and the user's own
# picture added, one per slide. sessions.waiting_for is None while the plan just waits for buttons.
SLIDE_EDIT_PREFIX = "slide_edit:"  # + N: the former «Исправить» (whole slide text); still served for old buttons
SLIDE_TITLE_PREFIX = "slide_title:"  # + N: «Заголовок» under slide N; also waiting_for while the new title is awaited
SLIDE_CONTENT_PREFIX = "slide_content:"  # + N: «Содержание»; also waiting_for while the new content is awaited
SLIDE_TYPE_PREFIX = "slide_type:"  # + N: «Тип ▾» — the slide's buttons become the list of types
SLIDE_SET_TYPE_PREFIX = "slide_set_type:"  # + N:i — type SLIDE_TYPES[i] for slide N
SLIDE_TYPE_BACK_PREFIX = "slide_type_back:"  # + N: back from the list of types
TEXT_EDIT_PREFIXES = (SLIDE_EDIT_PREFIX, SLIDE_TITLE_PREFIX, SLIDE_CONTENT_PREFIX)
FIELD_NAMES = {SLIDE_TITLE_PREFIX: ("заголовок", "Заголовок"), SLIDE_CONTENT_PREFIX: ("содержание", "Содержание")}
COPY_TEXT_MAX = 256  # Telegram's limit for a «copy» button
WAIT_SLIDE_PHOTO_PREFIX = "slide_photo:"  # + N: waiting for the photo for slide N
WAIT_CAPTION_PREFIX = "photo_caption:"  # + N: waiting for the caption of slide N's photo
SLIDE_IMAGE_PREFIX = "slide_image:"  # + N: «Добавить изображение» / «Заменить» under slide N
SLIDE_IMAGE_DELETE_PREFIX = "slide_image_delete:"  # + N: «Без изображения» under slide N
PHOTO_SLIDE_REMOVE_PREFIX = "photo_slide_remove:"  # + N: «Убрать фото-слайд» (made in the Mini App)
SLIDE_DELETE_PREFIX = "slide_delete:"  # + N: «Удалить слайд» under slide N (asks to confirm)
SLIDE_DELETE_YES_PREFIX = "slide_delete_yes:"  # + N: the confirmation
SLIDE_DELETE_NO = "slide_delete_no"
SLIDE_ACTION_CANCEL = "slide_action_cancel"  # «Отмена» while a slide's text or photo is awaited
SLIDE_IMAGES_DONE = "slide_images_done"  # artifact kind: the plan is accepted
PLAN_MESSAGES = "plan_messages"  # artifact kind: JSON {slide number: id of its message}, to update them
CAPTION_SKIP = "caption_skip"
PLAN_INTRO = (
    "Каждый слайд — отдельным сообщением. Под слайдом можно исправить заголовок, содержание и тип, поставить другое "
    "изображение или убрать его (одно на слайд, вставляется без изменений). "
    "Когда всё готово — «Принять план» в конце."
)
PLAN_REMINDER = "Нажмите кнопку под нужным слайдом или «Принять план»."
caption_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[[InlineKeyboardButton(text="Продолжить без подписи", callback_data=CAPTION_SKIP)]]
)
slide_cancel_keyboard = InlineKeyboardMarkup(
    inline_keyboard=[[InlineKeyboardButton(text="Отмена", callback_data=SLIDE_ACTION_CANCEL)]]
)

STYLE_REF_REQUEST = (
    "Теперь дизайн слайдов.\n\n"
    "Если у вас есть картинка, стиль которой нравится (фото, скриншот, слайд из другой презентации), "
    "пришлите её одним изображением или файлом PDF / PowerPoint — оформлю слайды в похожем стиле. "
    "Если нет — нажмите «Пропустить»."
)
STYLE_CHOICE_INTRO = "Теперь дизайн слайдов. Ниже — готовые стили: выберите один кнопкой под картинкой."
STYLE_CHOICE_REST = (
    "Не подошло? Пришлите свою картинку, стиль которой нравится (фото, скриншот, слайд из другой "
    "презентации), или файл PDF / PowerPoint — оформлю слайды в похожем стиле. "
    "Если ничего не нужно — нажмите «Пропустить»."
)

# Sessions whose pipeline is running right now: protects from double-clicks and
# from extra messages sent while the model is still working.



def markdown_to_telegram(text: str) -> str:
    """Minimal Markdown → Telegram HTML: the model answers in Markdown, Telegram can't render it.

    Converts only what LLMs typically emit (# headings, * / - bullets, **bold**, *italic*);
    everything else is escaped.
    """
    lines = []
    for line in escape(text).splitlines():
        if re.fullmatch(r"\s*[*\-=_]{3,}\s*", line):  # separator line like ********** or ---
            lines.append("———")
            continue
        heading = re.match(r"^\s*#{1,6}\s+(.*)$", line)
        if heading:
            line = f"**{heading.group(1).strip('*')}**"
        line = re.sub(r"^(\s*)[*-]\s+", r"\1• ", line)
        line = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line)
        line = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])", r"<i>\1</i>", line)
        lines.append(line)
    return "\n".join(lines)


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split on line boundaries so each chunk fits into one Telegram message.

    Tags produced by markdown_to_telegram never span lines, so chunks stay valid HTML.
    """
    chunks, current = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:  # a single giant line: hard cut
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit:
            chunks.append(current)
            current = ""
        current += line
    if current.strip():
        chunks.append(current)
    return chunks


async def survey_stage(db: Database, survey: Survey, session_id: int) -> str:
    """Where the session's survey stands, derived from the DB, so it survives a bot restart."""
    waiting_for = await db.get_waiting_for(session_id)
    if waiting_for in (STAGE_DESCRIPTION, STAGE_SOURCES, STAGE_SUMMARY, WAIT_PICTURES, WAIT_PICTURE_NUMBERS):
        return waiting_for
    artifacts = await db.get_artifacts(session_id)
    if ASKED_QUESTIONS in artifacts:
        if await current_question(db, survey, session_id) is not None:
            return STAGE_QUESTION
        return STAGE_DONE if SURVEY_CONFIRMED in artifacts else STAGE_SUMMARY
    if SOURCES_DONE in artifacts:
        return STAGE_ANALYSIS
    if TZ.kind in artifacts:  # an older session past its survey
        return STAGE_DONE
    return STAGE_OUTDATED


def asked_questions(survey: Survey, artifacts: dict[str, str]) -> list[Question]:
    """Questions the analysis found no answer to, in survey order. Questions removed from
    questions.yaml since then are dropped."""
    keys = set(json.loads(artifacts.get(ASKED_QUESTIONS) or "[]"))
    return [q for q in survey.questions if q.key in keys]


def next_question(questions: list[Question], answers: dict[str, str]) -> tuple[int, Question] | None:
    """(1-based number, question) of the first unanswered question; None if all are answered."""
    for number, q in enumerate(questions, start=1):
        if q.key not in answers:
            return number, q
    return None


async def current_question(db: Database, survey: Survey, session_id: int) -> tuple[int, Question] | None:
    """The question the bot is waiting an answer to, or None if it isn't asking one now."""
    if await db.get_waiting_for(session_id) is not None:
        return None
    artifacts = await db.get_artifacts(session_id)
    if ASKED_QUESTIONS not in artifacts:
        return None
    return next_question(asked_questions(survey, artifacts), await db.get_answers(session_id))


async def ask_description(message: Message, db: Database, session_id: int) -> None:
    await db.set_waiting_for(session_id, WAIT_DESCRIPTION)
    await message.answer(DESCRIPTION_REQUEST)


async def ask_next_question(message: Message, db: Database, bank: QuestionBank, session_id: int) -> None:
    """Ask the next unanswered question with a counter, or show the summary when all are answered."""
    survey = bank.load()
    questions = asked_questions(survey, await db.get_artifacts(session_id))
    current = next_question(questions, await db.get_answers(session_id))
    if current is None:
        await show_summary(message, db, bank, session_id)
        return
    number, q = current
    keyboard = volume_keyboard(await slide_limit(db, session_id)) if q.key == VOLUME_KEY else usage_keyboard(q) if q.key == USAGE_KEY else skip_keyboard(q)
    with chat_feed.group("question"):
        await message.answer(question_text(number, len(questions), q), reply_markup=keyboard)


def question_text(number: int, total: int, q: Question) -> str:
    return f"<b>Вопрос {number}/{total}</b>\n{escape(q.text)}"


async def show_answer(target: Message, db: Database, bank: QuestionBank, session_id: int,
                      current: tuple[int, Question], answer: str) -> None:
    """The answer as the bot saved it goes under the question itself; the question loses its buttons."""
    ids = await chat_feed.batch_ids(target, "question")
    if not ids:
        return
    total = len(asked_questions(bank.load(), await db.get_artifacts(session_id)))
    shown = "пропущено" if answer == SKIPPED_ANSWER else answer
    with suppress(TelegramBadRequest):
        await target.bot.edit_message_text(
            f"{question_text(current[0], total, current[1])}\n\n✓ Ответ: {escape(shown)}",
            chat_id=target.chat.id, message_id=ids[-1], reply_markup=None)


def brief_text(survey: Survey, answers: dict[str, str], deck: str | None = None) -> str:
    """«Бриф на презентацию»: every survey point in short — the user's answers and the ones the
    analysis found in the description and files. Built by the code, no model. First — the presentation's language."""
    lines = [f"<b>{BRIEF_TITLE}</b>"]
    if deck:
        lines.append(f"<b>Язык презентации:</b> {escape(deck_name(deck))}")
    for q in survey.questions:
        answer = answers.get(q.key, SKIPPED_ANSWER).strip() or SKIPPED_ANSWER
        shown = "не указано" if answer == SKIPPED_ANSWER else answer
        lines.append(f"<b>{escape(q.label)}:</b> {escape(shown)}")
    lines.append("Если всё верно — выберите, как продолжить: «Сделать презентацию без вопросов» или "
                 "«Согласовывать ход работы». Чтобы изменить пункт — «Исправить».")
    return "\n\n".join(lines)


async def show_summary(message: Message, db: Database, bank: QuestionBank, session_id: int) -> None:
    """The brief, for a final check before the pipeline runs."""
    await db.set_waiting_for(session_id, SURVEY_CONFIRM)
    deck, _ = await deck_languages(db, session_id)
    blocks = [brief_text(bank.load(), await db.get_answers(session_id), deck)]
    chunks = split_message("\n\n".join(blocks))
    async with chat_feed.fresh(message, "brief"):  # shown again after a fix: the old brief goes
        for chunk in chunks[:-1]:
            await message.answer(chunk)
        await message.answer(chunks[-1], reply_markup=summary_keyboard)


async def resume_survey(
    message: Message, db: Database, bank: QuestionBank, session_id: int, stage: str
) -> None:
    """Repeat what the bot is waiting for at this survey stage (any stage but STAGE_DONE)."""
    if stage == STAGE_DESCRIPTION:
        await message.answer(DESCRIPTION_REQUEST)
    elif stage == STAGE_SOURCES:
        await ask_source_files(message, db, session_id)
    elif stage == STAGE_QUESTION:
        await ask_next_question(message, db, bank, session_id)
    elif stage == STAGE_SUMMARY:
        await show_summary(message, db, bank, session_id)
    elif stage == WAIT_PICTURES:
        await chat_feed.remind(message, "pictures", "Выберите кнопкой, какие изображения из материалов использовать:",
                               pictures_keyboard(len(await chat_pictures(db, session_id))))
    elif stage == WAIT_PICTURE_NUMBERS:
        await message.answer(PICTURE_NUMBERS_REQUEST)
    elif stage == STAGE_ANALYSIS and session_id in _running:
        await message.answer("Работа уже идёт, подождите немного.")
    elif stage == STAGE_ANALYSIS:
        await message.answer(ANALYSIS_FAILED, reply_markup=retry_keyboard)
    else:
        await message.answer(OUTDATED_SESSION, reply_markup=start_keyboard)


async def ask_source_files(message: Message, db: Database, session_id: int) -> None:
    await db.set_waiting_for(session_id, WAIT_SOURCES)
    await message.answer(SOURCES_REQUEST, reply_markup=sources_skip_keyboard)


@_running.handle_cancellation
async def run_analysis(
    message: Message, db: Database, bank: QuestionBank, pipeline: Pipeline, session_id: int
) -> None:
    """Find answers to the survey in the description and source data, then ask the rest one by one.
    If everything is answered, the pipeline starts right away."""
    if not chat_feed.installed():  # otherwise the wait line says it
        await message.answer("Изучаю ваше описание и исходные данные…")
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    survey = bank.load()
    artifacts = await db.get_artifacts(session_id)
    sources = await db.get_source_files(session_id)
    try:
        found, model = await presentation.analyze_survey(db, bank, pipeline, session_id)
    except LLMError as e:
        log.error("Survey analysis failed for session %d: %s", session_id, e)
        await message.answer(ANALYSIS_FAILED, reply_markup=retry_keyboard)
        return
    log.info("Survey analysis for session %d found answers to: %s", session_id, sorted(found))
    for q in survey.questions:
        if q.key in found:
            await db.save_answer(session_id, q.key, q.text, found[q.key])
    missing = [q.key for q in survey.questions if q.key not in found]
    await db.save_artifact(session_id, ASKED_QUESTIONS, json.dumps(missing, ensure_ascii=False), model)
    await ask_next_question(message, db, bank, session_id)  # with nothing to ask: the brief


async def notice_links(message: Message) -> None:
    if _LINK.search(message.text or ""):
        await message.answer(LINKS_NOTICE)


# Telegram delivers files sent together as separate updates handled concurrently;
# the lock keeps the 10-file limit and the numbering exact.
_source_files_locks = session_locks()
_user_locks = session_locks()


async def receive_source_file(
    message: Message,
    db: Database,
    files_dir: Path,
    session_id: int,
    file,
    name: str | None,
    mime_type: str | None,
    soffice: str | None = None,
) -> None:
    """Validate, download and save one source file; it is converted right away (Word and
    PowerPoint to PDF, other text formats to text), so a broken file is reported now, not
    when the pipeline runs. name=None: a Telegram photo, which has no file name; it is
    called «Фото_N.jpg». soffice: LibreOffice binary, None if it is not installed."""
    suffix = Path(name).suffix.lower() if name else ".jpg"
    convertible = soffice is not None and suffix in PDF_CONVERTIBLE
    if suffix in OLD_FORMATS and not convertible:
        await message.answer(_old_format_text(name))
        return
    if suffix not in BINARY_TYPES and suffix not in TEXT_TYPES and not convertible:
        await message.answer(
            f"Файл «{escape(name)}» не подходит. Принимаю PDF, DOCX, XLSX, PPTX, TXT, CSV, JPG, PNG и WebP."
        )
        return
    if (file.file_size or 0) > MAX_SOURCE_FILE_BYTES:
        await message.answer(f"Файл «{escape(name or 'фото')}» больше 20 МБ — такие Telegram не даёт боту скачать.")
        return
    async with _source_files_locks[session_id]:
        if await db.get_waiting_for(session_id) != WAIT_SOURCES or not await db.is_active(session_id):
            await message.answer("Приём файлов для этой презентации уже завершён.")
            return
        count = len(await db.get_source_files(session_id))
        if count >= MAX_SOURCE_FILES:
            await message.answer(
                f"Уже получено {MAX_SOURCE_FILES} файлов — больше принять не могу. Нажмите «Готово».",
                reply_markup=sources_done_keyboard,
            )
            return
        name = name or f"Фото_{count + 1}.jpg"
        folder = files_dir / str(session_id) / "sources"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{count + 1:02d}{suffix}"  # original names may clash or be unsafe on disk
        path.write_bytes((await message.bot.download(file)).read())
        mime_type = mime_type or BINARY_TYPES.get(suffix, "")
        text = None
        if convertible:
            pdf = await _to_pdf(soffice, path, name)
            if pdf is not None:
                path.unlink()
                path, mime_type = pdf, BINARY_TYPES[".pdf"]
            elif suffix in OLD_FORMATS:  # no text reader for .doc/.ppt: nothing to fall back to
                path.unlink()
                await message.answer(_old_format_text(name))
                return
        if path.suffix in TEXT_TYPES:
            try:
                text = await asyncio.to_thread(extract_text, path)
            except UnreadableFile as e:
                log.warning("Unreadable source file %s: %s", name, e)
                text = ""
            if not text:
                path.unlink()
                await message.answer(f"Не удалось прочитать текст из файла «{escape(name)}». Проверьте файл.")
                return
        from bot.source_limits import over_limit
        existing = [(f.path, f.text) for f in await db.get_source_files(session_id)]
        if (reason := over_limit(existing + [(path, text)])):
            path.unlink(missing_ok=True)
            await message.answer(f"Файл «{escape(name)}» не принят: {reason}. Больший объём — в Pro-версии. "
                                 f"{presentation.PRO_STUB}.", reply_markup=sources_done_keyboard)
            return
        await db.add_source_file(session_id, SourceFile(name, path, mime_type, text))
    await message.answer(
        f"Получен файл «{escape(name)}» ({count + 1} из {MAX_SOURCE_FILES}). "
        "Пришлите ещё или нажмите «Готово».",
        reply_markup=sources_done_keyboard,
    )


def _old_format_text(name: str) -> str:
    suffix = Path(name).suffix.lower()
    return (
        f"Формат {escape(suffix)} не поддерживается. Пересохраните файл «{escape(name)}» "
        f"в {OLD_FORMATS[suffix]} и пришлите снова."
    )


async def _to_pdf(soffice: str, path: Path, name: str) -> Path | None:
    """PDF made from a Word/PowerPoint file, so the model sees its pictures and charts;
    None if conversion failed — the caller then falls back to the file's text."""
    try:
        pdf = await convert_to_pdf(soffice, path)
    except UnreadableFile as e:
        log.warning("Could not convert %s to PDF: %s", name, e)
        return None
    if pdf.stat().st_size > MAX_SOURCE_FILE_BYTES:
        log.warning("PDF made from %s is too big (%d bytes): using its text", name, pdf.stat().st_size)
        pdf.unlink()
        return None
    return pdf


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


def miniapp_url(db) -> str:
    """Address of the Mini App when the bot runs in the pilot with it, else ""."""
    settings = getattr(db, "queue_settings", None)
    return getattr(settings, "miniapp_url", "") or ""


def with_miniapp(keyboard: InlineKeyboardMarkup, db) -> InlineKeyboardMarkup:
    """The keyboard plus «Открыть в приложении» when there is an app to move to."""
    if not miniapp_url(db):
        return keyboard
    row = [InlineKeyboardButton(text="📱 Открыть в приложении", callback_data=TO_MINIAPP)]
    return InlineKeyboardMarkup(inline_keyboard=[*keyboard.inline_keyboard, row])


def pictures_keyboard(count: int) -> InlineKeyboardMarkup:
    if count == 1:
        rows = [[InlineKeyboardButton(text="✅ Использовать", callback_data=PICTURES_ALL),
                 InlineKeyboardButton(text="🚫 Не использовать", callback_data=PICTURES_NONE)]]
    else:
        rows = [[InlineKeyboardButton(text="✅ Все", callback_data=PICTURES_ALL),
                 InlineKeyboardButton(text="🚫 Никакие", callback_data=PICTURES_NONE)],
                [InlineKeyboardButton(text="✏️ Выбрать по номерам", callback_data=PICTURES_PICK)]]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def numbered_preview(path: str, number: int) -> bytes:
    """A copy of the picture for the album, at most 1280 px, with its number in the corner;
    the picture itself is not changed."""
    from PIL import Image as PILImage, ImageDraw, ImageFont

    with PILImage.open(path) as source:
        picture = source.convert("RGB")
    picture.thumbnail((1280, 1280))
    size = max(24, min(picture.size) // 7)
    font = ImageFont.load_default(size=size)
    draw = ImageDraw.Draw(picture)
    label = str(number)
    left, top, right, bottom = draw.textbbox((0, 0), label, font=font)
    pad = size // 3
    box = (pad, pad, pad + (right - left) + 2 * pad, pad + (bottom - top) + 2 * pad)
    draw.rounded_rectangle(box, radius=pad, fill=(0, 0, 0))
    draw.text((box[0] + pad - left, box[1] + pad - top), label, font=font, fill=(255, 255, 255))
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=85)
    return out.getvalue()


async def send_album(message: Message, pictures) -> None:
    """The pictures with their numbers: one album (Telegram puts up to 10 in one)."""
    await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_PHOTO)
    files = [BufferedInputFile(await asyncio.to_thread(numbered_preview, p.path, i), filename=f"{i}.jpg")
             for i, p in enumerate(pictures, start=1)]
    if len(files) == 1:
        await message.answer_photo(files[0])
    else:
        await message.answer_media_group([InputMediaPhoto(media=f) for f in files])


async def chat_pictures(db: Database, session_id: int) -> list:
    """The pictures of the chat's album in its order; None for one no longer in the set,
    so the others keep their numbers."""
    by_key = {p.key: p for p in presentation.pool(await db.get_artifacts(session_id))}
    keys = json.loads(await db.get_artifact(session_id, CHAT_PICTURES) or "[]")
    return [by_key.get(key) for key in keys]


async def show_album(message: Message, db: Database, session_id: int) -> list:
    """The album of the step 1 pictures with numbers; remembers its order. [] if there are none."""
    pictures = presentation.pool(await db.get_artifacts(session_id))
    if pictures:
        await send_album(message, pictures)
        await db.save_artifact(session_id, CHAT_PICTURES, json.dumps([p.key for p in pictures]), model="code")
    return pictures


async def offer_pictures(message: Message, db: Database, pipeline: Pipeline, session_id: int) -> bool:
    """After the files step: take the pictures out of the files, send them and ask which to use.
    False if there are none (or taking them out failed): the survey goes on."""
    sources = await db.get_source_files(session_id)
    if not sources:
        return False
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    try:
        await presentation.refresh_source_pictures(db, session_id, Path(sources[0].path).parent.parent)
        if len(json.loads(await db.get_artifact(session_id, SOURCE_PICTURES) or "[]")) > MAX_PICTURES:
            await message.answer("Подбираю изображения из материалов по теме…")
            await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_PHOTO)
        await presentation.choose_source_pictures(db, pipeline, session_id)
        async with chat_feed.fresh(message, "album"):
            pictures = await show_album(message, db, session_id)
    except Exception:
        log.exception("Pictures of the source files not offered in session %d", session_id)
        return False
    if not pictures:
        return False
    count = len(pictures)
    found = "Нашёл в материалах " + (
        "изображение, которое можно поставить на слайд" if count == 1 else
        f"{count} {plural(count, 'изображение', 'изображения', 'изображений')}, которые можно поставить на слайды")
    over = presentation.hidden_pictures(await db.get_artifacts(session_id))["over"]
    extra = f" Отобрал по теме из {count + over}." if over else ""
    ask = "Использовать его?" if count == 1 else "Использовать их?"
    await db.set_waiting_for(session_id, WAIT_PICTURES)
    app = " Или откройте приложение: там видны все найденные изображения." if miniapp_url(db) else ""
    async with chat_feed.fresh(message, "pictures"):
        await message.answer(f"{found}.{extra}\n\n{ask} Куда — предложу в плане, там можно будет поменять.{app}",
                             reply_markup=with_miniapp(pictures_keyboard(count), db))
    return True


def parse_numbers(text: str, count: int) -> list[int]:
    """Numbers like «1 3 5», «1, 3», «2-4» → sorted list; ValueError with the reason for the user."""
    chosen = set()
    for part in re.split(r"[\s,;]+", text.strip()):
        if not part:
            continue
        found = re.fullmatch(r"(\d+)(?:[-–—](\d+))?", part)
        if not found:
            raise ValueError("Не понял номера. Напишите их цифрами через пробел, например: 1 3 5")
        first, last = sorted((int(found[1]), int(found[2] or found[1])))
        if first < 1 or last > count:
            raise ValueError(f"Номера — от 1 до {count}.")
        chosen.update(range(first, last + 1))
    if not chosen:
        raise ValueError(PICTURE_NUMBERS_REQUEST)
    return sorted(chosen)


async def choose_pictures(message: Message, db: Database, bank: QuestionBank, pipeline: Pipeline,
                          session_id: int, numbers: list[int] | None) -> None:
    """Save which album pictures to use (None: all) and go on with the survey."""
    album = await chat_pictures(db, session_id)
    keys = [p.key for p in album if p is not None]
    if numbers is None:
        use = set(keys)
    else:
        use = {album[n - 1].key for n in numbers if n <= len(album) and album[n - 1] is not None}
    await db.save_artifact(session_id, SOURCE_PICTURES_OFF, json.dumps([k for k in keys if k not in use]), model="user")
    await db.set_waiting_for(session_id, None)
    if use:  # the plan names the pictures by their numbers in the album
        await chat_feed.keep(message, "album")
    await chat_feed.sweep(message)
    if not use:
        await message.answer("Хорошо, изображения из материалов не использую.")
    elif len(use) == len(keys) and numbers is None:
        await message.answer("Хорошо, использую " + ("его." if len(keys) == 1 else "все."))
    else:
        await message.answer("Хорошо, использую " + ", ".join(map(str, numbers)) + ".")
    await run_analysis(message, db, bank, pipeline, session_id)


@_running.handle_cancellation
async def run_pipeline(
    message: Message, db: Database, bank: QuestionBank, pipeline: Pipeline, session_id: int,
    files_dir: Path | None = None, presets: PresetStore | None = None,
) -> None:
    """Run every pipeline step that has no saved result yet, in order, then show the plan.

    Intermediate results are not shown to the user. They are saved after each step,
    so after a failure the retry continues from the failed step instead of starting over.
    """
    await presentation.prepare_plan(db, bank, pipeline, session_id, chat_feed.reporter(message), files_dir)
    if files_dir is not None and presets is not None and await presentation.is_autopilot(db, session_id):
        preset = await presentation.autopilot_design(db, pipeline, presets, files_dir, session_id)
        if preset is not None:  # without prepared styles the steps are asked as usual; nothing is shown
            await continue_generation(message, db, pipeline, files_dir, session_id)
            return
    await show_plan(message, db, session_id)


def slide_keyboard(number: int, has_image: bool, photo: bool = False, deletable: bool = True) -> InlineKeyboardMarkup:
    """Buttons under slide N: «Исправить» and the picture ones; slides past MAX_SLIDES_LARGE are not
    drawn, so they get no picture buttons. photo: a photo slide made in the Mini App, its text is not edited
    here and it goes as a whole."""
    if photo:
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔄 Другое изображение", callback_data=f"{SLIDE_IMAGE_PREFIX}{number}"),
            InlineKeyboardButton(text="🗑 Убрать фото-слайд", callback_data=f"{PHOTO_SLIDE_REMOVE_PREFIX}{number}"),
        ]])
    rows = [[
        InlineKeyboardButton(text="✏️ Заголовок", callback_data=f"{SLIDE_TITLE_PREFIX}{number}"),
        InlineKeyboardButton(text="✏️ Содержание", callback_data=f"{SLIDE_CONTENT_PREFIX}{number}"),
        InlineKeyboardButton(text="Тип ▾", callback_data=f"{SLIDE_TYPE_PREFIX}{number}"),
    ]]
    if deletable:  # not the title slide
        rows.append([InlineKeyboardButton(text="✖️ Удалить слайд", callback_data=f"{SLIDE_DELETE_PREFIX}{number}")])
    if has_image:
        rows.append(
            [
                InlineKeyboardButton(text="🔄 Другое изображение", callback_data=f"{SLIDE_IMAGE_PREFIX}{number}"),
                InlineKeyboardButton(text="🗑 Без изображения", callback_data=f"{SLIDE_IMAGE_DELETE_PREFIX}{number}"),
            ]
        )
    elif number <= MAX_SLIDES_LARGE:
        rows.append(
            [InlineKeyboardButton(text="🖼 Добавить изображение", callback_data=f"{SLIDE_IMAGE_PREFIX}{number}")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def picture_line(image: UserImage, album_number: int | None, photo: bool = False) -> str:
    """What the slide card says about its picture: its number in the album and where it came from,
    or «Ваше фото» for a photo sent for this slide; the caption; why the model put it here."""
    if image.source:
        number = f" {album_number}" if album_number else ""
        line = f"Изображение{number} ({escape(short_source(image.source))})"
    else:
        line = "Ваше фото"
    line = ("📷 На весь слайд: " if photo else "📎 ") + line
    if image.caption:
        line += f" с подписью «{escape(image.caption)}»"
    if image.reason:
        line += f"\n<i>Почему здесь: {escape(image.reason)}</i>"
    return line


def slide_card(number: int, text: str, missing: list[str], image: UserImage | None,
               album_number: int | None = None) -> str:
    """Message of one plan slide: its text, the missing-data notes, its picture."""
    body = re.sub(r"^(\s*)(ЗАГОЛОВОК|ТИП|СОДЕРЖАНИЕ):", r"\1<b>\2:</b>", escape(text), flags=re.MULTILINE)
    parts = [f"<b>СЛАЙД {number}</b>\n{body}"]
    if missing:
        parts.append("⚠️ <b>Не хватает данных:</b>\n" + "\n".join(f"• {escape(note)}" for note in missing))
    if image:
        parts.append(picture_line(image, album_number, slide_fields(text).type == PHOTO_TYPE))
    return "\n\n".join(parts)


async def album_numbers(db: Database, session_id: int) -> dict[str, int]:
    """{picture path: its number in the chat's album}."""
    return {p.path: n for n, p in enumerate(await chat_pictures(db, session_id), start=1) if p is not None}


def slide_message(number: int, text: str, plan: str, image: UserImage | None, numbers: dict[str, int]):
    """(text, keyboard) of slide N's message."""
    photo = slide_fields(text).type == PHOTO_TYPE
    card = slide_card(number, text, missing_data(plan)[0].get(number, []), image,
                      numbers.get(image.path) if image else None)
    return card, slide_keyboard(number, image is not None, photo, slide_fields(text).type != "титульный")


async def finish_slide_images(message: Message, db: Database, presets: PresetStore, session_id: int) -> None:
    await db.save_artifact(session_id, SLIDE_IMAGES_DONE, "", model="user")
    await db.set_waiting_for(session_id, WAIT_STYLE_REF)
    await show_style_choice(message, presets.load())


def style_preset_keyboard(preset: Preset) -> InlineKeyboardMarkup:
    button = InlineKeyboardButton(text=f"Стиль {preset.number}", callback_data=f"{STYLE_PRESET_PREFIX}{preset.number}")
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


async def show_style_choice(message: Message, presets: list[Preset]) -> None:
    """Each prepared design as its own preview with the «Стиль N» button under it, then the
    request for a reference with «Пропустить». Without prepared designs: only that request."""
    async with chat_feed.fresh(message, "styles"):
        if not presets:
            await message.answer(STYLE_REF_REQUEST, reply_markup=style_ref_keyboard)
            return
        await message.answer(STYLE_CHOICE_INTRO)
        for preset in presets[:MAX_PRESETS_SHOWN]:
            await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_PHOTO)
            await message.answer_photo(FSInputFile(preset.preview), reply_markup=style_preset_keyboard(preset))
        await message.answer(STYLE_CHOICE_REST, reply_markup=style_ref_keyboard)


async def show_standard_styles(message: Message, presets: list[Preset]) -> None:
    """After «Выбрать стандартный»: the prepared designs only, without the reference and «Пропустить»."""
    async with chat_feed.fresh(message, "styles"):
        await message.answer(STANDARD_INTRO)
        for preset in presets[:MAX_PRESETS_SHOWN]:
            await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_PHOTO)
            await message.answer_photo(FSInputFile(preset.preview), reply_markup=style_preset_keyboard(preset))


def waiting_number(waiting_for: str | None, prefix: str) -> int | None:
    """N from a waiting_for value like "slide_photo:N", or None if it has another prefix."""
    if waiting_for and waiting_for.startswith(prefix):
        return int(waiting_for.removeprefix(prefix))
    return None


async def receive_slide_photo(message: Message, db: Database, files_dir: Path, session_id: int, number: int) -> None:
    """Save the photo for slide N (its Telegram caption is ignored), replacing the previous one,
    and ask for a caption."""
    photo = message.photo[-1]  # Telegram sends several sizes; the last one is the largest
    if (photo.file_size or 0) > MAX_IMAGE_BYTES:
        await message.answer("Фото слишком большое (больше 10 МБ). Пришлите поменьше.")
        return
    if number in photo_numbers(await db.get_artifact(session_id, PLAN.kind) or "") and (problem := photo_problem(photo.width, photo.height)):
        await message.answer(f"{problem}. Пришлите другое фото.", reply_markup=slide_cancel_keyboard)
        return
    data = (await message.bot.download(photo)).read()
    path = save_image(files_dir, session_id, f"Фото_слайд_{number:02d}", Image(data, "image/jpeg"))
    replaced = await db.get_artifact(session_id, user_image_kind(number)) is not None
    image = UserImage(str(path), photo.width, photo.height)
    await db.save_artifact(session_id, user_image_kind(number), image.to_json(), model="user")
    await db.set_waiting_for(session_id, f"{WAIT_CAPTION_PREFIX}{number}")
    await update_slide_card(message, db, session_id, number)
    await message.answer(
        f"Фото для слайда {number} {'заменено' if replaced else 'получено'}. Если хотите добавить подпись, пришлите её следующим сообщением "
        f"(до {MAX_CAPTION_CHARS} символов).",
        reply_markup=caption_keyboard,
    )


async def receive_slide_picture_number(message: Message, db: Database, session_id: int, number: int) -> None:
    """A number from the album instead of a photo for slide N: that picture goes there
    (from another slide it moves)."""
    album = await chat_pictures(db, session_id)
    try:
        if not album:
            raise ValueError(f"Пришлите фото для слайда {number}.")
        chosen = parse_numbers(message.text, len(album))
        if len(chosen) != 1:
            raise ValueError("Нужен один номер.")
        picture = album[chosen[0] - 1]
        if picture is None:
            raise ValueError("Этого изображения уже нет в наборе. Выберите другой номер или пришлите фото.")
        left = await presentation.use_picture(db, session_id, number, picture.key)
    except ValueError as e:
        await message.answer(f"{e}", reply_markup=slide_cancel_keyboard)
        return
    await db.set_waiting_for(session_id, None)
    await update_slide_card(message, db, session_id, number)
    if left is not None:
        await update_slide_card(message, db, session_id, left)
    moved = f" (со слайда {left})" if left is not None else ""
    await message.answer(f"На слайде {number} — изображение {chosen[0]}{moved}.")


async def receive_slide_field(message: Message, db: Database, session_id: int, number: int, prefix: str) -> None:
    """The new title or content of slide N: only that field changes, the slide's message is redrawn
    in place; the request and the user's text go. Empty text is refused, the slide stays."""
    await chat_feed.note_user(message, "slide_prompt")
    plan = await db.get_artifact(session_id, PLAN.kind)
    old = plan_slides(plan).get(number)
    if old is None:
        await db.set_waiting_for(session_id, None)
        await message.answer("Этого слайда уже нет в плане.")
        return
    fields = slide_fields(old)
    value = message.text.strip()
    title, content = (value, fields.content) if prefix == SLIDE_TITLE_PREFIX else (fields.title, value)
    try:
        text = compose_slide(title, fields.type, content, number)
    except SlideFormatError as e:
        name = FIELD_NAMES[prefix][1]
        reason = f"{name} не может быть пустым." if not value else f"Не получилось сохранить слайд {number}: {e}"
        with chat_feed.group("slide_prompt"):
            await message.answer(f"{reason} Пришлите текст ещё раз или нажмите «Отмена».",
                                 reply_markup=slide_cancel_keyboard)
        return
    await db.save_artifact(session_id, PLAN.kind, replace_slide(plan, number, text), model="user")
    await db.set_waiting_for(session_id, None)
    await update_slide_card(message, db, session_id, number)
    if chat_feed.installed():  # the slide changed in place: the request and the answer go
        await chat_feed.drop(message.bot, message.chat.id, "slide_prompt")
    else:
        await message.answer(f"Слайд {number} обновлён.")


async def receive_slide_edit(message: Message, db: Database, session_id: int, number: int) -> None:
    """The user's edited text of slide N: checked, put into the plan, the slide's message redrawn."""
    try:
        text = parse_slide_edit(message.text, number)
    except SlideFormatError as e:
        await message.answer(
            f"Не получилось сохранить слайд {number}: {e}\n\nИсправьте текст и пришлите ещё раз — "
            "или нажмите «Отмена».",
            reply_markup=slide_cancel_keyboard,
        )
        return
    plan = await db.get_artifact(session_id, PLAN.kind)
    await db.save_artifact(session_id, PLAN.kind, replace_slide(plan, number, text), model="user")
    await db.set_waiting_for(session_id, None)
    await update_slide_card(message, db, session_id, number)
    await message.answer(f"Слайд {number} обновлён.")


async def show_plan(message: Message, db: Database, session_id: int) -> None:
    """Each slide as its own message with its buttons, notes about the whole plan,
    then «Принять план». A plan without «СЛАЙД N» lines is shown as is."""
    plan = await db.get_artifact(session_id, PLAN.kind)
    slides = plan_slides(plan)
    if not slides:
        async with chat_feed.fresh(message, "plan"):
            for chunk in split_message(markdown_to_telegram(plan)):
                await message.answer(chunk)
        async with chat_feed.fresh(message, "plan_prompt"):
            await message.answer("Если план устраивает — «Принять план».", reply_markup=plan_keyboard)
        return
    general = missing_data(plan)[1]
    images = await load_user_images(db, session_id)
    numbers = await album_numbers(db, session_id)
    async with chat_feed.fresh(message, "plan"):  # shown again after a slide is removed: the old one goes
        await message.answer(f"<b>{escape(PLAN.title)}</b>\n\n{PLAN_INTRO}")
        ids = {}
        for number, text in slides.items():
            card, keyboard = slide_message(number, text, plan, images.get(number), numbers)
            sent = await message.answer(card, reply_markup=keyboard)
            ids[number] = sent.message_id
        await db.save_artifact(session_id, PLAN_MESSAGES, json.dumps(ids), model="user")
        if general:
            notes = "\n".join(f"• {escape(note)}" for note in general)
            await message.answer(f"⚠️ <b>Обратите внимание</b>\n\n{notes}")
    app = (" В приложении можно поставить на слайды любое из найденных изображений и поменять порядок слайдов."
           if miniapp_url(db) else "")
    async with chat_feed.fresh(message, "plan_prompt"):
        await message.answer(f"Если план устраивает — «Принять план».{app}", reply_markup=with_miniapp(plan_keyboard, db))


async def plan_messages(db: Database, session_id: int) -> dict[int, int]:
    """Message ids of the plan slides by slide number."""
    saved = await db.get_artifact(session_id, PLAN_MESSAGES)
    return {int(number): message_id for number, message_id in json.loads(saved).items()} if saved else {}


async def update_slide_card(message: Message, db: Database, session_id: int, number: int) -> None:
    """Redraw slide N's message after its text or picture changed. If it can't be edited
    (deleted by the user), the change is still saved; the reply about it is enough."""
    message_id = (await plan_messages(db, session_id)).get(number)
    plan = await db.get_artifact(session_id, PLAN.kind)
    text = plan_slides(plan).get(number)
    if message_id is None or text is None:
        return
    image = (await load_user_images(db, session_id)).get(number)
    card, keyboard = slide_message(number, text, plan, image, await album_numbers(db, session_id))
    try:
        await message.bot.edit_message_text(card, chat_id=message.chat.id, message_id=message_id, reply_markup=keyboard)
    except TelegramBadRequest as e:
        log.warning("Could not update the message of slide %d in session %d: %s", number, session_id, e)


async def plan_session(db: Database, user_id: int) -> int | None:
    """Active session whose plan is shown and not accepted yet."""
    session_id = await db.get_active_session(user_id)
    if session_id is None:
        return None
    artifacts = await db.get_artifacts(session_id)
    if PLAN.kind not in artifacts or SLIDE_IMAGES_DONE in artifacts or STYLE_REF in artifacts:
        return None
    return session_id


async def session_with_plan(callback: CallbackQuery, db: Database) -> int | None:
    """plan_session for a button under the plan, or None (stale button) after telling the user."""
    session_id = await plan_session(db, callback.from_user.id)
    if session_id is None:
        await callback.message.answer("Этот план уже неактуален.", reply_markup=start_keyboard)
    return session_id


async def receive_style_ref(
    message: Message, db: Database, pipeline: Pipeline, files_dir: Path, session_id: int, file, mime_type: str
) -> None:
    """Save the uploaded reference image (a photo or an image document) and start the background."""
    if (file.file_size or 0) > MAX_IMAGE_BYTES:
        await message.answer("Картинка слишком большая (больше 10 МБ). Пришлите поменьше.")
        return
    data = (await message.bot.download(file)).read()
    path = save_image(files_dir, session_id, "Референс", Image(data, mime_type))
    await db.save_artifact(session_id, STYLE_REF, str(path), model="user")
    await db.set_waiting_for(session_id, None)
    await chat_feed.sweep(message)
    await message.answer("Референс получен.")
    await run_design(message, db, pipeline, files_dir, session_id)


async def receive_style_document(
    message: Message, db: Database, pipeline: Pipeline, files_dir: Path, session_id: int, document
) -> None:
    """A PDF or PPTX reference: checked (a PPTX converted at once), then the background."""
    from bot.web.uploads import reference_document
    if (document.file_size or 0) > 20_000_000:
        await message.answer("Файл больше 20 МБ. Пришлите поменьше или картинку.")
        return
    await message.answer("Читаю файл…")
    data = (await message.bot.download(document)).read()
    try:
        path = await reference_document(files_dir / str(session_id), document.file_name, data)
    except ValueError as e:
        await message.answer(str(e))
        return
    await db.save_artifact(session_id, STYLE_REF, str(path), model="user")
    await db.save_artifact(session_id, "style_ref_name", document.file_name[:100], model="user")
    await db.set_waiting_for(session_id, None)
    await chat_feed.sweep(message)
    await message.answer("Референс получен.")
    await run_design(message, db, pipeline, files_dir, session_id)


@_running.handle_cancellation
async def run_design(message: Message, db: Database, pipeline: Pipeline, files_dir: Path, session_id: int) -> None:
    """Generate the first background (prompt 04) and show it with «Принять» / «Доработать по
    комментарию» / «Выбрать стандартный». The prompt fields are filled from the ТЗ once and reused on retry."""
    if not chat_feed.installed():  # otherwise the wait line says it
        await message.answer("Рисую фон и подбираю стиль слайдов…")
    await presentation.draw_background(db, pipeline, files_dir, session_id,
                                       progress=chat_feed.reporter(message) if chat_feed.installed() else None)
    await show_background_offer(message, await db.get_artifacts(session_id))


async def show_background_offer(message: Message, artifacts) -> None:
    path, caption, keyboard = background_offer(artifacts)
    async with chat_feed.fresh(message, "background"):
        await message.answer_photo(FSInputFile(path), caption=caption, reply_markup=keyboard)


def background_stage(artifacts: dict[str, str], waiting_for: str | None) -> str | None:
    """Where the session's background stands; None if there is no background yet."""
    if BACKGROUND not in artifacts:
        return None
    if BACKGROUND_ACCEPTED in artifacts:
        return BG_ACCEPTED
    if BACKGROUND_ALT in artifacts:
        return BG_CHOICE
    if waiting_for == WAIT_BACKGROUND_COMMENT:
        return BG_COMMENT
    if BACKGROUND_ATTEMPT in artifacts:
        return BG_PENDING
    return BG_OFFERED


@_running.handle_cancellation
async def run_background_change(
    message: Message, db: Database, pipeline: Pipeline, files_dir: Path, session_id: int
) -> None:
    """The one change of the background: fix the first one by the user's comment («Доработать по
    комментарию»); then show both to choose from. (ATTEMPT_REDRAW — a different background — is left
    from the earlier «Нарисовать заново»: sessions that pressed it before the update still finish.)
    """
    artifacts = await db.get_artifacts(session_id)
    if not chat_feed.installed():  # otherwise the wait line says it
        await message.answer("Готовлю новый вариант фона…")
    await presentation.draw_background(db, pipeline, files_dir, session_id, change=True,
                                       progress=chat_feed.reporter(message) if chat_feed.installed() else None)
    await show_background_choice(message, *background_pair(await db.get_artifacts(session_id)), artifacts[BACKGROUND_ATTEMPT])


async def show_background_choice(message: Message, first: Image, second: Image, attempt: str) -> None:
    second_title = "доработанный" if attempt == ATTEMPT_EDIT else "нарисованный заново"
    async with chat_feed.fresh(message, "background"):  # the first offer goes: it is variant 1 here
        await message.answer_media_group(
            [
                InputMediaPhoto(media=BufferedInputFile(first.data, "Фон_1.png"), caption="Вариант 1 — исходный"),
                InputMediaPhoto(media=BufferedInputFile(second.data, "Фон_2.png"), caption=f"Вариант 2 — {second_title}"),
            ]
        )
    async with chat_feed.fresh(message, "background_prompt"):
        await message.answer("Какой фон берём для слайдов?", reply_markup=background_choice_keyboard)


async def session_at_background(callback: CallbackQuery, db: Database, stages: set[str]) -> int | None:
    """Active session whose background is at one of `stages`, or None (stale button) after telling the user."""
    session_id = await db.get_active_session(callback.from_user.id)
    if session_id is not None:
        stage = background_stage(await db.get_artifacts(session_id), await db.get_waiting_for(session_id))
        if stage in stages:
            return session_id
    await callback.message.answer("Эта кнопка уже неактуальна.")
    return None


async def ack(callback: CallbackQuery) -> None:
    """Confirm a button press (stops the spinner on the button). Telegram accepts it only
    within a short time; a press delivered late (the bot was asleep, offline or restarting)
    must still be handled, so a refused confirmation is ignored."""
    with suppress(TelegramBadRequest):
        await callback.answer()


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Привет! Я помогу собрать презентацию по методологии PowerGuide — с редактируемым PowerPoint на выходе.\n"
        "Сначала расскажите о презентации, а я уточню то, чего не хватает.",
        reply_markup=start_keyboard,
    )


@router.callback_query(F.data == NEW_PRESENTATION)
async def on_new_presentation(callback: CallbackQuery, db: Database, bank: QuestionBank) -> None:
    async with _user_locks[callback.from_user.id]:
        if getattr(db, 'queue_settings', None):
            from bot.web.storage import cancel, Conflict
            async with db.transaction():
                previous = await db.get_active_session(callback.from_user.id)
                if previous and previous != getattr(db, 'confirm_replace_sid', None):
                    raise Conflict('Активная презентация изменилась. Повторите создание.')
                if previous:
                    await cancel(db, previous)
                session_id = await db.start_session(callback.from_user.id)
            await ask_description(callback.message, db, session_id)
            return
        previous = await db.get_active_session(callback.from_user.id)
        if previous is not None:
            await db.finish_session(previous, status="cancelled")
            await _running.cancel(previous)
        session_id = await db.start_session(callback.from_user.id)
        await ack(callback)
        await ask_description(callback.message, db, session_id)


@router.callback_query(F.data == RETRY_STEP)
async def on_retry_step(
    callback: CallbackQuery, db: Database, bank: QuestionBank, pipeline: Pipeline, files_dir: Path,
    presets: PresetStore,
) -> None:
    await ack(callback)
    session_id = await db.get_active_session(callback.from_user.id)
    if session_id is None:
        await callback.message.answer("Активной презентации нет.", reply_markup=start_keyboard)
        return
    stage = await survey_stage(db, bank.load(), session_id)
    if stage != STAGE_DONE:
        await resume_survey(callback.message, db, bank, session_id, stage)
        return
    artifacts = await db.get_artifacts(session_id)
    if BACKGROUND_ACCEPTED in artifacts:
        await continue_generation(callback.message, db, pipeline, files_dir, session_id)
    elif STYLE_REF in artifacts and BACKGROUND not in artifacts:
        await run_design(callback.message, db, pipeline, files_dir, session_id)
    elif background_stage(artifacts, await db.get_waiting_for(session_id)) == BG_PENDING:
        await run_background_change(callback.message, db, pipeline, files_dir, session_id)
    elif STYLE_REF not in artifacts and await db.get_waiting_for(session_id) is None:
        await run_pipeline(callback.message, db, bank, pipeline, session_id, files_dir, presets)
    else:
        await callback.message.answer("Повторять нечего — продолжайте с последнего сообщения бота.")


async def session_with_summary(callback: CallbackQuery, db: Database) -> int | None:
    """Active session whose answer summary waits for a button, or None (stale button)."""
    session_id = await db.get_active_session(callback.from_user.id)
    if session_id is None or await db.get_waiting_for(session_id) != SURVEY_CONFIRM:
        await callback.message.answer("Это сообщение уже неактуально.", reply_markup=start_keyboard)
        return None
    return session_id


@router.callback_query(F.data.in_({SURVEY_CONFIRM, SURVEY_AUTOPILOT}))
async def on_survey_confirm(
    callback: CallbackQuery, db: Database, bank: QuestionBank, pipeline: Pipeline, files_dir: Path,
    presets: PresetStore,
) -> None:
    await ack(callback)
    session_id = await session_with_summary(callback, db)
    if session_id is None:
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    if callback.data == SURVEY_AUTOPILOT:
        await db.save_artifact(session_id, AUTOPILOT, "", model="user")
    await db.save_artifact(session_id, SURVEY_CONFIRMED, "", model="user")
    await db.set_waiting_for(session_id, None)
    await chat_feed.keep(callback.message, "brief")
    await chat_feed.sweep(callback.message)  # questions, short answers, the files step: the brief says it all
    await run_pipeline(callback.message, db, bank, pipeline, session_id, files_dir, presets)


@router.callback_query(F.data == SURVEY_EDIT)
async def on_survey_edit(callback: CallbackQuery, db: Database, bank: QuestionBank) -> None:
    await ack(callback)
    session_id = await session_with_summary(callback, db)
    if session_id is None:
        return
    await callback.message.edit_reply_markup(reply_markup=edit_question_keyboard(bank.load().questions))


@router.callback_query(F.data == SURVEY_SHOW)
async def on_survey_show(callback: CallbackQuery, db: Database) -> None:
    await ack(callback)
    if await session_with_summary(callback, db) is None:
        return
    await callback.message.edit_reply_markup(reply_markup=summary_keyboard)


@router.callback_query(F.data.startswith(DECK_PREFIX))
async def on_deck(callback: CallbackQuery, db: Database, bank: QuestionBank) -> None:
    """«Изменить язык» under the brief: the two languages, «Другие…», a choice."""
    await ack(callback)
    session_id = await session_with_summary(callback, db)
    if session_id is None:
        return
    value = callback.data.removeprefix(DECK_PREFIX)
    deck, detected = await deck_languages(db, session_id)
    if value in ("menu", "more"):
        await callback.message.edit_reply_markup(reply_markup=deck_keyboard(deck, detected, value == "more"))
        return
    if value not in i18n.NAMES and value != i18n.AUTO:
        return
    await db.save_artifact(session_id, i18n.DECK_CHOICE, "" if value == detected else value, "user")
    await show_summary(callback.message, db, bank, session_id)


@router.callback_query(F.data == SOURCES_DONE)
async def on_sources_done(callback: CallbackQuery, db: Database, bank: QuestionBank, pipeline: Pipeline) -> None:
    await ack(callback)
    session_id = await db.get_active_session(callback.from_user.id)
    if session_id is None:
        await callback.message.answer("Активной презентации нет.", reply_markup=start_keyboard)
        return
    async with _source_files_locks[session_id]:
        if session_id is None or await db.get_waiting_for(session_id) != WAIT_SOURCES:
            await callback.message.answer("Это сообщение уже неактуально.", reply_markup=start_keyboard)
            return
        await callback.message.edit_reply_markup(reply_markup=None)
        await db.save_artifact(session_id, SOURCES_DONE, "", model="user")
        await db.set_waiting_for(session_id, None)
    await chat_feed.sweep(callback.message)
    if await offer_pictures(callback.message, db, pipeline, session_id):
        return
    await run_analysis(callback.message, db, bank, pipeline, session_id)


@router.callback_query(F.data == TO_MINIAPP)
async def on_to_miniapp(callback: CallbackQuery, db: Database) -> None:
    """Move the active presentation to the Mini App: from the album to its step 1 (the files are
    there, the choice by meaning is made at «Продолжить»), from the plan to its plan step.
    The chat then only points to the app."""
    await ack(callback)
    url = miniapp_url(db)
    session_id = await db.get_active_session(callback.from_user.id)
    if not url or session_id is None:
        await callback.message.answer("Это сообщение уже неактуально.")
        return
    from bot.web.storage import project, update_project

    button = InlineKeyboardButton(text="Открыть презентацию", web_app=WebAppInfo(url=url))
    if (await project(db, session_id))["origin"] == "miniapp":
        await callback.message.answer("Презентация уже в приложении — продолжайте там.",
                                      reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button]]))
        return
    waiting_for = await db.get_waiting_for(session_id)
    if waiting_for in (WAIT_PICTURES, WAIT_PICTURE_NUMBERS):
        count = len(await db.get_source_files(session_id))
        await db.save_artifact(session_id, SOURCES_CONFIRMED_KIND, str(count), model="user")
        stage, waiting = "sources", WAIT_SOURCES
    elif await plan_session(db, callback.from_user.id) == session_id:
        stage, waiting = "plan", None
    else:
        await callback.message.answer("Сейчас перейти в приложение нельзя — продолжите в чате.")
        return
    async with db.transaction():
        await update_project(db, session_id, origin="miniapp", stage=stage, waiting_for=waiting)
    with suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer("Презентация перенесена в приложение — продолжайте там.",
                                  reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button]]))


async def session_choosing_pictures(callback: CallbackQuery, db: Database) -> int | None:
    """Active session whose album waits for a choice, or None (stale button) after telling the user."""
    session_id = await db.get_active_session(callback.from_user.id)
    if session_id is None or await db.get_waiting_for(session_id) not in (WAIT_PICTURES, WAIT_PICTURE_NUMBERS):
        await callback.message.answer("Это сообщение уже неактуально.")
        return None
    return session_id


@router.callback_query(F.data.in_({PICTURES_ALL, PICTURES_NONE}))
async def on_pictures_choice(callback: CallbackQuery, db: Database, bank: QuestionBank, pipeline: Pipeline) -> None:
    await ack(callback)
    session_id = await session_choosing_pictures(callback, db)
    if session_id is None:
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    await choose_pictures(callback.message, db, bank, pipeline, session_id,
                          None if callback.data == PICTURES_ALL else [])


@router.callback_query(F.data == PICTURES_PICK)
async def on_pictures_pick(callback: CallbackQuery, db: Database) -> None:
    await ack(callback)
    session_id = await session_choosing_pictures(callback, db)
    if session_id is None:
        return
    await db.set_waiting_for(session_id, WAIT_PICTURE_NUMBERS)
    await callback.message.answer(PICTURE_NUMBERS_REQUEST)


@router.callback_query(F.data.startswith(SKIP_QUESTION_PREFIX))
async def on_skip_question(callback: CallbackQuery, db: Database, bank: QuestionBank) -> None:
    await ack(callback)
    session_id = await db.get_active_session(callback.from_user.id)
    key = callback.data.removeprefix(SKIP_QUESTION_PREFIX)
    current = await current_question(db, bank.load(), session_id) if session_id is not None else None
    if current is None or current[1].key != key:  # an old question's button
        await callback.message.answer("Этот вопрос уже неактуален.")
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    await db.save_answer(session_id, key, current[1].text, SKIPPED_ANSWER)
    await show_answer(callback.message, db, bank, session_id, current, SKIPPED_ANSWER)
    await ask_next_question(callback.message, db, bank, session_id)


@router.callback_query(F.data.startswith(USAGE_PREFIX))
async def on_usage(callback: CallbackQuery, db: Database, bank: QuestionBank) -> None:
    """A usage button: for a talk, for mailing, or both."""
    await ack(callback)
    session_id = await db.get_active_session(callback.from_user.id)
    current = await current_question(db, bank.load(), session_id) if session_id is not None else None
    if current is None or current[1].key != USAGE_KEY:  # an old question's button
        await callback.message.answer("Этот вопрос уже неактуален.")
        return
    value = callback.data.removeprefix(USAGE_PREFIX)
    if value not in ("0", "1", "2"):
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    choice = USAGE_CHOICES[int(value)]
    await db.save_answer(session_id, USAGE_KEY, current[1].text, choice)
    await show_answer(callback.message, db, bank, session_id, current, choice)
    if not chat_feed.installed():
        await callback.message.answer(f"Использование: {choice}.")
    await ask_next_question(callback.message, db, bank, session_id)


@router.callback_query(F.data.startswith(VOLUME_PREFIX))
async def on_volume(callback: CallbackQuery, db: Database, bank: QuestionBank) -> None:
    """A volume button. «6+ слайдов в Pro-версии» answers with the Pro stub and leaves the question open."""
    await ack(callback)
    session_id = await db.get_active_session(callback.from_user.id)
    current = await current_question(db, bank.load(), session_id) if session_id is not None else None
    if current is None or current[1].key != VOLUME_KEY:  # an old question's button
        await callback.message.answer("Этот вопрос уже неактуален.")
        return
    value = callback.data.removeprefix(VOLUME_PREFIX)
    limit = await slide_limit(db, session_id)
    choices = volume_choices(limit)
    if value == "pro":
        await callback.message.answer(
            f"{volume_pro(limit)}. {presentation.PRO_STUB}.\n\n"
            f"Сейчас выберите объём до {limit} слайдов:", reply_markup=volume_keyboard(limit))
        return
    if value not in {str(i) for i in range(len(choices))}:
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    choice = choices[int(value)]
    await db.save_answer(session_id, VOLUME_KEY, current[1].text, choice)
    await show_answer(callback.message, db, bank, session_id, current, choice)
    if not chat_feed.installed():
        await callback.message.answer(f"Объём: {choice}.")
    await ask_next_question(callback.message, db, bank, session_id)


@router.callback_query(F.data.startswith(EDIT_QUESTION_PREFIX))
async def on_edit_question(callback: CallbackQuery, db: Database, bank: QuestionBank) -> None:
    """Forget the answer and ask the question again; the summary comes back after it."""
    await ack(callback)
    session_id = await session_with_summary(callback, db)
    if session_id is None:
        return
    key = callback.data.removeprefix(EDIT_QUESTION_PREFIX)
    if key not in {q.key for q in bank.load().questions}:  # questions.yaml was edited and the question is gone
        await callback.message.answer("Такого вопроса больше нет.")
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    asked = json.loads((await db.get_artifacts(session_id)).get(ASKED_QUESTIONS) or "[]")
    if key not in asked:  # a point the analysis found: it is asked now like the others
        await db.save_artifact(session_id, ASKED_QUESTIONS, json.dumps(asked + [key], ensure_ascii=False), "user")
    await db.delete_answers(session_id, [key])
    await db.set_waiting_for(session_id, None)
    await ask_next_question(callback.message, db, bank, session_id)


@router.callback_query(F.data == PLAN_ACCEPT)
async def on_plan_accept(callback: CallbackQuery, db: Database, presets: PresetStore) -> None:
    """«Принять план»: the slide buttons go away, on to the style."""
    await ack(callback)
    session_id = await session_with_plan(callback, db)
    if session_id is None:
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    for message_id in (await plan_messages(db, session_id)).values():
        with suppress(TelegramBadRequest):  # deleted by the user, or already without buttons
            await callback.bot.edit_message_reply_markup(
                chat_id=callback.message.chat.id, message_id=message_id, reply_markup=None
            )
    await chat_feed.keep(callback.message, "plan")
    await chat_feed.sweep(callback.message)
    header = (await chat_feed.batch_ids(callback.message, "plan"))[:1]
    if header and await plan_messages(db, session_id):  # how to edit the plan is no longer needed
        with suppress(TelegramBadRequest):
            await callback.bot.edit_message_text(f"<b>{escape(PLAN.title)}</b>", chat_id=callback.message.chat.id,
                                                 message_id=header[0])
    await callback.message.answer("План принят.")
    await finish_slide_images(callback.message, db, presets, session_id)


async def plan_slide(callback: CallbackQuery, db: Database, prefix: str) -> tuple[int, int, str] | None:
    """(session, N, slide N's text) for a button under slide N, or None after telling the user."""
    session_id = await session_with_plan(callback, db)
    if session_id is None:
        return None
    number = int(callback.data.removeprefix(prefix))
    text = plan_slides(await db.get_artifact(session_id, PLAN.kind)).get(number)
    if text is None:
        await callback.message.answer("Этого слайда уже нет в плане.")
        return None
    return session_id, number, text


@router.callback_query(F.data.startswith(SLIDE_EDIT_PREFIX))
async def on_slide_edit(callback: CallbackQuery, db: Database) -> None:
    """«Исправить»: the slide's text to copy, edit and send back."""
    await ack(callback)
    found = await plan_slide(callback, db, SLIDE_EDIT_PREFIX)
    if found is None:
        return
    session_id, number, text = found
    await db.set_waiting_for(session_id, f"{SLIDE_EDIT_PREFIX}{number}")
    await callback.message.answer(
        f"Исправляем слайд {number}. Нажмите на текст ниже, чтобы скопировать его, исправьте и пришлите "
        "следующим сообщением.\n\n"
        "⚠️ Сохраните структуру: строки ЗАГОЛОВОК, ТИП и СОДЕРЖАНИЕ в этом порядке. "
        f"ТИП — один из: {', '.join(SLIDE_TYPES)}. Содержимое схемы можно описать обычным текстом.\n\n"
        f"<pre>{escape(text)}</pre>",
        reply_markup=slide_cancel_keyboard,
    )


@router.callback_query(F.data.startswith(SLIDE_TITLE_PREFIX) | F.data.startswith(SLIDE_CONTENT_PREFIX))
async def on_slide_field(callback: CallbackQuery, db: Database) -> None:
    """«Заголовок» / «Содержание»: the current text to copy, the new one is awaited."""
    await ack(callback)
    prefix = SLIDE_TITLE_PREFIX if callback.data.startswith(SLIDE_TITLE_PREFIX) else SLIDE_CONTENT_PREFIX
    found = await plan_slide(callback, db, prefix)
    if found is None:
        return
    session_id, number, text = found
    fields = slide_fields(text)
    current = fields.title if prefix == SLIDE_TITLE_PREFIX else fields.content
    name = FIELD_NAMES[prefix][0]
    await db.set_waiting_for(session_id, f"{prefix}{number}")
    rows = []
    request = f"Пришлите новый {name} слайда {number}."
    if current and len(current) <= COPY_TEXT_MAX:
        rows.append([InlineKeyboardButton(text="📋 Скопировать текущий",
                                          copy_text=CopyTextButton(text=current))])
    elif current:
        request += f" Нажмите на текст ниже, чтобы скопировать его и исправить.\n\n<pre>{escape(current)}</pre>"
    rows.append([InlineKeyboardButton(text="Отмена", callback_data=SLIDE_ACTION_CANCEL)])
    async with chat_feed.fresh(callback.message, "slide_prompt"):
        await callback.message.answer(request, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith(SLIDE_TYPE_PREFIX))
async def on_slide_type(callback: CallbackQuery, db: Database) -> None:
    """«Тип ▾»: the slide's buttons become the list of types, the current one marked."""
    await ack(callback)
    found = await plan_slide(callback, db, SLIDE_TYPE_PREFIX)
    if found is None:
        return
    _, number, text = found
    current = slide_fields(text).type
    buttons = [InlineKeyboardButton(text=("✓ " if kind == current else "") + kind,
                                    callback_data=f"{SLIDE_SET_TYPE_PREFIX}{number}:{i}")
               for i, kind in enumerate(SLIDE_TYPES)]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(text="← Назад", callback_data=f"{SLIDE_TYPE_BACK_PREFIX}{number}")])
    with suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith(SLIDE_SET_TYPE_PREFIX))
async def on_slide_set_type(callback: CallbackQuery, db: Database) -> None:
    """A type from the list: the slide's message shows it, its buttons come back."""
    await ack(callback)
    session_id = await session_with_plan(callback, db)
    if session_id is None:
        return
    number, index = (int(x) for x in callback.data.removeprefix(SLIDE_SET_TYPE_PREFIX).split(":"))
    plan = await db.get_artifact(session_id, PLAN.kind)
    text = plan_slides(plan).get(number)
    if text is None or not 0 <= index < len(SLIDE_TYPES):
        await callback.message.answer("Этого слайда уже нет в плане.")
        return
    fields = slide_fields(text)
    try:
        new = compose_slide(fields.title, SLIDE_TYPES[index], fields.content, number)
    except SlideFormatError as e:  # a slide the model wrote without a title: the title first
        await callback.message.answer(f"Не получилось сменить тип слайда {number}: {e} "
                                      "Сначала исправьте заголовок или содержание.")
        return
    await db.save_artifact(session_id, PLAN.kind, replace_slide(plan, number, new), model="user")
    await update_slide_card(callback.message, db, session_id, number)


@router.callback_query(F.data.startswith(SLIDE_TYPE_BACK_PREFIX))
async def on_slide_type_back(callback: CallbackQuery, db: Database) -> None:
    await ack(callback)
    session_id = await session_with_plan(callback, db)
    if session_id is not None:
        await update_slide_card(callback.message, db, session_id, int(callback.data.removeprefix(SLIDE_TYPE_BACK_PREFIX)))


@router.callback_query(F.data.startswith(SLIDE_IMAGE_PREFIX))
async def on_slide_image(callback: CallbackQuery, db: Database) -> None:
    """«Добавить изображение» / «Другое изображение»: wait for a number from the album or a photo.
    The album is sent here if the chat has not shown it (the plan was made in the Mini App)."""
    await ack(callback)
    found = await plan_slide(callback, db, SLIDE_IMAGE_PREFIX)
    if found is None:
        return
    session_id, number, _ = found
    album = [p for p in await chat_pictures(db, session_id) if p is not None]
    if not album:
        album = await show_album(callback.message, db, session_id)
    await db.set_waiting_for(session_id, f"{WAIT_SLIDE_PHOTO_PREFIX}{number}")
    replace = await db.get_artifact(session_id, user_image_kind(number)) is not None
    photo = "новое фото" if replace else "фото"
    if album:
        count = len(await chat_pictures(db, session_id))
        text = f"Для слайда {number} пришлите номер изображения из альбома выше (от 1 до {count}) или {photo}."
    else:
        text = f"Пришлите {photo} для слайда {number}."
    if replace:
        text += " Оно заменит текущее."
    await callback.message.answer(text, reply_markup=slide_cancel_keyboard)


@router.callback_query(F.data.startswith(SLIDE_IMAGE_DELETE_PREFIX))
async def on_slide_image_delete(callback: CallbackQuery, db: Database) -> None:
    await ack(callback)
    found = await plan_slide(callback, db, SLIDE_IMAGE_DELETE_PREFIX)
    if found is None:
        return
    session_id, number, _ = found
    if await db.get_artifact(session_id, user_image_kind(number)) is None:
        await callback.message.answer(f"У слайда {number} нет изображения.")
        return
    if number in photo_numbers(await db.get_artifact(session_id, PLAN.kind)):
        await callback.message.answer(f"Слайд {number} — фото-слайд: его можно только убрать целиком.")
        return
    await db.delete_artifact(session_id, user_image_kind(number))
    waiting_for = await db.get_waiting_for(session_id)
    if number in (waiting_number(waiting_for, WAIT_CAPTION_PREFIX), waiting_number(waiting_for, WAIT_SLIDE_PHOTO_PREFIX)):
        await db.set_waiting_for(session_id, None)
    await update_slide_card(callback.message, db, session_id, number)
    await callback.message.answer(f"Изображение со слайда {number} убрано.")


@router.callback_query(F.data.startswith(PHOTO_SLIDE_REMOVE_PREFIX))
async def on_photo_slide_remove(callback: CallbackQuery, db: Database) -> None:
    """«Убрать фото-слайд»: the slides after it move up, so the whole plan is shown again."""
    await ack(callback)
    found = await plan_slide(callback, db, PHOTO_SLIDE_REMOVE_PREFIX)
    if found is None:
        return
    session_id, number, _ = found
    try:
        await presentation.remove_photo_slide(db, session_id, number)
    except ValueError as e:
        await callback.message.answer(f"{e}")
        return
    await db.set_waiting_for(session_id, None)
    await callback.message.answer(f"Фото-слайд {number} убран. План с новой нумерацией:")
    await show_plan(callback.message, db, session_id)


@router.callback_query(F.data.startswith(SLIDE_DELETE_PREFIX))
async def on_slide_delete(callback: CallbackQuery, db: Database) -> None:
    """«Удалить слайд»: asks to confirm, the slide's text is lost."""
    await ack(callback)
    found = await plan_slide(callback, db, SLIDE_DELETE_PREFIX)
    if found is None:
        return
    _, number, text = found
    await callback.message.answer(
        f"Удалить слайд {number} «{escape(slide_fields(text).title)}» из плана? Его текст и изображение уйдут "
        "из плана, слайды после него сдвинутся.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Да, удалить", callback_data=f"{SLIDE_DELETE_YES_PREFIX}{number}"),
            InlineKeyboardButton(text="Отмена", callback_data=SLIDE_DELETE_NO),
        ]]),
    )


@router.callback_query(F.data == SLIDE_DELETE_NO)
async def on_slide_delete_no(callback: CallbackQuery) -> None:
    await ack(callback)
    with suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer("Слайд не удалён.")


@router.callback_query(F.data.startswith(SLIDE_DELETE_YES_PREFIX))
async def on_slide_delete_yes(callback: CallbackQuery, db: Database) -> None:
    """The slide is deleted: the slides after it move up, so the whole plan is shown again."""
    await ack(callback)
    found = await plan_slide(callback, db, SLIDE_DELETE_YES_PREFIX)
    if found is None:
        return
    session_id, number, _ = found
    try:
        await presentation.delete_slide(db, session_id, number)
    except ValueError as e:
        await callback.message.answer(f"{e}")
        return
    await db.set_waiting_for(session_id, None)
    with suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(f"Слайд {number} удалён. План с новой нумерацией:")
    await show_plan(callback.message, db, session_id)


@router.callback_query(F.data == SLIDE_ACTION_CANCEL)
async def on_slide_action_cancel(callback: CallbackQuery, db: Database) -> None:
    """«Отмена» while a slide's new text or photo is awaited."""
    await ack(callback)
    session_id = await plan_session(db, callback.from_user.id)
    waiting_for = await db.get_waiting_for(session_id) if session_id is not None else None
    if not (waiting_for and waiting_for.startswith((*TEXT_EDIT_PREFIXES, WAIT_SLIDE_PHOTO_PREFIX))):
        await callback.message.answer("Эта кнопка уже неактуальна.")
        return
    await db.set_waiting_for(session_id, None)
    if waiting_for.startswith(tuple(FIELD_NAMES)) and chat_feed.installed():
        await chat_feed.drop(callback.bot, callback.message.chat.id, "slide_prompt")
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(f"Отменено. {PLAN_REMINDER}")


@router.callback_query(F.data == CAPTION_SKIP)
async def on_caption_skip(callback: CallbackQuery, db: Database) -> None:
    await ack(callback)
    session_id = await plan_session(db, callback.from_user.id)
    waiting_for = await db.get_waiting_for(session_id) if session_id is not None else None
    number = waiting_number(waiting_for, WAIT_CAPTION_PREFIX)
    if number is None:
        await callback.message.answer("Эта кнопка уже неактуальна.")
        return
    await db.set_waiting_for(session_id, None)
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(f"Фото для слайда {number} добавлено без подписи.")


@router.callback_query(F.data == STYLE_REF_SKIP)
async def on_style_ref_skip(
    callback: CallbackQuery, db: Database, pipeline: Pipeline, files_dir: Path
) -> None:
    await ack(callback)
    session_id = await db.get_active_session(callback.from_user.id)
    if session_id is None or await db.get_waiting_for(session_id) != WAIT_STYLE_REF:
        await callback.message.answer("Это сообщение уже неактуально.", reply_markup=start_keyboard)
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    await db.save_artifact(session_id, STYLE_REF, "", model="user")
    await db.set_waiting_for(session_id, None)
    await chat_feed.sweep(callback.message)
    await run_design(callback.message, db, pipeline, files_dir, session_id)


@router.callback_query(F.data.startswith(STYLE_PRESET_PREFIX))
async def on_style_preset(
    callback: CallbackQuery, db: Database, pipeline: Pipeline, files_dir: Path, presets: PresetStore
) -> None:
    """«Стиль N»: the prepared design replaces the reference, the background (04) and the style (05);
    the background counts as accepted, then the generation mode is chosen."""
    await ack(callback)
    session_id = await db.get_active_session(callback.from_user.id)
    if session_id is None or await db.get_waiting_for(session_id) not in (WAIT_STYLE_REF, WAIT_STYLE_PRESET):
        await callback.message.answer("Это сообщение уже неактуально.", reply_markup=start_keyboard)
        return
    preset = presets.get(int(callback.data.removeprefix(STYLE_PRESET_PREFIX)))
    if preset is None:
        await callback.message.answer("Этого стиля больше нет. Выберите другой или пришлите свою картинку.")
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    path = save_image(files_dir, session_id, "Фон", load_image(str(preset.background)))
    # The waiting state is cleared last: if saving stops halfway, the button still works.
    await db.save_artifact(session_id, STYLE, preset.style, model=f"preset:{preset.number}")
    await db.save_artifact(session_id, BACKGROUND, str(path), model=f"preset:{preset.number}")
    await db.save_artifact(session_id, STYLE_REF, "", model="user")
    await db.save_artifact(session_id, STYLE_PRESET, str(preset.number), model="user")
    await db.save_artifact(session_id, BACKGROUND_ACCEPTED, "", model="user")
    await db.set_waiting_for(session_id, None)
    await chat_feed.keep(callback.message, message_ids=[callback.message.message_id])  # the chosen style stays
    await chat_feed.sweep(callback.message)
    await callback.message.answer(f"Выбран стиль {preset.number}.")
    await continue_generation(callback.message, db, pipeline, files_dir, session_id)


@router.callback_query(F.data == BACKGROUND_ACCEPT)
async def on_background_accept(
    callback: CallbackQuery, db: Database, pipeline: Pipeline, files_dir: Path
) -> None:
    """Accept the first background: under it, while the comment is awaited, or after the change failed."""
    await ack(callback)
    session_id = await session_at_background(callback, db, {BG_OFFERED, BG_COMMENT, BG_PENDING})
    if session_id is None:
        return
    if session_id in _running:  # the second background is being drawn right now
        await callback.message.answer("Работа уже идёт, подождите немного.")
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    await db.set_waiting_for(session_id, None)
    await db.save_artifact(session_id, BACKGROUND_ACCEPTED, "", model="user")
    await chat_feed.keep(callback.message, "background")
    await chat_feed.sweep(callback.message)
    await continue_generation(callback.message, db, pipeline, files_dir, session_id)


@router.callback_query(F.data == BACKGROUND_EDIT)
async def on_background_edit(callback: CallbackQuery, db: Database) -> None:
    await ack(callback)
    session_id = await session_at_background(callback, db, {BG_OFFERED})
    if session_id is None:
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    await db.save_artifact(session_id, BACKGROUND_ATTEMPT, ATTEMPT_EDIT, model="user")
    await db.set_waiting_for(session_id, WAIT_BACKGROUND_COMMENT)
    await callback.message.answer(BACKGROUND_COMMENT_REQUEST)


@router.callback_query(F.data == BACKGROUND_REDRAW)
async def on_background_redraw(
    callback: CallbackQuery, db: Database, pipeline: Pipeline, files_dir: Path
) -> None:
    """«Нарисовать заново» (after the change; also under first backgrounds sent before the update):
    the Pro version, nothing is drawn."""
    await ack(callback)
    session_id = await session_at_background(callback, db, {BG_OFFERED, BG_CHOICE})
    if session_id is None:
        return
    await callback.message.answer(f"Новый фон с нуля — в Pro-версии. {presentation.PRO_STUB}.")


async def drawing(db: Database, session_id: int) -> bool:
    """A background is being drawn: here, or by the queue worker on the server."""
    if session_id in _running:
        return True
    if getattr(db, 'queue_settings', None):
        from bot.web.storage import latest_job
        job = await latest_job(db, session_id)
        return bool(job and job['status'] in ('queued', 'running'))
    return False


@router.callback_query(F.data == BACKGROUND_STANDARD)
async def on_background_standard(callback: CallbackQuery, db: Database, presets: PresetStore) -> None:
    """«Выбрать стандартный»: the drawn background and its style are dropped, only styles 1–6 are offered."""
    await ack(callback)
    session_id = await session_at_background(callback, db, {BG_OFFERED, BG_COMMENT, BG_PENDING, BG_CHOICE})
    if session_id is None:
        return
    if await drawing(db, session_id):  # the second background is being drawn right now
        await callback.message.answer("Работа уже идёт, подождите немного.")
        return
    available = presets.load()
    if not available:
        await callback.message.answer("Готовых стилей сейчас нет. Выберите фон кнопками выше.")
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    await presentation.to_standard_styles(db, session_id)
    await chat_feed.sweep(callback.message)  # the drawn background is dropped: its messages go too
    await db.set_waiting_for(session_id, WAIT_STYLE_PRESET)
    await show_standard_styles(callback.message, available)


@router.callback_query(F.data.startswith(BACKGROUND_PICK_PREFIX))
async def on_background_pick(
    callback: CallbackQuery, db: Database, pipeline: Pipeline, files_dir: Path
) -> None:
    await ack(callback)
    session_id = await session_at_background(callback, db, {BG_CHOICE})
    if session_id is None:
        return
    choice = callback.data.removeprefix(BACKGROUND_PICK_PREFIX)
    await callback.message.edit_reply_markup(reply_markup=None)
    await db.save_artifact(session_id, BACKGROUND_CHOICE, choice, model="user")
    await db.save_artifact(session_id, BACKGROUND_ACCEPTED, "", model="user")
    variants = await chat_feed.batch_ids(callback.message, "background")  # the album: variant 1, variant 2
    if len(variants) == 2:
        await chat_feed.keep(callback.message, message_ids=[variants[int(choice) - 1]])
    await chat_feed.sweep(callback.message)  # the other variant and the question go
    await callback.message.answer(f"Беру вариант {choice}.")
    await continue_generation(callback.message, db, pipeline, files_dir, session_id)


def unexpected_file_text(waiting_for: str | None) -> str:
    if waiting_for == WAIT_DESCRIPTION:
        return "Сначала опишите презентацию текстом — файлы можно будет прислать на следующем шаге."
    if waiting_for == WAIT_BACKGROUND_COMMENT:
        return "Напишите, что понравилось и что нет, текстом."
    if waiting_for == WAIT_STYLE_PRESET:
        return STANDARD_INTRO
    if waiting_for in (WAIT_PICTURES, WAIT_PICTURE_NUMBERS):
        return ("Приём файлов завершён. Своё фото можно будет поставить на нужный слайд в плане. "
                "Сейчас выберите, какие изображения из материалов использовать.")
    return "Сейчас я не жду файлов."


@router.message(F.photo)
async def on_photo(message: Message, db: Database, pipeline: Pipeline, files_dir: Path) -> None:
    session_id = await db.get_active_session(message.from_user.id)
    waiting_for = await db.get_waiting_for(session_id) if session_id is not None else None
    if waiting_for == WAIT_SOURCES:
        await receive_source_file(message, db, files_dir, session_id, message.photo[-1], None, "image/jpeg")
        return
    number = waiting_number(waiting_for, WAIT_SLIDE_PHOTO_PREFIX)
    if number is not None:
        await receive_slide_photo(message, db, files_dir, session_id, number)
        return
    if waiting_number(waiting_for, WAIT_CAPTION_PREFIX) is not None:
        await message.answer(
            "Пришлите подпись текстом или нажмите «Продолжить без подписи».", reply_markup=caption_keyboard
        )
        return
    edit_for = next((n for prefix in TEXT_EDIT_PREFIXES if (n := waiting_number(waiting_for, prefix)) is not None), None)
    if edit_for is not None:
        await message.answer(
            f"Сейчас я жду исправленный текст слайда {edit_for}. Чтобы добавить фото, нажмите «Отмена», "
            "а потом «Добавить изображение» под слайдом.",
            reply_markup=slide_cancel_keyboard,
        )
        return
    if waiting_for is None and await plan_session(db, message.from_user.id) is not None:
        await message.answer("Чтобы добавить фото, нажмите «Добавить изображение» под нужным слайдом.")
        return
    if waiting_for != WAIT_STYLE_REF:
        await message.answer(unexpected_file_text(waiting_for))
        return
    # Telegram sends a photo in several sizes; the last one is the largest. Photos are always JPEG.
    await receive_style_ref(message, db, pipeline, files_dir, session_id, message.photo[-1], "image/jpeg")


@router.message(F.document)
async def on_document(
    message: Message, db: Database, pipeline: Pipeline, files_dir: Path, soffice: str | None = None
) -> None:
    session_id = await db.get_active_session(message.from_user.id)
    waiting_for = await db.get_waiting_for(session_id) if session_id is not None else None
    if waiting_number(waiting_for, WAIT_SLIDE_PHOTO_PREFIX) is not None:
        await message.answer("Пришлите изображение как фото, а не файлом.")
        return
    if waiting_for == WAIT_STYLE_REF:
        # An image sent "as a file" keeps full quality; accept it like a photo.
        mime_type = message.document.mime_type or ""
        name = message.document.file_name or ""
        if Path(name).suffix.lower() in (".pdf", ".pptx"):
            await receive_style_document(message, db, pipeline, files_dir, session_id, message.document)
            return
        if mime_type not in IMAGE_EXTENSIONS:
            await message.answer("Пришлите картинку (JPG, PNG, WebP) или файл PDF / PowerPoint (.pptx).")
            return
        await receive_style_ref(message, db, pipeline, files_dir, session_id, message.document, mime_type)
        return
    if waiting_for == WAIT_SOURCES:
        document = message.document
        name = document.file_name or f"Файл_{document.file_unique_id}"
        await receive_source_file(message, db, files_dir, session_id, document, name, document.mime_type, soffice)
        return
    await message.answer(unexpected_file_text(waiting_for))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, db: Database) -> None:
    async with _user_locks[message.from_user.id]:
        session_id = await db.get_active_session(message.from_user.id)
        if session_id is None:
            await message.answer("Активной презентации нет.", reply_markup=start_keyboard)
            return
        if getattr(db, 'queue_settings', None):
            from bot.web.storage import cancel
            async with db.transaction():
                await cancel(db, session_id)
        else:
            await db.finish_session(session_id, status="cancelled")
        await _running.cancel(session_id)
        await message.answer("Презентация отменена.", reply_markup=start_keyboard)


@router.message(Command("codes", "codes6", "codes10", "codes_list", "stats"))
async def cmd_codes(message: Message, db: Database) -> None:
    """Invite codes from the chat: only for PILOT_CODE_ADMIN_IDS; anyone else's /codes is ordinary text."""
    from aiogram.dispatcher.event.bases import SkipHandler
    from bot.web import code_commands
    if message.from_user.id not in code_commands.code_admin_ids():
        raise SkipHandler
    command, _, args = (message.text or '').partition(' ')
    try:
        if command.split('@')[0] == '/stats':  # how people use the service: /stats [days], 7 by default
            from bot.web.stats import stats_text
            texts = [await stats_text(db, int(args.strip() or 7))]
        elif command.split('@')[0] == '/codes_list':
            texts = [await code_commands.list_text(db, args.strip())]
        else:
            me = await message.bot.me()
            texts = await code_commands.create_messages(db, command, args, me.username, os.getenv('MINIAPP_URL', ''))
    except ValueError as error:
        texts = [str(error)]
    for text in texts:  # an invitation is one message, to forward as it is
        for start in range(0, len(text), 4000):
            await message.answer(text[start:start + 4000], disable_web_page_preview=True)


@router.message(F.text)
async def on_answer(
    message: Message, db: Database, bank: QuestionBank, pipeline: Pipeline, files_dir: Path, presets: PresetStore
) -> None:
    session_id = await db.get_active_session(message.from_user.id)
    if session_id is None:
        await message.answer("Нажми «Новая презентация», чтобы начать.", reply_markup=start_keyboard)
        return
    waiting_for = await db.get_waiting_for(session_id)
    edit_for = waiting_number(waiting_for, SLIDE_EDIT_PREFIX)
    if edit_for is not None:
        await receive_slide_edit(message, db, session_id, edit_for)
        return
    for prefix in FIELD_NAMES:
        field_for = waiting_number(waiting_for, prefix)
        if field_for is not None:
            await receive_slide_field(message, db, session_id, field_for, prefix)
            return
    if waiting_for == WAIT_STYLE_REF:
        if presets.load():
            text = "Выберите стиль кнопкой под картинкой выше, пришлите картинку-референс или нажмите «Пропустить»."
        else:
            text = "Пришлите картинку-референс или нажмите «Пропустить»."
        await chat_feed.remind(message, "styles", text, style_ref_keyboard)
        return
    if waiting_for == WAIT_STYLE_PRESET:
        await chat_feed.remind(message, "styles", STANDARD_INTRO)
        return
    caption_for = waiting_number(waiting_for, WAIT_CAPTION_PREFIX)
    if caption_for is not None:
        caption = message.text.strip()
        if len(caption) > MAX_CAPTION_CHARS:
            await message.answer(
                f"Подпись слишком длинная: {len(caption)} символов, можно до {MAX_CAPTION_CHARS}. "
                "Сократите, пожалуйста.",
                reply_markup=caption_keyboard,
            )
            return
        image = UserImage.from_json(await db.get_artifact(session_id, user_image_kind(caption_for)))
        image = dataclasses.replace(image, caption=caption)  # source, fit and reason stay
        await db.save_artifact(session_id, user_image_kind(caption_for), image.to_json(), model="user")
        await db.set_waiting_for(session_id, None)
        await update_slide_card(message, db, session_id, caption_for)
        await message.answer("Подпись сохранена.")
        return
    photo_for = waiting_number(waiting_for, WAIT_SLIDE_PHOTO_PREFIX)
    if photo_for is not None:
        await receive_slide_picture_number(message, db, session_id, photo_for)
        return
    if waiting_for == WAIT_PICTURES:
        count = len(await chat_pictures(db, session_id))
        await chat_feed.remind(message, "pictures", "Выберите кнопкой, какие изображения из материалов использовать:",
                               pictures_keyboard(count))
        return
    if waiting_for == WAIT_PICTURE_NUMBERS:
        try:
            numbers = parse_numbers(message.text, len(await chat_pictures(db, session_id)))
        except ValueError as e:
            await message.answer(f"{e}")
            return
        await choose_pictures(message, db, bank, pipeline, session_id, numbers)
        return
    if waiting_for == WAIT_BACKGROUND_COMMENT:
        await db.save_artifact(session_id, BACKGROUND_COMMENT, message.text.strip(), model="user")
        await db.set_waiting_for(session_id, None)
        await run_background_change(message, db, pipeline, files_dir, session_id)
        return
    if waiting_for == WAIT_DESCRIPTION:
        await notice_links(message)
        await db.save_artifact(session_id, DESCRIPTION, message.text.strip(), model="user")
        await ask_source_files(message, db, session_id)
        return
    if waiting_for == WAIT_SOURCES:
        await notice_links(message)
        note = await db.get_artifact(session_id, SOURCES_NOTE)
        text = message.text.strip() if not note else f"{note}\n\n{message.text.strip()}"
        await db.save_artifact(session_id, SOURCES_NOTE, text, model="user")
        await message.answer(
            "Записал. Пришлите ещё файлы или текст — или нажмите «Готово».", reply_markup=sources_done_keyboard
        )
        return
    if waiting_for == SURVEY_CONFIRM:
        await chat_feed.remind(message, "brief", "Проверьте бриф выше и нажмите кнопку:", summary_keyboard)
        return
    artifacts = await db.get_artifacts(session_id)
    if BACKGROUND_ACCEPTED in artifacts:
        # Slides are being drawn, or the previous attempt failed: continue.
        await continue_generation(message, db, pipeline, files_dir, session_id)
        return
    stage = background_stage(artifacts, waiting_for)
    if stage == BG_CHOICE:
        await chat_feed.remind(message, "background_prompt", "Выберите фон выше:", background_choice_keyboard)
        return
    if stage == BG_PENDING:
        # The second background is being drawn, or the previous attempt failed: continue.
        await run_background_change(message, db, pipeline, files_dir, session_id)
        return
    if stage == BG_OFFERED:
        await chat_feed.remind(message, "background", "Посмотрите фон выше и нажмите кнопку:", background_keyboard)
        return
    if STYLE_REF in artifacts:
        # Plan accepted but there is no background yet: the previous attempt failed.
        await run_design(message, db, pipeline, files_dir, session_id)
        return
    if PLAN.kind in artifacts:
        await chat_feed.remind(message, "plan_prompt", PLAN_REMINDER, plan_keyboard)
        return
    survey = bank.load()
    stage = await survey_stage(db, survey, session_id)
    if stage == STAGE_DONE:
        # Answers confirmed but the pipeline hasn't finished (e.g. the model failed earlier).
        await run_pipeline(message, db, bank, pipeline, session_id, files_dir, presets)
        return
    current = await current_question(db, survey, session_id) if stage == STAGE_QUESTION else None
    if current is None:
        await resume_survey(message, db, bank, session_id, stage)
        return
    await chat_feed.note_user(message)  # a short answer: goes when the brief is confirmed
    await notice_links(message)
    q = current[1]
    answer = message.text.strip()
    if q.key == VOLUME_KEY:  # a button's text, or a number of slides; otherwise the buttons again
        limit = await slide_limit(db, session_id)
        choice = volume_choice(answer, limit)
        if choice is None:
            await chat_feed.remind(message, "question", "Выберите объём кнопкой:", volume_keyboard(limit))
            return
        answer = choice
    if q.key == USAGE_KEY:  # a button's text or clear words; otherwise the buttons again
        choice = usage_choice(answer)
        if choice is None:
            await chat_feed.remind(message, "question", "Выберите кнопкой, как будет использоваться презентация:",
                                   usage_keyboard(q))
            return
        answer = choice
    await db.save_answer(session_id, q.key, q.text, answer)
    await show_answer(message, db, bank, session_id, current, answer)
    if chat_feed.installed():  # the answer is under the question now
        with suppress(TelegramBadRequest):
            await message.delete()
    await ask_next_question(message, db, bank, session_id)


@router.message()
async def on_other(message: Message) -> None:
    await message.answer("Пока я понимаю только текстовые ответы.")
