import json
import logging
import math
import re
from dataclasses import dataclass
from pathlib import Path

from google.genai import types
from pydantic import BaseModel, TypeAdapter, ValidationError

from bot.llm import Image, ImageLLM, LLMError, TextLLM
from bot import i18n
from bot.plan import (PICTURE_MAX_WORDS, PICTURE_MAX_WORDS_READING, keep_slides, normalize_plan, only_plan, picture_slides,
                      plan_slides, slide_fields, title_slide)
from bot.questions import Survey
from bot.search import SearchResult, WebSearch
from bot.sources import SourceFile
from bot.textcheck import TextIssue, compare, confirmed, expected_text
from bot.user_images import UserImage, hex_color

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Step:
    kind: str  # artifact kind in the DB
    prompt: str  # prompt file name in prompts_dir, without .md
    title: str  # shown to the user
    filename: str  # name of the file sent to the user


TZ = Step("tz", "01_tz", "Техническое задание", "ТЗ_на_презентацию.txt")
DATA = Step("data", "02_data", "Структура данных", "Структура_данных.txt")
PLAN = Step("plan", "03-1_plan", "План презентации", "План_презентации.txt")

# Executed in this order; each step can use the artifacts of the previous ones.
STEPS = [TZ, DATA, PLAN]

# Stage А (survey). Artifact kinds:
DESCRIPTION = "description"  # the user's free-form description of the presentation
SOURCES_NOTE = "sources_note"  # what the user wrote about the source data instead of (or with) files
# JSON list of question keys the analysis found no answer to: the bot asks them one by one.
ASKED_QUESTIONS = "asked_questions"
SURVEY_CONFIRMED = "survey_confirmed"  # marker: answers confirmed (or nothing had to be asked)
SURVEY_ANALYSIS_PROMPT = "00_survey_analysis"
TITLE_PROMPT = "00a_title"  # the presentation's name from the author's idea
NEW_TITLE = "Новая презентация"  # shown until the name is made
MAX_TITLE = 80
SKIPPED_ANSWER = "Не указано"  # saved when the user presses «Пропустить / Не знаю»

# Web search results for DATA, saved so a retry doesn't spend search credits again.
# Empty string = search done (or unavailable) and found nothing.
SOURCES = "sources"

SEARCH_QUERIES_PROMPT = "02a_search_queries"
PLAN_CHECK_PROMPT = "03-2_plan_check"  # run right after 03-1, inside the PLAN step
PICTURES_PROMPT = "03-3_source_pictures"  # pictures from the source files placed on plan slides
CHOOSE_PICTURES_PROMPT = "03-4_choose_pictures"  # which found pictures fit the topic (before the plan)
CHOOSE_STYLE_PROMPT = "03-5_choose_style"  # «без вопросов»: the prepared style closest by colour and meaning
AUTOPILOT = "autopilot"  # marker: «Сделать презентацию без вопросов» — the bot takes the steps' choices itself
SOURCE_PICTURES = "source_pictures"  # artifact: JSON list of SourcePicture taken from the sources (candidates)
# artifact: JSON {"for": what it was chosen for, "keys": [SourcePicture.key]}: the candidates chosen by meaning
SOURCE_PICTURES_CHOSEN = "source_pictures_chosen"
PICTURE_PLACEMENTS = "picture_placements"  # artifact: JSON of the model's placements; marks the stage done
# The pictures are taken out on step 1, when a file is added or removed, so the user sees them there.
SOURCE_PICTURES_FOR = "source_pictures_for"  # artifact: which source files SOURCE_PICTURES came from
SOURCE_PICTURES_HIDDEN = "source_pictures_hidden"  # artifact: JSON {dropped, over, unread}: how many are not shown and why
SOURCE_PICTURES_OFF = "source_pictures_off"  # artifact: JSON list of SourcePicture.key the user turned off
OWN_PICTURES = "own_pictures"  # artifact: JSON list of SourcePicture the user added on step 1, for any slide
MAX_OWN_PICTURES = 6  # = source_images.MAX_PICTURES: the whole set of step 1
MAX_PLACED_PICTURES = 4  # per presentation; the model usually places fewer
# Gemini accepts up to 20 MB inside one request; bigger sets of files go through the File API.
INLINE_FILES_LIMIT = 15_000_000

# Stage Б (design). Artifact kinds:
STYLE_REF = "style_ref"  # path to the user's reference image; "" = skipped
BACKGROUND_FIELDS = "background_fields"  # JSON of BackgroundFields, reused on regeneration
BACKGROUND = "background"  # path to the accepted (or last generated) background image
STYLE = "style"  # result of prompt 05, the style text for slide generation
STYLE_PRESET = "style_preset"  # number of the prepared design the user picked: its background and style, no 04/05
BACKGROUND_ACCEPTED = "background_accepted"  # marker: the user pressed «Принять» under the background
# The one change of the background the user may ask for:
BACKGROUND_ATTEMPT = "background_attempt"  # "edit" (fix by a comment) or "redraw" (a different one)
BACKGROUND_COMMENT = "background_comment"  # the user's comment for "edit"
BACKGROUND_ALT = "background_alt"  # path to the second background
BACKGROUND_ALT_FIELDS = "background_alt_fields"  # JSON of BackgroundFields for "redraw", reused on retry
BACKGROUND_CHOICE = "background_choice"  # "2" = the user picked the second background; else the first
# The style passport for the editable slides when no prepared design is picked (bot.editable.passport):
# JSON of Passport per background, and the sample slide shown instead of the bare background.
STYLE_PASSPORT = "style_passport"
STYLE_PASSPORT_ALT = "style_passport_alt"
STYLE_SAMPLE = "style_sample"
STYLE_SAMPLE_ALT = "style_sample_alt"
# «Выбрать стандартный» under a drawn background: from then on only the prepared styles are offered.
STANDARD_ONLY = "style_standard_only"
ATTEMPT_EDIT = "edit"
ATTEMPT_REDRAW = "redraw"

# Stage В (slides). Artifact kinds:
DESCRIPTIONS = "descriptions"  # result of prompt 06: «Изображение N» blocks


def slide_kind(number: int) -> str:
    """Artifact kind of slide N: path to its image."""
    return f"slide_{number:02d}"


def slide_prompt_kind(number: int) -> str:
    """Artifact kind of the exact prompt slide N was drawn with: kept to trace problems back."""
    return f"slide_prompt_{number:02d}"


def user_image_kind(number: int) -> str:
    """Artifact kind of the user's picture for slide N: JSON of UserImage."""
    return f"user_image_{number:02d}"


def slide_marked_kind(number: int) -> str:
    """Artifact kind of slide N as drawn, with the marker area, before the user's picture is
    pasted in: path to the image. The text check reads it, so text on the picture doesn't count."""
    return f"slide_marked_{number:02d}"


def user_image_failed_kind(number: int) -> str:
    """Marker: the user's picture could not be put on slide N, the slide was drawn without it."""
    return f"user_image_failed_{number:02d}"


def text_check_kind(number: int) -> str:
    """Artifact kind of slide N's text check: JSON list of [expected, found] pairs, [] = no issues."""
    return f"text_check_{number:02d}"


