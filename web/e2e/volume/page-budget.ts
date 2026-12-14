// The page budget of 06-web.md section 12.2a in the volume gate: after a page was measured by its route, it is opened a
// second time inside the app – the home page first, then the page through the app's router, as a link or back and
// forward do – and timed until its content is shown. Every page is measured and printed; the pages in `HELD` must keep
// the bound (100 ms on the desktop, 400 ms on the phone with its CPU ×4), scaled by the slowdown of the test device
// calibrated in the tab (`speed.ts`), like every time bound of the gate.
import { expect, type Locator, type Page, type TestInfo } from '@playwright/test';
import { slowdown } from './speed.ts';

/** The bound of an in-app visit on the desktop profile (06-web.md section 12.2a). */
export const PAGE_BUDGET_MS = 100;
/** The CPU throttling of the phone profile (`budget.ts`): its bound is the desktop's times this. */
export const PHONE_FACTOR = 4;

/** The pages held to the bound, by their measured id: a page enters with the pull request that brings it under the
 *  bound (CONTRIBUTING.md, "Every page within 100 ms"), with its numbers before and after; none ever leaves. */
export const HELD: ReadonlySet<string> = new Set(['route:/community']);

/** Where an in-app visit starts: the app's home page. */
export const AWAY = '/';

const phone = (info: { readonly project: { readonly name: string } }): boolean => info.project.name.endsWith('-mobile');

/** The bound of a project in ms, before the slowdown. */
export const boundOf = (info: { readonly project: { readonly name: string } }): number =>
  phone(info) ? PAGE_BUDGET_MS * PHONE_FACTOR : PAGE_BUDGET_MS;

/** Opens `to` through the app's router (the history and its `popstate`, as back and forward do). */
async function route(page: Page, to: string): Promise<void> {
  await page.evaluate((target) => {
    history.pushState({}, '', target);
    dispatchEvent(new PopStateEvent('popstate', { state: {} }));
  }, to);
}

/** Milliseconds from the navigation to `path` inside the app until `shown` is visible (null: not within `waitMs`). */
export async function inAppVisit(page: Page, path: string, shown: Locator, waitMs: number): Promise<number | null> {
  await route(page, AWAY);
  // the home page settles first: its own reads are not the measured page's
  await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => undefined);
  await page.waitForTimeout(500);
  const since = Date.now();
  await route(page, path);
  try {
    await shown.waitFor({ state: 'visible', timeout: waitMs });
    return Date.now() - since;
  } catch {
    return null;
  }
}

/** Measures the in-app visit of the page `id` at `path`, prints it and, for a page in `HELD`, fails when it is slower
 *  than its bound times the calibrated slowdown. Returns the time (null: the content did not show). */
export async function checkPageBudget(
  page: Page,
  info: TestInfo,
  id: string,
  path: string,
  shown: Locator,
): Promise<number | null> {
  const factor = await slowdown(page, phone(info) ? PHONE_FACTOR : 1);
  const bound = Math.round(boundOf(info) * factor);
  const ms = await inAppVisit(page, path, shown, Math.max(10_000, bound * 20));
  const held = HELD.has(id);
  console.log(
    `PAGE-BUDGET ${info.project.name} ${id}: in-app ${ms === null ? 'not shown' : `${ms} ms`}, bound ${bound} ms` +
      `${held ? '' : ' (not held yet)'}`,
  );
  if (held) {
    expect.soft(ms, `06-web.md section 12.2a: in-app visit of ${id}`).not.toBeNull();
    expect.soft(ms ?? Infinity, `06-web.md section 12.2a: in-app visit of ${id}`).toBeLessThanOrEqual(bound);
  }
  return ms;
}
