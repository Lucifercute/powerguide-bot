"""Live check of the chat with a separate TEST bot and deterministic model fakes (27.11.2026).

The token is read from .env.test (BOT_TOKEN=…, never committed); .env is not read, so no model keys
are loaded and no model requests are made. The database and files are temporary. The survey is
answered by the fake analysis, the plan is fixed, the fake placement puts the first two pictures
on slides 1 and 2 with the mark «ТЕСТ». Stop with Ctrl+C.
"""
from pathlib import Path
import asyncio
import io
import logging
import os
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
os.chdir(ROOT)


def token() -> str:
    for line in (ROOT / '.env.test').read_text(encoding='utf-8-sig').splitlines():
        if line.strip().startswith('BOT_TOKEN='):
            return line.split('=', 1)[1].strip()
    raise SystemExit('No BOT_TOKEN in .env.test')


async def main() -> None:
    from aiogram import Bot, Dispatcher
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from PIL import Image as PILImage

    from bot.config import _find_libreoffice
    from bot.db import Database
    from bot.handlers import router
    from bot.llm import Image
    from bot.pipeline import PicturePlacement
    from bot.presets import PresetStore
    from bot.questions import QuestionBank
    from test_miniapp import fake_pipeline

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    bank = QuestionBank(Path('questions.yaml'))
    raw = io.BytesIO()
    PILImage.new('RGB', (320, 180), 'white').save(raw, format='PNG')
    pipeline = fake_pipeline(Image(raw.getvalue(), 'image/png'))

    async def analyze_survey(*args):  # every question answered: straight to the plan
        return {q.key: 'ТЕСТ' for q in bank.load().questions}, 'fake'
    pipeline.analyze_survey = analyze_survey

    async def place_pictures(plan, pictures, **_):
        logging.info('TEST placement gets %d pictures: %s', len(pictures), [p.source for p in pictures])
        return [PicturePlacement(slide=n, picture=p.id, fit='cover', reason=reason)
                for n, p, reason in zip((1, 2), pictures, ('ТЕСТ: вид объекта', 'ТЕСТ: к тексту слайда'))]
    pipeline.place_pictures = place_pictures

    async def choose_pictures(description, note, pictures, count):
        # TEST stand-in for the choice by meaning: the smallest ones, so it differs from «the largest».
        return [p.id for p in sorted(pictures, key=lambda p: p.width * p.height)][:count]
    pipeline.choose_pictures = choose_pictures

    with tempfile.TemporaryDirectory(prefix='powerguide-chat-test-', ignore_cleanup_errors=True) as folder:
        root = Path(folder)
        db = Database(root / 'test.db')
        await db.connect()
        bot = Bot(token(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        from bot import chat_feed
        chat_feed.install(bot, root / 'test.db')
        dp = Dispatcher(db=db, bank=bank, pipeline=pipeline, files_dir=root / 'sessions',
                        soffice=_find_libreoffice(), presets=PresetStore(root / 'presets'))
        dp.include_router(router)
        logging.info('TEST chat bot is running; temporary data in %s', root)
        try:
            await dp.start_polling(bot, handle_signals=False)
        finally:
            await db.close()
            await bot.session.close()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