DESCRIPTIONS_PROMPT = "06_descriptions"
TEXT_CHECK_PROMPT = "08_text_check"
# Reading text needs little reasoning, but with thinking fully off the model "corrects"
# typos while reading and misses them (tested on real slides): LOW catches them reliably.
TEXT_CHECK_CONFIG = types.GenerateContentConfig(
    thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
)
SLIDE_PROMPT = "07_slide"
SLIDE_REFERENCE_PROMPT = "07a_slide_reference"
USER_IMAGES_PROMPT = "06a_user_images"  # added to 06 when the user attached pictures
USER_IMAGE_AREA_PROMPT = "07b_user_image_area"  # added to 07 for a slide with the user's picture
NO_USER_IMAGE_PROMPT = "07c_no_user_image"  # added to 07 when the area didn't come out: draw without it
MAX_SLIDES = 6  # standard version (26.11.2026)
MAX_SLIDES_LARGE = 10  # invite codes marked -10, admins and the local preview (10.12.2026)
SLIDE_LIMIT_NOTE = (  # sessions without a volume button answer (older ones)
    f"\n\nОГРАНИЧЕНИЕ ОБЪЁМА: в плане не больше {MAX_SLIDES} слайдов, включая титульный и завершающий. "
    f"Если заказчик просит больше — уложи главное в {MAX_SLIDES} слайдов: объединяй близкие темы, второстепенное убирай."
)
# Volume is chosen by a button (27.11.2026): the plan gets the chosen range; the range's top is the
# presentation's ceiling (slide_ceiling). «7–10 слайдов» is offered only to accounts whose limit is
# MAX_SLIDES_LARGE; more than the account's limit is the Pro version (volume_pro).
VOLUME_KEY = "audience.volume"
VOLUME_CHOICES = ("3–4 слайда", "5–6 слайдов", "7–10 слайдов")


def volume_choices(limit: int = MAX_SLIDES) -> tuple[str, ...]:
    """The volume buttons of an account with this slide limit."""
    return VOLUME_CHOICES if limit >= MAX_SLIDES_LARGE else VOLUME_CHOICES[:2]


def volume_pro(limit: int = MAX_SLIDES) -> str:
    """The Pro version's label next to the volume buttons: «6+ слайдов в Pro-версии»."""
    return f"{MAX_SLIDES_LARGE if limit >= MAX_SLIDES_LARGE else MAX_SLIDES}+ слайдов в Pro-версии"


VOLUME_PRO = volume_pro()


def volume_choice(answer: str | None, limit: int = MAX_SLIDES) -> str | None:
    """The volume button an answer means: the button's own text, or a number of slides («5»,
    «4-5 слайдов» — the largest number counts). None for minutes, no number or more than the
    account's limit: then the user chooses by a button."""
    choices = volume_choices(limit)
    text = (answer or "").strip().lower().replace("–", "-").replace("—", "-")
    for choice in choices:
        if text == choice.lower().replace("–", "-"):
            return choice
    if re.search(r"мин|час|\bmin|hour", text):
        return None
    numbers = [int(n) for n in re.findall(r"\d+", text) if int(n) <= 100]  # not a year
    top = max(numbers) if numbers else 0
    if not 1 <= top <= (MAX_SLIDES_LARGE if len(choices) > 2 else MAX_SLIDES):
        return None
    return choices[0] if top <= 4 else choices[1] if top <= 6 else choices[2]


def slide_ceiling(answers: dict[str, str] | None) -> int:
    """The most slides the presentation may have: 10 when «7–10 слайдов» was chosen, otherwise 6.
    The button is offered only to accounts allowed it, so the saved answer is enough."""
    chosen = volume_choice((answers or {}).get(VOLUME_KEY), MAX_SLIDES_LARGE)
    return MAX_SLIDES_LARGE if chosen == VOLUME_CHOICES[2] else MAX_SLIDES


# How the presentation is used, chosen by a button (28.11.2026). «Рассылка» and «И выступление, и
# рассылка» take the corridor for reading: prompts from prompts/universal (text in two floors, details
# in small print) and the passport addition style_html_details.md. No answer: for a talk, as before.
USAGE_KEY = "audience.usage"
USAGE_CHOICES = ("Только выступление", "Рассылка", "И выступление, и рассылка")
UNIVERSAL_DIR = "universal"


def usage_choice(answer: str | None) -> str | None:
    """The usage button an answer means: the button's text, or words about a talk and/or mailing
    («для выступления», «рассылка и показ», «всё вместе»). None if it cannot be told."""
    text = (answer or "").strip().lower().replace("ё", "е")
    for choice in USAGE_CHOICES:
        if text == choice.lower():
            return choice
    # English answers too (the English prompts, 15.12.2026); the saved value stays the Russian button
    talk = bool(re.search(r"выступ|доклад|показ|презентовать|на экране|в зале|конференц"
                          r"|\btalk|speech|speak|present(?:ing|ed)? (?:it|live)|on (?:a |the )?screen|conference|meeting|pitch", text))
    mail = bool(re.search(r"рассыл|отправ|почт|читат|прочт|самостоятельн|без докладчик|раздат"
                          r"|mail|\bsend|\bread|handout|without (?:a |the )?(?:speaker|presenter)|on (?:their|its) own", text))
    if (talk and mail) or re.search(r"вс[её] вместе|оба|универсальн|на все случаи|и то,? и другое|\bboth\b", text):
        return USAGE_CHOICES[2]
    if mail:
        return USAGE_CHOICES[1]
    if talk:
        return USAGE_CHOICES[0]
    return None


def for_reading(answers: dict[str, str] | None) -> bool:
    """The presentation is also read on a computer: the corridor with details in small print."""
    return usage_choice((answers or {}).get(USAGE_KEY)) in USAGE_CHOICES[1:]


def prompt_dir(prompts_dir: Path, answers: dict[str, str] | None) -> Path:
    """The prompts of the presentation's corridor: prompts/universal for reading; a prompt missing
    there is taken from prompts/."""
    return prompts_dir / UNIVERSAL_DIR if for_reading(answers) else prompts_dir


def load_corridor_prompt(prompts_dir: Path, name: str, answers: dict[str, str] | None) -> str:
    folder = prompt_dir(prompts_dir, answers)
    return load_prompt(folder if (folder / f"{name}.md").is_file() else prompts_dir, name)


def slide_limit_note(answers: dict[str, str]) -> str:
    """Volume for the plan prompts: the range the user chose, or the old ceiling note."""
    choice = volume_choice(answers.get(VOLUME_KEY), MAX_SLIDES_LARGE)  # saved answers: any offered button
    if choice is None:
        return SLIDE_LIMIT_NOTE
    return (f"\n\nОБЪЁМ: {choice}, включая титульный и завершающий — так выбрал заказчик; небольшое "
            f"отклонение допустимо. Больше {slide_ceiling(answers)} слайдов нельзя: тогда объединяй близкие темы, "
            "второстепенное убирай.")
_DESCRIPTION_HEADER = re.compile(r"^[\s#*_«\"]*Изображение\s+(\d+)\b", re.MULTILINE)

