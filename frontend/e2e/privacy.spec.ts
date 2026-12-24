import { test, expect } from '@playwright/test';

// The page about data: a plain link at the entrance and in the footer, in the interface's language.
for (const [locale, width, link, heading, other] of [
  ['ru-RU', 1440, 'Как обрабатываются данные', 'Как обрабатываются данные', 'How your data is processed'],
  ['en-US', 390, 'How your data is processed', 'How your data is processed', 'Как обрабатываются данные'],
] as const) {
  test(`data page from the entrance, ${locale}`, async ({ browser }) => {
    const context = await browser.newContext({ locale, viewport: { width, height: 900 } });
    const page = await context.newPage();
    await page.goto('/');
    await expect(page.getByRole('link', { name: link })).toHaveCount(2);
    await page.screenshot({ path: `../snapshots/miniapp-ui/entrance-${width}.png`, fullPage: true });
    const opened = context.waitForEvent('page');
    await page.getByRole('link', { name: link }).first().click();
    const data = await opened;
    await expect(data.getByRole('heading', { name: heading, level: 1 })).toBeVisible();
    await expect(data.getByRole('heading', { name: other, level: 1 })).toBeHidden();
    expect(await data.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await context.close();
  });
}
