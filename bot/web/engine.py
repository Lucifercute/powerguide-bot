"""Run durable actions using the bot's existing model pipeline and exporters."""
import asyncio
import json
import logging
from pathlib import Path

from bot import costs, presentation
from bot.generation import generate_standard
from bot.pipeline import DESCRIPTION, ASKED_QUESTIONS, slide_ceiling, PLAN, SURVEY_CONFIRMED, BACKGROUND_ACCEPTED
from bot.web.storage import project, update_project


class PresentationEngine:
    def __init__(self, db, pipeline, bank, files_dir, presets=None):
        self.db, self.pipeline, self.bank, self.files_dir = db, pipeline, bank, files_dir
        self.presets = presets  # PresetStore: «без вопросов» picks a prepared style after the plan

    async def run(self, sid, action, progress):
        db, pipeline = self.db, self.pipeline
        p = await project(db, sid)
        if not p or p['status'] != 'in_progress':
            return
        if action == 'analyze':
            await progress('Изучаю описание и исходные материалы…')
            async with costs.stage('materials'):
                naming = asyncio.create_task(self._title(sid))  # alongside the analysis: no extra wait
                try:
                    await presentation.choose_source_pictures(db, pipeline, sid)  # by the topic, before the plan
                    found, model = await presentation.analyze_survey(db, self.bank, pipeline, sid)
                finally:
                    title = await naming
                if title:
                    await update_project(db, sid, title=title)
            questions = self.bank.load().questions
            for q in questions:
                if q.key in found:
                    await db.save_answer(sid, q.key, q.text, found[q.key])
            missing = [q.key for q in questions if q.key not in found]
            await db.save_artifact(sid, ASKED_QUESTIONS, json.dumps(missing), model)
            await update_project(db, sid, stage='survey', waiting_for=None)  # the brief is always checked
        elif action == 'plan':
            await presentation.prepare_plan(db, self.bank, pipeline, sid, progress, self.files_dir)
            from bot.plan import plan_slides
            slides = plan_slides(await db.get_artifact(sid, PLAN.kind))
            ceiling = slide_ceiling(await db.get_answers(sid))
            if not slides or len(slides) > ceiling or list(slides) != list(range(1, len(slides)+1)):
                await db.delete_artifact(sid, PLAN.kind)
                raise ValueError(f'План должен содержать от 1 до {ceiling} последовательно пронумерованных слайдов')
            if (self.presets is not None and await presentation.is_autopilot(db, sid)
                    and await self._autopilot_design(sid)):
                # «Без вопросов»: the worker queues the slides (in the chat — after showing the plan)
                await update_project(db, sid, stage='generating', waiting_for=None)
            else:
                await update_project(db, sid, stage='plan', waiting_for=None)
        elif action in ('background', 'background_change'):
            await progress('Рисую фон для слайдов…')
            async with costs.stage('design'):
                await presentation.draw_background(db, pipeline, self.files_dir, sid, change=action == 'background_change',
                                                   progress=progress)
            await update_project(db, sid, stage='background', waiting_for=None)
        elif action == 'generate':
            if await db.get_artifact(sid, BACKGROUND_ACCEPTED) is None:
                raise ValueError('Фон ещё не принят')
            await update_project(db, sid, stage='generating', waiting_for=None)
            mode = await db.get_artifact(sid, 'generation_mode')
            if mode == 'editable':
                async with costs.stage('layout'):
                    await pipeline.editable_service.generate(db, sid, self.files_dir, progress)
                from bot.results import prepare_editable
                async with costs.stage('files'):
                    await prepare_editable(db, sid, pipeline)  # pictures, the PDF and the speech; the HTML stays inside
            elif mode == 'standard':
                a = await db.get_artifacts(sid)
                if not all(a.get(k) and Path(a[k]).is_file() for k in ('result_pdf', 'result_pptx')):
                    async with costs.stage('layout'):
                        await generate_standard(db, pipeline, self.files_dir, sid, progress)
            else:
                raise ValueError('Режим генерации не выбран')
            if await db.is_active(sid):
                await update_project(db, sid, stage='complete', waiting_for=None)
                await db.finish_session(sid)
        else:
            raise ValueError('Неизвестное действие')

    async def _title(self, sid) -> str:
        """The name by the author's idea, once; a failure leaves «Новая презентация»."""
        p = await project(self.db, sid)
        description = await self.db.get_artifact(sid, DESCRIPTION)
        if not p or p['title'] or not (description or '').strip() or not hasattr(self.pipeline, 'title'):
            return ''
        try:
            return await self.pipeline.title(description)
        except Exception as e:  # the name is a nicety: the analysis goes on without it
            logging.getLogger(__name__).warning('Title not made for session %s: %r', sid, e)
            return ''

    async def _autopilot_design(self, sid):
        async with costs.stage('design'):
            return await presentation.autopilot_design(self.db, self.pipeline, self.presets, self.files_dir, sid)
