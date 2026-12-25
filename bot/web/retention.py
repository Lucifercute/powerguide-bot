"""How long files stay on the disk (25.12.2026; the privacy page tells people the same).

- the client's materials and the pictures from them — until the presentation is made;
- the working files of the build (requests, markup, HTML) — WORK_DAYS more, to look into complaints;
- the PDF, PPTX, DOCX and light pictures of the slides — RESULT_DAYS after it was made;
- an unfinished or cancelled presentation — RESULT_DAYS after the last action.
Runs in the worker and only with STORAGE_CLEANUP=1 (set for the server in docker-compose.yml): a developer's
saved presentations stay.
"""
import asyncio
import io
import json
import logging
import re
import shutil
from pathlib import Path

from bot.web.storage import row, rows, result_files

log = logging.getLogger(__name__)
WORK_DAYS = 7
RESULT_DAYS = 90
EVERY = 3600  # seconds between the checks
SOURCES_GONE, WORK_GONE = 'sources_deleted', 'work_files_deleted'  # artifacts: done for this presentation


def _inside(path, folder: Path) -> Path | None:
    """The file if it is in the presentation's folder: a prepared style's background is shared, never touched."""
    if not path:
        return None
    found = Path(path).resolve()
    return found if found.is_relative_to(folder.resolve()) and found.is_file() else None


def _image_path(value) -> str:
    try:
        return json.loads(value)['path']
    except (TypeError, ValueError, KeyError):
        return ''


async def drop_replaced(db, sid, files_dir, old) -> None:
    """The reference or the slide's photo the person replaced. Pictures from the materials and the person's
    own set (step 1) stay to choose from, and so does a file some other slide still uses."""
    folder = Path(files_dir) / str(sid)
    path = _inside(old, folder)
    if path is None or path.parent != folder.resolve():
        return
    for a in await rows(db, 'SELECT content FROM artifacts WHERE session_id=?', (sid,)):
        if path.name in a['content']:
            return
    path.unlink(missing_ok=True)
    if path.name.startswith('reference-'):  # its pages, layout and fonts next to it
        for cache in folder.glob(path.stem + '*'):
            if cache.is_file():
                cache.unlink(missing_ok=True)


async def drop_sources(db, sid, files_dir) -> None:
    """The presentation is made: the client's materials, the pictures from them and their text go."""
    from bot.pipeline import STYLE_REF
    folder = Path(files_dir) / str(sid)
    artifacts = await db.get_artifacts(sid)
    for name in ('sources', 'source-pictures', 'own-pictures'):
        if (folder / name).is_dir() and not (folder / name).is_symlink():
            await asyncio.to_thread(shutil.rmtree, folder / name)
    reference = _inside(artifacts.get(STYLE_REF), folder)
    if reference:
        for file in [reference, *(folder.glob(reference.stem + '*') if reference.name.startswith('reference-') else ())]:
            if file.is_file():
                file.unlink(missing_ok=True)
    for kind, value in artifacts.items():
        if kind.startswith('user_image_') and (photo := _inside(_image_path(value), folder)):
            photo.unlink(missing_ok=True)
    await db.conn.execute('UPDATE source_files SET text=NULL WHERE session_id=?', (sid,))
    await db.commit()
    await db.save_artifact(sid, SOURCES_GONE, '1', 'auto')


def _light(picture: Path) -> Path:
    """A slide's picture for the site: a JPEG instead of the PNG made for the PDF."""
    from PIL import Image
    if picture.suffix.lower() in ('.jpg', '.jpeg'):
        return picture
    target, data = picture.with_suffix('.jpg'), io.BytesIO()
    with Image.open(picture) as image:
        image.convert('RGB').save(data, 'JPEG', quality=85, optimize=True)
    target.write_bytes(data.getvalue())
    return target


async def drop_work_files(db, sid, files_dir) -> None:
    """Only the results and the light pictures of the slides stay."""
    folder = Path(files_dir) / str(sid)
    keep = {found for f in (await result_files(db, sid)).values() if (found := _inside(f['path'], folder))}
    if folder.is_dir() and keep:
        for kind, value in (await db.get_artifacts(sid)).items():
            if re.fullmatch(r'(editable_)?slide_\d\d', kind) and (picture := _inside(value, folder)):
                light = await asyncio.to_thread(_light, picture)
                keep.add(light.resolve())
                if light != picture:
                    await db.save_artifact(sid, kind, str(light), 'auto')

        def prune():
            for path in sorted(folder.rglob('*'), key=lambda p: len(p.parts), reverse=True):
                if path.is_symlink() or path.is_file():
                    if path.resolve() not in keep:
                        path.unlink(missing_ok=True)
                elif not any(path.iterdir()):
                    path.rmdir()
        await asyncio.to_thread(prune)
    await db.save_artifact(sid, WORK_GONE, '1', 'auto')


async def run(db, files_dir, *, active_sessions=()) -> None:
    """One check of all presentations. A failure with one of them does not stop the others."""
    live = "NOT EXISTS (SELECT 1 FROM presentation_jobs j WHERE j.session_id=s.id AND j.status IN ('queued','running'))"
    missing = "NOT EXISTS (SELECT 1 FROM artifacts a WHERE a.session_id=s.id AND a.kind='{}')"
    old = f'-{RESULT_DAYS} days'
    expired = await rows(db, f"""SELECT s.id FROM sessions s WHERE {live} AND {missing.format('delete_requested')} AND
        CASE WHEN s.status='completed' THEN s.finished_at ELSE max(s.created_at, COALESCE(s.finished_at,''),
            COALESCE((SELECT max(updated_at) FROM presentation_jobs j WHERE j.session_id=s.id),''),
            COALESCE((SELECT max(created_at) FROM artifacts a WHERE a.session_id=s.id),''),
            COALESCE((SELECT max(created_at) FROM answers a WHERE a.session_id=s.id),''),
            COALESCE((SELECT max(created_at) FROM events e WHERE e.session_id=s.id),'')) END < datetime('now',?)""", (old,))
    for s in expired:  # the worker's cleaning (cleanup_deleted) takes the files and the record
        if s['id'] not in active_sessions:
            await db.save_artifact(s['id'], 'delete_requested', 'expired', 'auto')
    for what, days, action in ((SOURCES_GONE, 0, drop_sources), (WORK_GONE, WORK_DAYS, drop_work_files)):
        found = await rows(db, f"SELECT s.id FROM sessions s WHERE s.status='completed' AND {live} AND {missing.format(what)} "
                               f"AND {missing.format('delete_requested')} AND s.finished_at <= datetime('now',?)", (f'-{days} days',))
        for s in found:
            if s['id'] in active_sessions:
                continue
            try:
                await action(db, s['id'], files_dir)
            except Exception:
                log.exception('%s of session %s failed', action.__name__, s['id'])
