import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { api, ApiError, report, statusLabel, type Project, type Summary, type Config, type Me, type Preset, type Picture, type Support } from './api';
import { bindBack, canPayStars, initData, inTelegram, openExternal, openTelegramChat, payStars, setupPlatform, telegramDownload, telegramLanguage } from './platform';
import { detect, lang as language, locale, setLang, store, stored, t, type Lang } from './i18n';
import './style.css';
import brandIcon from './assets/pg-ai-service-v2-dark.svg';
import brandIconLight from './assets/pg-ai-service-v2-light.svg';

const stepNames = ['Материалы', 'Бриф', 'План', 'Дизайн', 'Результат'];
setLang(stored() ?? detect(telegramLanguage() ?? navigator.language));

// RU / EN in the header: the account remembers the choice; before sign-in, this device does.
function LanguageSwitch({value, choose}: {value: Lang; choose: (value: Lang) => void}) {
  return <div className="lang-switch" role="group" aria-label={t('Язык интерфейса')}>{(['ru', 'en'] as const).map(code =>
    <button type="button" key={code} className={value === code ? 'on' : ''} aria-pressed={value === code} onClick={() => value !== code && choose(code)}>{code.toUpperCase()}</button>)}</div>;
}
const stepIndex: Record<string, number> = { sources: 0, survey: 1, plan: 2, style: 3, background: 3, mode: 3, generating: 4, complete: 4 };

// The fragment never goes to the HTTP server or its access logs. Remove it from
// browser history immediately, then exchange it once (also under StrictMode).
const invitationToken = new URLSearchParams(window.location.hash.slice(1)).get('invite');
if (invitationToken) window.history.replaceState(null, '', window.location.pathname + window.location.search);
let invitationExchange: Promise<unknown> | undefined;