BACKGROUND_PROMPT = "04_background"
BACKGROUND_FIELDS_PROMPT = "04a_background_fields"
BACKGROUND_EDIT_PROMPT = "04b_background_edit"
BACKGROUND_EDIT_PAGE_PROMPT = "04e_background_edit"  # a reference page edited into an empty background
BACKGROUND_LAYOUT_PROMPT = "04l_background_layout"  # the reference's cleanest inner page for the background
BACKGROUND_LAYOUT_BRANDBOOK_PROMPT = "04lb_background_layout_brandbook"  # a brand book: instead of 04l
BACKGROUND_FROM_SAMPLE_PROMPT = "04eb_background_brandbook"  # a brand book's slide sample and rules drawn as the backing
BRANDBOOK_TERMS_PROMPT = "04k_brandbook_terms"  # a long PDF: a brand book or not, the words of its language to find pages by
BACKGROUND_REFERENCE_PROMPT = "04h_background_reference"  # added to 04 with a reference: a calm middle for the text
BACKGROUND_REDRAW_PROMPT = "04c_background_redraw"  # added to 04 when the previous background is attached
BACKGROUND_FIELDS_REDRAW_PROMPT = "04d_background_fields_redraw"  # added to 04a for a different direction
STYLE_PROMPT = "05_style"

RATIO_ANSWER_KEY = "design.ratio"
RESEARCH_ANSWER_KEY = "source.research"  # «Нужен ли поиск информации в открытых источниках?»
# An answer starting like this turns web search off; anything else (incl. «Не указано») leaves it to 02a.
_NO_SEARCH = re.compile(r"^\W*(нет\b|не\s+(нуж|треб|надо|ищ|иск|стоит)|no\b|not\s+(need|requir|necessar)|none\b|don'?t\s+search|do\s+not\s+search)", re.IGNORECASE)
# The Mini App answers with buttons: «Тексты и изображения» / «Только тексты» / «Не искать».
# Search, but no pictures from the internet: the «Только тексты» button or a chat answer like «да, без фото».
_NO_WEB_PICTURES = re.compile(
    r"только\s+текст|без\s+(фото|картин|изображ|иллюстрац|снимк)|не\s+(бери|брать|ищи|искать|нужн\w*)\s+(фото|картин|изображ|снимк)"
    r"|texts?\s+only|only\s+texts?|no\s+(photo|picture|image)s?\b|without\s+(photo|picture|image)s?",
    re.IGNORECASE,
)
# Aspect ratios the image models accept (ImageConfig.aspect_ratio).
SUPPORTED_RATIOS = ("1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9")
DEFAULT_RATIO = "16:9"
_RATIO = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:[:xх×*/]|на)\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE)
_URL = re.compile(r"https?://[^\s\])>»\"']+")


def load_prompt(prompts_dir: Path, name: str) -> str:
    """Prompts are read on every call, so they can be edited without restarting the bot."""
    from bot import i18n  # an English presentation: prompts/en/<name>.md if there is one
    return i18n.read(prompts_dir / f"{name}.md").strip()


