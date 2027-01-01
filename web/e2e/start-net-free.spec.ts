// The start page of net free (06-web.md section 4.0, ADR-1189) against the real hub, on the desktop and both phones:
// with the switch `start_net_free` on (set by the spec, `startNetFree` of the fixtures), a new user finds Home in the
// form of the DFX Work prototype without the composer - the organization card with its five task states (the page's
// one summary), the numbers "Waiting for you" and "My open tasks", "Model availability" with the empty text of "My
// subscriptions" and the token use per hour alone, and the quiet link "Situations" to the sub-page of the situations -
// and nothing of the situation view and no single task, without an accessibility finding. With the switch off the start page is Home with its composer. The figure and the charts of a
// measured subscription are in `e2e/devices/start-net-free.spec.ts` (the device double logs it in and measures it).
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import type { Page } from '@playwright/test';
import { choosePeriod } from './helpers/home.ts';
import { axeViolations, horizontalOverflow, settled } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';

test.describe('with the switch on', () => {
  test.use({ startNetFree: true });

  test('a new user sees the five task states, the empty model availability and the link to the situations', async ({
    page,
    baseURL,
  }) => {
    await addAuthenticator(page);
    const user = await onboard(page, { origin: baseURL! });
    await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
    const start = page.getByTestId('home.netfree');
    await expect(start).toBeVisible();
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Home');
    // the page's one summary: the five task states of the organization card
    await expect(page.getByTestId('home.org-card.tiles').getByRole('link')).toHaveCount(5);
    // before them the first tile, the deploy requests that wait for the user, also while none does (ADR-3861)
    await expect(page.getByTestId('home.deploys')).toHaveAttribute('data-count', '0');
    await expect(page.getByTestId('home.availability.empty')).toContainText('No subscription yet.');
    // no course of net free without a subscription; the token use per hour in the one period of the page
    await expect(page.getByTestId('subscriptions.history')).toHaveCount(0);
    await expect(page.getByTestId('home.availability.charts').getByTestId('subscriptions.hours')).toBeVisible();
    await expect(page.getByTestId('subscriptions.hours.range')).toHaveCount(0);
    await expect(page.getByTestId('home.period.24h')).toHaveAttribute('aria-checked', 'true');
    await expect(page.getByTestId('home.steps')).toHaveAttribute('data-count', '0');
    await expect(page.getByTestId('home.card.waiting')).toBeVisible();
    await expect(page.getByTestId('home.card.mine')).toBeVisible();
    // nothing of the situation view: no situation tiles, no composer, no list of a situation
    for (const gone of ['overview', 'composer.prompt', 'attention.list', 'agents.switch'])
      await expect(page.getByTestId(gone)).toHaveCount(0);
    expect(await axeViolations(page)).toEqual([]);
    await page.getByTestId('home.situations').click();
    await expect(page).toHaveURL(new RegExp(`/o/${user.org}/situation$`));
    await expect(page.getByTestId('overview')).toBeVisible();
    // the period belongs to the start page and went with it (ADR-4707)
    await expect(page.getByTestId('home.filters')).toHaveCount(0);
  });

  test('the period stands in the header beside a long organization name at every width', async ({ page, baseURL }) => {
    await addAuthenticator(page);
    await onboard(page, { origin: baseURL!, name: 'Maximiliana Alexandra von Hohenzollern', code: false });
    await expect(page.getByTestId('home.netfree')).toBeVisible();
    for (const width of [1600, 1440, 1280, 1000, 820, 640, 390, 360]) {
      await page.setViewportSize({ width, height: 800 });
      await settled(page);
      expect(await headerProblems(page), `${width} px`).toEqual([]);
      expect(await horizontalOverflow(page), `${width} px`).toBeNull();
      // all ranges side by side where the header has the room beside the name, else the button with the chosen one
      await expect(page.getByTestId('home.period.open')).toBeVisible({ visible: width < 1440 });
      await expect(page.getByTestId('home.period.wide')).toBeVisible({ visible: width >= 1440 });
      if (width >= 1440) continue;
      // a touch target below `md` (861 px), from there the design's height, as the switcher
      const box = (await page.getByTestId('home.period.open').boundingBox())!;
      expect(box.height, `${width} px`).toBe(width < 861 ? 44 : 36);
      expect(box.width, `${width} px`).toBeGreaterThanOrEqual(44);
      // at every width, a touch tablet included, its hit area is at least 44 px high and no wider than the button
      expect(await periodHits(page), `${width} px`).toEqual({ button: true, beside: false });
    }
    // with the keyboard: directly after the switcher, the arrow keys choose, Escape closes with the focus back
    const button = page.getByTestId('home.period.open');
    await page.getByTestId('org-switcher.current').focus();
    await page.keyboard.press('Tab');
    await expect(button).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(page.getByTestId('home.period.menu.24h')).toBeFocused();
    await page.keyboard.press('ArrowDown');
    await expect(page).toHaveURL(/[?&]range=7d(&|$)/);
    await page.keyboard.press('Escape');
    await expect(button).toBeFocused();
    await expect(button).toHaveText('7 days');
    await choosePeriod(page, '90d');
    await expect(page).toHaveURL(/[?&]range=90d(&|$)/);
    await expect(page.getByTestId('subscriptions.hours')).toHaveAttribute('data-range', '90d');
    // a width that changes the form closes the open ranges, and the focus stays in the control, there and back
    await button.click();
    await expect(page.getByTestId('home.period.menu.90d')).toBeFocused();
    await page.setViewportSize({ width: 1440, height: 800 });
    await expect(page.getByTestId('home.period.90d')).toBeFocused();
    await page.setViewportSize({ width: 820, height: 800 });
    await expect(button).toBeFocused();
    await expect(page.getByTestId('home.period.menu')).toHaveCount(0);
    // on a tablet a press above the visible button opens the ranges, and one below it closes them: both are the button's
    await page.setViewportSize({ width: 1000, height: 800 });
    await settled(page);
    const box = (await button.boundingBox())!;
    const middle = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    await page.mouse.click(middle.x, middle.y - 21);
    await expect(page.getByTestId('home.period.menu')).toBeVisible();
    await page.mouse.click(middle.x, middle.y + 21);
    await expect(page.getByTestId('home.period.menu')).toHaveCount(0);
  });

  test('a desktop of 1280 px without a credit shows every range beside a short name in each language', async ({
    page,
    baseURL,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await addAuthenticator(page);
    const user = await onboard(page, { origin: baseURL!, name: 'DFX', code: false });
    for (const [language, day] of [
      ['de', '24 Std.'],
      ['en', '24 h'],
    ] as const) {
      await navigateInApp(page, '/settings/preferences');
      await page.getByTestId('settings.language.select').selectOption(language);
      await expect(page.locator('html')).toHaveAttribute('lang', language);
      await navigateInApp(page, `/o/${user.org}`);
      await expect(page.getByTestId('home.period.24h')).toHaveText(day);
      await expect(page.getByTestId('home.period.24h')).toBeVisible();
      await expect(page.getByTestId('home.period.open')).toBeHidden();
      // the ranges stand in one line, each at least 44 px wide
      const boxes = await Promise.all(
        (await page.getByTestId('home.period.wide').getByRole('radio').all()).map((range) => range.boundingBox()),
      );
      expect(new Set(boxes.map((box) => box!.y)).size).toBe(1);
      expect(Math.min(...boxes.map((box) => box!.width))).toBeGreaterThanOrEqual(44);
      expect(await headerProblems(page), language).toEqual([]);
      expect(await horizontalOverflow(page), language).toBeNull();
    }
    // the backdrop of a dialog opened from the switcher covers the period too: a click there does not reach it
    await page.getByTestId('org-switcher.current').click();
    await page.getByTestId('org-switcher.create.open').click();
    await expect(page.getByTestId('org-switcher.create')).toBeVisible();
    const reached = await page.getByTestId('home.period.24h').evaluate((range) => {
      const box = range.getBoundingClientRect();
      return range.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
    });
    expect(reached).toBe(false);
  });

  test('beside the credit the period has the form its balance leaves room for, and the bar one line', async ({
    page,
    baseURL,
  }) => {
    await addAuthenticator(page);
    // The test hub has no billing, and the page takes only an answer the hub signed: so the hub's own answer passes the
    // check of its signature, and the balance of the case goes into it as the page reads it.
    await page.addInitScript(() => {
      const parse = JSON.parse;
      JSON.parse = (...args: Parameters<typeof parse>) => {
        const body = parse(...args) as { billing_active?: unknown } | null;
        const balance = sessionStorage.getItem('e2e.balance');
        if (balance === null || typeof body?.billing_active !== 'boolean') return body;
        return { ...body, balance_micro_usd: Number(balance) * 1e6, exhausted: false, billing_active: true };
      };
    });
    const user = await onboard(page, { origin: baseURL!, name: 'DFX', code: false });
    for (const { language, usd, words, wideAt1280 } of [
      { language: 'de', usd: 12.34, words: /^Guthaben 12,34\s\$$/, wideAt1280: false },
      { language: 'de', usd: 123456.78, words: /^Guthaben 123\.456,78\s\$$/, wideAt1280: false },
      { language: 'en', usd: 12.34, words: /^Credit \$12\.34$/, wideAt1280: true },
      { language: 'en', usd: 123456.78, words: /^Credit \$123,456\.78$/, wideAt1280: false },
    ]) {
      await page.evaluate((balance) => sessionStorage.setItem('e2e.balance', balance), String(usd));
      await navigateInApp(page, '/settings/preferences');
      await page.getByTestId('settings.language.select').selectOption(language);
      await expect(page.locator('html')).toHaveAttribute('lang', language);
      // the hub has the language before the page is left: the load below reads it from there
      await expect(page.getByTestId('settings.language.saved')).toBeVisible();
      // loaded anew, so the header reads this balance; the load locks the identity, so the user signs in again
      await page.goto(`/o/${user.org}`);
      await page.getByTestId('login.submit').click();
      await expect(page.getByTestId('credit.badge')).toHaveText(words);
      for (const width of [1440, 1280, 1101, 820, 390, 360]) {
        await page.setViewportSize({ width, height: 800 });
        await settled(page);
        const place = `${language} ${usd} at ${width} px`;
        expect(await headerProblems(page), place).toEqual([]);
        expect(await horizontalOverflow(page), place).toBeNull();
        const wide = width === 1440 || (width === 1280 && wideAt1280);
        await expect(page.getByTestId('home.period.wide'), place).toBeVisible({ visible: wide });
        await expect(page.getByTestId('home.period.open'), place).toBeVisible({ visible: !wide });
      }
    }
  });
});

/** Whether the period's button takes a press at every point 21 px above and below its centre line, at its middle and 9 px
 *  inside its sides (past its rounded corners of 8 px, outside of whose curve a press goes to what lies below), and
 *  whether it takes one 2 px beside it, on those lines or on the centre line. */
function periodHits(page: Page): Promise<{ button: boolean; beside: boolean }> {
  return page.getByTestId('home.period.open').evaluate((button) => {
    const box = button.getBoundingClientRect();
    const middle = box.top + box.height / 2;
    const hit = (x: number, y: number) => button.contains(document.elementFromPoint(x, y));
    return {
      button: [box.left + 9, box.left + box.width / 2, box.right - 9].every((x) =>
        [middle - 21, middle + 21].every((y) => hit(x, y)),
      ),
      beside: [box.left - 2, box.right + 2].some((x) => [middle - 21, middle, middle + 21].some((y) => hit(x, y))),
    };
  });
}

/** What is wrong with the header: its height, a control outside of it, or one that starts before the last one ends. */
function headerProblems(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const header = document.querySelector<HTMLElement>('[data-testid="shell.header"]')!;
    const bar = header.getBoundingClientRect();
    const problems = bar.height === 64 ? [] : [`the bar is ${bar.height} px high`];
    let end = bar.left;
    for (const control of header.querySelectorAll<HTMLElement>('button, a[href], input')) {
      const box = control.getBoundingClientRect();
      if (box.width <= 1 || !control.checkVisibility()) continue;
      const name = control.dataset.testid ?? control.textContent;
      if (box.left < end - 0.5) problems.push(`${name} starts at ${box.left}, before ${end}`);
      const inside = box.right <= bar.right + 0.5 && box.top >= bar.top && box.bottom <= bar.bottom;
      if (!inside) problems.push(`${name} is outside`);
      end = box.right;
    }
    return problems;
  });
}

test.describe('with the switch off', () => {
  test.use({ startNetFree: false });

  test('the start page is Home with its composer and the link to the situations', async ({ page, baseURL }) => {
    await addAuthenticator(page);
    await onboard(page, { origin: baseURL! });
    await expect(page.getByTestId('home.screen')).toBeVisible();
    await expect(page.getByTestId('home.new.toggle')).toBeVisible();
    await expect(page.getByTestId('home.situations')).toBeVisible();
    await expect(page.getByTestId('overview')).toHaveCount(0);
    await expect(page.getByTestId('home.netfree')).toHaveCount(0);
  });
});
