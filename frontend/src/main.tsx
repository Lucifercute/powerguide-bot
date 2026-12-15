import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { api, ApiError, statusLabel, type Project, type Summary, type Config, type Me, type Preset, type Picture, type Support } from './api';
import { bindBack, canPayStars, initData, inTelegram, openExternal, openTelegramChat, payStars, setupPlatform, telegramDownload } from './platform';
import './style.css';
import brandIcon from './assets/pg-ai-service-v2-dark.svg';
import brandIconLight from './assets/pg-ai-service-v2-light.svg';

const stepNames = ['Материалы', 'Бриф', 'План', 'Дизайн', 'Результат'];
const stepIndex: Record<string, number> = { sources: 0, survey: 1, plan: 2, style: 3, background: 3, mode: 3, generating: 4, complete: 4 };

// The fragment never goes to the HTTP server or its access logs. Remove it from
// browser history immediately, then exchange it once (also under StrictMode).
const invitationToken = new URLSearchParams(window.location.hash.slice(1)).get('invite');
if (invitationToken) window.history.replaceState(null, '', window.location.pathname + window.location.search);
let invitationExchange: Promise<unknown> | undefined;

function CodeLogin({ working, submit }: { working: boolean; submit: (code: string) => Promise<void> }) {
  const [code, setCode] = useState('');
  return <form className="code-login" onSubmit={e => { e.preventDefault(); if (code.trim()) void submit(code.trim()); }}>
    <input aria-label="Инвайт-код" placeholder="PG-XXXX-XXXX" autoComplete="one-time-code" autoCapitalize="characters" spellCheck={false}
      maxLength={40} value={code} onChange={e => setCode(e.target.value)}/>
    <button className="primary" type="submit" disabled={working || !code.trim()}>Войти</button>
  </form>;
}

