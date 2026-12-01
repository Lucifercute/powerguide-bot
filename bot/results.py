"""What the person gets from the editable mode: pictures of the slides, a PDF made of them, the PPTX.
The HTML stays inside: the PPTX and the pictures are made from it (01.12.2026)."""
import asyncio
from pathlib import Path

from bot.export import build_pdf

EDITABLE_PDF = 'editable_pdf'


def editable_slide_kind(number: int) -> str:
    """Artifact kind: the picture of slide N of the editable presentation (for the Mini App)."""
    return f'editable_slide_{number:02d}'


async def prepare_editable(db, sid) -> list[Path]:
    """The pictures of the slides (taken while the PPTX was checked) and the PDF of them; done once.
    Returns the pictures in slide order, or [] when they are not there."""
    from bot.pipeline import PLAN
    from bot.plan import plan_slides
    html = await db.get_artifact(sid, 'editable_html')
    if not html:
        return []
    folder = Path(html).parent
    numbers = list(plan_slides(await db.get_artifact(sid, PLAN.kind) or ''))
    pictures = [folder / f'preview-slide-{n}.png' for n in numbers]
    if not pictures or not all(p.is_file() for p in pictures):
        return []
    for n, picture in zip(numbers, pictures):
        await db.save_artifact(sid, editable_slide_kind(n), str(picture), 'auto')
    pdf = folder / 'presentation.pdf'
    if await db.get_artifact(sid, EDITABLE_PDF) is None or not pdf.is_file():
        pdf.write_bytes(await asyncio.to_thread(build_pdf, pictures))
        await db.save_artifact(sid, EDITABLE_PDF, str(pdf), 'auto')
    return pictures
