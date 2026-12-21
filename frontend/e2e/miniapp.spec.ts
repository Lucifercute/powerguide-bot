import { test, expect } from '@playwright/test';

// Real HTTP API + temporary SQLite + real worker with explicit TEST model fakes.
// These fixtures are verification inputs, not a new generation through Google.
for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
  test(`drafts, upload, cancellation and deletion at ${viewport.width}px`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.route('https://telegram.org/**', route => route.abort());
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto('/');
    await page.getByRole('button', { name: /Открыть локальную версию/ }).click();
    await expect(page.getByRole('heading', { name: 'Мои презентации' })).toBeVisible();
    // Each browser context starts with its own login, while test cleanup removes its project.
    await page.screenshot({ path: `../snapshots/miniapp-ui/home-${viewport.width}.png`, fullPage: true });
    await page.getByRole('button', { name: '＋ Новая презентация', exact: true }).click();
    await page.getByLabel(/Описание презентации/).fill('Презентация для проверки интерфейса');
    await expect(page.getByLabel('Что ещё нужно учесть?')).toHaveCount(0);
    await Promise.all([page.waitForResponse(r => r.url().includes('/commands') && r.ok()), page.getByRole('button', { name: 'Сохранить черновик' }).click()]);
    await expect(page.getByRole('heading', { name: 'Новая презентация', exact: true })).toBeVisible();  // the name comes with the analysis
    await page.locator('input[type=file]:not([accept^="image/"])').setInputFiles({ name: 'facts.txt', mimeType: 'text/plain', buffer: Buffer.from('Материалы теста интерфейса') });
    await expect(page.getByText('facts.txt')).toBeVisible();
    await page.locator('input[type=file]:not([accept^="image/"])').setInputFiles({ name: 'remove.txt', mimeType: 'text/plain', buffer: Buffer.from('Лишний файл') });
    await page.getByRole('button', { name: 'Удалить файл 2 — remove.txt' }).click();
    await expect(page.getByText('remove.txt')).toHaveCount(0);
    await expect(page.getByRole('table', { name: 'Комментарии к исходным файлам' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /Продолжить →/ })).toBeDisabled();
    await page.getByRole('button', { name: 'Готово, все файлы добавлены' }).click();
    await page.getByRole('textbox', { name: /Комментарий к файлу .*facts.txt/ }).fill('Взять факты из первого раздела');
    await page.locator('input[type=file]:not([accept^="image/"])').setInputFiles({ name: 'facts.txt', mimeType: 'text/plain', buffer: Buffer.from('Второй файл с таким же именем') });
    await page.getByRole('button', { name: 'Готово, все файлы добавлены' }).click();
    await expect(page.getByRole('textbox', { name: 'Комментарий к файлу 1 — facts.txt' })).toHaveValue('Взять факты из первого раздела');
    await expect(page.getByRole('textbox', { name: 'Комментарий к файлу 2 — facts.txt' })).toHaveValue('');
    await Promise.all([page.waitForResponse(r => r.url().includes('/commands') && r.ok()), page.getByRole('button', { name: 'Сохранить черновик' }).click()]);
    await expect(page.getByRole('status').filter({ hasText: 'Сохраняем' })).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole('heading', { name: 'Мои презентации' })).toBeVisible();
    await page.getByRole('button', { name: /ПРОДОЛЖИТЬ РАБОТУ/ }).click();
    await expect(page.getByLabel(/Описание презентации/)).toHaveValue('Презентация для проверки интерфейса');
    await expect(page.getByRole('textbox', { name: 'Комментарий к файлу 1 — facts.txt' })).toHaveValue('Взять факты из первого раздела');
    await expect(page.getByRole('textbox', { name: 'Комментарий к файлу 2 — facts.txt' })).toHaveValue('');
    await page.getByRole('button', { name: 'Удалить файл 2 — facts.txt' }).click();
    await expect(page.getByRole('textbox', { name: 'Комментарий к файлу 2 — facts.txt' })).toHaveCount(0);
    await expect(page.getByRole('textbox', { name: 'Комментарий к файлу 1 — facts.txt' })).toHaveValue('Взять факты из первого раздела');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: `../snapshots/miniapp-ui/sources-${viewport.width}.png`, fullPage: true });
    await page.getByRole('button', { name: 'Отменить презентацию', exact: true }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await page.getByRole('button', { name: 'Остановить', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Презентация отменена' })).toBeVisible();
    await page.getByRole('button', { name: 'Удалить проект и файлы' }).click();
    await page.getByRole('button', { name: 'Удалить', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Мои презентации' })).toBeVisible();
    expect(errors).toEqual([]);
  });
}

test('complete creation through real API and worker with TEST model responses', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('https://telegram.org/**', route => route.abort());
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/');
  await page.getByRole('button', { name: /Открыть локальную версию/ }).click();
  await page.getByRole('button', { name: '＋ Новая презентация', exact: true }).click();
  await page.getByLabel(/Описание презентации/).fill('ТЕСТ: сквозная проверка приложения');
  await page.getByRole('button', { name: /Продолжить →/ }).click();
  await expect(page.getByRole('heading', { name: 'Проверьте бриф на презентацию' })).toBeVisible({ timeout: 15000 });
  await expect(page.getByRole('heading', { name: 'ТЕСТ: название презентации' })).toBeVisible();  // made by the TEST model
  const agree = page.getByRole('button', { name: 'Согласовывать ход работы →' });
  await expect(agree).toBeDisabled();
  await page.getByRole('button', { name: 'Только выступление' }).click();
  await page.getByLabel('Зрителей').selectOption('не знаю');
  await page.getByRole('button', { name: '3–4 слайда' }).click();
  await expect(page.getByRole('heading', { name: 'Как продолжим?' })).toBeVisible();
  await page.screenshot({ path: '../snapshots/miniapp-ui/survey-390.png', fullPage: true });
  await page.getByLabel('Что нужно сделать?').selectOption('Разработать презентацию с нуля');
  await expect(page.getByRole('group', { name: 'Язык презентации' }).getByRole('button', { name: 'Русский' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('button', { name: 'Тексты и изображения' })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: 'Не искать' }).click();
  await agree.click();
  await expect(page.getByRole('heading', { name: 'Сначала — правильная история' })).toBeVisible({ timeout: 15000 });
  await page.getByRole('textbox', { name: 'Заголовок слайда 1' }).fill('Тестовая правка');
  await page.getByRole('button', { name: 'Сохранить слайд', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Сохранить слайд', exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: /План подходит/ }).click();
  await expect(page.getByRole('heading', { name: 'Выберите оформление' })).toBeVisible();
  await page.getByRole('button', { name: /Подобрать дизайн автоматически/ }).click();
  await expect(page.getByRole('heading', { name: 'Оформление ваших слайдов' })).toBeVisible({ timeout: 15000 });
  // Only the editable mode is enabled: no format question, generation starts with the background.
  await page.getByRole('button', { name: /Принять фон/ }).click();
  await expect(page.getByRole('heading', { name: 'Ваша презентация готова' })).toBeVisible({ timeout: 15000 });
  await expect(page.getByRole('heading', { name: 'В каком формате создадим?' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: '↓ PowerPoint', exact: true })).toBeVisible();
  // HTML stays internal since 4bb4888: no download link.
  await expect(page.getByRole('link', { name: '↓ HTML', exact: true })).toHaveCount(0);
  const pptx = await page.getByRole('link', { name: '↓ PowerPoint', exact: true }).getAttribute('href');
  const response = await page.request.get(pptx!);
  expect(response.status()).toBe(200);
  expect((await response.body()).subarray(0, 2).toString()).toBe('PK');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(errors).toEqual([]);
  await page.getByRole('button', { name: 'Удалить проект и файлы' }).click();
  await page.getByRole('button', { name: 'Удалить', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Мои презентации' })).toBeVisible();
});

test('personal invitation logs in automatically, hides token and survives reload', async ({ page }) => {
  await page.route('https://telegram.org/**', route => route.abort());
  const fixtureResponse = await page.request.get('/_test/invitation');
  expect(fixtureResponse.status()).toBe(200);
  const fixture = await fixtureResponse.json();
  await page.goto('/#invite=' + fixture.token);
  await expect(page.getByRole('heading', { name: 'Мои презентации' })).toBeVisible();
  await expect(page.getByText('Друг — тест', { exact: false })).toBeVisible();
  expect(new URL(page.url()).hash).toBe('');
  await expect(page.getByRole('button', { name: /Открыть локальную версию/ })).toHaveCount(0);
  await page.getByRole('button', { name: '＋ Новая презентация', exact: true }).click();
  await page.getByLabel(/Описание презентации/).fill('Личный черновик тестировщика');
  await Promise.all([page.waitForResponse(r => r.url().includes('/commands') && r.ok()), page.getByRole('button', { name: 'Сохранить черновик' }).click()]);
  await expect(page.getByRole('heading', { name: 'Новая презентация', exact: true })).toBeVisible();  // the name comes with the analysis
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Мои презентации' })).toBeVisible();
  await expect(page.getByRole('button', { name: /ПРОДОЛЖИТЬ РАБОТУ/ })).toBeVisible();
});

test('invite code opens the account on the site: limits shown, wrong code refused, same account after reload', async ({ page }) => {
  await page.route('https://telegram.org/**', route => route.abort());
  const { code } = await (await page.request.get('/_test/code')).json();
  await page.goto('/');
  await expect(page.getByText('Для доступа к ПрезентацИИ нужен инвайт-код')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Запросить' })).toHaveAttribute('href', 'https://t.me/PowerGuide_ru');
  const field = page.getByLabel('Инвайт-код');
  await field.fill('PG-AAAA-BBBB');
  await page.getByRole('button', { name: 'Войти' }).click();
  await expect(page.getByRole('alert')).toContainText('Код не подошёл');
  await field.fill(code.toLowerCase());
  await page.getByRole('button', { name: 'Войти' }).click();
  await expect(page.getByRole('heading', { name: 'Мои презентации' })).toBeVisible();
  await expect(page.getByText('Осталось 5 из 5')).toBeVisible();
  await page.reload();
  await expect(page.getByText('Осталось 5 из 5')).toBeVisible();
});

test('slide form keeps the field names fixed, offers known types and unlocks the plan after saves', async ({ page }) => {
  await page.route('https://telegram.org/**', route => route.abort());
  await page.goto('/');
  await page.getByRole('button', { name: /Открыть локальную версию/ }).click();
  await page.getByRole('button', { name: '＋ Новая презентация', exact: true }).click();
  await page.getByLabel(/Описание презентации/).fill('ТЕСТ: сохранение правок плана');
  await page.getByRole('button', { name: /Продолжить →/ }).click();
  await expect(page.getByRole('heading', { name: 'Проверьте бриф на презентацию' })).toBeVisible({ timeout: 15000 });
  await page.getByRole('button', { name: '3–4 слайда' }).click();
  await page.getByRole('button', { name: 'Согласовывать ход работы →' }).click();
  const title1 = page.getByRole('textbox', { name: 'Заголовок слайда 1', exact: true });
  const type1 = page.getByRole('combobox', { name: 'Тип слайда 1', exact: true });
  const content1 = page.getByRole('textbox', { name: 'Содержание слайда 1', exact: true });
  const title2 = page.getByRole('textbox', { name: 'Заголовок слайда 2', exact: true });
  const first = page.locator('article').filter({ has: title1 });
  const second = page.locator('article').filter({ has: title2 });
  const accept = page.getByRole('button', { name: /План подходит/ });
  await expect(title1).toBeVisible({ timeout: 15000 });
  // Field names are labels, not text the user could erase.
  await expect(title1).toHaveValue('Проверка 1');
  await expect(type1).toHaveValue('текст');
  await expect(content1).toHaveValue('Доход 12,5 млн рублей');
  await expect(content1).not.toHaveValue(/ЗАГОЛОВОК|ТИП|СОДЕРЖАНИЕ/);
  await expect(type1.locator('option')).toHaveText(['титульный', 'текст', 'таблица', 'диаграмма', 'схема', 'текст + иллюстрация']);

  await title1.fill('Процесс');
  await type1.selectOption('схема');
  const scheme = 'Форма: этапы\nБлоки: Подготовка; Проверка; Результат\nСвязи: Подготовка → Проверка → Результат';
  await content1.fill(scheme);
  await title2.fill('Вторая правка');
  await expect(accept).toBeDisabled();
  await content1.fill('');
  await expect(first.getByRole('button', { name: 'Сохранить слайд', exact: true })).toBeDisabled();
  await content1.fill(scheme);
  await first.getByRole('button', { name: 'Сохранить слайд', exact: true }).click();
  await expect(first.getByRole('button', { name: 'Сохранить слайд', exact: true })).toHaveCount(0);
  await expect(first.getByRole('alert')).toHaveCount(0);
  await expect(title1).toHaveValue('Процесс');
  await expect(type1).toHaveValue('схема');
  await expect(content1).toHaveValue(scheme);
  await expect(title2).toHaveValue('Вторая правка');
  await expect(page.getByText('Несохранённые слайды: 2.', { exact: false })).toBeVisible();
  await second.getByRole('button', { name: 'Сохранить слайд', exact: true }).click();
  await expect(accept).toBeEnabled();
  await title1.fill('Несохранённый заголовок');
  await expect(accept).toBeDisabled();
  await first.getByRole('button', { name: 'Отменить правки', exact: true }).click();
  await expect(title1).toHaveValue('Процесс');
  await expect(accept).toBeEnabled();
  await accept.click();
  await expect(page.getByRole('heading', { name: 'Выберите оформление' })).toBeVisible();
  await page.getByRole('button', { name: 'Удалить проект и файлы' }).click();
  await page.getByRole('button', { name: 'Удалить', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Мои презентации' })).toBeVisible();
});

test('a code marked -10 offers 7–10 slides, a usual one only up to 6; both show the Pro label', async ({ page }) => {
  await page.route('https://telegram.org/**', route => route.abort());
  const { code, code_large } = await (await page.request.get('/_test/code')).json();
  const shots = process.env.SHOTS;
  for (const [typed, left, extra, pro] of [[code_large, 'Осталось 3 из 3', true, '10+ слайдов в Pro-версии'],
                                           [code, 'Осталось 5 из 5', false, '6+ слайдов в Pro-версии']] as const) {
    await page.context().clearCookies();
    await page.goto('/');
    await page.getByLabel('Инвайт-код').fill(typed);
    await page.getByRole('button', { name: 'Войти' }).click();
    await expect(page.getByText(left)).toBeVisible();
    await page.getByRole('button', { name: '＋ Новая презентация', exact: true }).click();
    await page.getByLabel(/Описание презентации/).fill('ТЕСТ: объём презентации');
    await page.getByRole('button', { name: /Продолжить →/ }).click();
    await expect(page.getByRole('heading', { name: 'Проверьте бриф на презентацию' })).toBeVisible({ timeout: 15000 });
    await expect(page.getByRole('button', { name: '7–10 слайдов' })).toHaveCount(extra ? 1 : 0);
    await expect(page.getByRole('button', { name: pro })).toBeVisible();
    if (shots) await page.getByRole('group', { name: /слайд|объём/i }).first().locator('..').screenshot({ path: `${shots}/volume-${extra ? 10 : 6}.png` });
    if (extra) await page.getByRole('button', { name: '7–10 слайдов' }).click();
  }
});