function App() {
  const [config, setConfig] = useState<Config | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);
  const [projects, setProjects] = useState<Summary[]>([]);
  const [project, setProject] = useState<Project | null>(null);
  const currentId = useRef<number | null>(null);
  const [presets, setPresets] = useState<Preset[]>([]);
  const [error, setError] = useState('');
  const [working, setWorking] = useState(false);
  const [confirmation, setConfirmation] = useState<'replace' | 'delete' | 'cancel' | null>(null);

  const refreshList = useCallback(async () => {
    const [list, account] = await Promise.all([api<Summary[]>('/projects'), api<Me>('/me')]);
    setProjects(list); setMe(account);
  }, []);
  const showError = useCallback((error: unknown) => {
    setError(error instanceof Error ? error.message : 'Не удалось связаться с сервисом');
    if (error instanceof ApiError && error.status === 401) setMe(null);
  }, []);
  const open = async (id: number) => {
    setError(''); setWorking(true); currentId.current = id;
    try { const p = await api<Project>(`/projects/${id}`); if (currentId.current === id) setProject(p); }
    catch (e) { showError(e); }
    finally { setWorking(false); }
  };
  const home = useCallback(() => { currentId.current = null; setProject(null); setError(''); void refreshList().catch(showError); }, [refreshList, showError]);
  useEffect(() => setupPlatform(), []);
  useEffect(() => bindBack(project ? home : null), [project?.id, home]);
  useEffect(() => {
    void (async () => {
      try {
        setConfig(await api<Config>('/config'));
        if (invitationToken) {
          invitationExchange ??= api('/auth/invite', { method: 'POST', body: JSON.stringify({ token: invitationToken }) });
          await invitationExchange;
        } else if (initData()) {
          // Not let in yet (no code for this Telegram account): the code form, without an error.
          try { await api('/auth/telegram', { method: 'POST', body: JSON.stringify({ init_data: initData() }) }); }
          catch (e) { if (!(e instanceof ApiError && e.status === 403)) throw e; }
        }
        try { await refreshList(); setPresets(await api<Preset[]>('/presets')); }
        catch (e) { if (!(e instanceof ApiError && e.status === 401)) throw e; }
      } catch (e) { showError(e); }
      finally { setLoading(false); }
    })();
  }, [refreshList, showError]);
  useEffect(() => {
    if (!project || !me) return;
    const id = project.id;
    const poll = async () => {
      try {
        const p = await api<Project>(`/projects/${id}`);
        if (currentId.current !== id) return;
        setProject(p); setError('');
        if (p.status !== project.status) await refreshList();
      } catch (e) { showError(e); }
    };
    const interval = window.setInterval(() => { if (document.visibilityState === 'visible') void poll(); }, project.busy ? 2500 : 15000);
    const visible = () => { if (document.visibilityState === 'visible') void poll(); };
    document.addEventListener('visibilitychange', visible);
    return () => { window.clearInterval(interval); document.removeEventListener('visibilitychange', visible); };
  }, [project?.id, project?.busy, project?.status, me?.user_id, refreshList, showError]);
  // The step starts from a button low on the page: bring the progress card into view (11.12.2026).
  const progressCard = useRef<HTMLElement | null>(null);
  const lastBusy = useRef<{ id: number | null; busy: boolean }>({ id: null, busy: false });
  useEffect(() => {
    const id = project?.id ?? null, busy = !!project?.busy;
    if (busy && !lastBusy.current.busy && lastBusy.current.id === id) progressCard.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    lastBusy.current = { id, busy };
  }, [project?.id, project?.busy]);

  const execute = async (operation: () => Promise<void>) => {
    setWorking(true); setError('');
    try { await operation(); }
    catch (e) {
      showError(e);
      if (e instanceof ApiError && e.status === 409 && currentId.current) {
        setProject(await api<Project>(`/projects/${currentId.current}`).catch(() => project));
      }
    } finally { setWorking(false); }
  };
  const command = async (action: string, values: Record<string, unknown> = {}): Promise<CommandResult> => {
    if (!project) return {};
    let result: CommandResult = {};
    await execute(async () => {
      try {
        const p = await api<Project>(`/projects/${project.id}/commands`, {
          method: 'POST', body: JSON.stringify({ revision: project.revision, action, ...values }),
        });
        result = { project: p };
        setProject(p);
      } catch (error) {
        result = { error: error instanceof Error ? error.message : 'Не удалось сохранить изменения. Повторите попытку.' };
        throw error;
      }
      await refreshList();
    });
    return result;
  };
  const create = async (replace = false) => {
    if (!replace && projects.some(p => p.status === 'in_progress')) { setConfirmation('replace'); return; }
    setConfirmation(null);
    await execute(async () => {
      const p = await api<Project>('/projects', { method: 'POST', body: JSON.stringify({ replace_active: replace }) });
      currentId.current = p.id; setProject(p); await refreshList();
    });
  };
  const upload = async (kind: string, files: FileList | null, number = 1, caption = '') => {
    if (!project || !files?.length) return;
    const saved = Array.from(files);
    await execute(async () => {
      let p = project;
      for (const file of saved) {
        const data = new FormData(); data.append('file', file);
        const query = new URLSearchParams({ kind, revision: String(p.revision), number: String(number), caption });
        p = await api<Project>(`/projects/${p.id}/uploads?${query}`, { method: 'POST', body: data });
        setProject(p);
      }
    });
  };
  const confirm = async () => {
    const action = confirmation; setConfirmation(null);
    if (action === 'replace') await create(true);
    if (action === 'cancel') await command('cancel');
    if (action === 'delete' && project) await execute(async () => {
      await api(`/projects/${project.id}`, { method: 'DELETE' });
      currentId.current = null; setProject(null); await refreshList();
    });
  };
  const active = projects.find(p => p.status === 'in_progress');
  return <div className="app-shell">
    <aside className="sidebar">
      <button className="brand" onClick={home}><img className="brand-logo" src={brandIcon} alt=""/><span className="brand-text"><b>Презентац<span className="ii">ИИ</span>я</b><small className="brand-by">технология PowerGuide</small><small className="brand-tag">презентации с ИИ</small></span></button>
      <div className="side-content">
        <h2>От замысла<br/>к убедительным<br/>слайдам.</h2><p>Соберите материалы,<br/>согласуйте план —<br/>остальное сделает ИИ.</p>
        <div className="side-deck" aria-hidden="true"><div className="deck-back"/><div className="deck-front"><span>POWERGUIDE</span><strong>Идеи, которые<br/>видно.</strong><div className="deck-circle"/><div className="deck-lines"/></div></div>
      </div>
      <div className="pilot"><span className="dot"/> Закрытый пилот <span className="version">v0.1</span></div>
    </aside>
    <main>
      <header className="topbar"><div><span className="mobile-brand"><img className="brand-logo logo-light" src={brandIconLight} alt=""/><img className="brand-logo logo-dark" src={brandIcon} alt=""/><span><b>Презентац<span className="ii">ИИ</span>я</b><small>технология PowerGuide</small></span></span><span className="desktop-breadcrumb">{project ? <>Мои презентации <span>/</span> Презентация {project.number}</> : 'Мои презентации'}</span></div>
        {me && <div className="account"><span className="avatar">{me.is_dev ? 'Л' : me.is_guest ? 'Т' : 'П'}</span><span>{me.is_dev ? 'Локальный просмотр' : me.is_guest ? me.name || 'Тестовый аккаунт' : me.generations_limit != null ? 'Презентации' : 'Участник пилота'}{me.generations_limit != null && <small>Осталось {me.generations_left} из {me.generations_limit}</small>}</span></div>}
      </header>
      <div className="content">
        {error && <div className="alert error" role="alert"><div>{error}{error.startsWith(OUT_OF_GENERATIONS) && <SupportProject support={config?.support}/>}</div><button aria-label="Закрыть сообщение" onClick={() => setError('')}>×</button></div>}
        {loading ? <div className="empty"><span className="spinner"/><h2>Открываем PowerGuide…</h2></div> : !me ?
          <section className="welcome"><span className="eyebrow">ВАША ПРЕЗЕНТАЦИЯ</span><h1>Начните с идеи.</h1>{(config?.about ?? ABOUT).split('\n\n').map(p => <p className="lead" key={p}>{p}</p>)}
            <div className="card login"><h2>Добро пожаловать</h2><p>Для доступа к ПрезентацИИ нужен инвайт-код.</p>
              <CodeLogin working={working} submit={code => execute(async () => {
                await api('/auth/code', { method: 'POST', body: JSON.stringify({ code, init_data: initData() }) });
                await refreshList(); setPresets(await api<Preset[]>('/presets'));
              })}/>
              <p className="hint">Нет кода? <a href={config?.request_code_url ?? 'https://t.me/PowerGuide_ru'} target="_blank" rel="noopener noreferrer">Запросить</a></p>
              {config?.dev_login && <button className="primary" disabled={working} onClick={() => void execute(async () => {
                await api('/auth/dev', { method: 'POST' }); await refreshList(); setPresets(await api<Preset[]>('/presets'));
              })}>Открыть локальную версию <span>↗</span></button>}
            </div>
          </section> : !project ? <>
          <section className="page-heading"><div><span className="eyebrow">ИДЕЯ → ПЛАН → СЛАЙДЫ</span><h1>Мои презентации</h1></div><button className="primary" disabled={working} onClick={() => void create()}>＋ Новая презентация</button></section>
          {active && <button className="active-banner" onClick={() => void open(active.id)}><span className="active-symbol">◷</span><span><small>ПРОДОЛЖИТЬ РАБОТУ</small><strong>{active.title}</strong></span><span>Открыть →</span></button>}
          <div className="section-label"><h2>Все презентации</h2><span>{projects.length}</span></div>
          {!projects.length ? <section className="card empty"><div className="empty-icon">▤</div><h2>Пока тут пусто</h2><p>Расскажите, что хотите донести до аудитории.<br/>Мы сделаем из этого PowerPoint-презентацию.</p><div className="feature-row"><span>До {me?.slide_limit ?? 6} слайдов</span><span>Редактируемый PowerPoint</span></div></section> :
            <div className="project-grid">{projects.map(p => <button className="card project-card" key={p.id} onClick={() => void open(p.id)}>
              <div className={'project-cover cover-'+p.status}><span>POWERGUIDE</span><strong>{p.title}</strong><span className="cover-arrow">↗</span></div>
              <div className="project-info"><span className={'badge '+p.status}>{statusLabel(p.status)}</span><small>{new Date(p.created_at.replace(' ', 'T')+'Z').toLocaleDateString('ru-RU')}</small></div><h3>{p.title}</h3><p>{p.origin === 'chat' ? 'Создана в чате' : 'Создана в приложении'} <span>→</span></p>
            </button>)}</div>}
          </> : <>
            <button className="back-link" onClick={home}>← Все презентации</button>
            <section className="project-heading"><div><span className="eyebrow">ПРЕЗЕНТАЦИЯ {project.number}</span><h1>{project.title}</h1></div><span className={'badge '+project.status}>{statusLabel(project.status)}</span></section>
            {project.origin === 'miniapp' && <ol className="stepper">{stepNames.map((name, i) => <li key={name} className={i === stepIndex[project.stage] ? 'current' : i < stepIndex[project.stage] ? 'done' : ''}><span>{i < stepIndex[project.stage] ? '✓' : i+1}</span><small>{name}</small></li>)}</ol>}
            {project.busy && <section ref={progressCard} className="card progress" aria-live="polite"><span className="spinner"/><div><h2>{project.job?.progress || 'Готовим презентацию…'}</h2>{project.job?.estimate && <p className="estimate">{project.job.estimate}.</p>}{project.job?.overdue && <p className="estimate">{project.job.overdue}.</p>}<p>Можно закрыть страницу — работа не остановится. Готовая презентация появится здесь{me?.telegram ? ' и придёт в Telegram' : ''}.</p></div></section>}
            {!project.busy && project.job && ['failed','interrupted'].includes(project.job.status) && <div className="alert warning"><div><strong>{project.job.status === 'interrupted' ? 'Работа была прервана' : project.job.action === 'deliver' ? 'Не удалось отправить результат в чат' : 'Не удалось завершить шаг'}</strong><p>{project.job.error || 'Сохранённые этапы будут использованы повторно.'}</p>{project.job.error?.startsWith(OUT_OF_GENERATIONS) && <SupportProject support={config?.support}/>}</div>
              {project.actions.includes('retry') && <button className="secondary" disabled={working} onClick={() => void command('retry')}>Продолжить</button>}
              {project.actions.includes('deliver') && !me.is_dev && !me.is_guest && <button className="secondary" disabled={working} onClick={() => void command('deliver')}>Отправить ещё раз</button>}
              {project.actions.includes('generate') && project.mode === 'editable' && <button className="secondary" disabled={working} onClick={() => void command('generate',{mode:'standard'})}>Перейти к стандартному режиму</button>}
            </div>}
            <fieldset className="workspace" disabled={working || project.busy}>
              {project.origin === 'chat' && project.status === 'in_progress' ? <section className="card empty"><h2>Продолжите в чате бота</h2><p>Эта презентация начата в Telegram-чате. Здесь появятся её готовые результаты.</p><button className="secondary" onClick={() => void create()}>Создать новую в приложении</button></section> : <>
                {project.stage === 'sources' && <Sources key={project.id} project={project} command={command} upload={upload}/>}
                {project.stage === 'survey' && <Survey key={project.id+':survey'} project={project} command={command} volume={{choices: me?.volume_choices ?? config?.volume_choices ?? VOLUME_CHOICES, pro: me?.volume_pro ?? config?.volume_pro ?? '6+ слайдов в Pro-версии'}} usage={config?.usage_choices ?? USAGE_CHOICES} proMessage={config?.pro_message ?? PRO_MESSAGE}/>}
                {project.stage === 'plan' && <Plan project={project} command={command} upload={upload} slideTypes={config?.slide_types ?? []} limits={{slides: project.max_slides ?? config?.max_slides ?? 6, photos: config?.max_photo_slides ?? 2, photoMin: config?.photo_min ?? [1280, 720]}} proMessage={config?.pro_message ?? PRO_MESSAGE}/>}
                {project.stage === 'style' && <section className="card form-card"><span className="eyebrow">ШАГ 4 / ДИЗАЙН</span><h2>Выберите оформление</h2><p>{project.standard_only ? 'Выберите готовый стиль — он задаст оформление всех слайдов.' : 'Загрузите свой референс или используйте готовый стиль.'}</p>
                  <div className="preset-grid">{presets.map(p => <button key={p.number} className="preset" onClick={() => void command('select_style',{preset:p.number})}><img src={p.preview} alt={`Пример оформления стиля ${p.number}`}/><span>Стиль {p.number} →</span></button>)}</div>
                  {!project.standard_only && <><label className="upload-box">＋ Загрузить референс <small>Картинка (JPG, PNG, WebP) до 10 МБ или файл PDF / PowerPoint (.pptx) до 20 МБ</small><input type="file" accept="image/jpeg,image/png,image/webp,application/pdf,.pdf,.pptx,application/vnd.openxmlformats-officedocument.presentationml.presentation" onChange={e => { void upload('reference',e.currentTarget.files); e.currentTarget.value=''; }}/></label>
                  {project.reference && (project.reference_kind === 'image' ? <img className="reference" src={project.reference} alt="Ваш референс"/> : <p className="hint">Ваш референс: {project.reference_name || 'файл'}</p>)}
                  <div className="form-actions"><button className="primary" onClick={() => void command('select_style')}>{project.reference ? 'Создать фон по референсу' : 'Подобрать дизайн автоматически'} →</button></div></>}
                </section>}
                {project.stage === 'background' && <Background project={project} command={command} proMessage={config?.pro_message ?? PRO_MESSAGE}/>}
                {project.stage === 'mode' && <section className="card form-card"><div className="form-actions"><button className="primary" onClick={() => void command('generate',{mode: config?.modes.includes('editable') ? 'editable' : 'standard'})}>Создать презентацию →</button></div></section>}
                {project.stage === 'complete' && <section className="card form-card"><h2>Ваша презентация готова</h2><p>Скачайте результат, слайды показаны ниже.</p><Downloads project={project}/><SupportProject support={config?.support}/>
                  {!!project.previews.length && <div className="slide-previews">{project.previews.map(s => <figure key={s.number}><img src={s.url} alt={`Слайд ${s.number}`} loading="lazy"/><figcaption>Слайд {s.number}</figcaption></figure>)}</div>}
                  {project.text_report && <details><summary>Результат проверки текста</summary><p className="pre-wrap">{project.text_report.replace(/<[^>]*>/g,'')}</p></details>}
                </section>}
                {project.stage === 'cancelled' && <section className="card empty"><h2>Презентация отменена</h2><p>Но можно сделать новую.</p><button className="primary" onClick={() => void create()}>Новая презентация</button></section>}
              </>}
            </fieldset>
            <div className="project-tools">{project.status === 'in_progress' && project.origin === 'miniapp' && <button className="text-button" disabled={working} onClick={() => setConfirmation('cancel')}>Отменить презентацию</button>}<button className="text-button danger" disabled={working} onClick={() => setConfirmation('delete')}>Удалить проект и файлы</button></div>
          </>}
        <footer>PowerGuide <span>Ваша идея. Убедительная форма.</span></footer>
      </div>
    </main>
    {working && <div className="working" role="status"><span className="spinner"/> Сохраняем…</div>}
    {confirmation && <div className="modal-overlay"><section className="card modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"><h2 id="modal-title">{confirmation === 'replace' ? 'Начать новую презентацию?' : confirmation === 'delete' ? 'Удалить презентацию?' : 'Остановить работу?'}</h2><p>{confirmation === 'replace' ? 'Текущая незавершённая презентация будет отменена. Её генерация остановится.' : confirmation === 'delete' ? 'Проект, исходные материалы и готовые файлы будут удалены. Это действие нельзя отменить.' : 'Работа над презентацией будет прервана, продолжить её будет нельзя.'}</p><div className="form-actions"><button className="secondary" onClick={() => setConfirmation(null)}>Назад</button><button className="primary" onClick={() => void confirm()}>{confirmation === 'delete' ? 'Удалить' : confirmation === 'replace' ? 'Создать новую' : 'Остановить'}</button></div></section></div>}
  </div>;
}

