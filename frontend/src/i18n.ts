// The interface language (15.12.2026). The Russian texts stay in the screens; t() gives the English ones.
// {0}, {1}… are the inserted values. The server sends its own texts already in the account's language;
// the values the code compares (slide types, volume, usage) stay Russian and are shown through t().
export type Lang = 'ru' | 'en';
const RUSSIAN = ['ru', 'uk', 'be', 'kk'];
const STORED = 'powerguide-lang';

let current: Lang = 'ru';
export const lang = () => current;
export const setLang = (value: Lang) => {
  current = value; document.documentElement.lang = value;
  document.title = value === 'en' ? 'PresentAItion — PowerGuide' : 'ПрезентацИИя — презентации с ИИ в вашем фирменном стиле';
};
export const detect = (code?: string | null): Lang => RUSSIAN.includes((code || '').toLowerCase().split(/[-_]/)[0]) ? 'ru' : 'en';
// Before sign-in: the choice made on this device, else Telegram's language, else the browser's.
export const stored = (): Lang | null => { try { const v = localStorage.getItem(STORED); return v === 'ru' || v === 'en' ? v : null; } catch { return null; } };
export const store = (value: Lang) => { try { localStorage.setItem(STORED, value); } catch { /* private mode */ } };
export const locale = () => current === 'en' ? 'en-US' : 'ru-RU';

export function t(text: string, ...values: (string | number)[]): string {
  const result = current === 'en' ? EN[text] ?? text : text;
  return values.reduce<string>((s, v, i) => s.replace(`{${i}}`, String(v)), result);
}