function CodeLogin({ working, submit }: { working: boolean; submit: (code: string) => Promise<void> }) {
  const [code, setCode] = useState('');
  return <form className="code-login" onSubmit={e => { e.preventDefault(); if (code.trim()) void submit(code.trim()); }}>
    <input aria-label={t('Инвайт-код')} placeholder="PG-XXXX-XXXX" autoComplete="one-time-code" autoCapitalize="characters" spellCheck={false}
      maxLength={40} value={code} onChange={e => setCode(e.target.value)}/>
    <button className="primary" type="submit" disabled={working || !code.trim()}>{t('Войти')}</button>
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
  const [lang, setLangState] = useState<Lang>(language());
  const useLanguage = useCallback((value: Lang) => { setLang(value); setLangState(value); }, []);

  const refreshList = useCallback(async () => {
    const [list, account] = await Promise.all([api<Summary[]>('/projects'), api<Me>('/me')]);
    setProjects(list); setMe(account);
    if (account.lang && account.lang !== language()) { useLanguage(account.lang); store(account.lang); }
  }, [useLanguage]);
  const showError = useCallback((error: unknown) => {
    const message = error instanceof Error ? error.message : t('Не удалось связаться с сервисом');
    setError(message);
    if (error instanceof ApiError && error.status === 401) setMe(null);
    else report('error', (error instanceof ApiError ? error.status + ': ' : '') + message);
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
        result = { error: error instanceof Error ? error.message : t('Не удалось сохранить изменения. Повторите попытку.') };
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
  // The server's texts (errors, progress, questions, the about text) come in the account's language: reload them.
  const chooseLanguage = (value: Lang) => void execute(async () => {
    useLanguage(value); store(value);
    if (me) await api('/language', { method: 'POST', body: JSON.stringify({ lang: value }) });
    setConfig(await api<Config>('/config'));
    if (me) { await refreshList(); if (currentId.current) setProject(await api<Project>(`/projects/${currentId.current}`)); }
  });
  // The service name (21.12.2026): «ПрезентацИИя» in Russian, «PresentAItion» in English — AI / ИИ in colour.
  const brandName = lang === 'en' ? <>Present<span className="ii">AI</span>tion</> : <>Презентац<span className="ii">ИИ</span>я</>;
  return <div className="app-shell">
    <aside className="sidebar">
      <button className="brand" onClick={home}><img className="brand-logo" src={brandIcon} alt=""/><span className="brand-text"><b>{brandName}</b><small className="brand-by">{t('технология PowerGuide')}</small><small className="brand-tag">{t('презентации с ИИ')}</small></span></button>
      <div className="side-content">
        <h2>{t('От замысла')}<br/>{t('к убедительным')}<br/>{t('слайдам.')}</h2><p>{t('Соберите материалы,')}<br/>{t('согласуйте план —')}<br/>{t('остальное сделает ИИ.')}</p>
        <div className="side-deck" aria-hidden="true"><div className="deck-back"/><div className="deck-front"><span>POWERGUIDE</span><strong>{t('Идеи, которые')}<br/>{t('видно.')}</strong><div className="deck-circle"/><div className="deck-lines"/></div></div>
      </div>
      <div className="pilot"><span className="dot"/> {t('Закрытый пилот')} <span className="version">v0.1</span></div>
    </aside>
    <main>
      <header className="topbar"><div><span className="mobile-brand"><img className="brand-logo logo-light" src={brandIconLight} alt=""/><img className="brand-logo logo-dark" src={brandIcon} alt=""/><span><b>{brandName}</b><small>{t('технология PowerGuide')}</small></span></span><span className="desktop-breadcrumb">{project ? <>{t('Мои презентации')} <span>/</span> {t('Презентация {0}', project.number)}</> : t('Мои презентации')}</span></div>
        <div className="topbar-tools"><LanguageSwitch value={lang} choose={chooseLanguage}/>
        {me && <div className="account"><span className="avatar">{me.is_dev ? (lang === 'en' ? 'L' : 'Л') : me.is_guest ? (lang === 'en' ? 'T' : 'Т') : (lang === 'en' ? 'P' : 'П')}</span><span>{me.is_dev ? t('Локальный просмотр') : me.is_guest ? me.name || t('Тестовый аккаунт') : me.generations_limit != null ? t('Презентации') : t('Участник пилота')}{me.generations_limit != null && <small>{t('Осталось {0} из {1}', me.generations_left ?? 0, me.generations_limit)}</small>}</span></div>}</div>
      </header>
      <div className="content">
        {error && <div className="alert error" role="alert"><div>{error}{outOfGenerations(error) && <SupportProject support={config?.support}/>}</div><button aria-label={t('Закрыть сообщение')} onClick={() => setError('')}>×</button></div>}
        {loading ? <div className="empty"><span className="spinner"/><h2>{t('Открываем PowerGuide…')}</h2></div> : !me ?
          <section className="welcome"><span className="eyebrow">{t('ВАША ПРЕЗЕНТАЦИЯ')}</span><h1>{t('Начните с идеи.')}</h1>{(config?.about ?? (lang === 'en' ? ABOUT_EN : ABOUT)).split('\n\n').map(p => <p className="lead" key={p}>{p}</p>)}
            <div className="card login"><h2>{t('Добро пожаловать')}</h2><p>{t('Для доступа к ПрезентацИИ нужен инвайт-код.')}</p>
              <CodeLogin working={working} submit={code => execute(async () => {
                await api('/auth/code', { method: 'POST', body: JSON.stringify({ code, init_data: initData() }) });
                await refreshList(); setPresets(await api<Preset[]>('/presets'));
              })}/>
              <p className="hint">{t('Нет кода?')} <a href={config?.request_code_url ?? 'https://t.me/PowerGuide_ru'} target="_blank" rel="noopener noreferrer">{t('Запросить')}</a></p>
              <p className="hint"><PrivacyLink/></p>
              {config?.dev_login && <button className="primary" disabled={working} onClick={() => void execute(async () => {
                await api('/auth/dev', { method: 'POST' }); await refreshList(); setPresets(await api<Preset[]>('/presets'));
              })}>{t('Открыть локальную версию')} <span>↗</span></button>}
            </div>
          </section> : !project ? <>
          <section className="page-heading"><div><span className="eyebrow">{t('ИДЕЯ → ПЛАН → СЛАЙДЫ')}</span><h1>{t('Мои презентации')}</h1></div><button className="primary" disabled={working} onClick={() => void create()}>{t('＋ Новая презентация')}</button></section>
          {active && <button className="active-banner" onClick={() => void open(active.id)}><span className="active-symbol">◷</span><span><small>{t('ПРОДОЛЖИТЬ РАБОТУ')}</small><strong>{active.title}</strong></span><span>{t('Открыть →')}</span></button>}
          <div className="section-label"><h2>{t('Все презентации')}</h2><span>{projects.length}</span></div>
          {!projects.length ? <section className="card empty"><div className="empty-icon">▤</div><h2>{t('Пока тут пусто')}</h2><p>{t('Расскажите, что хотите донести до аудитории.')}<br/>{t('Мы сделаем из этого PowerPoint-презентацию.')}</p><div className="feature-row"><span>{t('До {0} слайдов', me?.slide_limit ?? 6)}</span><span>{t('Редактируемый PowerPoint')}</span></div></section> :
            <div className="project-grid">{projects.map(p => <button className="card project-card" key={p.id} onClick={() => void open(p.id)}>
              <div className={'project-cover cover-'+p.status}><span>POWERGUIDE</span><strong>{p.title}</strong><span className="cover-arrow">↗</span></div>
              <div className="project-info"><span className={'badge '+p.status}>{statusLabel(p.status)}</span><small>{new Date(p.created_at.replace(' ', 'T')+'Z').toLocaleDateString(locale())}</small></div><h3>{p.title}</h3><p>{p.origin === 'chat' ? t('Создана в чате') : t('Создана в приложении')} <span>→</span></p>
            </button>)}</div>}
          </> : <>
            <button className="back-link" onClick={home}>{t('← Все презентации')}</button>
            <section className="project-heading"><div><span className="eyebrow">{t('ПРЕЗЕНТАЦИЯ {0}', project.number)}</span><h1>{project.title}</h1></div><span className={'badge '+project.status}>{statusLabel(project.status)}</span></section>
            {project.origin === 'miniapp' && <ol className="stepper">{stepNames.map((name, i) => <li key={name} className={i === stepIndex[project.stage] ? 'current' : i < stepIndex[project.stage] ? 'done' : ''}><span>{i < stepIndex[project.stage] ? '✓' : i+1}</span><small>{t(name)}</small></li>)}</ol>}
            {project.busy && <section ref={progressCard} className="card progress" aria-live="polite"><span className="spinner"/><div><h2>{project.job?.progress || t('Готовим презентацию…')}</h2>{project.job?.estimate && <p className="estimate">{project.job.estimate}.</p>}{project.job?.overdue && <p className="estimate">{project.job.overdue}.</p>}<p>{t('Можно закрыть страницу — работа не остановится. Готовая презентация появится здесь{0}.', me?.telegram ? t(' и придёт в Telegram') : '')}</p></div></section>}
            {!project.busy && project.job && ['failed','interrupted'].includes(project.job.status) && <div className="alert warning"><div><strong>{project.job.status === 'interrupted' ? t('Работа была прервана') : project.job.action === 'deliver' ? t('Не удалось отправить результат в чат') : t('Не удалось завершить шаг')}</strong><p>{project.job.error || t('Сохранённые этапы будут использованы повторно.')}</p>{outOfGenerations(project.job.error) && <SupportProject support={config?.support}/>}</div>
              {project.actions.includes('retry') && <button className="secondary" disabled={working} onClick={() => void command('retry')}>{t('Продолжить')}</button>}
              {project.actions.includes('deliver') && !me.is_dev && !me.is_guest && <button className="secondary" disabled={working} onClick={() => void command('deliver')}>{t('Отправить ещё раз')}</button>}
              {project.actions.includes('generate') && project.mode === 'editable' && <button className="secondary" disabled={working} onClick={() => void command('generate',{mode:'standard'})}>{t('Перейти к стандартному режиму')}</button>}
            </div>}
            <fieldset className="workspace" disabled={working || project.busy}>
              {project.origin === 'chat' && project.status === 'in_progress' ? <section className="card empty"><h2>{t('Продолжите в чате бота')}</h2><p>{t('Эта презентация начата в Telegram-чате. Здесь появятся её готовые результаты.')}</p><button className="secondary" onClick={() => void create()}>{t('Создать новую в приложении')}</button></section> : <>
                {project.stage === 'sources' && <Sources key={project.id} project={project} command={command} upload={upload}/>}
                {project.stage === 'survey' && <Survey key={project.id+':survey'} project={project} command={command} volume={{choices: me?.volume_choices ?? config?.volume_choices ?? VOLUME_CHOICES, pro: t(me?.volume_pro ?? config?.volume_pro ?? '6+ слайдов в Pro-версии')}} usage={config?.usage_choices ?? USAGE_CHOICES} proMessage={config?.pro_message ?? PRO_MESSAGE}/>}
                {project.stage === 'plan' && <Plan project={project} command={command} upload={upload} slideTypes={config?.slide_types ?? []} limits={{slides: project.max_slides ?? config?.max_slides ?? 6, photos: config?.max_photo_slides ?? 2, photoMin: config?.photo_min ?? [1280, 720]}} proMessage={config?.pro_message ?? PRO_MESSAGE}/>}
                {project.stage === 'style' && <section className="card form-card"><span className="eyebrow">{t('ШАГ 4 / ДИЗАЙН')}</span><h2>{t('Выберите оформление')}</h2><p>{project.standard_only ? t('Выберите готовый стиль — он задаст оформление всех слайдов.') : t('Загрузите свой референс или используйте готовый стиль.')}</p>
                  <div className="preset-grid">{presets.map(p => <button key={p.number} className="preset" onClick={() => void command('select_style',{preset:p.number})}><img src={p.preview} alt={t('Пример оформления стиля {0}', p.number)}/><span>{t('Стиль {0} →', p.number)}</span></button>)}</div>
                  {!project.standard_only && <><label className="upload-box">{t('＋ Загрузить референс')} <small>{t('Картинка (JPG, PNG, WebP) до 10 МБ или файл PDF / PowerPoint (.pptx) до 20 МБ')}</small><input type="file" accept="image/jpeg,image/png,image/webp,application/pdf,.pdf,.pptx,application/vnd.openxmlformats-officedocument.presentationml.presentation" onChange={e => { void upload('reference',e.currentTarget.files); e.currentTarget.value=''; }}/></label>
                  {project.reference && (project.reference_kind === 'image' ? <img className="reference" src={project.reference} alt={t('Ваш референс')}/> : <p className="hint">{t('Ваш референс: {0}', project.reference_name || t('файл'))}</p>)}
                  </>}
                </section>}
                {project.stage === 'style' && !project.standard_only && <div className="next-step"><h3>{project.reference ? t('Нарисуем фон по вашему референсу') : t('Нет референса — подберём оформление сами')}</h3><div className="form-actions equal"><div className="choice"><button className="primary" onClick={() => void command('select_style')}>{project.reference ? t('Создать фон по референсу') : t('Подобрать дизайн автоматически')} →</button></div></div></div>}
                {project.stage === 'background' && <Background project={project} command={command} proMessage={config?.pro_message ?? PRO_MESSAGE}/>}
                {project.stage === 'mode' && <section className="card form-card"><div className="form-actions"><button className="primary" onClick={() => void command('generate',{mode: config?.modes.includes('editable') ? 'editable' : 'standard'})}>{t('Создать презентацию →')}</button></div></section>}
                {project.stage === 'complete' && <section className="card form-card"><h2>{t('Ваша презентация готова')}</h2><p>{t('Скачайте результат, слайды показаны ниже.')}</p><Downloads project={project}/><SupportProject support={config?.support}/>
                  {!!project.previews.length && <div className="slide-previews">{project.previews.map(s => <figure key={s.number}><img src={s.url} alt={t('Слайд {0}', s.number)} loading="lazy"/><figcaption>{t('Слайд {0}', s.number)}</figcaption></figure>)}</div>}
                  {project.text_report && <details><summary>{t('Результат проверки текста')}</summary><p className="pre-wrap">{project.text_report.replace(/<[^>]*>/g,'')}</p></details>}
                </section>}
                {project.stage === 'cancelled' && <section className="card empty"><h2>{t('Презентация отменена')}</h2><p>{t('Но можно сделать новую.')}</p><button className="primary" onClick={() => void create()}>{t('Новая презентация')}</button></section>}
              </>}
            </fieldset>
            <div className="project-tools">{project.status === 'in_progress' && project.origin === 'miniapp' && <button className="text-button" disabled={working} onClick={() => setConfirmation('cancel')}>{t('Отменить презентацию')}</button>}<button className="text-button danger" disabled={working} onClick={() => setConfirmation('delete')}>{t('Удалить проект и файлы')}</button></div>
          </>}
        <footer>PowerGuide <PrivacyLink/> <span>{t('Ваша идея. Убедительная форма.')}</span></footer>
      </div>
    </main>
    {working && <div className="working" role="status"><span className="spinner"/> {t('Сохраняем…')}</div>}
    {confirmation && <div className="modal-overlay"><section className="card modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"><h2 id="modal-title">{t(confirmation === 'replace' ? 'Начать новую презентацию?' : confirmation === 'delete' ? 'Удалить презентацию?' : 'Остановить работу?')}</h2><p>{t(confirmation === 'replace' ? 'Текущая незавершённая презентация будет отменена. Её генерация остановится.' : confirmation === 'delete' ? 'Проект, исходные материалы и готовые файлы будут удалены. Это действие нельзя отменить.' : 'Работа над презентацией будет прервана, продолжить её будет нельзя.')}</p><div className="form-actions"><button className="secondary" onClick={() => setConfirmation(null)}>{t('Назад')}</button><button className="primary" onClick={() => void confirm()}>{t(confirmation === 'delete' ? 'Удалить' : confirmation === 'replace' ? 'Создать новую' : 'Остановить')}</button></div></section></div>}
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
      aria-label={t('Удалить файл {0} — {1}', file.position, file.name)}
      onClick={() => void removeSource(file.position)}>{t('Удалить')}</button>
  );
  return <section className="card form-card"><span className="eyebrow">{t('ШАГ 1 / ИСХОДНЫЕ МАТЕРИАЛЫ')}</span><h2>{t('О чём презентация?')}</h2><p>{t('Изложите идею презентации так, как вам удобно. Например, без готового плана — разберёмся.')}</p>
    <label>{t('Описание презентации')} <span className="required">*</span><textarea value={description} maxLength={20000} onChange={e=>setDescription(e.target.value)} placeholder={t('Например: презентация новой услуги для руководителей малого бизнеса. Нужно объяснить пользу и пригласить на консультацию…')} rows={5}/></label>
    <label>{t('Формат слайдов')}<select value={ratio} onChange={e=>setRatio(e.target.value)}><option value="16:9">{t('16:9 — широкоформатный')}</option><option value="4:3">{t('4:3 — классический')}</option></select></label>
    <label className="upload-box">{t('＋ Добавить исходные данные')}<small>{t('PDF, Word, Excel, PowerPoint, TXT, CSV, изображения')}<br/>{t('До 10 файлов, каждый до 20 МБ')}</small><input type="file" multiple accept=".pdf,.doc,.docx,.ppt,.pptx,.xlsx,.txt,.csv,.jpg,.jpeg,.png,.webp" onChange={e=>{void upload('source',e.currentTarget.files);e.currentTarget.value='';}}/></label>
    {!!project.sources.length && (confirmed ? (
      <table className="source-comments" aria-label={t('Комментарии к исходным файлам')}>
        <caption>{t('Если нужно — укажите, что использовать из каждого файла.')}</caption>
        <colgroup><col className="source-name-column"/><col/></colgroup>
        <thead><tr><th scope="col">{t('Файл')}</th><th scope="col">{t('Комментарий')}</th></tr></thead>
        <tbody>{project.sources.map(file => (
          <tr key={file.position}>
            <th scope="row">{file.name}{removeButton(file)}</th>
            <td><textarea aria-label={t('Комментарий к файлу {0} — {1}', file.position, file.name)}
              value={comments[file.position] ?? file.comment} rows={2} maxLength={2000}
              placeholder={t('Например, используйте данные из таблицы 2')}
              onChange={e => setComments({...comments, [file.position]: e.target.value})}/></td>
          </tr>
        ))}</tbody>
      </table>
    ) : (
      <div className="source-confirmation">
        <ul className="file-list">{project.sources.map(file => <li key={file.position}><span aria-hidden="true">▤</span><span className="source-file-name">{file.name}</span>{removeButton(file)}</li>)}</ul>
        <button type="button" className="secondary" onClick={() => setConfirmedList(sourceList)}>{t('Готово, все файлы добавлены')}</button>
      </div>
    ))}
    <p className="hint">{t('Ссылки на документы пока не читаются. Прикрепите сами файлы.')}</p>
    <Pictures project={project} command={command} upload={upload} confirmed={!project.sources.length || confirmed}/>
    <div className="form-actions"><button className="secondary" disabled={!description.trim()} onClick={()=>void command('save_sources',values)}>{t('Сохранить черновик')}</button><button className="primary" disabled={analyzeDisabled} onClick={()=>void command('analyze',values)}>{t('Продолжить →')}</button></div>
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
    <div className="section-sub"><h3 id="pictures-title">{t('Изображения для слайдов')}</h3></div>
    {!confirmed ? null : found.length ? <p className="hint">{t('В материалах найдено изображений: {0}. Подходящие по теме (до 6) подберём, когда нажмёте «Продолжить». Куда какое — предложим в плане, там можно поменять.', Math.max(total, found.length))}</p>
      : !!project.sources.length && <p className="hint">{t('В материалах не нашлось изображений, подходящих для слайдов.')}</p>}
    {!!own.length && <div className="pool">{own.map(p => <figure key={p.key} className="tile">
      <img src={p.url} alt={p.source} loading="lazy"/>
      <figcaption><b>{t('Ваше изображение')}</b><br/>{p.width}×{p.height}</figcaption>
      <button type="button" className="text-button danger" onClick={() => void command('delete_picture', {picture: p.key})}>{t('Убрать')}</button>
    </figure>)}</div>}
    {!!project.pictures_hidden.unread && <p className="hint">{t('В материалах очень много изображений: {0} крупных не просмотрены.', project.pictures_hidden.unread)}</p>}
    <label className="upload-box">{t('＋ Добавить свои фото и изображения')}<small>{t('Их предложим в первую очередь. Не обязательно к конкретному слайду — распределим сами. JPG, PNG или WebP, до 10 МБ')}</small><input type="file" multiple accept="image/jpeg,image/png,image/webp" onChange={e => { void upload('picture', e.currentTarget.files); e.currentTarget.value=''; }}/></label>
  </section>;
}
const usageKey = 'audience.usage';
// How the presentation is used — a button (the server sends the same texts); it chooses the prompts' corridor.
const USAGE_CHOICES = ['Только выступление', 'Рассылка', 'И выступление, и рассылка'];

const volumeKey = 'audience.volume';
// The volume is chosen by a button (the server sends the same texts); more slides is the Pro version.
const VOLUME_CHOICES = ['3–4 слайда', '5–6 слайдов'];
function surveyChoices(): Record<string, {label?: string; options: string[]}> {
  // Free answers for the prompts: in the presentation's language (only the volume and usage are compared by the code).
  if (language() === 'en') return {
    'audience.viewers': {options: ['1', 'up to 5', 'up to 20', 'up to 100', 'over 100', 'not sure']},
    'source.task': {label: t('Что нужно сделать?'), options: ['Create a presentation from scratch', 'Rework an existing presentation']},
    'source.research': {options: ['Texts and images', 'Texts only', "Don't search"]},
  };
  return {
    'audience.viewers': {options: ['1', 'до 5', 'до 20', 'до 100', 'больше 100', 'не знаю']},
    'source.task': {label: 'Что нужно сделать?', options: ['Разработать презентацию с нуля', 'Переработать существующую презентацию']},
    'source.research': {options: ['Тексты и изображения', 'Только тексты', 'Не искать']},
  };
}

// «Язык презентации» in the brief (18.12.2026): the names in both interfaces (the server's i18n.NAMES).
const DECK_NAMES: Record<string, [string, string]> = {
  ru: ['Русский', 'Russian'], en: ['Английский', 'English'], th: ['Тайский', 'Thai'], zh: ['Китайский', 'Chinese'],
  ja: ['Японский', 'Japanese'], ko: ['Корейский', 'Korean'], ar: ['Арабский', 'Arabic'], he: ['Иврит', 'Hebrew'],
  el: ['Греческий', 'Greek'], hi: ['Хинди', 'Hindi'], ka: ['Грузинский', 'Georgian'], hy: ['Армянский', 'Armenian'],
  es: ['Испанский', 'Spanish'], pt: ['Португальский', 'Portuguese'], fr: ['Французский', 'French'], de: ['Немецкий', 'German'],
  it: ['Итальянский', 'Italian'], nl: ['Нидерландский', 'Dutch'], pl: ['Польский', 'Polish'], tr: ['Турецкий', 'Turkish'],
  vi: ['Вьетнамский', 'Vietnamese'], id: ['Индонезийский', 'Indonesian'],
  auto: ['Как в описании', 'As in the description'],
};
const deckName = (code: string) => (DECK_NAMES[code] ?? [code, code])[language() === 'en' ? 1 : 0];

function DeckLanguage({detected, value, onChange}: {detected: string; value: string; onChange: (code: string) => void}) {
  const first = [detected, ...(language() !== detected ? [language()] : [])];
  const rest = Object.keys(DECK_NAMES).filter(code => code !== 'auto' && !first.includes(code))
    .sort((x, y) => deckName(x).localeCompare(deckName(y), language()));
  return <div className="deck-language">
    <span className="field-label">{t('Язык презентации')}</span>
    <div className="opts" role="group" aria-label={t('Язык презентации')}>
      {first.map(code => <button type="button" key={code} className={'chip' + (value === code ? ' on' : '')} aria-pressed={value === code} onClick={() => onChange(code)}>{deckName(code)}</button>)}
      <select aria-label={t('Другой язык')} value={first.includes(value) ? '' : value} onChange={e => e.target.value && onChange(e.target.value)}>
        <option value="">{t('Другие…')}</option>
        {rest.map(code => <option key={code} value={code}>{deckName(code)}</option>)}
      </select>
    </div>
    <p className="hint">{value === detected ? t('Определили по описанию. На этом языке будут план, слайды и текст доклада.') : t('На этом языке будут план, слайды и текст доклада. Ответы брифа останутся как есть — они только задание.')}</p>
  </div>;
}

const researchKey = 'source.research';
const RESEARCH_HINTS = [
  'Найдём недостающие сведения и, где не хватит ваших изображений, до 3 изображений из открытых источников. Ответственность за использование изображений несёте вы.',
  'Найдём недостающие сведения. Изображения из интернета не берём — где нет ваших изображений, нарисуем иллюстрации.',
  'Работаем только с вашим описанием и материалами. Где нет ваших изображений, нарисуем иллюстрации.',
];
// Web search, as the server reads it (search_declined, web_pictures_declined): «нет…» — no search,
// «только тексты» / «без фото» — search without pictures, anything else (an older «да» too) — texts and images.
function researchChoice(value: string, options: string[]): string {
  if (/только\s+текст|без\s+(?:фото|картин|изображ|иллюстрац|снимк)|не\s+(?:бери|брать|ищи|искать|нужн\S*)\s+(?:фото|картин|изображ|снимк)|texts?\s+only|only\s+texts?|no\s+(?:photo|picture|image)s?\b|without\s+(?:photo|picture|image)s?/.test(value)) return options[1];
  if (/^\W*(?:нет(?![а-я])|не\s+(?:нуж|треб|надо|ищ|иск|стоит)|no\b|not\s+(?:need|requir|necessar)|none\b|don'?t\s+search|do\s+not\s+search)/.test(value)) return options[2];
  return options[0];
}

function normalizeSurveyChoice(key: string, answer: string, options: string[]): string {
  const normalize = (value: string) => value.trim().toLowerCase().replaceAll('ё', 'е').replace(/[.!?]+$/, '');
  const value = normalize(answer);
  const exact = options.find(option => normalize(option) === value);
  if (exact) return exact;
  if (!value || value === 'не указано' || value === 'not specified') return key === 'source.research' ? options[0] : '';

  if (key === usageKey) {  // as the server reads it (usage_choice)
    const talk = /выступ|доклад|показ|презентовать|на экране|в зале|конференц/.test(value);
    const mail = /рассыл|отправ|почт|читат|прочт|самостоятельн|без докладчик|раздат|mail|\bsend|\bread|handout|without (?:a |the )?(?:speaker|presenter)/.test(value);
    const speech = talk || /\btalk|speech|speak|on (?:a |the )?screen|conference|meeting|pitch/.test(value);
    if ((speech && mail) || /вс[её] вместе|оба|универсальн|на все случаи|и то,? и другое|\bboth\b/.test(value)) return options[2] ?? '';
    return mail ? options[1] ?? '' : speech ? options[0] ?? '' : '';
  }
  if (key === 'audience.viewers') {
    if (/^(?:неизвестно|пока не знаю)$/.test(value)) return 'не знаю';
    if (/^(?:unknown|not sure|don'?t know)$/.test(value)) return 'not sure';
    const match = value.match(/^(\d+)\s*(?:человек[аи]?|зрител(?:ь|я|ей))?$/);
    if (match && Number(match[1]) >= 1) {
      const count = Number(match[1]);
      if (count === 1) return '1';
      const en = options.includes('not sure');
      return [5, 20, 100].map(limit => ({limit, label: en ? `up to ${limit}` : `до ${limit}`}))
        .find(option => count <= option.limit)?.label ?? (en ? 'over 100' : 'больше 100');
    }
  }
  if (key === 'audience.volume') {
    const count = value.match(/^(\d+)\s+слайд(?:а|ов)?$/)?.[1];
    if (count && options.includes(count)) return count;
  }
  if (key === volumeKey) {  // a number of slides, as the server reads it; minutes and over the limit: choose again
    if (/мин|час|\bmin|hour/.test(value)) return '';
    const numbers = (value.match(/\d+/g) ?? []).map(Number).filter(n => n <= 100);
    const top = numbers.length ? Math.max(...numbers) : 0;
    const most = options.length > 2 ? 10 : 6;
    return top < 1 || top > most ? '' : options[top <= 4 ? 0 : top <= 6 ? 1 : 2] ?? '';
  }
  if (key === 'source.task') {
    if (/^(?:создать |разработать )?(?:презентацию )?с нуля$/.test(value)) return options[0];
    if (/^(?:переработать|оптимизировать)(?: (?:уже )?существующую)?(?: презентацию)?$/.test(value)) return options[1];
  }
  if (key === 'source.research') return researchChoice(value, options);
  return '';
}

// «Без вопросов»: when the presentation will be ready, by the server's estimate (plan + slides + the queue).
function readyIn(minutes?: [number, number] | null) {
  if (!minutes) return t('Сервис всё сделает сам');
  const lo = Math.max(1, minutes[0]), hi = Math.max(lo + 1, minutes[1]);
  return t('Сервис всё сделает сам, презентация будет готова через {0}–{1} мин', lo, hi);
}
function Survey({project,command,volume,usage,proMessage}: Props & {volume: {choices: string[]; pro: string}; usage: string[]; proMessage: string}) {
  const choices = surveyChoices();
  const [pro, setPro] = useState(false);
  const [answers, setAnswers] = useState<Record<string, string>>(() => Object.fromEntries(project.questions.map(question => {
    const raw = project.answers[question.key] || '';
    const choice = question.key === volumeKey ? {options: volume.choices} : question.key === usageKey ? {options: usage} : choices[question.key];
    return [question.key, choice ? normalizeSurveyChoice(question.key, raw, choice.options) : raw === 'Не указано' || raw === 'Not specified' ? '' : raw];
  })));
  const detected = project.deck?.detected || language();
  const [deck, setDeck] = useState(project.deck?.chosen || detected);
  const confirm = (autopilot: boolean) => void command('confirm_survey', {answers, autopilot, deck});
  return <><section className="card form-card">
    <span className="eyebrow">{t('ШАГ 2 / БРИФ')}</span><h2>{t('Проверьте бриф на презентацию')}</h2>
    <p>{t('Дополните или исправьте его. Если нет идей — поля можно оставить пустыми. Укажите только число слайдов в презентации.')}</p>
    <DeckLanguage detected={detected} value={deck} onChange={setDeck}/>
    <div className="survey-grid">{project.questions.map(question => {
      const choice = choices[question.key];
      const value = answers[question.key] || '';
      const raw = project.answers[question.key]?.trim();
      const change = (text: string) => setAnswers(current => ({...current, [question.key]: text}));
      if (question.key === usageKey) return <div key={question.key}>
        <span className="field-label">{question.brief || question.text}</span>
        <div className="opts" role="group" aria-label={question.text}>
          {usage.map(option => <button type="button" key={option} className={'chip' + (value === option ? ' on' : '')} aria-pressed={value === option} onClick={() => change(value === option ? '' : option)}>{t(option)}</button>)}
        </div>
        <p className="hint">{t('В презентации для рассылки слайды получат дополнительные пояснения, необходимые для понимания слайдов без участия спикера.')}</p>
        {!value && raw && !['не указано', 'not specified'].includes(raw.toLowerCase()) && <p className="hint survey-previous-answer">{t('Ранее найденный ответ: {0}', raw)}</p>}
      </div>;
      if (question.key === researchKey && choice) return <div key={question.key}>
        <span className="field-label">{question.brief || question.text}</span>
        <div className="opts" role="group" aria-label={question.brief || question.text}>
          {choice.options.map(option => <button type="button" key={option} className={'chip' + (value === option ? ' on' : '')} aria-pressed={value === option} onClick={() => change(option)}>{option}</button>)}
        </div>
        <p className="hint">{t(RESEARCH_HINTS[Math.max(0, choice.options.indexOf(value))])}</p>
      </div>;
      if (question.key === volumeKey) return <div key={question.key}>
        <span className="field-label">{question.brief || question.text}</span>
        <div className="opts" role="group" aria-label={question.text}>
          {volume.choices.map(option => <button type="button" key={option} className={'chip' + (value === option ? ' on' : '')} aria-pressed={value === option} onClick={() => { change(option); setPro(false); }}>{t(option)}</button>)}
          <button type="button" className={'chip pro-chip' + (pro ? ' on' : '')} aria-pressed={pro} onClick={() => setPro(true)}>{volume.pro}</button>
        </div>
        <p className="hint">{t('Для выступления — примерно 1–2 минуты на слайд.')}</p>
        {pro && <div className="alert pro" role="status"><ProNote message={proMessage}/></div>}
        {!value && raw && !['не указано', 'not specified'].includes(raw.toLowerCase()) && <p className="hint survey-previous-answer">{t('Ранее найденный ответ: {0}', raw)}</p>}
      </div>;
      return <div key={question.key}>
        <label>{choice?.label ?? question.brief ?? question.text}{choice ?
          <select value={value} onChange={e => change(e.target.value)}>
            <option value="">{t('Не выбрано')}</option>
            {choice.options.map(option => <option key={option}>{option}</option>)}
          </select> :
          <textarea value={value} onChange={e => change(e.target.value)} maxLength={10000} rows={3} placeholder={question.text}/>}
        </label>
        {choice && !value && raw && !['не указано', 'not specified'].includes(raw.toLowerCase()) && <p className="hint survey-previous-answer">{t('Ранее найденный ответ: {0}', raw)}</p>}
      </div>;
    })}</div>
  </section>
  <div className="next-step"><h3>{t('Как продолжим?')}</h3><div className="form-actions equal"><div className="choice"><button className="primary" disabled={!answers[volumeKey]} title={answers[volumeKey] ? undefined : t('Выберите объём')} onClick={() => confirm(true)}>{t('Сделать презентацию без вопросов →')}</button><p className="hint">{readyIn(project.autopilot_minutes)}</p></div><div className="choice"><button className="primary" disabled={!answers[volumeKey]} title={answers[volumeKey] ? undefined : t('Выберите объём')} onClick={() => confirm(false)}>{t('Согласовывать ход работы →')}</button><p className="hint">{t('Возможность изменить план презентации и стиль слайдов')}</p></div></div></div></>;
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
  width <= height ? t('На весь слайд можно поставить только горизонтальное изображение')
  : width < minW || height < minH ? t('Изображение мелкое для всего слайда — будет нечётким (нужно от {0}×{1})', minW, minH) : '';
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
  return <section className="plan-editor"><div className="card form-card"><span className="eyebrow">{t('ШАГ 3 / СТРУКТУРА')}</span><h2>{t('Сначала — правильная история')}</h2><p>{t('Проверьте каждый слайд: заголовок, тип и содержание.')} {placed ? t('Где изображение уместно, мы его уже поставили — проверьте и поменяйте, если нужно.') : t('Добавьте изображения, которые нужно использовать.')} {t('Порядок слайдов меняется стрелками или перетаскиванием за ⠿.')}</p>{project.notes.map((n,i)=><p className="note" key={i}>{n}</p>)}<Unused project={project}/></div>
    {project.slides.map(s=>{
      const draft = drafts[s.number] ?? {title: s.title, type: s.type, content: s.content};
      const changed = !!drafts[s.number] && !sameSlide(drafts[s.number], s);
      const error = saveErrors[s.number];
      const describedBy = error ? `slide-error-${s.number}` : undefined;
      const photo = s.type === PHOTO;
      const number = <div className="slide-number">{String(s.number).padStart(2,'0')}<small>{t(photo ? 'ФОТО' : 'СЛАЙД')}</small>
        <div className="reorder">
          <span className="drag-handle" draggable={!dirty} title={dirty ? t('Сначала сохраните изменения слайдов') : t('Перетащите, чтобы поменять порядок')} aria-hidden="true"
            onDragStart={e => { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', String(s.number)); setDragged(s.number); }}
            onDragEnd={() => setDragged(null)}>⠿</span>
          <button type="button" aria-label={t('Переместить слайд {0} выше', s.number)} disabled={dirty || s.number === 1} onClick={() => move(s.number, s.number - 1)}>↑</button>
          <button type="button" aria-label={t('Переместить слайд {0} ниже', s.number)} disabled={dirty || s.number === count} onClick={() => move(s.number, s.number + 1)}>↓</button>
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
        <label>{t('Заголовок')}<input aria-label={t('Заголовок слайда {0}', s.number)} aria-invalid={!!error} aria-describedby={describedBy} maxLength={1000} value={draft.title} onChange={e=>change(s,'title',e.target.value)}/></label>
        <label>{t('Тип слайда')}<select aria-label={t('Тип слайда {0}', s.number)} aria-invalid={!!error} aria-describedby={describedBy} value={draft.type} onChange={e=>change(s,'type',e.target.value)}>
          {!draft.type && <option value="">{t('— выберите тип —')}</option>}
          {slideTypes.map(type => <option key={type} value={type}>{t(type)}</option>)}
        </select></label>
        <label>{t('Содержание')}<textarea aria-label={t('Содержание слайда {0}', s.number)} aria-invalid={!!error} aria-describedby={describedBy} rows={7} maxLength={20000} value={draft.content} onChange={e=>change(s,'content',e.target.value)}/></label>
        {s.missing.map((n,i)=><p className="note" key={i}>{t('Не хватает данных: {0}', n)}</p>)}
        {changed && <div className="form-actions"><button className="secondary" disabled={!draft.title.trim() || !draft.type || !draft.content.trim()} onClick={()=>void save(s.number)}>{t('Сохранить слайд')}</button><button className="text-button" onClick={()=>discard(s.number)}>{t('Отменить правки')}</button></div>}
        {error && <div className="alert error" id={`slide-error-${s.number}`} role="alert">{error}</div>}
        <SlidePicture project={project} slide={s} command={command} upload={upload} limits={limits} caption={captions[s.number]||''} setCaption={value=>setCaptions({...captions,[s.number]:value})} askPhoto={() => setDialog({kind: 'photo', number: s.number})}/>
        {s.type !== TITLE && <div className="slide-delete"><button type="button" className="text-button danger" disabled={dirty} title={dirty ? t('Сначала сохраните изменения слайдов') : undefined} onClick={() => setDialog({kind: 'delete', number: s.number})}>{t('Удалить слайд')}</button></div>}
      </div></article>;
    })}
    <div className="next-step"><div className="next-step-text"><h3>{t('Дальше выберем оформление слайдов')}</h3>{dirty&&<p className="hint" role="status">{t('Несохранённые слайды: {0}. Нажмите «Сохранить слайд» под каждой изменённой карточкой.', dirtyNumbers.join(', '))}</p>}
      {project.slides.some(s=>!s.type) && <p className="hint">{t('Выберите тип для слайдов: {0}.', project.slides.filter(s=>!s.type).map(s=>s.number).join(', '))}</p>}</div>
      <div className="form-actions equal"><div className="choice"><button className="primary" disabled={dirty||!project.slides.length||project.slides.some(s=>!s.type)} onClick={()=>void command('accept_plan')}>{t('План подходит, перейти к дизайну →')}</button></div></div></div>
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
    <h2 id="plan-modal-title">{t('Удалить слайд {0}?', slide.number)}</h2>
    <p>{t('«{0}» уйдёт из плана{1}, слайды после него сдвинутся.{2}', slide.title, slide.image ? t(' вместе с изображением') : '', slide.image ? t(' Изображение из материалов можно будет поставить на другой слайд через «Заменить».') : '')}</p>
    <div className="form-actions"><button className="secondary" onClick={close}>{t('Назад')}</button><button className="primary" onClick={() => void run('delete_slide', {number: slide.number})}>{t('Удалить')}</button></div>
  </section></div>;
  const candidates = project.slides.filter(s => s.number !== slide.number && s.type !== PHOTO && s.type !== TITLE);
  return <div className="modal-overlay"><section className="card modal" role="dialog" aria-modal="true" aria-labelledby="plan-modal-title">
    <h2 id="plan-modal-title">{t('Фото на весь слайд')}</h2>
    <p>{t('В обычной версии — до {0} слайдов, а фото на весь слайд добавляет ещё один. Удалите один из слайдов или перейдите на Pro-версию — в ней слайдов больше.', limits.slides)}</p>
    <fieldset className="remove-list"><legend>{t('Какой слайд удалить')}</legend>
      {candidates.map(s => <label key={s.number}><input type="radio" name="remove" checked={remove === s.number} onChange={() => setRemove(s.number)}/><span>{s.number}. {s.title}</span></label>)}
    </fieldset>
    {pro && <div className="alert pro" role="status"><ProNote message={proMessage}/></div>}
    <div className="form-actions"><button className="text-button" onClick={close}>{t('Назад')}</button><button className="secondary" onClick={() => setPro(true)}>{t('Pro-версия')}</button><button className="primary" disabled={remove === null} onClick={() => void run('add_photo_slide', {number: slide.number, remove})}>{t('Удалить и добавить фото')}</button></div>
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
    <div className="photo-preview">{s.image && <img src={s.image} alt={t('Фото на весь слайд {0}', s.number)}/>}{caption.trim() && <span>{caption}</span>}</div>
    <p className="hint">{t('Фото на весь слайд: края по длинной стороне могут обрезаться, главное держите ближе к центру. Подпись — на подложке внизу.')}</p>
    <label>{t('Подпись к фото')}<input aria-label={t('Подпись к фото слайда {0}', s.number)} maxLength={200} value={caption} onChange={e => setCaption(e.target.value)}/></label>
    {changed && <div className="form-actions"><button className="secondary" disabled={!caption.trim()} onClick={() => void save({title: caption, type: PHOTO, content: caption})}>{t('Сохранить подпись')}</button><button className="text-button" onClick={() => setCaption(s.content)}>{t('Отменить')}</button></div>}
    {error && <div className="alert error" role="alert">{error}</div>}
    <div className="acts"><button type="button" className="text-button" aria-expanded={open} onClick={() => setOpen(!open)}>{t('Заменить фото')}</button><button type="button" className="text-button danger" onClick={() => void command('remove_photo_slide', {number: s.number})}>{t('Убрать фото-слайд')}</button></div>
    {open && <div className="picker">
      {!!choices.length && <div className="mini">{choices.map(p => <button type="button" key={p.key} title={p.source} aria-label={t('Поставить {0}', p.source)} onClick={() => { void command('use_picture', {number: s.number, picture: p.key}); setOpen(false); }}><img src={p.url} alt="" loading="lazy"/></button>)}</div>}
      <p className="hint">{t('Только горизонтальные изображения от {0}×{1}.', limits.photoMin[0], limits.photoMin[1])}</p>
      <label className="upload-link">{t('＋ Загрузить новое')}<input type="file" accept="image/jpeg,image/png,image/webp" onChange={e => { void upload('slide', e.currentTarget.files, s.number, ''); e.currentTarget.value=''; setOpen(false); }}/></label>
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
  return <div className="unused"><p>{t('Не использованы: {0} из {1} подобранных изображений.', unused.length, chosen.length)} <button type="button" className="text-button" aria-expanded={open} onClick={() => setOpen(!open)}>{t(open ? 'Скрыть' : 'Показать')}</button></p>
    {open && <><div className="mini">{unused.map(p => <img key={p.key} src={p.url} alt={p.source} title={p.source} loading="lazy"/>)}</div><p className="hint">{t('Поставить на слайд — кнопкой «Заменить» или «Добавить изображение» у нужного слайда.')}</p></>}
  </div>;
}

function SlidePicture({project, slide: s, command, upload, limits, caption, setCaption, askPhoto}: Props & Upload & {slide: Slide; limits: Limits; caption: string; setCaption: (value: string) => void; askPhoto: () => void}) {
  const [open, setOpen] = useState(false);
  const photoSlides = project.slides.filter(x => x.type === PHOTO);
  const onPhotoSlide = new Set(photoSlides.map(x => x.picture));
  const choices = byUse(project.pictures).filter(p => p.key !== s.picture && !onPhotoSlide.has(p.key));
  const where = (key: string) => project.slides.find(x => x.picture === key)?.number;
  const pick = async (key: string) => { await command('use_picture', {number: s.number, picture: key}); setOpen(false); };
  const from = s.source ? (/^(ваше изображение|your image)/.test(s.source) ? t('Ваше изображение') : t('Из материалов: {0}', s.source)) : t('Ваше изображение');
  const wide = !!s.width && !!s.height && s.width > s.height;
  const small = wide ? photoProblem(s.width!, s.height!, limits.photoMin) : '';
  const full = photoSlides.length >= limits.photos ? t('Фото на весь слайд — не больше {0} на презентацию.', limits.photos) : small;
  const planFull = project.slides.length >= limits.slides;  // the user chooses: delete a slide or the Pro version
  return <div className={'slot' + (s.image ? '' : ' empty')}>
    {s.image ? <>
      <img src={s.image} alt={t('Изображение слайда {0}', s.number)}/>
      <div>
        <div className="why"><b>{from}</b>{s.caption && <> · {s.caption}</>}{s.reason && <><br/>{t('Почему здесь: {0}', s.reason)}</>}</div>
        {wide && <div className="opts" role="group" aria-label={t('Место изображения слайда {0}', s.number)}>
          <button type="button" className="chip on" aria-pressed="true">{t('Рядом с текстом')}</button>
          <button type="button" className="chip" aria-pressed="false" disabled={!!full} title={full || t('Отдельный слайд с этим фото на весь экран сразу после этого слайда')} onClick={() => planFull ? askPhoto() : void command('add_photo_slide', {number: s.number})}>{t('На весь слайд')}</button>
        </div>}
        <div className="opts" role="group" aria-label={t('Обрезка изображения слайда {0}', s.number)}>
          {(['cover', 'whole'] as const).map(fit => <button type="button" key={fit} className={'chip' + (s.fit === fit ? ' on' : '')} aria-pressed={s.fit === fit} onClick={() => s.fit !== fit && void command('set_fit', {number: s.number, fit})}>{t(fit === 'cover' ? 'Можно обрезать края' : 'Только целиком')}</button>)}
        </div>
        {wide && full && <p className="hint">{full}</p>}
        <div className="acts"><button type="button" className="text-button" aria-expanded={open} onClick={() => setOpen(!open)}>{t('Заменить')}</button><button type="button" className="text-button danger" onClick={() => void command('delete_image', {number: s.number})}>{t('Убрать')}</button></div>
      </div></>
      : <div>{t('Без изображения.')} <button type="button" className="text-button" aria-expanded={open} onClick={() => setOpen(!open)}>{t('＋ Добавить изображение')}</button></div>}
    {open && <div className="picker">
      {!!choices.length && <div className="mini">{choices.map(p => <button type="button" key={p.key} title={p.source} aria-label={t('Поставить {0}', p.source)} onClick={() => void pick(p.key)}><img src={p.url} alt="" loading="lazy"/>{where(p.key) && <em>{t('сл. {0}', where(p.key) ?? '')}</em>}</button>)}</div>}
      {!!choices.length && <p className="hint">{t('Изображение с другого слайда перейдёт сюда.')}</p>}
      <div className="slide-photo-form"><label>{t('Подпись к новому изображению')}<input maxLength={100} value={caption} onChange={e => setCaption(e.target.value)} placeholder={t('Необязательно, до 100 символов')}/></label><label className="upload-link">{t('＋ Загрузить новое')}<input type="file" accept="image/jpeg,image/png,image/webp" onChange={e => { void upload('slide', e.currentTarget.files, s.number, caption); e.currentTarget.value=''; setOpen(false); }}/></label></div>
    </div>}
  </div>;
}

// The page about data (24.12.2026): a plain link, nothing to accept. The language goes in the address:
// Telegram opens the page in another browser, which does not know the choice made here.
function PrivacyLink() {
  const path = `/privacy.html#${language()}`;
  return <a href={path} target="_blank" rel="noopener" onClick={e => { if (inTelegram()) { e.preventDefault(); openExternal(window.location.origin + path); } }}>{t('Как обрабатываются данные')}</a>;
}

// «Поддержать проект» (15.12.2026): PayPal by link; Telegram Stars by invoice inside Telegram.
// What the service is: the server's text (code_commands.ABOUT); this copy until the config loads.
const ABOUT = 'Присылаете материалы, в общих чертах ставите задачу, и сервис делает презентацию с инфографикой в PowerPoint.\n\n'
  + 'Можно и без материалов: достаточно назвать тему, а нужные сведения он сам найдёт в интернете.';
const ABOUT_EN = 'Send your materials, outline the task, and the service makes a presentation with infographics in PowerPoint.\n\n'
  + 'No materials? Just name the topic, and it will find the facts on the web.';
// The server's error starts so (in either language): the support button is offered with it.
const OUT_OF_GENERATIONS = ['Бесплатные генерации закончились', 'Your free presentations have run out'];
const outOfGenerations = (text?: string | null) => OUT_OF_GENERATIONS.some(start => text?.startsWith(start));
function SupportProject({support}: {support?: Support}) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState('');
  if (!support) return null;
  const stars = async (n: number) => {
    setNote('');
    try {
      const {url} = await api<{ url: string }>('/support/invoice', { method: 'POST', body: JSON.stringify({stars: n}) });
      if (await payStars(url) === 'paid') setNote(t('Спасибо за поддержку!'));
    } catch { setNote(t('Не удалось открыть оплату звёздами. Попробуйте позже или через PayPal.')); }
  };
  return <div className="support">{!open ? <button type="button" className="secondary" onClick={() => { setOpen(true); report('click', 'support'); }}>{t('Поддержать проект')}</button> : <>
    <div className="form-actions support-actions">{canPayStars() && support.stars.map(n => <button type="button" key={n} className="secondary" onClick={() => { report('click', 'support_stars_' + n); void stars(n); }}>⭐ {n}</button>)}
      <a className="secondary" href={support.paypal} target="_blank" rel="noopener" onClick={e => { e.preventDefault(); report('click', 'support_paypal'); openExternal(support.paypal); }}>PayPal</a></div>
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
    const load = () => void fetchLinks().catch(() => setError(t('Не удалось подготовить ссылки на файлы. Обновите страницу.')));
    load();
    const timer = window.setInterval(load, 4*60*1000);
    return () => window.clearInterval(timer);
  }, [fetchLinks, project.files.length]);
  return <><div className="downloads">{project.files.map(file => <a className="primary" key={file.kind} href={file.url} download onClick={e => {
    if (!inTelegram()) return;
    e.preventDefault();
    const link = links[file.kind];
    if (link && Date.now() - link.at < 4*60*1000) { setError(''); telegramDownload(window.location.origin + link.path, link.file_name); }
    else { setError(t('Готовим ссылку на файл, нажмите ещё раз через секунду.')); void fetchLinks().catch(() => setError(t('Не удалось подготовить ссылку на файл.'))); }
  }}>↓ {file.label}</a>)}</div>
    {inTelegram() && <p className="hint">{t('Файл откроется в окне загрузки Telegram. Его также можно получить в чате с ботом.')}</p>}
    {error && <div className="alert error" role="alert">{error}</div>}</>;
}
function Background({project,command,proMessage}: Props & {proMessage: string}) {
  const [comment,setComment] = useState('');
  const [pro,setPro] = useState(false);
  const changed = project.backgrounds.length > 1;
  return <><section className="card form-card"><span className="eyebrow">{t('ШАГ 4 / СОГЛАСОВАНИЕ ФОНА')}</span><h2>{t('Оформление ваших слайдов')}</h2><p>{t('Фон для ваших слайдов. Контент будет добавлен на следующем этапе.')}</p><div className="background-grid">{project.backgrounds.map(bg=><div key={bg.choice}><img src={bg.url} alt={t('Вариант фона {0}', bg.choice)}/>{changed&&<button className="primary" onClick={()=>void command('accept_background',{choice:bg.choice})}>{t('Принять вариант {0} →', bg.choice)}</button>}</div>)}</div>
    <div className="background-row">{project.can_change_background&&!changed&&<details><summary>{t('Доработать по комментарию')}</summary><p>{t('Можно подготовить один дополнительный вариант.')}</p><label>{t('Что изменить?')}<textarea rows={3} maxLength={20000} value={comment} onChange={e=>setComment(e.target.value)} placeholder={t('Опишите: что понравилось, а что нужно доработать')}/></label><div className="form-actions"><button className="secondary" disabled={!comment.trim()} onClick={()=>void command('change_background',{change:'edit',text:comment})}>{t('Доработать по комментарию')}</button></div></details>}
    <div className="form-actions">{changed&&<button className="secondary" onClick={()=>setPro(true)}>{t('Нарисовать заново')}</button>}<div className="std-choice"><button className="secondary" onClick={()=>void command('standard_background')}>{t('Выбрать типовое оформление')}</button><p className="hint">{t('Вернуться к готовым стилям вместо этого фона')}</p></div></div></div>
    {pro&&<div className="note"><ProNote message={proMessage}/></div>}
  </section>
  {!changed&&project.backgrounds[0]&&<div className="next-step"><h3>{t('Дальше сервис сделает слайды по плану на этом фоне')}</h3><div className="form-actions equal"><div className="choice"><button className="primary" onClick={()=>void command('accept_background',{choice:project.backgrounds[0].choice})}>{t('Принять фон →')}</button></div></div></div>}</>;
}

createRoot(document.getElementById('root')!).render(<React.StrictMode><App/></React.StrictMode>);
