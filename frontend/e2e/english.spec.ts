import { test, expect, type Page } from '@playwright/test';

// The English interface (15.12.2026): an English browser gets English screens; RU / EN in the header switches
// and the account remembers it. The TEST model's own texts (the plan, the title) stay as the fakes write them.
test.use({ locale: 'en-US' });
const shots = process.env.SHOTS ?? '../snapshots/miniapp-ui';
const shot = (page: Page, name: string) => page.screenshot({ path: `${shots}/en-${name}.png`, fullPage: true });

test('an English browser goes through the presentation in English and can switch to Russian', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.route('https://telegram.org/**', route => route.abort());
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/');
  await expect(page.getByText('You need an invite code to use PresentAItion.')).toBeVisible();
  await expect(page.getByText('Send your materials, outline the task')).toBeVisible();
  await expect(page).toHaveTitle('PresentAItion — PowerGuide');
  await shot(page, '1-sign-in');
  await page.getByRole('button', { name: /Open the local version/ }).click();
  await expect(page.getByRole('heading', { name: 'My presentations' })).toBeVisible();
  await page.getByRole('button', { name: '＋ New presentation', exact: true }).click();
  await page.getByLabel(/Presentation description/).fill('TEST: an English presentation');
  await shot(page, '2-materials');
  await page.getByRole('button', { name: /Continue →/ }).click();
  await expect(page.getByRole('heading', { name: 'Check the presentation brief' })).toBeVisible({ timeout: 15000 });
  await page.getByRole('button', { name: 'A talk only' }).click();
  await page.getByRole('button', { name: '3–4 slides' }).click();
  await page.getByLabel('Audience size').selectOption('not sure');
  await page.getByLabel('What needs to be done?').selectOption('Create a presentation from scratch');
  await page.getByRole('button', { name: "Don't search" }).click();
  await expect(page.getByRole('group', { name: 'Presentation language' }).getByRole('button', { name: 'English' })).toBeVisible();
  await page.getByLabel('Other language').selectOption('es');
  await expect(page.getByText('The brief stays as it is')).toBeVisible();
  await shot(page, '3-brief');
  await page.getByRole('button', { name: 'Review each step →' }).click();
  await expect(page.getByRole('heading', { name: 'First, the right story' })).toBeVisible({ timeout: 15000 });
  await expect(page.getByRole('combobox', { name: 'Type of slide 1' }).locator('option:checked')).toHaveText('text');
  await shot(page, '4-plan');
  // The account keeps the choice: Russian after a reload, English again by the switch.
  await page.getByRole('group', { name: 'Interface language' }).getByRole('button', { name: 'RU' }).click();
  await expect(page.getByRole('heading', { name: 'Сначала — правильная история' })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Мои презентации' })).toBeVisible();
  await page.getByRole('group', { name: 'Язык интерфейса' }).getByRole('button', { name: 'EN' }).click();
  await expect(page.getByRole('heading', { name: 'My presentations' })).toBeVisible();
  await page.getByRole('button', { name: /CONTINUE/ }).click();
  await page.getByRole('button', { name: /The plan is good/ }).click();
  await expect(page.getByRole('heading', { name: 'Choose the design', exact: true })).toBeVisible();
  await shot(page, '5-design');
  await page.getByRole('button', { name: /Choose the design automatically/ }).click();
  await expect(page.getByRole('heading', { name: 'The design of your slides' })).toBeVisible({ timeout: 15000 });
  await shot(page, '6-background');
  await page.getByRole('button', { name: /Accept the background/ }).click();
  await expect(page.getByRole('heading', { name: 'Your presentation is ready' })).toBeVisible({ timeout: 15000 });
  await shot(page, '7-result');
  await page.getByRole('button', { name: 'Delete the project and files' }).click();
  await page.getByRole('button', { name: 'Delete', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'My presentations' })).toBeVisible();
  await shot(page, '8-list');
  expect(errors).toEqual([]);
});