const EN: Record<string, string> = {
  // steps, header, list
  'Материалы': 'Materials', 'Бриф': 'Brief', 'План': 'Plan', 'Дизайн': 'Design', 'Результат': 'Result',
  'Инвайт-код': 'Invite code', 'Войти': 'Sign in',
  'Не удалось связаться с сервисом': 'Could not reach the service',
  'Не удалось сохранить изменения. Повторите попытку.': 'Could not save the changes. Please try again.',
  'Не удалось выполнить действие. Проверьте данные и повторите.': 'Could not complete the action. Check the data and try again.',
  'технология PowerGuide': 'PowerGuide technology', 'презентации с ИИ': 'presentations with AI',
  'От замысла': 'From an idea', 'к убедительным': 'to convincing', 'слайдам.': 'slides.',
  'Соберите материалы,': 'Gather the materials,', 'согласуйте план —': 'agree on the plan —', 'остальное сделает ИИ.': 'AI does the rest.',
  'Идеи, которые': 'Ideas you can', 'видно.': 'see.',
  'Закрытый пилот': 'Closed pilot',
  'Мои презентации': 'My presentations', 'Презентация {0}': 'Presentation {0}',
  'Локальный просмотр': 'Local preview', 'Тестовый аккаунт': 'Test account', 'Презентации': 'Presentations', 'Участник пилота': 'Pilot member',
  'Осталось {0} из {1}': '{0} of {1} left',
  'Закрыть сообщение': 'Close the message',
  'Открываем PowerGuide…': 'Opening PowerGuide…',
  'ВАША ПРЕЗЕНТАЦИЯ': 'YOUR PRESENTATION', 'Начните с идеи.': 'Start with an idea.',
  'Добро пожаловать': 'Welcome', 'Для доступа к ПрезентацИИ нужен инвайт-код.': 'You need an invite code to use PresentAItion.',
  'Нет кода?': 'No code?', 'Запросить': 'Request one', 'Открыть локальную версию': 'Open the local version',
  'ИДЕЯ → ПЛАН → СЛАЙДЫ': 'IDEA → PLAN → SLIDES', '＋ Новая презентация': '＋ New presentation',
  'ПРОДОЛЖИТЬ РАБОТУ': 'CONTINUE', 'Открыть →': 'Open →', 'Все презентации': 'All presentations',
  'Пока тут пусто': 'Nothing here yet',
  'Расскажите, что хотите донести до аудитории.': 'Tell us what you want to get across to your audience.',
  'Мы сделаем из этого PowerPoint-презентацию.': 'We will turn it into a PowerPoint presentation.',
  'До {0} слайдов': 'Up to {0} slides', 'Редактируемый PowerPoint': 'Editable PowerPoint',
  'Создана в чате': 'Made in the chat', 'Создана в приложении': 'Made in the app',
  'В работе': 'In progress', 'Готово': 'Done', 'Отменена': 'Canceled',
  '← Все презентации': '← All presentations', 'ПРЕЗЕНТАЦИЯ {0}': 'PRESENTATION {0}',
  'Готовим презентацию…': 'Making the presentation…',
  'Можно закрыть страницу — работа не остановится. Готовая презентация появится здесь{0}.':
    'You can close the page — the work will go on. The finished presentation will appear here{0}.',
  ' и придёт в Telegram': ' and in Telegram',
  'Работа была прервана': 'The work was interrupted', 'Не удалось отправить результат в чат': 'Could not send the result to the chat',
  'Не удалось завершить шаг': 'Could not finish the step', 'Сохранённые этапы будут использованы повторно.': 'The saved stages will be reused.',
  'Продолжить': 'Continue', 'Отправить ещё раз': 'Send again', 'Перейти к стандартному режиму': 'Switch to standard mode',
  'Продолжите в чате бота': 'Continue in the bot chat',
  'Эта презентация начата в Telegram-чате. Здесь появятся её готовые результаты.': 'This presentation was started in the Telegram chat. Its results will appear here.',
  'Создать новую в приложении': 'Create a new one in the app',
  'ШАГ 4 / ДИЗАЙН': 'STEP 4 / DESIGN', 'Выберите оформление': 'Choose the design',
  'Выберите готовый стиль — он задаст оформление всех слайдов.': 'Choose a ready-made style — it sets the design of all the slides.',
  'Загрузите свой референс или используйте готовый стиль.': 'Upload your own reference or use a ready-made style.',
  'Пример оформления стиля {0}': 'Example of style {0}', 'Стиль {0} →': 'Style {0} →',
  '＋ Загрузить референс': '＋ Upload a reference',
  'Картинка (JPG, PNG, WebP) до 10 МБ или файл PDF / PowerPoint (.pptx) до 20 МБ': 'A picture (JPG, PNG, WebP) up to 10 MB or a PDF / PowerPoint (.pptx) file up to 20 MB',
  'Ваш референс': 'Your reference', 'Ваш референс: {0}': 'Your reference: {0}', 'файл': 'file',
  'Создать фон по референсу': 'Create a background from the reference', 'Подобрать дизайн автоматически': 'Choose the design automatically',
  'Создать презентацию →': 'Create the presentation →',
  'Ваша презентация готова': 'Your presentation is ready', 'Скачайте результат, слайды показаны ниже.': 'Download the result; the slides are shown below.',
  'Слайд {0}': 'Slide {0}', 'Результат проверки текста': 'Text check result',
  'Презентация отменена': 'The presentation is canceled', 'Но можно сделать новую.': 'But you can make a new one.', 'Новая презентация': 'New presentation',
  'Отменить презентацию': 'Cancel the presentation', 'Удалить проект и файлы': 'Delete the project and files',
  'Как обрабатываются данные': 'How your data is processed',
  'Ваша идея. Убедительная форма.': 'Your idea. A convincing form.', 'Сохраняем…': 'Saving…',
  'Начать новую презентацию?': 'Start a new presentation?', 'Удалить презентацию?': 'Delete the presentation?', 'Остановить работу?': 'Stop the work?',
  'Текущая незавершённая презентация будет отменена. Её генерация остановится.': 'The current unfinished presentation will be canceled. Its generation will stop.',
  'Проект, исходные материалы и готовые файлы будут удалены. Это действие нельзя отменить.': 'The project, the source materials and the finished files will be deleted. This cannot be undone.',
  'Работа над презентацией будет прервана, продолжить её будет нельзя.': 'Work on the presentation will stop, and it cannot be continued.',
  'Назад': 'Back', 'Удалить': 'Delete', 'Создать новую': 'Create a new one', 'Остановить': 'Stop',
  'Язык интерфейса': 'Interface language',
  // step 1
  'Удалить файл {0} — {1}': 'Delete file {0} — {1}',
  'ШАГ 1 / ИСХОДНЫЕ МАТЕРИАЛЫ': 'STEP 1 / SOURCE MATERIALS', 'О чём презентация?': 'What is the presentation about?',
  'Изложите идею презентации так, как вам удобно. Например, без готового плана — разберёмся.': 'Describe the idea of the presentation in whatever way suits you — even without a ready plan; we will figure it out.',
  'Описание презентации': 'Presentation description',
  'Например: презентация новой услуги для руководителей малого бизнеса. Нужно объяснить пользу и пригласить на консультацию…':
    'For example: a presentation of a new service for small business owners. It should explain the benefits and invite them to a consultation…',
  'Формат слайдов': 'Slide format', '16:9 — широкоформатный': '16:9 — widescreen', '4:3 — классический': '4:3 — classic',
  '＋ Добавить исходные данные': '＋ Add source materials',
  'PDF, Word, Excel, PowerPoint, TXT, CSV, изображения': 'PDF, Word, Excel, PowerPoint, TXT, CSV, images', 'До 10 файлов, каждый до 20 МБ': 'Up to 10 files, up to 20 MB each',
  'Комментарии к исходным файлам': 'Comments on the source files', 'Если нужно — укажите, что использовать из каждого файла.': 'If needed, say what to use from each file.',
  'Файл': 'File', 'Комментарий': 'Comment', 'Комментарий к файлу {0} — {1}': 'Comment on file {0} — {1}',
  'Например, используйте данные из таблицы 2': 'For example, use the data from table 2',
  'Готово, все файлы добавлены': 'Done, all files are added',
  'Ссылки на документы пока не читаются. Прикрепите сами файлы.': 'Links to documents are not read yet. Attach the files themselves.',
  'Сохранить черновик': 'Save draft', 'Продолжить →': 'Continue →',
  'Изображения для слайдов': 'Images for the slides',
  'В материалах найдено изображений: {0}. Подходящие по теме (до 6) подберём, когда нажмёте «Продолжить». Куда какое — предложим в плане, там можно поменять.':
    'Images found in the materials: {0}. We will pick the ones that fit the topic (up to 6) when you tap “Continue”, and suggest where each goes in the plan, where you can change it.',
  'В материалах не нашлось изображений, подходящих для слайдов.': 'No images suitable for slides were found in the materials.',
  'Ваше изображение': 'Your image', 'Убрать': 'Remove',
  'В материалах очень много изображений: {0} крупных не просмотрены.': 'The materials have very many images: {0} large ones were not reviewed.',
  '＋ Добавить свои фото и изображения': '＋ Add your own photos and images',
  'Их предложим в первую очередь. Не обязательно к конкретному слайду — распределим сами. JPG, PNG или WebP, до 10 МБ':
    'We will offer them first. No need to pick a slide — we will place them. JPG, PNG or WebP, up to 10 MB',
  // step 2
  'Что нужно сделать?': 'What needs to be done?',
  'ШАГ 2 / БРИФ': 'STEP 2 / BRIEF', 'Проверьте бриф на презентацию': 'Check the presentation brief',
  'Дополните или исправьте его. Если нет идей — поля можно оставить пустыми. Укажите только число слайдов в презентации.':
    'Add to it or correct it. If you have no ideas, the fields can stay empty. Only the number of slides is required.',
  'В презентации для рассылки слайды получат дополнительные пояснения, необходимые для понимания слайдов без участия спикера.':
    'In a presentation for a mailing, the slides get extra explanations so they can be understood without a speaker.',
  'Найдём недостающие сведения и, где не хватит ваших изображений, до 3 изображений из открытых источников. Ответственность за использование изображений несёте вы.':
    'We will find the missing facts and, where your images are not enough, up to 3 images from open sources. You are responsible for how the images are used.',
  'Найдём недостающие сведения. Изображения из интернета не берём — где нет ваших изображений, нарисуем иллюстрации.':
    'We will find the missing facts. No images from the internet: where you have no images, we will draw illustrations.',
  'Работаем только с вашим описанием и материалами. Где нет ваших изображений, нарисуем иллюстрации.':
    'We work only with your description and materials. Where you have no images, we will draw illustrations.',
  'Язык презентации': 'Presentation language', 'Другой язык': 'Other language', 'Другие…': 'Other…',
  'Определили по описанию. На этом языке будут план, слайды и текст доклада.': 'Detected from your description. The plan, the slides and the speech will be in this language.',
  'На этом языке будут план, слайды и текст доклада. Ответы брифа останутся как есть — они только задание.': 'The plan, the slides and the speech will be in this language. The brief stays as it is — it is only the task.',
  'Ранее найденный ответ: {0}': 'Answer found earlier: {0}',
  'Для выступления — примерно 1–2 минуты на слайд.': 'For a talk, about 1–2 minutes per slide.',
  'Не выбрано': 'Not chosen', 'Выберите объём': 'Choose the length',
  'Согласовывать ход работы →': 'Review each step →', 'Как продолжим?': 'How shall we continue?', 'Дальше выберем оформление слайдов': 'Next, we choose the slide design', 'Нет референса — подберём оформление сами': 'No reference? We will choose the design ourselves', 'Нарисуем фон по вашему референсу': 'We will draw the background after your reference', 'Дальше сервис сделает слайды по плану на этом фоне': 'Next, the service makes the slides by the plan on this background', 'Вернуться к готовым стилям вместо этого фона': 'Go back to the ready-made styles instead of this background', 'Сервис всё сделает сам, презентация будет готова через {0}–{1} мин': 'The service will do everything itself; the presentation will be ready in {0}–{1} min', 'Сервис всё сделает сам': 'The service will do everything itself', 'Возможность изменить план презентации и стиль слайдов': 'You can change the presentation plan and the slide style', 'Сделать презентацию без вопросов →': 'Make the presentation without questions →',
  'Только выступление': 'A talk only', 'Рассылка': 'A mailing', 'И выступление, и рассылка': 'Both a talk and a mailing',
  '3–4 слайда': '3–4 slides', '5–6 слайдов': '5–6 slides', '7–10 слайдов': '7–10 slides',
  '6+ слайдов в Pro-версии': '6+ slides in the Pro version', '10+ слайдов в Pro-версии': '10+ slides in the Pro version',
  // step 3
  'ШАГ 3 / СТРУКТУРА': 'STEP 3 / STRUCTURE', 'Сначала — правильная история': 'First, the right story',
  'Проверьте каждый слайд: заголовок, тип и содержание.': 'Check each slide: the title, the type and the content.',
  'Где изображение уместно, мы его уже поставили — проверьте и поменяйте, если нужно.': 'Where an image fits, we have already placed it — check it and change it if needed.',
  'Добавьте изображения, которые нужно использовать.': 'Add the images you want to use.',
  'Порядок слайдов меняется стрелками или перетаскиванием за ⠿.': 'Change the order of the slides with the arrows or by dragging ⠿.',
  'ФОТО': 'PHOTO', 'СЛАЙД': 'SLIDE',
  'Сначала сохраните изменения слайдов': 'Save the slide changes first', 'Перетащите, чтобы поменять порядок': 'Drag to change the order',
  'Переместить слайд {0} выше': 'Move slide {0} up', 'Переместить слайд {0} ниже': 'Move slide {0} down',
  'Заголовок': 'Title', 'Заголовок слайда {0}': 'Title of slide {0}', 'Тип слайда': 'Slide type', 'Тип слайда {0}': 'Type of slide {0}',
  '— выберите тип —': '— choose a type —', 'Содержание': 'Content', 'Содержание слайда {0}': 'Content of slide {0}',
  'Не хватает данных: {0}': 'Missing data: {0}', 'Сохранить слайд': 'Save the slide', 'Отменить правки': 'Discard changes',
  'Удалить слайд': 'Delete the slide',
  'Несохранённые слайды: {0}. Нажмите «Сохранить слайд» под каждой изменённой карточкой.': 'Unsaved slides: {0}. Tap “Save the slide” under each changed card.',
  'План подходит, перейти к дизайну →': 'The plan is good, go to design →',
  'Выберите тип для слайдов: {0}.': 'Choose a type for slides: {0}.',
  'титульный': 'title', 'текст': 'text', 'таблица': 'table', 'диаграмма': 'chart', 'схема': 'diagram', 'текст + иллюстрация': 'text + illustration', 'фото': 'photo',
  'Удалить слайд {0}?': 'Delete slide {0}?',
  '«{0}» уйдёт из плана{1}, слайды после него сдвинутся.{2}': '“{0}” will leave the plan{1}, and the slides after it will move up.{2}',
  ' вместе с изображением': ' with its image',
  ' Изображение из материалов можно будет поставить на другой слайд через «Заменить».': ' The image from the materials can be put on another slide with “Replace”.',
  'Фото на весь слайд': 'Full-slide photo',
  'В обычной версии — до {0} слайдов, а фото на весь слайд добавляет ещё один. Удалите один из слайдов или перейдите на Pro-версию — в ней слайдов больше.':
    'The regular version allows up to {0} slides, and a full-slide photo adds one more. Delete one of the slides or switch to the Pro version, which allows more slides.',
  'Какой слайд удалить': 'Which slide to delete', 'Pro-версия': 'Pro version', 'Удалить и добавить фото': 'Delete and add the photo',
  'Фото на весь слайд {0}': 'Full-slide photo {0}',
  'Фото на весь слайд: края по длинной стороне могут обрезаться, главное держите ближе к центру. Подпись — на подложке внизу.':
    'A full-slide photo: the edges along the long side may be cropped, so keep the main subject near the center. The caption goes on a band at the bottom.',
  'Подпись к фото': 'Photo caption', 'Подпись к фото слайда {0}': 'Photo caption of slide {0}', 'Сохранить подпись': 'Save the caption', 'Отменить': 'Cancel',
  'Заменить фото': 'Replace the photo', 'Убрать фото-слайд': 'Remove the photo slide', 'Поставить {0}': 'Use {0}',
  'Только горизонтальные изображения от {0}×{1}.': 'Landscape images from {0}×{1} only.', '＋ Загрузить новое': '＋ Upload a new one',
  'Не использованы: {0} из {1} подобранных изображений.': 'Not used: {0} of the {1} images picked.', 'Скрыть': 'Hide', 'Показать': 'Show',
  'Поставить на слайд — кнопкой «Заменить» или «Добавить изображение» у нужного слайда.': 'To put one on a slide, use “Replace” or “Add an image” on that slide.',
  'Из материалов: {0}': 'From the materials: {0}',
  'Фото на весь слайд — не больше {0} на презентацию.': 'No more than {0} full-slide photos per presentation.',
  'Изображение слайда {0}': 'Image of slide {0}', 'Почему здесь: {0}': 'Why here: {0}', 'Место изображения слайда {0}': 'Image position on slide {0}',
  'Рядом с текстом': 'Next to the text', 'Отдельный слайд с этим фото на весь экран сразу после этого слайда': 'A separate slide with this photo full screen, right after this slide',
  'На весь слайд': 'Full slide', 'Обрезка изображения слайда {0}': 'Cropping of the image on slide {0}',
  'Можно обрезать края': 'Edges may be cropped', 'Только целиком': 'Whole image only', 'Заменить': 'Replace',
  'Без изображения.': 'No image.', '＋ Добавить изображение': '＋ Add an image', 'сл. {0}': 'sl. {0}',
  'Изображение с другого слайда перейдёт сюда.': 'An image from another slide will move here.',
  'Подпись к новому изображению': 'Caption for the new image', 'Необязательно, до 100 символов': 'Optional, up to 100 characters',
  'На весь слайд можно поставить только горизонтальное изображение': 'Only a landscape image can fill the whole slide',
  'Изображение мелкое для всего слайда — будет нечётким (нужно от {0}×{1})': 'The image is too small for the whole slide and would look blurry (at least {0}×{1} needed)',
  'Для доступа к pro-версии напишите нам на t.me/PowerGuide_ru': 'For the Pro version, write to us at t.me/PowerGuide_ru',
  // support, downloads, background
  'Бесплатные генерации закончились': 'Your free presentations have run out',
  'Спасибо за поддержку!': 'Thank you for your support!',
  'Не удалось открыть оплату звёздами. Попробуйте позже или через PayPal.': 'Could not open the Stars payment. Try later or use PayPal.',
  'Поддержать проект': 'Support the project',
  'Не удалось подготовить ссылки на файлы. Обновите страницу.': 'Could not prepare the file links. Refresh the page.',
  'Готовим ссылку на файл, нажмите ещё раз через секунду.': 'Preparing the file link, tap again in a second.',
  'Не удалось подготовить ссылку на файл.': 'Could not prepare the file link.',
  'Файл откроется в окне загрузки Telegram. Его также можно получить в чате с ботом.': 'The file opens in Telegram’s download window. You can also get it in the bot chat.',
  'ШАГ 4 / СОГЛАСОВАНИЕ ФОНА': 'STEP 4 / BACKGROUND', 'Оформление ваших слайдов': 'The design of your slides',
  'Фон для ваших слайдов. Контент будет добавлен на следующем этапе.': 'The background for your slides. The content is added at the next stage.',
  'Вариант фона {0}': 'Background option {0}', 'Принять вариант {0} →': 'Accept option {0} →', 'Принять фон →': 'Accept the background →',
  'Доработать по комментарию': 'Revise by comment', 'Можно подготовить один дополнительный вариант.': 'One more option can be prepared.',
  'Что изменить?': 'What should change?', 'Опишите: что понравилось, а что нужно доработать': 'Describe what you liked and what needs work',
  'Нарисовать заново': 'Redraw', 'Выбрать типовое оформление': 'Choose a ready-made style',
};
