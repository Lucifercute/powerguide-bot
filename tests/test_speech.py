"""The speech (17.12.2026): references kept only to collected sources and renumbered, the notes of the
PPTX, the Word document, the whole step on a finished presentation and its failure."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from docx import Document
from pptx import Presentation
from pptx.util import Inches

from bot import i18n, speech

SOURCES = ("[1] Sir Malcolm Campbell\nURL: https://a.example/1\nФрагмент: x\n\n"
           "[2] Bluebird CN7\nURL: https://b.example/2\nФрагмент: y\n\n"
           "[3] Daytona\nURL: https://c.example/3\nФрагмент: z")
PLAN = ("СЛАЙД 1\nЗАГОЛОВОК: Blue Bird cars set records\nТИП: титульный\nСОДЕРЖАНИЕ: 1924–1964\n\n"
        "СЛАЙД 2\nЗАГОЛОВОК: Donald Campbell reached 403 mph\nТИП: текст\nСОДЕРЖАНИЕ: * 1964: 403.10 mph")


def make_pptx(path: Path, texts):
    deck = Presentation()
    for text in texts:
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame.text = text
    deck.save(str(path))


class RenumberTests(unittest.TestCase):
    def test_unknown_numbers_dropped_the_rest_in_order_of_appearance(self):
        text, order = speech.renumber({1: 'Started in 1924 [3].', 2: 'Then 403 mph [2, 9] and [3] .'}, 3)
        self.assertEqual(order, [3, 2])
        self.assertEqual(text[1], 'Started in 1924 [1].')
        self.assertEqual(text[2], 'Then 403 mph [2] and [1].')

    def test_a_reference_to_nothing_disappears(self):
        text, order = speech.renumber({1: 'A fact [7].'}, 3)
        self.assertEqual((text[1], order), ('A fact.', []))

    def test_sources_of_the_pipeline(self):
        self.assertEqual(speech.parse_sources(SOURCES)[1], ('Bluebird CN7', 'https://b.example/2'))


class Db:
    def __init__(self, artifacts):
        self.a = dict(artifacts)

    async def get_artifacts(self, sid):
        return dict(self.a)

    async def get_source_files(self, sid):
        return [SimpleNamespace(name='brochure.pdf')]

    async def save_artifact(self, sid, kind, value, model=None):
        self.a[kind] = value


class PrepareSpeechTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        make_pptx(self.folder / 'presentation.pptx', ['Blue Bird cars set records', 'Donald Campbell reached 403 mph'])
        self.db = Db({'editable_pptx': str(self.folder / 'presentation.pptx'), 'sources': SOURCES, 'plan': PLAN,
                      'tz': 'brief', 'data': 'data'})
        i18n.DECK.set('en')

    def tearDown(self):
        i18n.DECK.set(None)
        self.tmp.cleanup()

    def pipeline(self, answer):
        calls = []

        async def generate(prompt, config=None):
            calls.append(prompt)
            return answer, 'stub'
        return SimpleNamespace(llm=SimpleNamespace(generate=generate), prompts_dir=Path('prompts')), calls

    async def test_notes_document_and_sources(self):
        answer = json.dumps({'slides': [{'number': 1, 'speech': 'Today: Blue Bird [3].'},
                                        {'number': 2, 'speech': 'In 1964 Donald reached 403 mph [2] [4].'}]})
        pipeline, calls = self.pipeline(answer)
        await speech.prepare_speech(self.db, pipeline, 1)
        self.assertIn('TEXTS OF THE FINISHED SLIDES', calls[0])
        self.assertIn('[4] customer materials: brochure.pdf', calls[0])
        self.assertEqual(Path(self.db.a['editable_pptx']).name, speech.SPEECH_PPTX)
        notes = [s.notes_slide.notes_text_frame.text for s in Presentation(self.db.a['editable_pptx']).slides]
        self.assertEqual(notes[0], 'Today: Blue Bird [1].\n\nSources:\n[1] Daytona — https://c.example/3')
        self.assertIn('403 mph [2] [3].', notes[1])
        self.assertIn('[3] brochure.pdf', notes[1])
        doc = Document(self.db.a[speech.SPEECH_DOCX])
        texts = [p.text for p in doc.paragraphs]
        self.assertEqual(texts[0], 'Blue Bird cars set records')
        self.assertIn('Slide 2. Donald Campbell reached 403 mph', texts)
        self.assertEqual(texts[-3:], ['[1] Daytona — https://c.example/3', '[2] Bluebird CN7 — https://b.example/2',
                                      '[3] brochure.pdf'])
        # Done once: a second call does not ask the model again.
        await speech.prepare_speech(self.db, pipeline, 1)
        self.assertEqual(len(calls), 1)

    async def test_a_failed_model_leaves_the_presentation(self):
        pipeline, _ = self.pipeline('not json')
        await speech.prepare_speech(self.db, pipeline, 1)
        self.assertEqual(Path(self.db.a['editable_pptx']).name, 'presentation.pptx')
        self.assertNotIn(speech.SPEECH_DOCX, self.db.a)


if __name__ == '__main__':
    unittest.main()