def format_answers(survey: Survey, answers: dict[str, str]) -> str:
    blocks = []
    for group in survey.groups:
        lines = [group.title]
        for q in group.questions:
            answer = answers.get(q.key, '—')
            if answer == SKIPPED_ANSWER:  # an English request: no Russian words of the code in it (17.12.2026)
                answer = answer if i18n.deck() == i18n.RU else i18n.tr(answer, i18n.EN)
            lines.append(f"{q.number}. {q.text}\nОтвет: {answer}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def format_customer_data(file_names: list[str], note: str | None) -> str:
    """What the customer gave as source data: file names and their own comment."""
    lines = [f"Приложенные файлы: {', '.join(file_names)}." if file_names else "Файлы не приложены."]
    if note:
        lines.append(f"Комментарий заказчика об исходных данных:\n{note}")
    return "\n\n".join(lines)


def format_sources(results: list[SearchResult]) -> str:
    return "\n\n".join(
        f"[{i}] {r.title}\nURL: {r.url}\nФрагмент: {r.content}" for i, r in enumerate(results, start=1)
    )


def _urls(text: str) -> set[str]:
    return {u.rstrip(".,;:") for u in _URL.findall(text)}


def clean_title(text: str) -> str:
    """The model's name as one line: no quotes, no full stop; cut by a word past MAX_TITLE."""
    line = next((l for l in (text or '').splitlines() if l.strip()), '')
    line = ' '.join(line.split()).strip(' "«»\'*#').rstrip('.').strip()
    if len(line) > MAX_TITLE:
        line = line[:MAX_TITLE].rsplit(' ', 1)[0].rstrip(',;:—-') + '…'
    return line


# The presentation's language set by the code (17.12.2026): the English prompts asked for «the language of
# the brief», yet a plan came out Russian (session 60: skipped answers «Не указано», Russian labels and
# notes of the code). The line goes last, where the model reads it after everything Russian.
RU_LANGUAGE_NOTE = ("\n\nЯЗЫК ПРЕЗЕНТАЦИИ: русский. Все тексты для пользователя — на русском, даже если данные или часть "
                    "запроса на другом языке; имена и названия — как принято в русском тексте.")
_PLAN_LABELS = re.compile(r"Форма:|Блоки:|Связи:|\[ЗАПОЛНИТЬ:", re.IGNORECASE)


def target_language() -> str:
    """The presentation's language in words for the model: «Thai»; for AUTO — by the author's own text."""
    name = i18n.language_name()
    if name:
        return name
    sample = " ".join((i18n.DECK_SAMPLE.get() or "").split())[:300]
    return f"the language of the author's description «{sample}»" if sample else "the language of the brief"


def language_note() -> str:
    if i18n.deck() == i18n.RU:
        return RU_LANGUAGE_NOTE
    language = target_language()
    return (f"\n\nLANGUAGE OF THE PRESENTATION: {language}. Write every text for the user in {language}, even if the "
            "brief, the data, the answers or the notes of this request are in English or Russian. Only the labels of "
            "the format stay in Russian, exactly as given.")


def plan_language(plan: str) -> str | None:
    """Language of the plan's own texts (titles and content, without the Russian labels), or None."""
    texts = []
    for text in plan_slides(plan).values():
        fields = slide_fields(text)
        texts += [fields.title, fields.content]
    return i18n.text_language(_PLAN_LABELS.sub(" ", "\n".join(texts)), min_letters=40)


def wrong_language(plan: str) -> bool:
    """The plan is in another language than the presentation's (a mixed or short one is not judged; for a
    Latin-script language other than English only another script counts as wrong)."""
    found, wanted = plan_language(plan), i18n.deck()
    if found is None or found == wanted:
        return False
    # A Latin-script language other than English: words are a weaker sign than letters, so only English or
    # another script counts as wrong; an unclear Latin text (AUTO) or a neighbour language is not judged.
    latin = {i18n.AUTO, *i18n._LATIN_SETS}
    if wanted in latin:
        return found not in latin and not (wanted == i18n.AUTO and found == i18n.EN)
    return True


def build_prompt(
    step: Step,
    template: str,
    survey: Survey,
    answers: dict[str, str],
    artifacts: dict[str, str],
    files: list[types.Part | str] | None = None,
    file_names: list[str] = (),
    file_comments: list[str] = (),
) -> types.ContentListUnion:
    """Prompt for the step. For DATA, `files` are the customer's files ready for the model
    (see Pipeline._file_parts); the result is then a list of text and file parts.
    file_names: names of the customer's files, for the ТЗ to say what data there is."""
    note = artifacts.get(SOURCES_NOTE)
    if step is TZ:
        description = artifacts.get(DESCRIPTION)
        about = f"Описание презентации моими словами:\n\n{description}\n\n" if description else ""
        customer_data = format_customer_data(list(file_names), note)
        if file_comments:
            customer_data += "\n\nКомментарии к отдельным файлам:\n" + "\n".join(file_comments)
        ratio = parse_aspect_ratio(answers.get(RATIO_ANSWER_KEY))
        if ratio != DEFAULT_RATIO:  # the template names the usual format
            template = template.replace(DEFAULT_RATIO, ratio)
        return (
            f"{template}\n\n{about}"
            f"Исходные данные:\n\n{customer_data}\n\n"
            f"Мои ответы на вопросы:\n\n{format_answers(survey, answers)}"
        )
    if step is DATA:
        # Without these explicit notes the model invents customer files and URLs.
        sources = artifacts.get(SOURCES)
        if sources:
            internet = (
                "РЕЗУЛЬТАТЫ ПОИСКА В ОТКРЫТЫХ ИСТОЧНИКАХ\n\n"
                "Это все страницы, которые ты открыл. Ссылайся только на них и копируй URL отсюда "
                "символ в символ. Других источников из интернета у тебя нет.\n\n"
                f"{sources}"
            )
        else:
            internet = "ДОСТУП К ИНТЕРНЕТУ\n\nНет. Поиск в открытых источниках недоступен."
        head = f"{template}\n\nТЕХНИЧЕСКОЕ ЗАДАНИЕ НА ПРЕЗЕНТАЦИЮ\n\n{artifacts[TZ.kind]}\n\nИСХОДНЫЕ МАТЕРИАЛЫ ЗАКАЗЧИКА\n\n"
        if note:
            head += f"Комментарий заказчика об исходных данных:\n{note}\n\n"
        if not files:
            return f"{head}Файлы не приложены.\n\n{internet}"
        return [head, *files, f"\n\n{internet}"]
    if step is PLAN:
        return (
            f"{template}\n\n"
            f"ТЕХНИЧЕСКОЕ ЗАДАНИЕ НА ПРЕЗЕНТАЦИЮ\n\n{artifacts[TZ.kind]}\n\n"
            f"СТРУКТУРА ДАННЫХ\n\n{artifacts[DATA.kind]}"
            f"{slide_limit_note(answers)}{language_note()}"
        )
    raise ValueError(f"unknown step: {step.kind}")


def parse_aspect_ratio(answer: str | None) -> str:
    """User's answer like "16х9", "4:3", "1920x1080" → nearest supported ratio; DEFAULT_RATIO if unclear."""
    text = answer or ""
    if "квадрат" in text.lower():
        return "1:1"
    for match in _RATIO.finditer(text):
        width, height = (float(g.replace(",", ".")) for g in match.groups())
        if width > 0 and height > 0:
            value = math.log(width / height)
            return min(SUPPORTED_RATIOS, key=lambda r: abs(math.log(_ratio_value(r)) - value))
    return DEFAULT_RATIO


def search_declined(answer: str | None) -> bool:
    """The user said web search is not needed («нет», «не нужен», «не требуется»…). Decided here,
    not by the models: the ТЗ turns «нет» into «не требуется», and 02a read that as «not forbidden»."""
    return bool(_NO_SEARCH.match(answer or ""))


def web_pictures_declined(answer: str | None) -> bool:
    """No pictures from the internet: web search declined altogether, or texts only."""
    return search_declined(answer) or bool(_NO_WEB_PICTURES.search(answer or ""))


def _ratio_value(ratio: str) -> float:
    width, height = ratio.split(":")
    return int(width) / int(height)


def canvas_size(ratio: str) -> str:
    """Canvas in pixels for prompt 05: the short side is 1080, like 1920×1080 for 16:9."""
    value = _ratio_value(ratio)
    if value >= 1:
        return f"{round(1080 * value)}×1080"
    return f"1080×{round(1080 / value)}"


class PicturePlacement(BaseModel):
    slide: int
    picture: str
    fit: str  # "cover" (a photo) or "whole" (a scheme, drawing, chart, screenshot)
    reason: str


class PicturePlacements(BaseModel):
    placements: list[PicturePlacement]


class PictureChoice(BaseModel):
    pictures: list[str]  # ids, the most fitting first


class StyleChoice(BaseModel):
    style: int  # number of the prepared style


def valid_placements(placements, slides, pictures) -> list[PicturePlacement]:
    """The model's placements the code accepts: a known slide and picture, one picture per slide,
    each picture once, at most MAX_PLACED_PICTURES."""
    ids, used_slides, used_pictures, kept = {p.id for p in pictures}, set(), set(), []
    for p in placements:
        if p.slide not in slides or p.picture not in ids or p.slide in used_slides or p.picture in used_pictures:
            continue
        used_slides.add(p.slide); used_pictures.add(p.picture)
        kept.append(p.model_copy(update={'fit': 'whole' if p.fit == 'whole' else 'cover'}))
    return kept[:MAX_PLACED_PICTURES]


PLACE_ON_TITLE = "Самое подходящее изображение из материалов — на титульном слайде"


def picture_slides_note(plan: str, max_words: int = PICTURE_MAX_WORDS) -> str:
    """Added by the code to prompt 03-3: the slides a picture may go on (see plan.picture_slides)."""
    listed = ", ".join(map(str, picture_slides(plan, max_words))) or "нет"
    return (f"\n\nСЛАЙДЫ, НА КОТОРЫЕ МОЖНО СТАВИТЬ ИЗОБРАЖЕНИЯ: {listed}. На остальных будет насыщенная "
            "инфографика — изображения туда не ставь. Если какое-то изображение уместно в презентации, "
            "хотя бы одно поставь на один из этих слайдов (например, на титульный).")


def restrict_placements(placements, plan: str, max_words: int = PICTURE_MAX_WORDS) -> list[PicturePlacement]:
    """Only the placements on slides a picture may go on. If the model placed pictures, but none of
    them there, the first one goes on the title slide: a presentation keeps at least one picture
    the model found fitting."""
    allowed = set(picture_slides(plan, max_words))
    kept = [p for p in placements if p.slide in allowed]
    title = title_slide(plan)
    if not kept and placements and title is not None:
        kept = [placements[0].model_copy(update={'slide': title, 'reason': PLACE_ON_TITLE})]
    return kept


def _preview(path, size: int = 768) -> bytes:
    """A copy of a picture for the model to look at: at most `size` px, JPEG."""
    import io
    from PIL import Image as PILImage
    with PILImage.open(path) as image:
        image = image.convert("RGB")
        image.thumbnail((size, size))
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=80)
    return out.getvalue()


class FoundAnswer(BaseModel):
    """An answer the survey analysis found in the user's description or files."""

    key: str
    answer: str


class BackgroundFields(BaseModel):
    """The bracketed fields of prompt 04."""

    topic: str
    palette: str
    style: str
    mood: str


def build_background_prompt(template: str, ratio: str, fields: BackgroundFields) -> str:
    values = {"ratio": ratio, **fields.model_dump()}
    for name, value in values.items():
        template = template.replace(f"{{{name}}}", value.strip())
    return template


def split_descriptions(text: str) -> dict[int, str]:
    """Prompt 06 result → {N: the «Изображение N» block}, in order. Text before the first block
    is dropped; if a number repeats, the first block wins."""
    headers = list(_DESCRIPTION_HEADER.finditer(text))
    blocks: dict[int, str] = {}
    for header, following in zip(headers, headers[1:] + [None]):
        number = int(header.group(1))
        end = following.start() if following else len(text)
        blocks.setdefault(number, text[header.start() : end].strip())
    return blocks