type CommandResult = { project?: Project; error?: string };
type Props = { project: Project; command: (action: string, values?: Record<string, unknown>) => Promise<CommandResult> };
type Upload = { upload: (kind: string, files: FileList | null, number?: number, caption?: string) => Promise<void> };

function Sources({project,command,upload}: Props & Upload) {
  const [description,setDescription] = useState(project.description);
  const [ratio,setRatio] = useState(project.answers['design.ratio'] || '16:9');
  const sourceList = project.sources.map(file => file.position).join(',');
  const [confirmedList, setConfirmedList] = useState(project.sources_confirmed ? sourceList : null);
  const [comments, setComments] = useState<Record<number, string>>({});
  const confirmed = confirmedList === sourceList;
  const analyzeDisabled = !description.trim() || (!!sourceList && !confirmed);
  const values = {
    description, ratio, sources_confirmed: confirmed,
    source_comments: Object.fromEntries(project.sources
      .filter(file => comments[file.position] !== undefined)
      .map(file => [file.position, comments[file.position]])),
  };
  const removeSource = async (position: number) => {
    const result = await command('delete_source', {source_position: position});
    if (!result.project) return;
    setComments(current => {
      const next = {...current};
      delete next[position];
      return next;
    });
    setConfirmedList(confirmed ? result.project.sources.map(file => file.position).join(',') : null);
  };
  const removeButton = (file: Project['sources'][number]) => (
    <button type="button" className="text-button danger remove-source"
      aria-label={`Удалить файл ${file.position} — ${file.name}`}
      onClick={() => void removeSource(file.position)}>Удалить</button>
  );
  return <section className="card form-card"><span className="eyebrow">ШАГ 1 / ИСХОДНЫЕ МАТЕРИАЛЫ</span><h2>О чём презентация?</h2><p>Изложите идею презентации так, как вам удобно. Например, без готового плана — разберёмся.</p>
    <label>Описание презентации <span className="required">*</span><textarea value={description} maxLength={20000} onChange={e=>setDescription(e.target.value)} placeholder="Например: презентация новой услуги для руководителей малого бизнеса. Нужно объяснить пользу и пригласить на консультацию…" rows={5}/></label>
    <label>Формат слайдов<select value={ratio} onChange={e=>setRatio(e.target.value)}><option value="16:9">16:9 — широкоформатный</option><option value="4:3">4:3 — классический</option></select></label>
    <label className="upload-box">＋ Добавить исходные данные<small>PDF, Word, Excel, PowerPoint, TXT, CSV, изображения<br/>До 10 файлов, каждый до 20 МБ</small><input type="file" multiple accept=".pdf,.doc,.docx,.ppt,.pptx,.xlsx,.txt,.csv,.jpg,.jpeg,.png,.webp" onChange={e=>{void upload('source',e.currentTarget.files);e.currentTarget.value='';}}/></label>
    {!!project.sources.length && (confirmed ? (
      <table className="source-comments" aria-label="Комментарии к исходным файлам">
        <caption>Если нужно — укажите, что использовать из каждого файла.</caption>
        <colgroup><col className="source-name-column"/><col/></colgroup>
        <thead><tr><th scope="col">Файл</th><th scope="col">Комментарий</th></tr></thead>
        <tbody>{project.sources.map(file => (
          <tr key={file.position}>
            <th scope="row">{file.name}{removeButton(file)}</th>
            <td><textarea aria-label={`Комментарий к файлу ${file.position} — ${file.name}`}
              value={comments[file.position] ?? file.comment} rows={2} maxLength={2000}
              placeholder="Например, используйте данные из таблицы 2"
              onChange={e => setComments({...comments, [file.position]: e.target.value})}/></td>
          </tr>
        ))}</tbody>
      </table>
    ) : (
      <div className="source-confirmation">
        <ul className="file-list">{project.sources.map(file => <li key={file.position}><span aria-hidden="true">▤</span><span className="source-file-name">{file.name}</span>{removeButton(file)}</li>)}</ul>
        <button type="button" className="secondary" onClick={() => setConfirmedList(sourceList)}>Готово, все файлы добавлены</button>
      </div>
    ))}
    <p className="hint">Ссылки на документы пока не читаются. Прикрепите сами файлы.</p>
    <Pictures project={project} command={command} upload={upload} confirmed={!project.sources.length || confirmed}/>
    <div className="form-actions"><button className="secondary" disabled={!description.trim()} onClick={()=>void command('save_sources',values)}>Сохранить черновик</button><button className="primary" disabled={analyzeDisabled} onClick={()=>void command('analyze',values)}>Продолжить →</button></div>
  </section>;
}
// Step 1: the user's own pictures; the ones found in the files are only counted here. Up to 6
// that fit the topic are chosen by the model on «Продолжить»; in the plan the user may
// put any found picture on a slide instead.
function Pictures({project,command,upload,confirmed}: Props & Upload & {confirmed: boolean}) {
  const found = project.pictures.filter(p => !p.own);
  const own = project.pictures.filter(p => p.own);
  const total = found.length + project.pictures_hidden.over - project.pictures.filter(p => !p.own && !p.use).length;
  return <section className="pictures" aria-labelledby="pictures-title">
    <div className="section-sub"><h3 id="pictures-title">Изображения для слайдов</h3></div>
    {!confirmed ? null : found.length ? <p className="hint">В материалах найдено изображений: {Math.max(total, found.length)}. Подходящие по теме (до 6) подберём, когда нажмёте «Продолжить». Куда какое — предложим в плане, там можно поменять.</p>
      : !!project.sources.length && <p className="hint">В материалах не нашлось изображений, подходящих для слайдов.</p>}
    {!!own.length && <div className="pool">{own.map(p => <figure key={p.key} className="tile">
      <img src={p.url} alt={p.source} loading="lazy"/>
      <figcaption><b>Ваше изображение</b><br/>{p.width}×{p.height}</figcaption>
      <button type="button" className="text-button danger" onClick={() => void command('delete_picture', {picture: p.key})}>Убрать</button>
    </figure>)}</div>}
    {!!project.pictures_hidden.unread && <p className="hint">В материалах очень много изображений: {project.pictures_hidden.unread} крупных не просмотрены.</p>}
    <label className="upload-box">＋ Добавить свои фото и изображения<small>Их предложим в первую очередь. Не обязательно к конкретному слайду — распределим сами. JPG, PNG или WebP, до 10 МБ</small><input type="file" multiple accept="image/jpeg,image/png,image/webp" onChange={e => { void upload('picture', e.currentTarget.files); e.currentTarget.value=''; }}/></label>
  </section>;
}
const usageKey = 'audience.usage';
// How the presentation is used — a button (the server sends the same texts); it chooses the prompts' corridor.
const USAGE_CHOICES = ['Только выступление', 'Рассылка', 'И выступление, и рассылка'];

