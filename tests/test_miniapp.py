"""Pilot contract tests. Models, search and Telegram are fakes; no paid calls."""
import asyncio
import hashlib
import hmac
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlencode

import httpx
from PIL import Image as PILImage

from bot.db import Database
from bot.editable.passport import Passport
from bot.llm import Image
from bot.pipeline import BackgroundFields, Pipeline, PLAN, PicturePlacement
from bot.questions import QuestionBank
from bot.web.api import create_app
from bot.web.auth import telegram_user, issue_session
from bot.web.engine import PresentationEngine
from bot.web.settings import WebSettings
from bot.web.storage import project, latest_job, enqueue, row, cleanup_deleted, Conflict
from bot.web.worker import Worker

PLAN_TEXT = '\n\n'.join(f'СЛАЙД {n}\nЗАГОЛОВОК: Проверка {n}\nТИП: текст\nСОДЕРЖАНИЕ: Доход 12,5 млн рублей' for n in (1,2))
DESCRIPTIONS = '\n\n'.join(f'Изображение {n}\nТекст на изображении: «Доход 12,5 млн рублей»' for n in (1,2))


def signed_data(token, uid=42, timestamp=None):
    data = {'auth_date': str(int(time.time()) if timestamp is None else timestamp), 'user': json.dumps({'id':uid})}
    secret = hmac.new(b'WebAppData',token.encode(),hashlib.sha256).digest()
    data['hash'] = hmac.new(secret,'\n'.join(f'{k}={v}' for k,v in sorted(data.items())).encode(),hashlib.sha256).hexdigest()
    return urlencode(data)


FAKE_PASSPORT = Passport('# ПЕРСОНАЛЬНЫЙ СТИЛЬ', {'heading': 'Inter', 'body': 'Inter', 'numbers': 'Inter'}, '- Деталь',
                         ['Arial Narrow → Roboto Condensed'])


def fake_pipeline(image):
    return SimpleNamespace(
        analyze_survey=AsyncMock(return_value=({'about.type':'Компания'},'fake')),
        title=AsyncMock(return_value='ТЕСТ: название презентации'),
        run_step=AsyncMock(side_effect=lambda step,*a: (PLAN_TEXT if step.kind=='plan' else 'Тестовые данные','fake')),
        find_sources=AsyncMock(return_value=''),
        place_pictures=AsyncMock(return_value=[]),  # pictures of step 1: none placed unless a test says so
        background_fields=AsyncMock(return_value=BackgroundFields(topic='test',palette='white',style='simple',mood='calm')),
        background=AsyncMock(return_value=(image,'fake')),
        edit_background=AsyncMock(return_value=(image,'fake')),
        style=AsyncMock(return_value=('simple','fake')),descriptions=AsyncMock(return_value=(DESCRIPTIONS,'fake')),
        slide_prompt=Mock(return_value='prompt'),slide=AsyncMock(return_value=(image,'fake')),
        check_slide_text=AsyncMock(return_value=([],'fake')),
        editable_service=SimpleNamespace(generate=AsyncMock(), passport=AsyncMock(return_value=FAKE_PASSPORT),
                                         sample=AsyncMock(return_value=image.data)),
        )


class TelegramAuthTests(unittest.TestCase):
    def test_valid_expired_future_tampered_and_duplicate_initdata(self):
        token = '123:test'
        self.assertEqual(telegram_user(signed_data(token),token),42)
        for data in (signed_data(token,timestamp=int(time.time())-601), signed_data(token,timestamp=int(time.time())+100),
                     signed_data(token)+'&auth_date=1', signed_data(token).replace('42','43')):
            with self.assertRaises(ValueError):
                telegram_user(data,token)


class MiniAppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.settings = WebSettings(db_path=self.root/'bot.db',files_dir=self.root/'sessions',
            presets_dir=self.root/'presets', questions_path=Path('questions.yaml'),
            secret='x'*40,bot_token='123:test',allowed_ids=frozenset({42,43}),dev_auth=True,
            editable_enabled=True,frontend=self.root/'absent')
        self.app = create_app(self.settings)
        self.life = self.app.router.lifespan_context(self.app)
        await self.life.__aenter__()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app,client=('127.0.0.1',123)),base_url='http://127.0.0.1',
                                         headers={'accept-language':'ru-RU'})  # the texts below are Russian; English: test_i18n
        response = await self.client.post('/api/v1/auth/dev')
        self.assertEqual(response.status_code,200)
        self.db = Database(self.settings.db_path)
        await self.db.connect(migrate=False)
        raw = io.BytesIO(); PILImage.new('RGB',(320,180),'white').save(raw,format='PNG')
        self.image = Image(raw.getvalue(),'image/png')
        self.pipeline = fake_pipeline(self.image)
        self.worker = Worker(self.settings,self.pipeline,QuestionBank(self.settings.questions_path))

    async def asyncTearDown(self):
        await self.client.aclose(); await self.db.close(); await self.life.__aexit__(None,None,None)
        self.tmp.cleanup()

    async def create(self):
        response = await self.client.post('/api/v1/projects',json={})
        self.assertEqual(response.status_code,201,response.text)
        return response.json()

    async def command(self,p,action,**values):
        response = await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':action,**values})
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    async def get(self,p):
        response = await self.client.get(f'/api/v1/projects/{p["id"]}')
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    async def work(self):
        job = await self.worker.claim(self.db)
        self.assertIsNotNone(job)
        await self.worker.run_job(job)
        return job

    async def to_plan(self):
        p = await self.create()
        p = await self.command(p,'analyze',description='Презентация компании')
        self.assertTrue(p['busy'])
        await self.work(); p = await self.get(p)
        self.assertEqual(p['stage'],'survey')
        self.assertEqual(p['answers']['about.type'],'Компания')
        r = await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':'confirm_survey','answers':{'audience.volume':'10-15 слайдов'}})
        self.assertGreaterEqual(r.status_code,400); self.assertIn('объём',r.text)  # the volume is a button: no plan without it
        p = await self.command(p,'confirm_survey',answers={'audience.volume':'5–6 слайдов','about.type':'Компания','source.research':'Нет'})
        self.assertEqual(p['answers']['audience.volume'],'5–6 слайдов')
        await self.work(); p = await self.get(p)
        self.assertEqual(p['stage'],'plan'); self.assertEqual(len(p['slides']),2)
        return p

    async def to_mode(self):
        p = await self.to_plan()
        p = await self.command(p,'accept_plan')
        p = await self.command(p,'select_style')
        await self.work(); p = await self.get(p)
        self.assertEqual(p['stage'],'background')
        image = await self.client.get(p['backgrounds'][0]['url'])
        self.assertEqual(image.status_code,200)
        return await self.command(p,'accept_background')

    async def test_source_comments_reach_analysis_with_the_correct_files(self):
        p = await self.create()
        for contents in (b'First document', b'Second document'):
            response = await self.client.post(
                f'/api/v1/projects/{p["id"]}/uploads',
                params={'kind': 'source', 'revision': p['revision']},
                files={'file': ('data.txt', contents, 'text/plain')},
            )
            self.assertEqual(response.status_code, 200, response.text)
            p = response.json()

        p = await self.command(p, 'save_sources', description='Presentation', note='General instructions')
        p = await self.command(p, 'analyze', description='Presentation', sources_confirmed=True, source_comments={1: 'Use section 1', 2: 'Check section 2'})
        await self.work()
        analysis_args = self.pipeline.analyze_survey.await_args.args
        self.assertEqual(analysis_args[2], 'General instructions')
        parts = await Pipeline._file_parts(SimpleNamespace(llm=SimpleNamespace(can_upload=False)), analysis_args[3])
        self.assertIn('Use section 1', parts[1])
        self.assertIn('First document', parts[1])
        self.assertIn('Check section 2', parts[2])
        self.assertIn('Second document', parts[2])

    async def test_delete_sources_preserves_other_comments_and_frees_upload_slot(self):
        p = await self.create()

        async def upload(project, content):
            response = await self.client.post(
                f'/api/v1/projects/{project["id"]}/uploads',
                params={'kind': 'source', 'revision': project['revision']},
                files={'file': ('same.txt', content, 'text/plain')},
            )
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        p = await upload(p, b'First')
        p = await upload(p, b'Second')
        first, second = await self.db.get_source_files(p['id'])
        p = await self.command(p, 'delete_source', source_position=first.position)
        self.assertFalse(first.path.exists())
        self.assertFalse(p['sources_confirmed'])
        p = await upload(p, b'Third')
        third = p['sources'][-1]['position']
        self.assertNotEqual(third, second.position)
        p = await self.command(p, 'save_sources', description='Presentation', sources_confirmed=True,
                               source_comments={second.position: 'Keep this comment'})
        p = await self.command(p, 'delete_source', source_position=third)
        self.assertTrue(p['sources_confirmed'])
        self.assertEqual(p['sources'], [{'position': second.position, 'name': 'same.txt',
                                         'comment': 'Keep this comment'}])
        self.assertTrue(second.path.exists())
        p = await self.command(p, 'delete_source', source_position=second.position)
        self.assertEqual(p['sources'], [])
        self.assertFalse(second.path.exists())

    async def test_complete_standard_pipeline_and_history_downloads(self):
        p = await self.to_mode()
        p = await self.command(p,'generate',mode='standard')
        await self.work(); p = await self.get(p)
        self.assertEqual(p['status'],'completed')
        self.assertEqual(len(p['files']),2); self.assertEqual(len(p['previews']),2)
        for file in p['files']:
            r = await self.client.get(file['url']); self.assertEqual(r.status_code,200)
            self.assertIn('attachment',r.headers['content-disposition'])
            self.assertTrue(r.content.startswith(b'%PDF' if file['kind']=='result_pdf' else b'PK'))
        # Telegram.WebApp.downloadFile: a signed link that works without the session cookie.
        file = p['files'][0]
        link = (await self.client.post(file['url']+'/link')).json()
        self.assertEqual(link['file_name'],'PowerGuide.pdf')
        cookies = dict(self.client.cookies); self.client.cookies.clear()
        try:
            r = await self.client.get(link['path']); self.assertEqual(r.status_code,200)
            self.assertTrue(r.content.startswith(b'%PDF'))
            self.assertIn('attachment',r.headers['content-disposition'])
            self.assertEqual(r.headers['access-control-allow-origin'],'https://web.telegram.org')
            token = link['path'].rsplit('/',1)[1]
            payload, signature = token.split('.')
            for bad in (payload+'.'+'0'*64, payload[:-2]+'.'+signature, 'garbage'):
                self.assertEqual((await self.client.get('/api/v1/downloads/'+bad)).status_code,404)
            # The link is not a session, and the session is not a link.
            self.client.cookies.set('powerguide_session', token, path='/api')
            self.assertEqual((await self.client.get('/api/v1/me')).status_code,401)
            self.assertEqual((await self.client.get('/api/v1/downloads/'+cookies['powerguide_session'])).status_code,404)
        finally:
            self.client.cookies.clear(); self.client.cookies.update(cookies)
        from bot.web.auth import issue_download
        expired = issue_download(self.settings.dev_user_id, p['id'], 'result_pdf', self.app.state.settings, now=time.time()-301)
        self.assertEqual((await self.client.get('/api/v1/downloads/'+expired)).status_code,404)
        other = issue_download(999, p['id'], 'result_pdf', self.app.state.settings)
        self.assertEqual((await self.client.get('/api/v1/downloads/'+other)).status_code,404)
        # Every successful download is logged with its channel; refused ones are not (22.12.2026).
        async with self.db.conn.execute("SELECT user_id, session_id, kind, detail, channel FROM events WHERE kind='download' ORDER BY id") as cur:
            logged = [tuple(r) for r in await cur.fetchall()]
        uid = self.settings.dev_user_id
        self.assertEqual(logged, [*[(uid, p['id'], 'download', f['kind'], 'site') for f in p['files']],
                                  (uid, p['id'], 'download', 'result_pdf', 'telegram')])
        self.assertEqual(self.pipeline.slide.await_count,2)
        await self.work()  # independent notification job, disabled for local identity
        self.assertEqual(self.pipeline.slide.await_count,2)
        self.assertEqual((await row(self.db,'SELECT count(*) AS n FROM generation_usage'))['n'],1)  # a retry is not a new start

    async def test_only_editable_mode_starts_generation_with_the_background(self):
        self.settings.standard_enabled = False
        self.assertEqual((await self.client.get('/api/v1/config')).json()['modes'],['editable'])
        p = await self.to_mode()  # accept_background
        self.assertEqual(p['stage'],'generating'); self.assertTrue(p['busy'])
        self.assertEqual(p['mode'],'editable')
        self.assertEqual((await latest_job(self.db,p['id']))['action'],'generate')
        r = await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':'generate','mode':'standard'})
        self.assertEqual(r.status_code,409)

    async def test_slide_form_fields_and_known_types(self):
        p = await self.to_plan()
        self.assertEqual((await self.client.get('/api/v1/config')).json()['slide_types'],
                         ['титульный','текст','таблица','диаграмма','схема','текст + иллюстрация'])
        slide = p['slides'][0]
        self.assertEqual((slide['title'],slide['type'],slide['content']),('Проверка 1','текст','Доход 12,5 млн рублей'))
        content = 'Форма: этапы\nБлоки: Подготовка; Проверка\nТИП: не поле, а текст'
        p = await self.command(p,'edit_slide',number=1,title='  Новый   заголовок ',slide_type='схема',content=content)
        slide = p['slides'][0]
        self.assertEqual((slide['title'],slide['type'],slide['content']),('Новый заголовок','схема',content))
        self.assertTrue(slide['text'].startswith('ЗАГОЛОВОК: Новый заголовок\nТИП: схема\nСОДЕРЖАНИЕ:\nФорма'))
        for values, error in (({'title':'','slide_type':'текст','content':'x'},'заголовок пустой'),
                              ({'title':'T','slide_type':'инфографика','content':'x'},'выберите тип'),
                              ({'title':'T','slide_type':'текст','content':'  '},'содержание пустое')):
            r = await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':'edit_slide','number':1,**values})
            self.assertEqual(r.status_code,422); self.assertIn(error,r.json()['detail'])
        # A model-written unknown type leaves the select empty and blocks the plan until fixed.
        from bot.pipeline import PLAN as PLAN_STEP
        plan = await self.db.get_artifact(p['id'],PLAN_STEP.kind)
        await self.db.save_artifact(p['id'],PLAN_STEP.kind,plan.replace('ТИП: текст','ТИП: коллаж',1))
        p = await self.get(p)
        self.assertEqual(p['slides'][1]['type'],'')
        r = await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':'accept_plan'})
        self.assertEqual(r.status_code,422); self.assertIn('2',r.json()['detail'])
        p = await self.command(p,'edit_slide',number=2,title='Проверка 2',slide_type='таблица',content='Доход')
        p = await self.command(p,'accept_plan')
        self.assertEqual(p['stage'],'style')

    async def test_editable_result_is_pictures_pdf_and_pptx_and_delivery_is_separate(self):
        async def editable(db,sid,folder,status):
            folder = folder/str(sid); folder.mkdir(parents=True,exist_ok=True)
            html = folder/'presentation.html'; pptx=folder/'presentation.pptx'
            html.write_text('<html><body><section class="slide">Test</section></body></html>')
            pptx.write_bytes(b'PK_TEST_FIXTURE')
            for n in (1, 2):
                PILImage.new('RGB',(160,90),'white').save(folder/f'preview-slide-{n}.png')
            await db.save_artifact(sid,'editable_html',str(html)); await db.save_artifact(sid,'editable_pptx',str(pptx))
            return html,pptx
        self.pipeline.editable_service.generate.side_effect=editable
        p=await self.to_mode(); p=await self.command(p,'generate',mode='editable')
        await self.work(); p=await self.get(p)
        self.assertEqual(p['status'],'completed')
        self.assertEqual([f['kind'] for f in p['files']],['editable_pdf','editable_pptx'])  # no HTML
        self.assertNotIn('html_preview',p)
        self.assertEqual(len(p['previews']),2)
        self.assertEqual((await self.client.get(p['previews'][0]['url'])).status_code,200)
        pdf = await self.client.get(next(f['url'] for f in p['files'] if f['kind']=='editable_pdf'))
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        self.assertEqual((await latest_job(self.db,p['id']))['action'],'deliver')

    async def test_uploads_edit_plan_image_and_stale_commands(self):
        p=await self.create()
        r=await self.client.post(f'/api/v1/projects/{p["id"]}/uploads?kind=source&revision={p["revision"]}',files={'file':('data.txt','Факты'.encode(),'text/plain')})
        self.assertEqual(r.status_code,200,r.text); p=r.json(); self.assertEqual(p['sources'][0]['name'],'data.txt')
        r=await self.client.post(f'/api/v1/projects/{p["id"]}/uploads?kind=source&revision={p["revision"]}',files={'file':('bad.png',b'not image','image/png')})
        self.assertEqual(r.status_code,422)
        old=p['revision']; p=await self.command(p,'analyze',description='Описание')
        r=await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':old,'action':'analyze','description':'Описание'})
        self.assertEqual(r.status_code,409)
        await self.work();p=await self.get(p);p=await self.command(p,'confirm_survey',answers={'audience.volume':'5–6 слайдов'})
        await self.work();p=await self.get(p)
        r=await self.client.post(f'/api/v1/projects/{p["id"]}/uploads?kind=slide&number=1&caption=Фото&revision={p["revision"]}',files={'file':('photo.png',self.image.data,'image/png')})
        self.assertEqual(r.status_code,200,r.text);p=r.json()
        self.assertEqual((await self.client.get(p['slides'][0]['image'])).status_code,200)
        p=await self.command(p,'edit_slide',number=1,text='ЗАГОЛОВОК: Новый\nТИП: текст\nСОДЕРЖАНИЕ: Факты')
        self.assertIn('Новый',p['slides'][0]['text'])
        p=await self.command(p,'delete_image',number=1)
        self.assertIsNone(p['slides'][0]['image'])

    async def test_plan_order_and_photo_slides(self):
        from test_source_pictures import photo
        p=await self.to_plan()
        async def put(number,data,caption=''):
            r=await self.client.post(f'/api/v1/projects/{p["id"]}/uploads?kind=slide&number={number}&caption={caption}&revision={p["revision"]}',files={'file':('p.png',data,'image/png')})
            self.assertEqual(r.status_code,200,r.text); return r.json()
        async def refused(p,action,**values):
            r=await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':action,**values})
            self.assertNotEqual(r.status_code,200,r.text)
        p=await put(2,photo(1100,700,3))
        r=await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':'add_photo_slide','number':2})
        self.assertEqual(r.status_code,422); self.assertIn('мелкое',r.json()['detail'])  # blurred on the whole slide
        p=await put(1,photo(1500,1000,1),'Цех')
        p=await put(2,photo(600,900,2))
        await refused(p,'add_photo_slide',number=2)  # vertical: not on the whole slide
        p=await self.command(p,'add_photo_slide',number=1)
        self.assertEqual([(s['title'],s['type'],bool(s['image'])) for s in p['slides']],
                         [('Проверка 1','текст',False),('Цех','фото',True),('Проверка 2','текст',True)])
        await refused(p,'delete_image',number=2)  # a photo slide goes whole
        await refused(p,'edit_slide',number=2,title='Цех',slide_type='текст',content='Цех')
        await refused(p,'edit_slide',number=1,title='А',slide_type='фото',content='А')
        await refused(p,'use_picture',number=2,picture='nope')
        p=await self.command(p,'edit_slide',number=2,title='Новый цех',slide_type='фото',content='Новый цех')
        self.assertEqual(p['slides'][1]['content'],'Новый цех')
        p=await self.command(p,'move_slide',number=2,to=1)  # the picture follows its slide
        self.assertEqual([(s['type'],bool(s['image'])) for s in p['slides']],[('фото',True),('текст',False),('текст',True)])
        p=await self.command(p,'move_slide',number=1,to=2)
        p=await self.command(p,'remove_photo_slide',number=2)  # its picture returns to the slide before
        self.assertEqual([(s['title'],bool(s['image'])) for s in p['slides']],[('Проверка 1',True),('Проверка 2',True)])
        self.assertEqual(p['slides'][0]['width'],1500)

    async def test_delete_slide_and_full_plan_photo_slide(self):
        from test_source_pictures import photo
        from bot.pipeline import PLAN as PLAN_STEP
        p=await self.to_plan()
        kinds=['титульный','текст','таблица','текст','схема','текст']
        await self.db.save_artifact(p['id'],PLAN_STEP.kind,'\n\n'.join(f'СЛАЙД {n}\nЗАГОЛОВОК: Слайд {n}\nТИП: {k}\nСОДЕРЖАНИЕ: Факт {n}' for n,k in enumerate(kinds,1)))
        p=await self.get(p)
        r=await self.client.post(f'/api/v1/projects/{p["id"]}/uploads?kind=slide&number=4&revision={p["revision"]}',files={'file':('p.png',photo(1400,800,1),'image/png')})
        p=r.json()
        async def post(**values):
            return await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],**values})
        r=await post(action='add_photo_slide',number=4)  # 6 slides: delete one or the Pro version
        self.assertEqual(r.status_code,422); self.assertIn('Pro-версию',r.json()['detail'])
        for remove,why in ((1,'Титульный'),(4,'с которого берётся фото')):
            r=await post(action='add_photo_slide',number=4,remove=remove)
            self.assertEqual(r.status_code,422); self.assertIn(why,r.json()['detail'])
        self.assertEqual(len((await self.get(p))['slides']),6)  # nothing deleted on a refusal
        p=await self.command(p,'add_photo_slide',number=4,remove=2)
        self.assertEqual([(s['title'],s['type'],bool(s['image'])) for s in p['slides']],
                         [('Слайд 1','титульный',False),('Слайд 3','таблица',False),('Слайд 4','текст',False),
                          ('Слайд 4','фото',True),('Слайд 5','схема',False),('Слайд 6','текст',False)])
        p=await self.command(p,'delete_slide',number=4)  # a photo slide: its picture returns to the slide before
        self.assertEqual([(s['title'],bool(s['image'])) for s in p['slides']][2],('Слайд 4',True))
        p=await self.command(p,'delete_slide',number=3)
        self.assertEqual([s['title'] for s in p['slides']],['Слайд 1','Слайд 3','Слайд 5','Слайд 6'])
        r=await post(action='delete_slide',number=1)
        self.assertEqual(r.status_code,422)
        config=(await self.client.get('/api/v1/config')).json()
        self.assertIn('t.me/PowerGuide_ru',config['pro_message'])

    async def test_step1_pictures_from_sources_and_own_pictures_reach_placement(self):
        from test_source_pictures import photo
        p=await self.create()
        async def send(kind,name,data):
            r=await self.client.post(f'/api/v1/projects/{p["id"]}/uploads?kind={kind}&revision={p["revision"]}',files={'file':(name,data,'image/png')})
            self.assertEqual(r.status_code,200,r.text); return r.json()
        for seed,name in enumerate(('a.png','b.png','c.png')):
            p=await send('source',name,photo(640,480,seed))
        self.assertEqual([x['source'] for x in p['pictures']],['a.png','b.png','c.png'])  # on step 1, before any model call
        self.assertEqual((await self.client.get(p['pictures'][0]['url'])).status_code,200)
        off=p['pictures'][0]['key']
        p=await self.command(p,'toggle_picture',picture=off,use=False)
        self.assertEqual([x['use'] for x in p['pictures']],[False,True,True])
        p=await send('picture','IMG_1.png',photo(800,600,10))
        own=p['pictures'][0]; self.assertTrue(own['own'] and own['use']); self.assertIn('IMG_1.png',own['source'])
        p=await self.command(p,'delete_picture',picture=own['key'])
        self.assertFalse(any(x['own'] for x in p['pictures']))
        p=await send('picture','IMG_2.png',photo(2400,1800,11))
        self.assertEqual([(x['width'],x['height']) for x in p['pictures'] if x['own']],[(1333,1000)])  # made smaller
        p=await self.command(p,'delete_source',source_position=3)  # pictures taken out again, the choice kept
        self.assertEqual([(x['source'],x['use']) for x in p['pictures'] if not x['own']],[('a.png',False),('b.png',True)])
        seen=[]
        async def place_pictures(plan,pictures, **_):
            seen.extend(x.source for x in pictures)
            return [PicturePlacement(slide=1,picture=next(x.id for x in pictures if x.source=='b.png'),fit='whole',reason='схема процесса')]
        self.pipeline.place_pictures=place_pictures
        p=await self.command(p,'analyze',description='Описание')
        await self.work();p=await self.get(p);p=await self.command(p,'confirm_survey',answers={'audience.volume':'5–6 слайдов'})
        await self.work()
        self.assertEqual(seen,['ваше изображение «IMG_2.png»','b.png'])
        # Step 3: the card of the placed picture, its fit, a picture from the set put on another slide.
        p=await self.get(p);self.assertEqual(p['stage'],'plan');self.assertGreaterEqual(len(p['slides']),2)
        found={x['source']:x['key'] for x in p['pictures']}
        first=p['slides'][0]
        self.assertEqual((first['source'],first['fit'],first['reason'],first['picture']),('b.png','whole','схема процесса',found['b.png']))
        p=await self.command(p,'set_fit',number=1,fit='cover');self.assertEqual(p['slides'][0]['fit'],'cover')
        p=await self.command(p,'use_picture',number=2,picture=found['ваше изображение «IMG_2.png»'])
        self.assertEqual((p['slides'][1]['picture'],p['slides'][1]['reason']),(found['ваше изображение «IMG_2.png»'],None))
        p=await self.command(p,'use_picture',number=2,picture=found['b.png'])  # moves from slide 1
        self.assertEqual((p['slides'][0]['image'],p['slides'][1]['picture']),(None,found['b.png']))
        r=await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':'set_fit','number':1,'fit':'whole'})
        self.assertNotEqual(r.status_code,200)  # no picture on slide 1 now

    async def test_failed_and_interrupted_resume_reuse_artifacts_and_quota(self):
        p=await self.to_mode();p=await self.command(p,'generate',mode='standard')
        self.pipeline.slide.side_effect=RuntimeError('provider failed')
        with self.assertLogs('bot.web.worker',level='ERROR'): await self.work()
        p=await self.get(p);self.assertIn('retry',p['actions'])
        self.pipeline.slide.side_effect=None
        p=await self.command(p,'retry');job=await self.worker.claim(self.db)
        # Simulate process exit after claim. Recovery requires an explicit retry.
        await self.db.conn.execute("UPDATE presentation_jobs SET status='interrupted' WHERE id=?",(job['id'],));await self.db.commit()
        p=await self.get(p);self.assertFalse(p['busy'])
        p=await self.command(p,'retry');await self.work();p=await self.get(p)
        self.assertEqual(p['status'],'completed')
        self.assertEqual(self.pipeline.descriptions.await_count,1)
        self.assertEqual((await row(self.db,'SELECT count(*) AS n FROM generation_usage'))['n'],1)  # a retry is not a new start

    async def test_accept_original_background_after_failed_change(self):
        p=await self.to_plan();p=await self.command(p,'accept_plan');p=await self.command(p,'select_style')
        await self.work();p=await self.get(p)
        self.pipeline.edit_background.side_effect=RuntimeError('provider failed')
        p=await self.command(p,'change_background',change='edit',text='Исправить фон')
        with self.assertLogs('bot.web.worker',level='ERROR'):await self.work()
        p=await self.get(p);self.assertIn('accept_background',p['actions'])
        p=await self.command(p,'accept_background',choice='1')
        self.assertEqual(p['stage'],'mode');self.assertEqual(p['actions'],['generate'])
        self.assertEqual(p['job']['status'],'superseded')

    async def test_standard_background_offers_only_presets(self):
        preset = self.settings.presets_dir/'1'
        preset.mkdir(parents=True)
        for name in ('preview.jpg', 'background.png'):
            PILImage.new('RGB', (160, 90), 'white').save(preset/name)
        (preset/'style.md').write_text('Стиль', encoding='utf-8')
        p=await self.to_plan();p=await self.command(p,'accept_plan');p=await self.command(p,'select_style')
        await self.work();p=await self.get(p)
        self.assertIn('standard_background',p['actions'])
        r=await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':'change_background','change':'redraw'})
        self.assertGreaterEqual(r.status_code,400);self.assertIn('Pro',r.text)
        p=await self.command(p,'standard_background')
        self.assertEqual(p['stage'],'style');self.assertTrue(p['standard_only']);self.assertEqual(p['backgrounds'],[])
        # Drawing again — automatically or by a new reference — is closed.
        r=await self.client.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':'select_style'})
        self.assertGreaterEqual(r.status_code,400)
        r=await self.client.post(f'/api/v1/projects/{p["id"]}/uploads',params={'kind':'reference','revision':p['revision']},
                                 files={'file':('brand.pdf',b'%PDF-1.4 fake','application/pdf')})
        self.assertGreaterEqual(r.status_code,400)
        p=await self.command(await self.get(p),'select_style',preset=1)
        self.assertIn(p['stage'],('mode','generating'))

    async def test_standard_background_after_failed_change(self):
        p=await self.to_plan();p=await self.command(p,'accept_plan');p=await self.command(p,'select_style')
        await self.work();p=await self.get(p)
        self.pipeline.edit_background.side_effect=RuntimeError('provider failed')
        p=await self.command(p,'change_background',change='edit',text='Исправить фон')
        with self.assertLogs('bot.web.worker',level='ERROR'):await self.work()
        p=await self.get(p);self.assertIn('standard_background',p['actions'])
        p=await self.command(p,'standard_background')
        self.assertEqual(p['stage'],'style');self.assertEqual(p['job']['status'],'superseded')

    async def test_ownership_csrf_and_no_static_filesystem_access(self):
        p=await self.create()
        token=issue_session(43,self.settings)
        self.client.cookies.set('powerguide_session',token)
        r=await self.client.get(f'/api/v1/projects/{p["id"]}');self.assertEqual(r.status_code,404)
        r=await self.client.delete(f'/api/v1/projects/{p["id"]}');self.assertEqual(r.status_code,404)
        r=await self.client.post('/api/v1/projects',json={},headers={'origin':'https://attacker.example'})
        self.assertEqual(r.status_code,403)
        r=await self.client.get('/data/bot.db');self.assertEqual(r.status_code,404)

    async def test_local_auth_blocked_for_tunnels_and_non_loopback(self):
        r=await self.client.post('/api/v1/auth/dev',headers={'x-forwarded-for':'127.0.0.1'})
        self.assertEqual(r.status_code,403)
        r=await self.client.get('/api/v1/projects',headers={'host':'public.example'})
        self.assertEqual(r.status_code,401)
        external=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app,client=('192.0.2.1',80)),base_url='http://127.0.0.1')
        try:self.assertEqual((await external.post('/api/v1/auth/dev')).status_code,403)
        finally:await external.aclose()

    async def test_telegram_allowlist_and_session_cookie(self):
        r=await self.client.post('/api/v1/auth/telegram',json={'init_data':signed_data(self.settings.bot_token,44)})
        self.assertEqual(r.status_code,403)
        r=await self.client.post('/api/v1/auth/telegram',json={'init_data':signed_data(self.settings.bot_token,42)})
        self.assertEqual(r.status_code,200);self.assertIn('Secure',r.headers['set-cookie']);self.assertIn('HttpOnly',r.headers['set-cookie'])
        # TLS terminates at the local tunnel, while Uvicorn receives plain HTTP.
        r=await self.client.post('/api/v1/auth/telegram',json={'init_data':signed_data(self.settings.bot_token,42)},
            headers={'host':'pilot.example','origin':'https://pilot.example','x-forwarded-proto':'https'})
        self.assertEqual(r.status_code,200)

    async def test_activity_log_and_stats(self):
        """The activity log (22.12.2026): logins, opens, steps, language, page events — and /stats counts them."""
        from bot.web import access
        from bot.web.stats import stats_text
        code=(await access.create_codes(self.db,1,generations=1))[0]
        self.client.cookies.clear()
        self.assertEqual((await self.client.post('/api/v1/auth/code',json={'code':'WRONG-CODE'})).status_code//100,4)
        self.assertEqual((await self.client.post('/api/v1/auth/code',json={'code':code})).status_code,200)
        phone={'user-agent':'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148'}
        uid=(await self.client.get('/api/v1/me',headers=phone)).json()['user_id']
        await self.client.get('/api/v1/me',headers=phone)  # within 30 minutes: still one visit
        await self.client.post('/api/v1/language',json={'lang':'ru'})
        self.assertEqual((await self.client.post('/api/v1/events',json={'kind':'error','detail':'409: Работа уже идёт'})).status_code,204)
        self.assertEqual((await self.client.post('/api/v1/events',json={'kind':'click','detail':'support'})).status_code,204)
        self.assertEqual((await self.client.post('/api/v1/events',json={'kind':'other','detail':'x'})).status_code,422)
        p=await self.create();p=await self.command(p,'analyze',description='Первая')
        async with self.db.conn.execute('SELECT user_id, kind, detail, channel FROM events ORDER BY id') as cur:
            logged=[tuple(r) for r in await cur.fetchall()]
        self.assertEqual(logged[:6],[(0,'login','invalid','site'),(uid,'login','ok','site'),(uid,'open','mobile iOS','site'),
                                     (uid,'language','ru','site'),(uid,'error','409: Работа уже идёт','site'),(uid,'click','support','site')])
        steps=[d for _,k,d,_ in logged if k=='stage']
        self.assertTrue(steps); self.assertEqual(len(steps),len(set(steps)))  # each step once
        text=await stats_text(self.db,7)
        for part in ('открывали сервис 1','телефон iOS 1','успешно 1, отказ 1','начато 1','Нажатия: support 1','409: Работа уже идёт'):
            self.assertIn(part,text)

    async def test_single_active_confirmation_quota_and_deletion(self):
        from bot.web import access
        code=(await access.create_codes(self.db,1,generations=1))[0]
        self.client.cookies.clear()
        r=await self.client.post('/api/v1/auth/code',json={'code':code});self.assertEqual(r.status_code,200,r.text)
        me=(await self.client.get('/api/v1/me')).json()
        self.assertEqual((me['generations_left'],me['generations_limit'],me['telegram']),(1,1,False))
        p=await self.create();p=await self.command(p,'analyze',description='Первая')
        r=await self.client.post('/api/v1/projects',json={});self.assertEqual(r.status_code,409)
        r=await self.client.post('/api/v1/projects',json={'replace_active':True});self.assertEqual(r.status_code,201)
        new=r.json();self.assertEqual((await project(self.db,p['id']))['status'],'cancelled')
        self.assertEqual((await latest_job(self.db,p['id']))['status'],'cancelled')
        # An abandoned presentation does not use a generation up; a finished one does.
        self.assertEqual((await self.client.get('/api/v1/me')).json()['generations_left'],1)
        await self.db.finish_session(new['id'])
        self.assertEqual((await self.client.get('/api/v1/me')).json()['generations_left'],0)
        r=await self.client.post('/api/v1/projects',json={});self.assertEqual(r.status_code,429)
        self.assertIn('t.me/PowerGuide_ru',r.json()['detail'])
        folder=self.settings.files_dir/str(new['id']);folder.mkdir(parents=True);(folder/'source.txt').write_text('private')
        r=await self.client.delete(f'/api/v1/projects/{new["id"]}');self.assertEqual(r.status_code,204)
        self.assertFalse(folder.exists());self.assertIsNone(await project(self.db,new['id']))
        # Deleting a presentation does not give the generation back.
        self.assertEqual((await self.client.get('/api/v1/me')).json()['generations_left'],0)

    async def test_the_name_appears_after_the_analysis_and_stays(self):
        p=await self.create();self.assertEqual(p['title'],'Новая презентация')
        p=await self.command(p,'save_sources',description='Я ищу инвесторов для глэмпинга на речке Песь. Есть только идея')
        self.assertEqual(p['title'],'Новая презентация')  # no cut description in the meantime
        p=await self.command(p,'analyze',description=p['description']);await self.work();p=await self.get(p)
        self.assertEqual(p['title'],'ТЕСТ: название презентации')
        self.pipeline.title.assert_awaited_once()
        self.assertEqual((await self.client.get('/api/v1/projects')).json()[0]['title'],'ТЕСТ: название презентации')

    async def test_a_failed_name_leaves_the_placeholder(self):
        from bot.llm import LLMError
        self.pipeline.title.side_effect=LLMError('busy',quota_exceeded=True)
        p=await self.create();p=await self.command(p,'analyze',description='Идея');await self.work();p=await self.get(p)
        self.assertEqual((p['title'],p['stage']),('Новая презентация','survey'))

    async def test_duplicate_claims_and_job_rejection(self):
        p=await self.create();await self.command(p,'analyze',description='Test')
        other=Database(self.settings.db_path);await other.connect(migrate=False)
        try:
            claims=await asyncio.gather(self.worker.claim(self.db),self.worker.claim(other))
            self.assertEqual(sum(j is not None for j in claims),1)
            async with self.db.transaction():
                with self.assertRaises(Conflict): await enqueue(self.db,p['id'],'analyze')
        finally:await other.close()

    async def test_chat_origin_cannot_be_edited_in_app(self):
        sid=await self.db.start_session(1)
        p=(await self.client.get(f'/api/v1/projects/{sid}')).json()
        self.assertEqual(p['stage'],'chat')
        r=await self.client.post(f'/api/v1/projects/{sid}/commands',json={'action':'analyze','revision':0,'description':'test'})
        self.assertEqual(r.status_code,409)

    def make_presets(self):
        for n, color in ((1, 'white'), (2, 'navy')):
            folder = self.settings.presets_dir / str(n)
            folder.mkdir(parents=True)
            PILImage.new('RGB', (64, 36), color).save(folder / 'preview.jpg')
            PILImage.new('RGB', (64, 36), color).save(folder / 'background.png')
            (folder / 'style.md').write_text(f'стиль {n}', encoding='utf-8')
        self.pipeline.choose_style = AsyncMock(return_value=2)
        self.pipeline.editable_enabled = True

    async def test_autopilot_goes_from_the_brief_to_the_slides(self):
        """«Сделать презентацию без вопросов»: after the plan the style is chosen by the model and the slides are queued."""
        self.make_presets()
        p = await self.create()
        p = await self.command(p, 'analyze', description='Презентация компании')
        await self.work(); p = await self.get(p)
        p = await self.command(p, 'confirm_survey', autopilot=True, answers={'audience.volume': '5–6 слайдов'})
        await self.work(); p = await self.get(p)
        self.assertEqual(p['stage'], 'generating')
        self.assertEqual((await latest_job(self.db, p['id']))['action'], 'generate')
        a = await self.db.get_artifacts(p['id'])
        self.assertEqual((a['style_preset'], a['style'], a['generation_mode']), ('2', 'стиль 2', 'editable'))
        self.assertIn('background_accepted', a)
        self.pipeline.choose_style.assert_awaited_once()

    async def test_without_autopilot_the_plan_waits(self):
        self.make_presets()
        p = await self.to_plan()
        self.assertEqual(p['stage'], 'plan')
        self.pipeline.choose_style.assert_not_awaited()

    async def test_autopilot_in_the_chat_queue_goes_from_the_plan_to_the_slides(self):
        from bot import handlers
        self.make_presets()
        bank = QuestionBank(self.settings.questions_path)
        sid = await self.db.start_session(42)
        self.db.queue_settings = self.settings
        message = AsyncMock()
        await handlers.run_analysis(message, self.db, bank, self.pipeline, sid)
        await self.work()
        await self.work()  # deliver: the brief
        await self.db.save_answer(sid, 'audience.volume', 'Объём', '5–6 слайдов')
        await self.db.save_artifact(sid, 'autopilot', '', 'user')
        await self.db.save_artifact(sid, 'survey_confirmed', '', 'user')
        await handlers.run_pipeline(message, self.db, bank, self.pipeline, sid)
        self.assertEqual((await self.work())['action'], 'plan')  # nothing goes to the chat: the slides next
        self.assertEqual((await latest_job(self.db, sid))['action'], 'generate')

    async def test_chat_generation_queues_without_calling_models(self):
        from bot import handlers
        sid=await self.db.start_session(42)
        self.db.queue_settings=self.settings
        message=AsyncMock()
        await handlers.run_analysis(message,self.db,QuestionBank(self.settings.questions_path),self.pipeline,sid)
        self.pipeline.analyze_survey.assert_not_awaited()
        self.assertEqual((await latest_job(self.db,sid))['action'],'analyze')
        await self.work()
        self.pipeline.analyze_survey.assert_awaited_once()
        self.assertEqual((await project(self.db,sid))['stage'],'survey')

    async def test_worker_cancels_inflight_request_before_deleting_files(self):
        started,stopped=asyncio.Event(),asyncio.Event()
        async def analyze(*args):
            started.set()
            try:await asyncio.Event().wait()
            finally:stopped.set()
        self.pipeline.analyze_survey.side_effect=analyze
        p=await self.create();p=await self.command(p,'analyze',description='Долгая генерация')
        task=asyncio.create_task(self.worker.run())
        try:
            await asyncio.wait_for(started.wait(),5)
            second=Worker(self.settings,self.pipeline,QuestionBank(self.settings.questions_path))
            with self.assertRaisesRegex(RuntimeError,'уже запущен'):
                await second.run()
            folder=self.settings.files_dir/str(p['id']);folder.mkdir(parents=True);(folder/'data.txt').write_text('private')
            r=await self.client.delete(f'/api/v1/projects/{p["id"]}')
            self.assertEqual(r.status_code,204)
            await asyncio.wait_for(stopped.wait(),5)
            for _ in range(30):
                if await project(self.db,p['id']) is None:break
                await asyncio.sleep(.1)
            self.assertIsNone(await project(self.db,p['id']));self.assertFalse(folder.exists())
        finally:
            self.worker.stopping.set();await asyncio.wait_for(task,5)

    async def test_a_job_cut_off_by_a_restart_goes_on_by_itself_once(self):
        p=await self.create();await self.command(p,'analyze',description='Тест перезапуска')
        await self.worker.claim(self.db)  # the worker dies here: the job stays «running»
        task=asyncio.create_task(self.worker.run())
        try:
            for _ in range(100):
                if (await latest_job(self.db,p['id']))['status']=='succeeded':break
                await asyncio.sleep(.05)
            job=await latest_job(self.db,p['id'])
            self.assertEqual((job['status'],job['resumed']),('succeeded',1))
            self.pipeline.analyze_survey.assert_awaited_once()
        finally:
            self.worker.stopping.set();await asyncio.wait_for(task,5)

    async def test_a_stop_during_the_work_leaves_the_job_for_the_next_start(self):
        started=asyncio.Event()
        async def analyze(*args):
            started.set();await asyncio.Event().wait()
        self.pipeline.analyze_survey.side_effect=analyze
        p=await self.create();await self.command(p,'analyze',description='Остановка')
        task=asyncio.create_task(self.worker.run())
        await asyncio.wait_for(started.wait(),5)
        self.worker.stopping.set();await asyncio.wait_for(task,5)
        self.assertEqual((await latest_job(self.db,p['id']))['status'],'running')
        await self.worker.recover(self.db)
        job=await latest_job(self.db,p['id'])
        self.assertEqual((job['status'],job['resumed'],job['finished_at']),('queued',1,None))

    async def test_a_job_cut_off_twice_waits_for_the_button_and_tells_the_chat(self):
        sid=await self.db.start_session(42)
        self.db.queue_settings=self.settings
        async with self.db.transaction():await enqueue(self.db,sid,'analyze',self.settings)
        self.worker.bot=AsyncMock()
        await self.worker.claim(self.db);await self.worker.recover(self.db)
        self.worker.bot.send_message.assert_not_awaited()
        await self.worker.claim(self.db);await self.worker.recover(self.db)
        self.assertEqual((await latest_job(self.db,sid))['status'],'interrupted')
        self.worker.bot.send_message.assert_awaited_once()
        button=self.worker.bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual((button.text,button.callback_data),('Продолжить','retry_step'))

    async def test_a_folder_that_cannot_be_deleted_does_not_stop_the_work(self):
        from unittest.mock import patch
        gone=await self.create()
        (self.settings.files_dir/str(gone['id'])).mkdir(parents=True)
        await self.db.save_artifact(gone['id'],'delete_requested','1')
        await self.db.finish_session(gone['id'],'cancelled')
        p=await self.create();await self.command(p,'analyze',description='Другая презентация')
        with patch('shutil.rmtree',side_effect=PermissionError('busy')) as rmtree, self.assertLogs('bot.web.storage',level='ERROR'):
            await self.worker.step(self.db)
            await asyncio.gather(*self.worker.tasks.values())
            await self.worker.step(self.db)
        rmtree.assert_called_once()  # the next try is later, not at every turn
        self.assertEqual((await latest_job(self.db,p['id']))['status'],'succeeded')

    async def test_a_short_step_does_not_wait_behind_other_peoples_slides(self):
        self.settings.concurrency=1
        async def hold(job):
            await asyncio.Event().wait()
        self.worker.run_job=hold
        async def queued(user,action):
            sid=await self.db.start_session(user)
            async with self.db.transaction():return await enqueue(self.db,sid,action)
        first,second=await queued(101,'generate'),await queued(102,'generate')
        analyze=await queued(103,'analyze')
        try:
            await self.worker.step(self.db)
            self.assertEqual(set(self.worker.tasks),{first,analyze})  # the slides one at a time, the short step beside them
            self.assertNotIn(second,self.worker.tasks)
        finally:
            for task in self.worker.tasks.values():task.cancel()
            await asyncio.gather(*self.worker.tasks.values(),return_exceptions=True)

    async def test_a_failure_of_the_loop_does_not_stop_the_worker(self):
        from unittest.mock import patch
        import sqlite3
        p=await self.create();await self.command(p,'analyze',description='Сбой базы')
        claim=self.worker.claim;calls=[]
        async def broken(db,name=None):
            calls.append(1)
            if len(calls)==1:raise sqlite3.OperationalError('database or disk is full')
            return await claim(db,name)
        self.worker.claim=broken
        with patch('bot.web.worker.ERROR_PAUSE',.05), self.assertLogs('bot.web.worker',level='ERROR'):
            task=asyncio.create_task(self.worker.run())
            try:
                for _ in range(100):
                    if (await latest_job(self.db,p['id']))['status']=='succeeded':break
                    await asyncio.sleep(.05)
                self.assertEqual((await latest_job(self.db,p['id']))['status'],'succeeded')
            finally:
                self.worker.stopping.set();await asyncio.wait_for(task,5)

    async def test_notification_failure_keeps_completed_presentation(self):
        from aiogram import Bot
        from aiogram.methods import SendDocument
        from aiogram.types import Message, Chat
        from datetime import datetime, timezone
        class RecordingBot(Bot):
            def __init__(self):
                super().__init__('123:test')
                self.fail=True;self.sent=[]
            async def __call__(self,method,**kwargs):
                if isinstance(method,SendDocument) and self.fail:
                    raise RuntimeError('Telegram unavailable')
                self.sent.append(method)
                return Message(message_id=len(self.sent),date=datetime.now(timezone.utc),chat=Chat(id=1,type='private')).as_(self)
        bot=RecordingBot();self.worker.bot=bot
        try:
            p=await self.to_mode();await self.db.delete_artifact(p['id'],'notification_disabled')
            await self.command(p,'generate',mode='standard');await self.work()
            with self.assertLogs('bot.web.worker',level='ERROR'):await self.work()
            p=await self.get(p);self.assertEqual(p['status'],'completed');self.assertEqual(len(p['files']),2)
            self.assertEqual((await latest_job(self.db,p['id']))['status'],'failed')
            bot.fail=False
            async with self.db.transaction():await enqueue(self.db,p['id'],'deliver')
            await self.work()
            self.assertEqual(self.pipeline.slide.await_count,2)
            self.assertEqual(sum(isinstance(m,SendDocument) for m in bot.sent),2)
        finally:await bot.session.close()

    async def test_concurrent_startup_migrations_preserve_old_sessions(self):
        path=self.root/'fresh.db'
        connections=[Database(path) for _ in range(3)]
        try:
            await asyncio.gather(*(db.connect() for db in connections))
            self.assertEqual((await row(connections[0],'SELECT count(*) AS n FROM schema_migrations'))['n'],11)  # 3: invite codes, 4: costs and code limits, 5: numbers in the account, 6: job times, 7: slides per code, 8: languages, 9: activity log, 10: who gets the site's messages, 11: jobs resumed after a restart
            sid=await connections[0].start_session(42)
        finally:
            for db in connections:await db.close()
        reopened=Database(path);await reopened.connect()
        try:self.assertEqual((await project(reopened,sid))['origin'],'chat')
        finally:await reopened.close()

    async def test_streamed_body_limit_and_upload_auth_before_parsing(self):
        self.client.cookies.clear()
        r=await self.client.post('/api/v1/projects/1/uploads?kind=source&revision=0',content=b'invalid multipart')
        self.assertEqual(r.status_code,401)
        await self.client.post('/api/v1/auth/dev')
        async def body():
            for _ in range(22):yield b'x'*1_000_000
        r=await self.client.post('/api/v1/projects',content=body(),headers={'content-type':'application/json'})
        self.assertEqual(r.status_code,413,r.text)

    async def chat_session_with_pictures(self):
        """A presentation made in the chat: 8 candidates found, the first 6 in the set."""
        from bot.pipeline import SOURCE_PICTURES
        from bot.source_images import SourcePicture
        from bot.sources import SourceFile
        sid = await self.db.start_session(1)
        folder = self.root / 'sessions' / str(sid)
        folder.mkdir(parents=True)
        (folder / 'a.pdf').write_bytes(b'%PDF-1.4')
        await self.db.add_source_file(sid, SourceFile('a.pdf', folder / 'a.pdf', 'application/pdf', None))
        pictures = []
        for i in range(1, 9):
            PILImage.new('RGB', (400, 300), (i * 20, 50, 90)).save(folder / f'p{i}.png')
            pictures.append(SourcePicture(f'p{i}', str(folder / f'p{i}.png'), 400, 300, f'a.pdf, стр. {i}', f'k{i}'))
        await self.db.save_artifact(sid, SOURCE_PICTURES, json.dumps([p.to_dict() for p in pictures]))
        self.db.queue_settings = SimpleNamespace(miniapp_url='https://app.test')
        return sid

    async def move_to_app(self):
        from bot import handlers
        callback = SimpleNamespace(from_user=SimpleNamespace(id=1), message=AsyncMock(), answer=AsyncMock(), data=handlers.TO_MINIAPP)
        await handlers.on_to_miniapp(callback, self.db)
        return callback.message.answer.call_args.args[0]

    async def test_chat_presentation_moves_to_the_app_from_the_album(self):
        from bot import handlers
        sid = await self.chat_session_with_pictures()
        await self.db.set_waiting_for(sid, handlers.WAIT_PICTURES)
        self.assertIn('перенесена в приложение', await self.move_to_app())
        view = (await self.client.get(f'/api/v1/projects/{sid}')).json()
        self.assertEqual((view['stage'], view['sources_confirmed']), ('sources', True))
        self.assertIn('analyze', view['actions'])
        self.assertEqual(len(view['pictures']), 8)

    async def test_chat_presentation_moves_to_the_app_at_the_plan(self):
        from bot import handlers
        from bot.pipeline import user_image_kind
        from bot.user_images import UserImage
        sid = await self.chat_session_with_pictures()
        await self.db.save_artifact(sid, PLAN.kind, PLAN_TEXT)
        first = self.root / 'sessions' / str(sid) / 'p1.png'
        await self.db.save_artifact(sid, user_image_kind(1), UserImage(str(first), 400, 300, None, 'a.pdf, стр. 1').to_json())
        self.assertIn('перенесена в приложение', await self.move_to_app())
        view = (await self.client.get(f'/api/v1/projects/{sid}')).json()
        self.assertEqual(view['stage'], 'plan')
        self.assertEqual(view['slides'][0]['picture'], 'k1')
        self.assertEqual([p['use'] for p in view['pictures']], [True] * 6 + [False] * 2)
        view = await self.command(view, 'use_picture', number=2, picture='k8')  # not in the set of 6
        self.assertEqual(view['slides'][1]['picture'], 'k8')
        self.assertIn('уже в приложении', await self.move_to_app())  # a second press moves nothing

    async def test_invitation_isolated_persistent_account_and_revocation(self):
        from bot.web.invitations import create_invitation, revoke_invitation
        self.settings.invites_enabled=True
        owner=await self.create()
        invitation=await create_invitation(self.db,'Друг',48)
        self.assertLess(invitation['user_id'],0)
        stored=await row(self.db,'SELECT * FROM test_invitations WHERE id=?',(invitation['id'],))
        self.assertNotIn(invitation['token'],str(stored))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app,client=('192.0.2.10',123)),base_url='https://pilot.example') as guest:
            r=await guest.post('/api/v1/auth/invite',json={'token':invitation['token']})
            self.assertEqual(r.status_code,200,r.text)
            self.assertIn('Secure',r.headers['set-cookie']);self.assertIn('HttpOnly',r.headers['set-cookie'])
            me=(await guest.get('/api/v1/me')).json()
            self.assertTrue(me['is_guest']);self.assertEqual(me['name'],'Друг')
            self.assertEqual((await guest.get('/api/v1/projects')).json(),[])
            self.assertEqual((await guest.get(f'/api/v1/projects/{owner["id"]}')).status_code,404)
            self.assertEqual((await guest.delete(f'/api/v1/projects/{owner["id"]}')).status_code,404)
            p=(await guest.post('/api/v1/projects',json={})).json()
            self.assertIsNotNone(await self.db.get_artifact(p['id'],'notification_disabled'))
            self.assertEqual((await self.client.get(f'/api/v1/projects/{p["id"]}')).status_code,404)
            r=await guest.post('/api/v1/auth/invite',json={'token':invitation['token']})
            self.assertEqual(r.status_code,200)
            self.assertEqual((await guest.get('/api/v1/projects')).json()[0]['id'],p['id'])
            r=await guest.post(f'/api/v1/projects/{p["id"]}/commands',json={'revision':p['revision'],'action':'analyze','description':'Тест друга'})
            self.assertEqual(r.status_code,200,r.text)
            await revoke_invitation(self.db,invitation['id'])
            self.assertEqual((await guest.get('/api/v1/projects')).status_code,401)
            self.assertEqual((await guest.post('/api/v1/auth/invite',json={'token':invitation['token']})).status_code,401)
            self.assertEqual((await latest_job(self.db,p['id']))['status'],'cancelled')
            self.assertEqual((await project(self.db,owner['id']))['status'],'in_progress')

    async def test_invitation_disabled_expired_invalid_and_forged_account(self):
        from bot.web.invitations import create_invitation
        invitation=await create_invitation(self.db)
        other=await create_invitation(self.db)
        self.assertNotEqual(invitation['user_id'],other['user_id'])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url='https://pilot.example') as guest:
            self.assertEqual((await guest.post('/api/v1/auth/invite',json={'token':invitation['token']})).status_code,403)
            self.settings.invites_enabled=True
            self.assertEqual((await guest.post('/api/v1/auth/invite',json={'token':'x'*43})).status_code,401)
            forged=issue_session(other['user_id'],self.settings,invitation=invitation)
            guest.cookies.set('powerguide_session',forged)
            self.assertEqual((await guest.get('/api/v1/projects')).status_code,401)
            guest.cookies.clear()
            await self.db.conn.execute('UPDATE test_invitations SET expires_at=1 WHERE id=?',(invitation['id'],));await self.db.commit()
            self.assertEqual((await guest.post('/api/v1/auth/invite',json={'token':invitation['token']})).status_code,401)


if __name__=='__main__':unittest.main()