def validate_descriptions(plan: str, text: str) -> dict[int, str]:
    """Require one description per approved slide, in the approved order."""
    expected = list(plan_slides(plan))
    headers = [int(match.group(1)) for match in _DESCRIPTION_HEADER.finditer(text)]
    if not expected or headers != expected:
        raise LLMError(
            f"description slide numbers {headers} do not match plan {expected}", quota_exceeded=False
        )
    blocks = split_descriptions(text)
    if any(not expected_text(block).strip() for block in blocks.values()):
        raise LLMError("description lacks expected slide text", quota_exceeded=False)
    return blocks


def build_slide_prompt(template: str, number: int, description: str, style: str, ratio: str) -> str:
    values = {"number": str(number), "description": description, "style": style, "ratio": ratio}
    for name, value in values.items():
        template = template.replace(f"{{{name}}}", value.strip())
    return template


def strip_review_request(plan: str) -> str:
    """Prompt 03-1 ends the plan with "Проверьте план и напишите, что поправить…".
    In the bot each slide is edited with its own button, so that line would mislead."""
    lines = plan.rstrip().splitlines()
    if lines and lines[-1].strip().strip('"«»').startswith("Проверьте план"):
        lines.pop()
    return "\n".join(lines).rstrip()


class Pipeline:
    """Model-facing part of the pipeline: builds prompts, calls the LLM and web search.
    Talking to the user stays in handlers."""

    def __init__(
        self, llm: TextLLM, images: ImageLLM, search: WebSearch | None, prompts_dir: Path, max_queries: int
    ):
        self.llm = llm
        self.images = images
        self.search = search
        self.prompts_dir = prompts_dir
        self.max_queries = max_queries
        self.editable_enabled = False
        self.editable_service = None
        self.title_llm: TextLLM | None = None  # a cheap model for the name; None — self.llm

    async def title(self, description: str) -> str:
        """A short name of the presentation from the author's idea. Raises LLMError; "" — nothing usable."""
        text, _ = await (self.title_llm or self.llm).generate(
            f"{load_prompt(self.prompts_dir, TITLE_PROMPT)}\n\nИДЕЯ ПРЕЗЕНТАЦИИ ОТ АВТОРА\n\n{description[:4000]}")
        return clean_title(text)

    async def run_step(
        self,
        step: Step,
        survey: Survey,
        answers: dict[str, str],
        artifacts: dict[str, str],
        sources: list[SourceFile] = (),
    ) -> tuple[str, str]:
        """Return (result, model). Raises LLMError if every model failed."""
        files = await self._file_parts(sources) if step is DATA else None
        template = load_corridor_prompt(self.prompts_dir, step.prompt, answers)
        file_comments = [
            f"Файл №{i} «{file.name}»: {file.comment}"
            for i, file in enumerate(sources, start=1) if file.comment
        ] if step is TZ else []
        prompt = build_prompt(step, template, survey, answers, artifacts, files, [f.name for f in sources], file_comments)
        result, model = await self.llm.generate(prompt)
        if step is DATA:
            invented = _urls(result) - _urls(artifacts.get(SOURCES) or "")
            if invented:
                log.warning("DATA result cites URLs that were not in search results: %s", sorted(invented))
        if step is PLAN:
            result = await self.fit_plan(await self.check_plan(artifacts, strip_review_request(only_plan(result)), answers), answers)
            result, fixes = normalize_plan(result)
            if fixes:  # how often the model breaks the plan format: the code fixes it, the log counts it
                log.warning("Plan format fixed by the code (%d): %s", len(fixes), "; ".join(fixes))
            result = await self.fix_language(result)
        return result, model

    async def fix_language(self, plan: str) -> str:
        """A plan in the other language than the presentation's is translated once, the format kept;
        if that fails, the plan stays as it is (the user sees it before the slides are made)."""
        if not wrong_language(plan):
            return plan
        language = target_language()
        log.warning("Plan came out in %s, the presentation is %s: translating", plan_language(plan), i18n.deck())
        try:
            translated, _ = await self.llm.generate(
                f"Translate the texts of this slide plan into {language}. Keep the format exactly: the labels "
                "(СЛАЙД N, ЗАГОЛОВОК, ТИП and its values, СОДЕРЖАНИЕ, «Форма:», «Блоки:», «Связи:», НЕ ХВАТАЕТ ДАННЫХ, "
                "ОПОРА НА СТРУКТУРУ, «Слайд N», [ЗАПОЛНИТЬ: …]) stay in Russian as they are; numbers, dates and "
                "units stay as they are. Return only the whole plan.\n\nPLAN\n\n" + plan)
            translated, _ = normalize_plan(strip_review_request(translated))
            if list(plan_slides(translated)) == list(plan_slides(plan)) and not wrong_language(translated):
                return translated
            log.warning("Plan translation rejected: other slides or still the wrong language")
        except LLMError as e:
            log.warning("Plan translation failed: %s", e)
        return plan

    async def place_pictures(self, plan: str, pictures, max_words: int = PICTURE_MAX_WORDS) -> list[PicturePlacement]:
        """Prompt 03-3: which source pictures go on which plan slides. The model looks at a small
        copy of each picture. No prompt file or a failed request: no placements."""
        try:
            template = load_prompt(self.prompts_dir, PICTURES_PROMPT)
        except OSError:
            log.warning("No %s prompt: source pictures are not placed", PICTURES_PROMPT)
            return []
        # "u…": added by the user on step 1, "p…": taken out of the source files.
        listing = "\n".join(f"{p.id}: {p.width}×{p.height} px, "
                            + ("добавлено заказчиком" if p.id.startswith("u") else f"из «{p.source}»") for p in pictures)
        parts = [f"{template}\n\nПОСЛАЙДОВЫЙ ПЛАН\n\n{plan}\n\nИЗОБРАЖЕНИЯ ИЗ МАТЕРИАЛОВ\n\n{listing}{picture_slides_note(plan, max_words)}"]
        for p in pictures:
            parts += [f"Изображение {p.id}:", types.Part.from_bytes(data=_preview(p.path), mime_type="image/jpeg")]
        text, model = await self.llm.generate(parts, config=types.GenerateContentConfig(
            response_mime_type="application/json", response_schema=PicturePlacements))
        try:
            placements = PicturePlacements.model_validate_json(text).placements
        except ValidationError as e:
            raise LLMError(f"malformed picture placements: {text[:200]}", quota_exceeded=False) from e
        log.info("Pictures placed by %s: %s", model, [(p.slide, p.picture, p.fit) for p in placements])
        return valid_placements(placements, plan_slides(plan), pictures)

    async def choose_pictures(self, description: str, note: str, pictures, count: int) -> list[str]:
        """Prompt 03-4: at most `count` of the found pictures that fit the presentation's topic,
        the most fitting first. The model looks at a small copy of each. Raises LLMError or
        OSError (no prompt file); the caller then keeps the largest."""
        template = load_prompt(self.prompts_dir, CHOOSE_PICTURES_PROMPT)
        listing = "\n".join(f"{p.id}: {p.width}×{p.height} px, из «{p.source}»" for p in pictures)
        task = f"О ЧЁМ ПРЕЗЕНТАЦИЯ\n\n{description}"
        if note:
            task += f"\n\nО ДАННЫХ\n\n{note}"
        parts = [f"{template}\n\nВЫБЕРИ НЕ БОЛЬШЕ: {count}\n\n{task}\n\nИЗОБРАЖЕНИЯ ИЗ МАТЕРИАЛОВ\n\n{listing}"]
        for p in pictures:
            parts += [f"Изображение {p.id}:", types.Part.from_bytes(data=_preview(p.path, 384), mime_type="image/jpeg")]
        text, model = await self.llm.generate(parts, config=types.GenerateContentConfig(
            response_mime_type="application/json", response_schema=PictureChoice))
        try:
            chosen = PictureChoice.model_validate_json(text).pictures
        except ValidationError as e:
            raise LLMError(f"malformed picture choice: {text[:200]}", quota_exceeded=False) from e
        ids = {p.id for p in pictures}
        kept = list(dict.fromkeys(i for i in chosen if i in ids))[:count]
        log.info("Pictures chosen by %s: %s of %d", model, kept, len(pictures))
        return kept

    async def choose_style(self, about: str, styles: list[tuple[int, Path]], pictures: list[Path]) -> int:
        """Prompt 03-5: the prepared style closest to the presentation by colour, then by meaning.
        styles: (number, preview); pictures: the customer's ones, for their colours. Raises LLMError
        or OSError (no prompt file); the caller then takes the first style."""
        template = load_prompt(self.prompts_dir, CHOOSE_STYLE_PROMPT)
        parts = [f"{template}\n\nО ЧЁМ ПРЕЗЕНТАЦИЯ\n\n{about}"]
        if pictures:
            parts.append("ИЗОБРАЖЕНИЯ ИЗ МАТЕРИАЛОВ ЗАКАЗЧИКА")
            parts += [types.Part.from_bytes(data=_preview(path, 384), mime_type="image/jpeg") for path in pictures]
        parts.append("ГОТОВЫЕ СТИЛИ")
        for number, preview in styles:
            parts += [f"Стиль {number}:", types.Part.from_bytes(data=_preview(preview, 512), mime_type="image/jpeg")]
        text, model = await self.llm.generate(parts, config=types.GenerateContentConfig(
            response_mime_type="application/json", response_schema=StyleChoice))
        try:
            number = StyleChoice.model_validate_json(text).style
        except ValidationError as e:
            raise LLMError(f"malformed style choice: {text[:200]}", quota_exceeded=False) from e
        log.info("Style chosen by %s: %s of %s", model, number, [n for n, _ in styles])
        return number

    async def fit_plan(self, plan: str, answers: dict[str, str] | None = None) -> str:
        """A plan over the ceiling (slide_ceiling) is shortened by the model once; if it still is too
        long (or the request fails), the slides past the ceiling are dropped by the code."""
        ceiling = slide_ceiling(answers)
        if len(plan_slides(plan)) <= ceiling:
            return plan
        log.warning("Plan has %d slides, over the limit of %d", len(plan_slides(plan)), ceiling)
        try:
            shorter, _ = await self.llm.generate(
                f"Сократи послайдовый план до {ceiling} слайдов, включая титульный и завершающий: объединяй "
                "близкие темы, второстепенное убирай. Формат плана не меняй: те же поля и разделы, слайды "
                f"«СЛАЙД 1» … «СЛАЙД N» подряд. Верни только план целиком.\n\nПЛАН\n\n{plan}{language_note()}"
            )
            shorter = strip_review_request(shorter)
            slides = plan_slides(shorter)
            if slides and len(slides) <= ceiling and list(slides) == list(range(1, len(slides) + 1)):
                return shorter
        except LLMError as e:
            log.warning("Plan shortening failed: %s", e)
        return keep_slides(plan, ceiling)

    async def check_plan(self, artifacts: dict[str, str], plan: str, answers: dict[str, str] | None = None) -> str:
        """Prompt 03-2: the plan checked against the ТЗ and the data structure and corrected.
        On any failure the plan of 03-1 is kept: the check only improves it."""
        try:
            template = load_corridor_prompt(self.prompts_dir, PLAN_CHECK_PROMPT, answers)
            checked, model = await self.llm.generate(
                f"{template}\n\n"
                f"ТЕХНИЧЕСКОЕ ЗАДАНИЕ НА ПРЕЗЕНТАЦИЮ\n\n{artifacts[TZ.kind]}\n\n"
                f"СТРУКТУРА ДАННЫХ\n\n{artifacts[DATA.kind]}\n\n"
                f"ПОСЛАЙДОВЫЙ ПЛАН ПРЕЗЕНТАЦИИ\n\n{plan}"
                f"{slide_limit_note(answers or {})}{language_note()}"
            )
        except (LLMError, OSError) as e:  # OSError: no prompt file, e.g. after rolling the prompts back
            log.warning("Plan check failed, keeping the plan as is: %s", e)
            return plan
        checked = strip_review_request(only_plan(checked))
        if not plan_slides(checked):  # the answer lost the «СЛАЙД N» structure
            log.warning("Plan check returned no slides, keeping the plan as is")
            return plan
        log.info("Plan checked by %s", model)
        return checked

    async def analyze_survey(
        self, survey: Survey, description: str, note: str | None, sources: list[SourceFile]
    ) -> tuple[dict[str, str], str]:
        """Find answers to the survey questions in the user's description, comment and files.
        Returns ({question key: answer}, model) for the answered questions only. Raises LLMError,
        also on a malformed answer: then nobody knows which questions to ask."""
        questions = "\n".join(f"{q.key}: {q.text}" for q in survey.questions)
        head = (
            f"{load_prompt(self.prompts_dir, SURVEY_ANALYSIS_PROMPT)}\n\n"
            f"ВОПРОСЫ (ключ: вопрос)\n\n{questions}\n\n"
            f"ОПИСАНИЕ ПРЕЗЕНТАЦИИ ОТ ЗАКАЗЧИКА\n\n{description}\n\n"
            f"КОММЕНТАРИЙ ЗАКАЗЧИКА ОБ ИСХОДНЫХ ДАННЫХ\n\n{note or 'Нет.'}\n\n"
            "ПРИЛОЖЕННЫЕ ФАЙЛЫ\n\n"
        )
        files = await self._file_parts(sources)
        contents = [head, *files] if files else f"{head}Файлы не приложены."
        text, model = await self.llm.generate(
            contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json", response_schema=list[FoundAnswer]
            ),
        )
        try:
            found = TypeAdapter(list[FoundAnswer]).validate_json(text)
        except ValidationError as e:
            raise LLMError(f"malformed survey analysis: {text[:200]}", quota_exceeded=False) from e
        keys = {q.key for q in survey.questions}
        unknown = [a.key for a in found if a.key not in keys]
        if unknown:
            log.warning("Survey analysis returned unknown question keys: %s", unknown)
        return {a.key: a.answer.strip() for a in found if a.key in keys and a.answer.strip()}, model

    async def _file_parts(self, sources: list[SourceFile]) -> list[types.Part | str]:
        """Customer's files as prompt parts: a caption with the file name (the model cites it),
        then the extracted text or the file itself. Raises LLMError if an upload fails."""
        if not sources:
            return []
        binary = [f for f in sources if f.text is None]
        upload = self.llm.can_upload and sum(f.path.stat().st_size for f in binary) > INLINE_FILES_LIMIT
        parts: list[types.Part | str] = [f"Приложено файлов: {len(sources)}. Ссылайся на них по имени файла."]
        for i, file in enumerate(sources, start=1):
            caption = f"\n\nФайл №{i} «{file.name}»"
            if file.comment:
                caption += f"\nКомментарий заказчика к этому файлу: {file.comment}"
            if file.text is not None:
                parts.append(f"{caption}\nИзвлечённый текст файла:\n\n{file.text}")
                continue
            parts.append(caption)
            if upload:
                parts.append(await self.llm.upload(file.path, file.mime_type))
            else:
                parts.append(types.Part.from_bytes(data=file.path.read_bytes(), mime_type=file.mime_type))
        return parts

    async def find_sources(self, tz: str) -> str:
        """Search the web for facts the ТЗ needs. Returns formatted sources, or "" if
        search is not configured, not allowed by the ТЗ, or failed — the step then runs without it."""
        if self.search is None:
            return ""
        try:
            queries = await self._search_queries(tz)
        except (LLMError, ValueError) as e:  # ValueError covers malformed JSON
            log.warning("Could not build search queries: %s", e)
            return ""
        log.info("Search queries: %s", queries)
        if not queries:
            return ""
        return format_sources(await self.search.search(queries))

    async def _search_queries(self, tz: str) -> list[str]:
        template = load_prompt(self.prompts_dir, SEARCH_QUERIES_PROMPT).replace(
            "{max_queries}", str(self.max_queries)
        )
        text, _ = await self.llm.generate(
            f"{template}\n\nТЕХНИЧЕСКОЕ ЗАДАНИЕ\n\n{tz}",
            config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=list[str]),
        )
        queries = json.loads(text)
        if not isinstance(queries, list):
            raise ValueError(f"expected a JSON list, got: {text[:200]}")
        return [q.strip() for q in queries if isinstance(q, str) and q.strip()][: self.max_queries]

    async def background_fields(
        self, tz: str, has_reference: bool, previous: BackgroundFields | None = None
    ) -> BackgroundFields:
        """Fill the bracketed fields of prompt 04 from the ТЗ. previous: fields of a background
        the user wants redrawn; the new ones then take a different direction. Raises LLMError."""
        template = load_prompt(self.prompts_dir, BACKGROUND_FIELDS_PROMPT)
        if previous is not None:
            template += "\n\n" + load_prompt(self.prompts_dir, BACKGROUND_FIELDS_REDRAW_PROMPT)
            template += f"\n\nПРЕДЫДУЩИЙ ВАРИАНТ\n\n{previous.model_dump_json()}"
        reference = "да" if has_reference else "нет"
        text, _ = await self.llm.generate(
            f"{template}\n\nПОЛЬЗОВАТЕЛЬ ПРИЛОЖИЛ ГРАФИЧЕСКИЙ РЕФЕРЕНС: {reference}\n\n"
            f"ТЕХНИЧЕСКОЕ ЗАДАНИЕ НА ПРЕЗЕНТАЦИЮ\n\n{tz}",
            config=types.GenerateContentConfig(
                response_mime_type="application/json", response_schema=BackgroundFields
            ),
        )
        try:
            return BackgroundFields.model_validate_json(text)
        except ValidationError as e:
            raise LLMError(f"malformed background fields: {text[:200]}", quota_exceeded=False) from e

    async def background(
        self, fields: BackgroundFields, ratio: str, reference: Image | None, previous: Image | None = None
    ) -> tuple[Image, str]:
        """Prompt 04 → background image. previous: a background the user wants redrawn; it is
        attached last, and the new one must differ from it. Raises LLMError."""
        prompt = build_background_prompt(load_prompt(self.prompts_dir, BACKGROUND_PROMPT), ratio, fields)
        if previous is not None:
            prompt += "\n\n" + load_prompt(self.prompts_dir, BACKGROUND_REDRAW_PROMPT)
        if reference is not None and (self.prompts_dir / f"{BACKGROUND_REFERENCE_PROMPT}.md").is_file():
            prompt += "\n\n" + load_prompt(self.prompts_dir, BACKGROUND_REFERENCE_PROMPT)
        log.info("Background prompt:\n%s", prompt)
        contents: list = [prompt]
        for image in (reference, previous):
            if image is not None:
                contents.append(types.Part.from_bytes(data=image.data, mime_type=image.mime_type))
        return await self.images.generate(contents, aspect_ratio=ratio)

    async def background_layout(self, reference: Image, brandbook: bool = False):
        """Prompt 04l: the reference's cleanest inner page (PageChoice), or None without the prompt or
        on a malformed answer (then the first page). A brand book: prompt 04lb instead — the page with a
        slide sample and the page with its rules (BrandbookChoice)."""
        from bot.background_spec import PageChoice, BrandbookChoice
        name, schema = BACKGROUND_LAYOUT_PROMPT, PageChoice
        if brandbook and (self.prompts_dir / f"{BACKGROUND_LAYOUT_BRANDBOOK_PROMPT}.md").is_file():
            name, schema = BACKGROUND_LAYOUT_BRANDBOOK_PROMPT, BrandbookChoice
        if not (self.prompts_dir / f"{name}.md").is_file():
            return None
        text, _ = await self.llm.generate(
            [types.Part.from_bytes(data=reference.data, mime_type=reference.mime_type),
             load_prompt(self.prompts_dir, name)],
            config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=schema),
        )
        log.info("Background page choice: %s", text[:300])
        try:
            return schema.model_validate_json(text)
        except ValidationError:
            log.warning("malformed page choice: %s", text[:300])
            return None

    async def brandbook_terms(self, excerpt: str):
        """Prompt 04k on the text of a long PDF (bookmarks, the start of the pages): whether it is a brand
        book, its language and the words of that language naming its sections (brandbook.Terms).
        None without the prompt or on a malformed answer; raises LLMError."""
        from bot.editable.brandbook import Terms
        if not (self.prompts_dir / f"{BRANDBOOK_TERMS_PROMPT}.md").is_file():
            return None
        text, _ = await self.llm.generate(
            [load_prompt(self.prompts_dir, BRANDBOOK_TERMS_PROMPT), excerpt],
            config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=Terms),
        )
        log.info("Brand book terms: %s", text[:500])
        try:
            return Terms.model_validate_json(text)
        except ValidationError:
            log.warning("malformed brand book terms: %s", text[:300])
            return None

    async def background_from_page(self, page: Image, ratio: str) -> tuple[Image, str]:
        """Prompt 04e: the image model removes the content of a real inner page of the reference and
        keeps its background and decoration (a picture of the page, not a PDF: with a whole PDF it
        draws its own). Raises LLMError."""
        prompt = load_prompt(self.prompts_dir, BACKGROUND_EDIT_PAGE_PROMPT).replace(
            "{page}", "приложенная картинка — внутренняя страница референса")
        log.info("Background from page prompt:\n%s", prompt)
        return await self.images.generate(
            [prompt, types.Part.from_bytes(data=page.data, mime_type=page.mime_type)], aspect_ratio=ratio)

    async def background_from_sample(self, pages: list[Image], ratio: str, slide: bool, corner: str) -> tuple[Image, str]:
        """Prompt 04eb: the image model reads a brand book's pages as a designer — a slide sample and
        the slides' rules, or the palette and a branded item — and draws the empty backing of an inner
        slide without the logo, its corner left free (corner: 'левый верхний' …). Raises LLMError."""
        what = ('первая — с образцом внутреннего слайда, следующая, если есть, — с правилами оформления слайдов'
                if slide else 'фирменная палитра и пример фирменного носителя; образца слайда в брендбуке нет')
        prompt = (load_prompt(self.prompts_dir, BACKGROUND_FROM_SAMPLE_PROMPT)
                  .replace("{pages}", what).replace("{corner}", corner))
        log.info("Background from brand book prompt:\n%s", prompt)
        return await self.images.generate(
            [prompt] + [types.Part.from_bytes(data=p.data, mime_type=p.mime_type) for p in pages], aspect_ratio=ratio)

    async def background_title(self, page: Image, background: Image):
        """Prompt 04t: roughly where the title holder of the reference page is on the finished
        background: (x, y, w, h) in %, or None when the page's title stands on the field."""
        class Title(BaseModel):
            has_field: bool
            x: float = 0
            y: float = 0
            w: float = 0
            h: float = 0
            notes: str = ""
        if not (self.prompts_dir / "04t_background_title.md").is_file():
            return None
        text, _ = await self.llm.generate(
            [types.Part.from_bytes(data=page.data, mime_type=page.mime_type),
             types.Part.from_bytes(data=background.data, mime_type=background.mime_type),
             load_prompt(self.prompts_dir, "04t_background_title")],
            config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=Title))
        try:
            t = Title.model_validate_json(text)
        except ValidationError:
            return None
        log.info("Background title field: %s", t.model_dump())
        return (t.x, t.y, t.w, t.h) if t.has_field and t.w > 0 and t.h > 0 else None

    async def background_cleanup(self, background: Image, ratio: str) -> tuple[Image, str] | None:
        """Prompt 04r finds what is left of the page's content on the background (frames, buttons,
        text); if anything, prompt 04c2 removes exactly that. One round. None: nothing to clean."""
        class Review(BaseModel):
            leftovers: list[str]
        if not (self.prompts_dir / "04r_background_review.md").is_file():
            return None
        text, _ = await self.llm.generate(
            [types.Part.from_bytes(data=background.data, mime_type=background.mime_type),
             load_prompt(self.prompts_dir, "04r_background_review")],
            config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=Review))
        try:
            leftovers = Review.model_validate_json(text).leftovers
        except ValidationError:
            return None
        if not leftovers:
            return None
        log.info("Background leftovers: %s", leftovers)
        prompt = load_prompt(self.prompts_dir, "04c2_background_cleanup").replace(
            "{items}", "\n".join(f"- {x}" for x in leftovers[:8]))
        return await self.images.generate(
            [prompt, types.Part.from_bytes(data=background.data, mime_type=background.mime_type)], aspect_ratio=ratio)

    async def edit_background(self, background: Image, comment: str, ratio: str) -> tuple[Image, str]:
        """Prompt 04b: fix the background by the user's comment, keeping what they liked. Raises LLMError."""
        prompt = load_prompt(self.prompts_dir, BACKGROUND_EDIT_PROMPT).replace("{ratio}", ratio)
        prompt = prompt.replace("{comment}", comment.strip())
        log.info("Background edit prompt:\n%s", prompt)
        image = types.Part.from_bytes(data=background.data, mime_type=background.mime_type)
        return await self.images.generate([prompt, image], aspect_ratio=ratio)

    async def style(self, background: Image, ratio: str) -> tuple[str, str]:
        """Prompt 05 with the background as the reference → style text. Raises LLMError."""
        prompt = load_prompt(self.prompts_dir, STYLE_PROMPT).replace("{canvas}", canvas_size(ratio))
        image = types.Part.from_bytes(data=background.data, mime_type=background.mime_type)
        return await self.llm.generate([image, prompt])

    async def descriptions(self, plan: str, images: dict[int, UserImage] | None = None) -> tuple[str, str]:
        """Prompt 06 on the plan → «Изображение N» blocks. images: the user's pictures by slide
        number; their slides get a place for the picture (06a). Raises LLMError, also when the
        answer has no blocks, so a malformed result is not saved and the retry asks again."""
        template = load_prompt(self.prompts_dir, DESCRIPTIONS_PROMPT)
        request = f"{template}\n\nПОСЛАЙДОВЫЙ ПЛАН ПРЕЗЕНТАЦИИ\n\n{plan}"
        if images:
            lines = [
                f"Слайд {n}: изображение с пропорциями {image.ratio} (ширина к высоте); "
                + (f"подпись «{image.caption}»." if image.caption else "без подписи.")
                for n, image in sorted(images.items())
            ]
            request = (
                f"{template}\n\n{load_prompt(self.prompts_dir, USER_IMAGES_PROMPT)}\n\n"
                f"ПОСЛАЙДОВЫЙ ПЛАН ПРЕЗЕНТАЦИИ\n\n{plan}\n\nИЗОБРАЖЕНИЯ ПОЛЬЗОВАТЕЛЯ\n\n" + "\n".join(lines)
            )
        text, model = await self.llm.generate(request)
        validate_descriptions(plan, text)
        return text, model

    async def check_slide_text(self, slide: Image, description: str) -> tuple[list[TextIssue], str | None]:
        """Prompt 08: read the text on a drawn slide and compare it with the captions its
        description asked for. A slide with differences is read once more, and only the
        differences found both times are kept. Returns (issues, model). Raises LLMError."""
        expected = expected_text(description)
        if not expected:  # nothing to compare with: every word on the slide would look "extra"
            return [], None
        issues, model = await self._read_and_compare(slide, expected)
        if issues:
            again, model = await self._read_and_compare(slide, expected)
            issues = confirmed(issues, again)
        return issues, model

    async def _read_and_compare(self, slide: Image, expected: str) -> tuple[list[TextIssue], str]:
        prompt = load_prompt(self.prompts_dir, TEXT_CHECK_PROMPT)
        image = types.Part.from_bytes(data=slide.data, mime_type=slide.mime_type)
        text, model = await self.llm.generate([image, prompt], config=TEXT_CHECK_CONFIG)
        return compare(expected, text), model

    def slide_prompt(
        self,
        number: int,
        description: str,
        style: str,
        ratio: str,
        with_sample: bool,
        image: UserImage | None = None,
        marker: tuple[int, int, int] | None = None,
    ) -> str:
        """Text of prompt 07-1 for one slide. Only this slide's description goes in, so the
        model can't pull text from other slides. with_sample: a finished slide will be attached
        as a sample of the design, and the prompt says how to use it. image and marker: the slide
        has a place for the user's picture; with a marker color it is drawn as a solid area of
        that color (07b), without one the slide is drawn without the place (07c)."""
        prompt = build_slide_prompt(load_prompt(self.prompts_dir, SLIDE_PROMPT), number, description, style, ratio)
        if with_sample:
            prompt += "\n\n" + load_prompt(self.prompts_dir, SLIDE_REFERENCE_PROMPT)
        if image is not None and marker is not None:
            area = load_prompt(self.prompts_dir, USER_IMAGE_AREA_PROMPT)
            prompt += "\n\n" + area.replace("{color}", hex_color(marker)).replace("{ratio}", image.ratio)
        elif image is not None:
            prompt += "\n\n" + load_prompt(self.prompts_dir, NO_USER_IMAGE_PROMPT)
        return prompt

    async def slide(
        self, prompt: str, ratio: str, background: Image, sample: Image | None
    ) -> tuple[Image, str]:
        """Slide prompt (see slide_prompt) + background (+ a finished slide as a design sample) → image.
        Raises LLMError."""
        contents: list = [prompt, types.Part.from_bytes(data=background.data, mime_type=background.mime_type)]
        if sample is not None:
            contents.append(types.Part.from_bytes(data=sample.data, mime_type=sample.mime_type))
        return await self.images.generate(contents, aspect_ratio=ratio)