const volumeKey = 'audience.volume';
// The volume is chosen by a button (the server sends the same texts); more slides is the Pro version.
const VOLUME_CHOICES = ['3–4 слайда', '5–6 слайдов'];
function surveyChoices(): Record<string, {label?: string; options: string[]}> {
  return {
    'audience.viewers': {options: ['1', 'до 5', 'до 20', 'до 100', 'больше 100', 'не знаю']},
    'source.task': {label: 'Что нужно сделать?', options: ['Разработать презентацию с нуля', 'Переработать существующую презентацию']},
    'source.research': {options: ['да', 'нет']},
  };
}

function normalizeSurveyChoice(key: string, answer: string, options: string[]): string {
  const normalize = (value: string) => value.trim().toLowerCase().replaceAll('ё', 'е').replace(/[.!?]+$/, '');
  const value = normalize(answer);
  const exact = options.find(option => normalize(option) === value);
  if (exact) return exact;
  if (!value || value === 'не указано') return '';

  if (key === usageKey) {  // as the server reads it (usage_choice)
    const talk = /выступ|доклад|показ|презентовать|на экране|в зале|конференц/.test(value);
    const mail = /рассыл|отправ|почт|читат|прочт|самостоятельн|без докладчик|раздат/.test(value);
    if ((talk && mail) || /вс[её] вместе|оба|универсальн|на все случаи|и то,? и другое/.test(value)) return options[2] ?? '';
    return mail ? options[1] ?? '' : talk ? options[0] ?? '' : '';
  }
  if (key === 'audience.viewers') {
    if (/^(?:неизвестно|пока не знаю)$/.test(value)) return 'не знаю';
    const match = value.match(/^(\d+)\s*(?:человек[аи]?|зрител(?:ь|я|ей))?$/);
    if (match && Number(match[1]) >= 1) {
      const count = Number(match[1]);
      if (count === 1) return '1';
      return [5, 20, 100].map(limit => ({limit, label: `до ${limit}`}))
        .find(option => count <= option.limit)?.label ?? 'больше 100';
    }
  }
  if (key === 'audience.volume') {
    const count = value.match(/^(\d+)\s+слайд(?:а|ов)?$/)?.[1];
    if (count && options.includes(count)) return count;
  }
  if (key === volumeKey) {  // a number of slides, as the server reads it; minutes and over the limit: choose again
    if (/мин|час/.test(value)) return '';
    const numbers = (value.match(/\d+/g) ?? []).map(Number).filter(n => n <= 100);
    const top = numbers.length ? Math.max(...numbers) : 0;
    const most = options.length > 2 ? 10 : 6;
    return top < 1 || top > most ? '' : options[top <= 4 ? 0 : top <= 6 ? 1 : 2] ?? '';
  }
  if (key === 'source.task') {
    if (/^(?:создать |разработать )?(?:презентацию )?с нуля$/.test(value)) return options[0];
    if (/^(?:переработать|оптимизировать)(?: (?:уже )?существующую)?(?: презентацию)?$/.test(value)) return options[1];
  }
  if (key === 'source.research') {
    if (/^(?:не нужен|не нужно|не требуется|нет, не (?:нужен|нужно|требуется))$/.test(value)) return 'нет';
    if (/^(?:нужен|нужно|требуется|да, (?:нужен|нужно|требуется))$/.test(value)) return 'да';
  }
  return '';
}

