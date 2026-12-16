"""Load private model instructions; prompt text is not distributed in Git."""
from dataclasses import dataclass
from pathlib import Path

from bot import i18n

FILES = {
    "PLAN": "editable_visual_plan.md",
    "HTML": "editable_html.md",
    "IMAGE": "editable_image.md",
}
# Optional: without it the rendered slides are not reviewed by a model.
OPTIONAL = {"REVIEW": "editable_review.md"}


@dataclass(frozen=True)
class PromptSet:
    PLAN: str
    HTML: str
    IMAGE: str
    REVIEW: str = ""


def load(directory: Path) -> PromptSet:
    missing = [name for name in FILES.values() if not (directory / name).is_file()]
    if missing:
        raise RuntimeError(
            "Не найдены закрытые промпты редактируемой презентации: "
            + ", ".join(missing)
            + ". Получите комплект у владельца проекта и поместите в PROMPTS_DIR."
        )
    values = {key: i18n.read(directory / name) for key, name in FILES.items()}
    if any(not value.strip() for value in values.values()):
        raise RuntimeError("Файлы промптов редактируемой презентации не должны быть пустыми")
    values.update({key: i18n.read(directory / name)
                   for key, name in OPTIONAL.items() if (directory / name).is_file()})
    return PromptSet(**values)

def with_overrides(base: PromptSet, directory: Path) -> PromptSet:
    """The prompts of `base` with the files present in `directory` instead (a corridor's prompts)."""
    values = dict(vars(base))
    for key, name in {**FILES, **OPTIONAL}.items():
        path = directory / name
        if path.is_file() and i18n.read(path).strip():
            values[key] = i18n.read(path)
    return PromptSet(**values)
