import { test, expect } from '@playwright/test';

// The data page leads to the form; both follow the language switch. Nothing is sent to Telegram here.
test('contact form from the data page, in the chosen language', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let sent: Record<string, string> | null = null;
  let status = 503;
  await page.route('**/api/v1/feedback', route => { sent = route.request().postDataJSON(); return route.fulfill({ status, json: {} }); });
  await page.goto('/privacy.html#ru');
  await expect(page.getByRole('link', { name: 'Связаться с нами' })).toBeVisible();
  await page.getByRole('link', { name: 'English' }).click();
  await page.getByRole('link', { name: 'Contact us' }).click();
  await expect(page.getByRole('heading', { name: 'Contact us', level: 1 })).toBeVisible();
  await page.screenshot({ path: '../snapshots/miniapp-ui/contact-en.png', fullPage: true });
  await page.getByRole('button', { name: 'Send' }).click();
  await expect(page.getByRole('status')).toHaveText('Please enter your question.');
  await page.getByLabel('If you like, leave your contact details').fill('anna@example.com');
  await page.getByLabel('Your question').fill('Hello');
  await page.getByRole('button', { name: 'Send' }).click();
  await expect(page.getByRole('status')).toHaveText('Could not send the message. Please try again.');
  await page.getByRole('link', { name: 'Русский' }).click();
  await expect(page.getByRole('status')).toHaveText('Не удалось отправить сообщение. Попробуйте ещё раз.');
  await expect(page.getByLabel('Изложите ваш вопрос')).toHaveValue('Hello');
  await page.screenshot({ path: '../snapshots/miniapp-ui/contact-ru.png', fullPage: true });
  status = 200;
  await page.getByRole('button', { name: 'Отправить' }).click();
  await expect(page.getByRole('status')).toHaveText('Сообщение отправлено. Спасибо!');
  expect(sent).toEqual({ contact: 'anna@example.com', text: 'Hello', lang: 'ru', website: '' });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.getByRole('link', { name: '← ПрезентацИИя' }).click();
  await expect(page.getByRole('heading', { name: 'Начните с идеи.' })).toBeVisible();
});