function Survey({project,command,volume,usage,proMessage}: Props & {volume: {choices: string[]; pro: string}; usage: string[]; proMessage: string}) {
  const choices = surveyChoices();
  const [pro, setPro] = useState(false);
  const [answers, setAnswers] = useState<Record<string, string>>(() => Object.fromEntries(project.questions.map(question => {
    const raw = project.answers[question.key] || '';
    const choice = question.key === volumeKey ? {options: volume.choices} : question.key === usageKey ? {options: usage} : choices[question.key];
    return [question.key, choice ? normalizeSurveyChoice(question.key, raw, choice.options) : raw === 'Не указано' ? '' : raw];
  })));
  const confirm = (autopilot: boolean) => void command('confirm_survey', {answers, autopilot});
  return <section className="card form-card">
    <span className="eyebrow">ШАГ 2 / БРИФ</span><h2>Проверьте бриф на презентацию</h2>
    <p>Дополните или исправьте его. Если нет идей — поля можно оставить пустыми. Укажите только число слайдов в презентации.</p>
    <div className="survey-grid">{project.questions.map(question => {
      const choice = choices[question.key];
      const value = answers[question.key] || '';
      const raw = project.answers[question.key]?.trim();
      const change = (text: string) => setAnswers(current => ({...current, [question.key]: text}));
      if (question.key === usageKey) return <div key={question.key}>
        <span className="field-label">{question.brief || question.text}</span>
        <div className="opts" role="group" aria-label={question.text}>
          {usage.map(option => <button type="button" key={option} className={'chip' + (value === option ? ' on' : '')} aria-pressed={value === option} onClick={() => change(value === option ? '' : option)}>{option}</button>)}
        </div>
        <p className="hint">В презентации для рассылки слайды получат дополнительные пояснения, необходимые для понимания слайдов без участия спикера.</p>
        {!value && raw && raw.toLowerCase() !== 'не указано' && <p className="hint survey-previous-answer">Ранее найденный ответ: {raw}</p>}
      </div>;
      if (question.key === volumeKey) return <div key={question.key}>
        <span className="field-label">{question.brief || question.text}</span>
        <div className="opts" role="group" aria-label={question.text}>
          {volume.choices.map(option => <button type="button" key={option} className={'chip' + (value === option ? ' on' : '')} aria-pressed={value === option} onClick={() => { change(option); setPro(false); }}>{option}</button>)}
          <button type="button" className={'chip pro-chip' + (pro ? ' on' : '')} aria-pressed={pro} onClick={() => setPro(true)}>{volume.pro}</button>
        </div>
        <p className="hint">Для выступления — примерно 1–2 минуты на слайд.</p>
        {pro && <div className="alert pro" role="status"><ProNote message={proMessage}/></div>}
        {!value && raw && raw.toLowerCase() !== 'не указано' && <p className="hint survey-previous-answer">Ранее найденный ответ: {raw}</p>}
      </div>;
      return <div key={question.key}>
        <label>{choice?.label ?? question.brief ?? question.text}{choice ?
          <select value={value} onChange={e => change(e.target.value)}>
            <option value="">Не выбрано</option>
            {choice.options.map(option => <option key={option}>{option}</option>)}
          </select> :
          <textarea value={value} onChange={e => change(e.target.value)} maxLength={10000} rows={3} placeholder={question.text}/>}
        </label>
        {choice && !value && raw && raw.toLowerCase() !== 'не указано' && <p className="hint survey-previous-answer">Ранее найденный ответ: {raw}</p>}
      </div>;
    })}</div>
    <div className="form-actions"><button className="secondary" disabled={!answers[volumeKey]} title={answers[volumeKey] ? undefined : 'Выберите объём'} onClick={() => confirm(false)}>Согласовывать ход работы</button><button className="primary" disabled={!answers[volumeKey]} title={answers[volumeKey] ? undefined : 'Выберите объём'} onClick={() => confirm(true)}>Сделать презентацию без вопросов →</button></div>
  </section>;
}
type SlideDraft = { title: string; type: string; content: string };
const sameSlide = (draft: SlideDraft, slide: Project['slides'][number]) =>
  draft.title === slide.title && draft.type === slide.type && draft.content === slide.content;

const PHOTO = 'фото';
const TITLE = 'титульный';
// Until the Pro version is ready every offer of it shows this message (the server sends the same text).
const PRO_MESSAGE = 'Для доступа к pro-версии напишите нам на t.me/PowerGuide_ru';
function ProNote({message}: {message: string}) {
  const link = message.match(/t\.me\/\w+/)?.[0];
  if (!link) return <p>{message}</p>;
  const [before, after] = message.split(link);
  return <p className="pro-note">{before}<a href={`https://${link}`} onClick={e => { e.preventDefault(); openTelegramChat(`https://${link}`); }}>{link}</a>{after}</p>;
}
type PlanDialog = { kind: 'delete' | 'photo'; number: number } | null;
type Limits = { slides: number; photos: number; photoMin: [number, number] };
// Why a picture cannot go on a photo slide (the same rule as the server's photo_problem); '' if it can.
const photoProblem = (width: number, height: number, [minW, minH]: [number, number]) =>
  width <= height ? 'На весь слайд можно поставить только горизонтальное изображение'
  : width < minW || height < minH ? `Изображение мелкое для всего слайда — будет нечётким (нужно от ${minW}×${minH})` : '';
type Slide = Project['slides'][number];

function Plan({project,command,upload,slideTypes,limits,proMessage}: Props & Upload & {slideTypes: string[]; limits: Limits; proMessage: string}) {
  const [dialog,setDialog] = useState<PlanDialog>(null);
  const [drafts,setDrafts] = useState<Record<number,SlideDraft>>({});
  const [captions,setCaptions] = useState<Record<number,string>>({});
  const [saveErrors,setSaveErrors] = useState<Record<number,string>>({});
  const [dragged,setDragged] = useState<number | null>(null);
  const dirtyNumbers = project.slides.filter(s => drafts[s.number] && !sameSlide(drafts[s.number], s)).map(s => s.number);
  const dirty = dirtyNumbers.length > 0;
  const discard = (number: number) => {
    setDrafts(current => { const next = {...current}; delete next[number]; return next; });
    setSaveErrors(current => ({...current,[number]:''}));
  };
  const change = (slide: Slide, field: keyof SlideDraft, value: string) => {
    setDrafts(current => ({...current, [slide.number]: {...(current[slide.number] ?? {title: slide.title, type: slide.type, content: slide.content}), [field]: value}}));
    setSaveErrors(current => ({...current,[slide.number]:''}));
  };
  const save = async (number: number, values?: SlideDraft) => {
    const draft = values ?? drafts[number];
    setSaveErrors(current => ({...current,[number]:''}));
    const result = await command('edit_slide',{number,title:draft.title,slide_type:draft.type,content:draft.content});
    if (result.project) {
      // The server normalizes spaces. Compare against its fields after saving,
      // without clearing drafts of other slides.
      discard(number);
    } else if (result.error) {
      setSaveErrors(current => ({...current,[number]:result.error!}));
    }
  };
  // Drafts are kept by slide number: the order changes only when nothing is left unsaved.
  const move = (number: number, to: number) => { if (!dirty && to !== number) void command('move_slide', {number, to}); };
  const placed = project.slides.some(s => s.reason);
  const count = project.slides.length;
  return <section className="plan-editor"><div className="card form-card"><span className="eyebrow">ШАГ 3 / СТРУКТУРА</span><h2>Сначала — правильная история</h2><p>Проверьте каждый слайд: заголовок, тип и содержание. {placed ? 'Где изображение уместно, мы его уже поставили — проверьте и поменяйте, если нужно.' : 'Добавьте изображения, которые нужно использовать.'} Порядок слайдов меняется стрелками или перетаскиванием за ⠿.</p>{project.notes.map((n,i)=><p className="note" key={i}>{n}</p>)}<Unused project={project}/></div>
    {project.slides.map(s=>{
      const draft = drafts[s.number] ?? {title: s.title, type: s.type, content: s.content};
      const changed = !!drafts[s.number] && !sameSlide(drafts[s.number], s);
      const error = saveErrors[s.number];
      const describedBy = error ? `slide-error-${s.number}` : undefined;
      const photo = s.type === PHOTO;
      const number = <div className="slide-number">{String(s.number).padStart(2,'0')}<small>{photo ? 'ФОТО' : 'СЛАЙД'}</small>
        <div className="reorder">
          <span className="drag-handle" draggable={!dirty} title={dirty ? 'Сначала сохраните изменения слайдов' : 'Перетащите, чтобы поменять порядок'} aria-hidden="true"
            onDragStart={e => { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', String(s.number)); setDragged(s.number); }}
            onDragEnd={() => setDragged(null)}>⠿</span>
          <button type="button" aria-label={`Переместить слайд ${s.number} выше`} disabled={dirty || s.number === 1} onClick={() => move(s.number, s.number - 1)}>↑</button>
          <button type="button" aria-label={`Переместить слайд ${s.number} ниже`} disabled={dirty || s.number === count} onClick={() => move(s.number, s.number + 1)}>↓</button>
        </div></div>;
      const drop = {
        onDragOver: (e: React.DragEvent) => { if (dragged !== null && dragged !== s.number) e.preventDefault(); },
        onDrop: (e: React.DragEvent) => { e.preventDefault(); const from = Number(e.dataTransfer.getData('text/plain')); setDragged(null); if (from) move(from, s.number); },
      };
      const className = 'card slide-editor' + (photo ? ' photo-slide' : '') + (dragged !== null && dragged !== s.number ? ' drop-target' : '') + (dragged === s.number ? ' dragging' : '');
      if (photo) return <article className={className} key={s.number} {...drop}>{number}<div className="slide-body">
        <PhotoSlide project={project} slide={s} limits={limits} command={command} upload={upload} save={values => save(s.number, values)} error={error}/>
      </div></article>;
      return <article className={className} key={s.number} {...drop}>{number}<div className="slide-body">
        <label>Заголовок<input aria-label={`Заголовок слайда ${s.number}`} aria-invalid={!!error} aria-describedby={describedBy} maxLength={1000} value={draft.title} onChange={e=>change(s,'title',e.target.value)}/></label>
        <label>Тип слайда<select aria-label={`Тип слайда ${s.number}`} aria-invalid={!!error} aria-describedby={describedBy} value={draft.type} onChange={e=>change(s,'type',e.target.value)}>
          {!draft.type && <option value="">— выберите тип —</option>}
          {slideTypes.map(type => <option key={type} value={type}>{type}</option>)}
        </select></label>
        <label>Содержание<textarea aria-label={`Содержание слайда ${s.number}`} aria-invalid={!!error} aria-describedby={describedBy} rows={7} maxLength={20000} value={draft.content} onChange={e=>change(s,'content',e.target.value)}/></label>
        {s.missing.map((n,i)=><p className="note" key={i}>Не хватает данных: {n}</p>)}
        {changed && <div className="form-actions"><button className="secondary" disabled={!draft.title.trim() || !draft.type || !draft.content.trim()} onClick={()=>void save(s.number)}>Сохранить слайд</button><button className="text-button" onClick={()=>discard(s.number)}>Отменить правки</button></div>}
        {error && <div className="alert error" id={`slide-error-${s.number}`} role="alert">{error}</div>}
        <SlidePicture project={project} slide={s} command={command} upload={upload} limits={limits} caption={captions[s.number]||''} setCaption={value=>setCaptions({...captions,[s.number]:value})} askPhoto={() => setDialog({kind: 'photo', number: s.number})}/>
        {s.type !== TITLE && <div className="slide-delete"><button type="button" className="text-button danger" disabled={dirty} title={dirty ? 'Сначала сохраните изменения слайдов' : undefined} onClick={() => setDialog({kind: 'delete', number: s.number})}>Удалить слайд</button></div>}
      </div></article>;
    })}
    <div className="card form-card"><div className="form-actions">{dirty&&<span className="hint" role="status">Несохранённые слайды: {dirtyNumbers.join(', ')}. Нажмите «Сохранить слайд» под каждой изменённой карточкой.</span>}<button className="primary" disabled={dirty||!project.slides.length||project.slides.some(s=>!s.type)} onClick={()=>void command('accept_plan')}>План подходит, перейти к дизайну →</button></div>
      {project.slides.some(s=>!s.type) && <p className="hint">Выберите тип для слайдов: {project.slides.filter(s=>!s.type).map(s=>s.number).join(', ')}.</p>}</div>
    {dialog && <PlanModal key={dialog.kind + dialog.number} project={project} command={command} dialog={dialog} limits={limits} proMessage={proMessage} close={() => setDialog(null)}/>}
  </section>;
}

function PlanModal({project, command, dialog, limits, proMessage, close}: Props & {dialog: NonNullable<PlanDialog>; limits: Limits; proMessage: string; close: () => void}) {
  const [remove, setRemove] = useState<number | null>(null);
  const [pro, setPro] = useState(false);
  const slide = project.slides.find(s => s.number === dialog.number);
  if (!slide) return null;
  const run = async (action: string, values: Record<string, unknown>) => { const result = await command(action, values); if (result.project) close(); };
  if (dialog.kind === 'delete') return <div className="modal-overlay"><section className="card modal" role="dialog" aria-modal="true" aria-labelledby="plan-modal-title">
    <h2 id="plan-modal-title">Удалить слайд {slide.number}?</h2>
    <p>«{slide.title}» уйдёт из плана{slide.image ? ' вместе с изображением' : ''}, слайды после него сдвинутся.{slide.image ? ' Изображение из материалов можно будет поставить на другой слайд через «Заменить».' : ''}</p>
    <div className="form-actions"><button className="secondary" onClick={close}>Назад</button><button className="primary" onClick={() => void run('delete_slide', {number: slide.number})}>Удалить</button></div>
  </section></div>;
  const candidates = project.slides.filter(s => s.number !== slide.number && s.type !== PHOTO && s.type !== TITLE);
  return <div className="modal-overlay"><section className="card modal" role="dialog" aria-modal="true" aria-labelledby="plan-modal-title">
    <h2 id="plan-modal-title">Фото на весь слайд</h2>
    <p>В обычной версии — до {limits.slides} слайдов, а фото на весь слайд добавляет ещё один. Удалите один из слайдов или перейдите на Pro-версию — в ней слайдов больше.</p>
    <fieldset className="remove-list"><legend>Какой слайд удалить</legend>
      {candidates.map(s => <label key={s.number}><input type="radio" name="remove" checked={remove === s.number} onChange={() => setRemove(s.number)}/><span>{s.number}. {s.title}</span></label>)}
    </fieldset>
    {pro && <div className="alert pro" role="status"><ProNote message={proMessage}/></div>}
    <div className="form-actions"><button className="text-button" onClick={close}>Назад</button><button className="secondary" onClick={() => setPro(true)}>Pro-версия</button><button className="primary" disabled={remove === null} onClick={() => void run('add_photo_slide', {number: slide.number, remove})}>Удалить и добавить фото</button></div>
  </section></div>;
}

function PhotoSlide({project, slide: s, limits, command, upload, save, error}: Props & Upload & {slide: Slide; limits: Limits; save: (values: SlideDraft) => Promise<void>; error?: string}) {
  const [caption, setCaption] = useState(s.content);
  const [open, setOpen] = useState(false);
  useEffect(() => setCaption(s.content), [s.content]);
  const changed = caption.trim() !== s.content.trim();
  const photos = new Set(project.slides.filter(x => x.type === PHOTO).map(x => x.picture));
  const choices = byUse(project.pictures).filter(p => !photoProblem(p.width, p.height, limits.photoMin) && p.key !== s.picture && !photos.has(p.key));
  return <>
    <div className="photo-preview">{s.image && <img src={s.image} alt={`Фото на весь слайд ${s.number}`}/>}{caption.trim() && <span>{caption}</span>}</div>
    <p className="hint">Фото на весь слайд: края по длинной стороне могут обрезаться, главное держите ближе к центру. Подпись — на подложке внизу.</p>
    <label>Подпись к фото<input aria-label={`Подпись к фото слайда ${s.number}`} maxLength={200} value={caption} onChange={e => setCaption(e.target.value)}/></label>
    {changed && <div className="form-actions"><button className="secondary" disabled={!caption.trim()} onClick={() => void save({title: caption, type: PHOTO, content: caption})}>Сохранить подпись</button><button className="text-button" onClick={() => setCaption(s.content)}>Отменить</button></div>}
    {error && <div className="alert error" role="alert">{error}</div>}
    <div className="acts"><button type="button" className="text-button" aria-expanded={open} onClick={() => setOpen(!open)}>Заменить фото</button><button type="button" className="text-button danger" onClick={() => void command('remove_photo_slide', {number: s.number})}>Убрать фото-слайд</button></div>
    {open && <div className="picker">
      {!!choices.length && <div className="mini">{choices.map(p => <button type="button" key={p.key} title={p.source} aria-label={`Поставить ${p.source}`} onClick={() => { void command('use_picture', {number: s.number, picture: p.key}); setOpen(false); }}><img src={p.url} alt="" loading="lazy"/></button>)}</div>}
      <p className="hint">Только горизонтальные изображения от {limits.photoMin[0]}×{limits.photoMin[1]}.</p>
      <label className="upload-link">＋ Загрузить новое<input type="file" accept="image/jpeg,image/png,image/webp" onChange={e => { void upload('slide', e.currentTarget.files, s.number, ''); e.currentTarget.value=''; setOpen(false); }}/></label>
    </div>}
  </>;
}

// Pictures to put on a slide by hand: the ones chosen for the plan first, then the other found ones.
const byUse = (pictures: Picture[]) => [...pictures.filter(p => p.use), ...pictures.filter(p => !p.use)];

function Unused({project}: {project: Project}) {
  const [open, setOpen] = useState(false);
  const chosen = project.pictures.filter(p => p.use);
  const unused = chosen.filter(p => !project.slides.some(s => s.picture === p.key));
  if (!unused.length) return null;
  return <div className="unused"><p>Не использованы: {unused.length} из {chosen.length} подобранных изображений. <button type="button" className="text-button" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Скрыть' : 'Показать'}</button></p>
    {open && <><div className="mini">{unused.map(p => <img key={p.key} src={p.url} alt={p.source} title={p.source} loading="lazy"/>)}</div><p className="hint">Поставить на слайд — кнопкой «Заменить» или «Добавить изображение» у нужного слайда.</p></>}
  </div>;
}

function SlidePicture({project, slide: s, command, upload, limits, caption, setCaption, askPhoto}: Props & Upload & {slide: Slide; limits: Limits; caption: string; setCaption: (value: string) => void; askPhoto: () => void}) {
  const [open, setOpen] = useState(false);
  const photoSlides = project.slides.filter(x => x.type === PHOTO);
  const onPhotoSlide = new Set(photoSlides.map(x => x.picture));
  const choices = byUse(project.pictures).filter(p => p.key !== s.picture && !onPhotoSlide.has(p.key));
  const where = (key: string) => project.slides.find(x => x.picture === key)?.number;
  const pick = async (key: string) => { await command('use_picture', {number: s.number, picture: key}); setOpen(false); };
  const from = s.source ? (s.source.startsWith('ваше изображение') ? 'Ваше изображение' : `Из материалов: ${s.source}`) : 'Ваше изображение';
  const wide = !!s.width && !!s.height && s.width > s.height;
  const small = wide ? photoProblem(s.width!, s.height!, limits.photoMin) : '';
  const full = photoSlides.length >= limits.photos ? `Фото на весь слайд — не больше ${limits.photos} на презентацию.` : small;
  const planFull = project.slides.length >= limits.slides;  // the user chooses: delete a slide or the Pro version
  return <div className={'slot' + (s.image ? '' : ' empty')}>
    {s.image ? <>
      <img src={s.image} alt={`Изображение слайда ${s.number}`}/>
      <div>
        <div className="why"><b>{from}</b>{s.caption && <> · {s.caption}</>}{s.reason && <><br/>Почему здесь: {s.reason}</>}</div>
        {wide && <div className="opts" role="group" aria-label={`Место изображения слайда ${s.number}`}>
          <button type="button" className="chip on" aria-pressed="true">Рядом с текстом</button>
          <button type="button" className="chip" aria-pressed="false" disabled={!!full} title={full || 'Отдельный слайд с этим фото на весь экран сразу после этого слайда'} onClick={() => planFull ? askPhoto() : void command('add_photo_slide', {number: s.number})}>На весь слайд</button>
        </div>}
        <div className="opts" role="group" aria-label={`Обрезка изображения слайда ${s.number}`}>
          {(['cover', 'whole'] as const).map(fit => <button type="button" key={fit} className={'chip' + (s.fit === fit ? ' on' : '')} aria-pressed={s.fit === fit} onClick={() => s.fit !== fit && void command('set_fit', {number: s.number, fit})}>{fit === 'cover' ? 'Можно обрезать края' : 'Только целиком'}</button>)}
        </div>
        {wide && full && <p className="hint">{full}</p>}
        <div className="acts"><button type="button" className="text-button" aria-expanded={open} onClick={() => setOpen(!open)}>Заменить</button><button type="button" className="text-button danger" onClick={() => void command('delete_image', {number: s.number})}>Убрать</button></div>
      </div></>
      : <div>Без изображения. <button type="button" className="text-button" aria-expanded={open} onClick={() => setOpen(!open)}>＋ Добавить изображение</button></div>}
    {open && <div className="picker">
      {!!choices.length && <div className="mini">{choices.map(p => <button type="button" key={p.key} title={p.source} aria-label={`Поставить ${p.source}`} onClick={() => void pick(p.key)}><img src={p.url} alt="" loading="lazy"/>{where(p.key) && <em>сл. {where(p.key)}</em>}</button>)}</div>}
      {!!choices.length && <p className="hint">Изображение с другого слайда перейдёт сюда.</p>}
      <div className="slide-photo-form"><label>Подпись к новому изображению<input maxLength={100} value={caption} onChange={e => setCaption(e.target.value)} placeholder="Необязательно, до 100 символов"/></label><label className="upload-link">＋ Загрузить новое<input type="file" accept="image/jpeg,image/png,image/webp" onChange={e => { void upload('slide', e.currentTarget.files, s.number, caption); e.currentTarget.value=''; setOpen(false); }}/></label></div>
    </div>}
  </div>;
}

// «Поддержать проект» (15.12.2026): PayPal by link; Telegram Stars by invoice inside Telegram.
// What the service is: the server's text (code_commands.ABOUT); this copy until the config loads.
const ABOUT = 'Присылаете материалы, в общих чертах ставите задачу, и сервис делает презентацию с инфографикой в PowerPoint.\n\n'
  + 'Можно и без материалов: достаточно назвать тему, а нужные сведения он сам найдёт в интернете.';
const OUT_OF_GENERATIONS = 'Бесплатные генерации закончились';
function SupportProject({support}: {support?: Support}) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState('');
  if (!support) return null;
  const stars = async (n: number) => {
    setNote('');
    try {
      const {url} = await api<{ url: string }>('/support/invoice', { method: 'POST', body: JSON.stringify({stars: n}) });
      if (await payStars(url) === 'paid') setNote('Спасибо за поддержку!');
    } catch { setNote('Не удалось открыть оплату звёздами. Попробуйте позже или через PayPal.'); }
  };
  return <div className="support">{!open ? <button type="button" className="secondary" onClick={() => setOpen(true)}>Поддержать проект</button> : <>
    <div className="form-actions support-actions">{canPayStars() && support.stars.map(n => <button type="button" key={n} className="secondary" onClick={() => void stars(n)}>⭐ {n}</button>)}
      <a className="secondary" href={support.paypal} target="_blank" rel="noopener" onClick={e => { e.preventDefault(); openExternal(support.paypal); }}>PayPal</a></div>
    {note && <p className="hint" role="status">{note}</p>}</>}</div>;
}

type DownloadLink = { path: string; file_name: string; at: number };
// Inside Telegram a click must reach downloadFile/openLink right away, so signed links
// (valid 5 minutes on the server) are fetched in advance and refreshed after 4 minutes.
function Downloads({project}: {project: Project}) {
  const [links, setLinks] = useState<Record<string, DownloadLink>>({});
  const [error, setError] = useState('');
  const fetchLinks = useCallback(async () => {
    const entries = await Promise.all(project.files.map(async file => [file.kind,
      {...await api<{ path: string; file_name: string }>(`/projects/${project.id}/files/${file.kind}/link`, { method: 'POST' }), at: Date.now()}] as const));
    setLinks(Object.fromEntries(entries));
  }, [project.id, project.files.map(f => f.kind).join()]);
  useEffect(() => {
    if (!inTelegram() || !project.files.length) return;
    const load = () => void fetchLinks().catch(() => setError('Не удалось подготовить ссылки на файлы. Обновите страницу.'));
    load();
    const timer = window.setInterval(load, 4*60*1000);
    return () => window.clearInterval(timer);
  }, [fetchLinks, project.files.length]);
  return <><div className="downloads">{project.files.map(file => <a className="primary" key={file.kind} href={file.url} download onClick={e => {
    if (!inTelegram()) return;
    e.preventDefault();
    const link = links[file.kind];
    if (link && Date.now() - link.at < 4*60*1000) { setError(''); telegramDownload(window.location.origin + link.path, link.file_name); }
    else { setError('Готовим ссылку на файл, нажмите ещё раз через секунду.'); void fetchLinks().catch(() => setError('Не удалось подготовить ссылку на файл.')); }
  }}>↓ {file.label}</a>)}</div>
    {inTelegram() && <p className="hint">Файл откроется в окне загрузки Telegram. Его также можно получить в чате с ботом.</p>}
    {error && <div className="alert error" role="alert">{error}</div>}</>;
}
function Background({project,command,proMessage}: Props & {proMessage: string}) {
  const [comment,setComment] = useState('');
  const [pro,setPro] = useState(false);
  const changed = project.backgrounds.length > 1;
  return <section className="card form-card"><span className="eyebrow">ШАГ 4 / СОГЛАСОВАНИЕ ФОНА</span><h2>Оформление ваших слайдов</h2><p>Фон для ваших слайдов. Контент будет добавлен на следующем этапе.</p><div className="background-grid">{project.backgrounds.map(bg=><div key={bg.choice}><img src={bg.url} alt={`Вариант фона ${bg.choice}`}/><button className="primary" onClick={()=>void command('accept_background',{choice:bg.choice})}>Принять {project.backgrounds.length>1?`вариант ${bg.choice}`:'фон'} →</button></div>)}</div>
    {project.can_change_background&&!changed&&<details><summary>Доработать по комментарию</summary><p>Можно подготовить один дополнительный вариант.</p><label>Что изменить?<textarea rows={3} maxLength={20000} value={comment} onChange={e=>setComment(e.target.value)} placeholder="Опишите: что понравилось, а что нужно доработать"/></label><div className="form-actions"><button className="secondary" disabled={!comment.trim()} onClick={()=>void command('change_background',{change:'edit',text:comment})}>Доработать по комментарию</button></div></details>}
    <div className="form-actions">{changed&&<button className="secondary" onClick={()=>setPro(true)}>Нарисовать заново</button>}<button className="secondary" onClick={()=>void command('standard_background')}>Выбрать типовое оформление</button></div>
    {pro&&<div className="note"><ProNote message={proMessage}/></div>}
  </section>;
}

createRoot(document.getElementById('root')!).render(<React.StrictMode><App/></React.StrictMode>);
