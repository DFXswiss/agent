// The query of the header search (ADR-906 sections 6 and 10, "a search, which takes a key, a title or a query"; work
// package WM-11b) against the suite's test hub, which runs with every feature on (`scripts/hub_test_server.py`), on
// the desktop and both phones, with the data of `helpers/work.ts` (`seedWork`: the topic "Payments" with the key
// prefix PAY and the workflow "Review flow" with the statuses "Open", "Working", "In review" and "Done"):
// - a query the resolver takes is offered and leads, by keyboard, to the query field of the task overview with the text
//   in the fragment; no request of the page names the text or a name of it, and the header reads nothing in a shape the
//   query field of the overview does not read already;
// - a lower-case query without an operator or a keyword in capitals keeps the title search as its first option, the
//   query as its second, and Enter searches the titles, as before WM-11b;
// - a query the resolver refuses is said with the field it concerns, announced, the field marked invalid, nothing
//   covering it, and only the title search of the same text is offered; Escape closes the listbox only;
// - the page with the header at rest stays calm (ADR-796 C2, C3, C8).
//
// With `DESIGN_ACCEPTANCE=<dir>` the tests also take the pictures of the design acceptance (rule 8 of
// work-management-work-packages.md) in the light and the dark theme into that directory.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import type { Locator, Page, TestInfo } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations, layoutProblems } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { seedWork, type WorkSeed } from './helpers/work.ts';
import { calmCheck } from './volume/calm.ts';

// seeding through the hub's routes takes longer than a test's default time beside the other projects
test.describe.configure({ timeout: 150_000 });

const SHOTS = process.env.DESIGN_ACCEPTANCE ?? '';

/** The pictures of the design acceptance: the viewport, light and dark, named by the project's device; `shown` (the
 *  open listbox's options) must be visible in each picture, so a picture never shows a state that closed. */
async function picture(page: Page, info: TestInfo, name: string, shown: Locator): Promise<void> {
  if (SHOTS === '' || info.project.name === 'mobile-iphone') return;
  mkdirSync(SHOTS, { recursive: true });
  const device = phone(info) ? 'phone' : 'desktop';
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await expect(page.locator('html')).toHaveAttribute('data-theme', scheme);
    await expect(shown.first()).toBeVisible();
    await page.screenshot({ path: join(SHOTS, `${name}-${scheme}-${device}.png`) });
  }
  await page.emulateMedia({ colorScheme: 'light' });
}

const phone = (info: TestInfo) => info.project.name.startsWith('mobile');

/** The test ID of the element that has the focus ("body" when it fell there). */
const focused = (page: Page): Promise<string> =>
  page.evaluate(() =>
    document.activeElement === document.body ? 'body' : (document.activeElement?.getAttribute('data-testid') ?? ''),
  );

/** No axe violation in both themes, no layout problem, no sideways scroll. */
async function checks(page: Page): Promise<void> {
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    expect(await axeViolations(page)).toEqual([]);
  }
  await page.emulateMedia({ colorScheme: 'light' });
  expect(await layoutProblems(page)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    page.viewportSize()!.width,
  );
}

async function setUp(page: Page, baseURL: string): Promise<WorkSeed> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  const seed = await seedWork(user, ada.org);
  await navigateInApp(page, `/o/${seed.org}/topics`);
  return seed;
}

/** The search of the header: in the header, or below `sm` in the dialog its icon button opens (the header's own,
 *  hidden there, is not the one the person uses). */
async function openSearch(page: Page, info: TestInfo): Promise<Locator> {
  if (!phone(info)) return page.getByTestId('work.header').getByTestId('work.search');
  await page.getByTestId('work.search.open').click();
  return page.getByTestId('work.search.dialog').getByTestId('work.search');
}

/** Whether the element at the middle of `part` is `part` or inside it: nothing covers it. */
async function uncovered(page: Page, part: Locator, testId: string): Promise<boolean> {
  const box = (await part.boundingBox())!;
  return page.evaluate(
    ([x, y, id]) => document.elementFromPoint(x as number, y as number)?.closest(`[data-testid="${id}"]`) != null,
    [box.x + box.width / 2, box.y + box.height / 2, testId] as const,
  );
}

test('the page with the header search at rest stays calm (ADR-796 C2, C3, C8)', async ({ page, baseURL }, info) => {
  await setUp(page, baseURL!);
  await expect(
    phone(info) ? page.getByTestId('work.search.open') : page.getByTestId('work.search.field'),
  ).toBeVisible();
  // at rest the header search shows no list
  await expect(page.getByTestId('work.search.option')).toHaveCount(0);
  expect(await calmCheck(page, info, 'route:/o/:org/topics')).toEqual([]);
});

test('a query is led to the query field of the task overview, by keyboard, its text only in the fragment', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  // every address the page asks for from here on
  const sent: string[] = [];
  page.on('request', (request) => sent.push(decodeURIComponent(request.url())));
  const box = await openSearch(page, info);
  const search = box.getByTestId('work.search.field');
  await search.focus();
  await page.keyboard.type('topic = Payments');
  const option = box.getByTestId('work.search.option');
  await expect(option).toHaveText(['Find the tasks of this query on the task overview']);
  await expect(search).toHaveAttribute('aria-expanded', 'true');
  await expect(search).toHaveAttribute('aria-invalid', 'false');
  await expect(box.getByTestId('work.search.status')).toHaveText('1 result. Press Enter to open it.');
  await checks(page);
  // the checks above move the focus: back to the field, whose listbox opens again with the same option
  await search.focus();
  await expect(option).toBeVisible();
  await picture(page, info, '01-query', option);
  // the header evaluates no query: no task list or count was asked for it (ADR-1191: no hub call in a new shape; the
  // names it reads are the sealed events of the organization the query field of the overview reads as well); the
  // counters of the page itself ("waiting", the person's open tasks) may be read meanwhile and name no topic
  expect(sent.filter((url) => /\/v1\/.*\/tasks(\/counts)?\?/.test(url) && /"field":"topic"/.test(url))).toEqual([]);
  await expect(option).toBeVisible();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(new RegExp(`/o/${seed.org}/tasks#query=topic`));
  expect(new URL(page.url()).search).toBe('');
  // the overview's query field holds the query and applies it: its hub part goes to the hub as a tree of IDs
  await expect(page.getByTestId('query.input')).toHaveValue('topic = Payments');
  await expect(page.getByTestId('query.problem')).toHaveCount(0);
  await expect.poll(() => sent.some((url) => /\/tasks\?.*query=/.test(url))).toBe(true);
  // no request of the page names the text or a name of it
  expect(sent.filter((url) => /Payments|topic(\+| )=/.test(url))).toEqual([]);
  expect(await focused(page)).not.toBe('body');
});

test('a lower-case query without a mark keeps the title search first, the query second, and Enter searches titles', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  const box = await openSearch(page, info);
  const search = box.getByTestId('work.search.field');
  await search.focus();
  await page.keyboard.type('topic in (Payments)');
  const option = box.getByTestId('work.search.option');
  await expect(option).toHaveText([
    'Search the titles of all tasks for "topic in (Payments)"',
    'Find the tasks of this query on the task overview',
  ]);
  await expect(box.getByTestId('work.search.status')).toHaveText(
    '2 results. Use the arrow keys to choose one and Enter to open it.',
  );
  await expect(box.getByTestId('work.search.live')).toContainText('2 results');
  await expect(search).toHaveAttribute('aria-invalid', 'false');
  await expect(option.first()).toHaveAttribute('aria-selected', 'true');
  await checks(page);
  await search.focus();
  await expect(option).toHaveCount(2);
  await picture(page, info, '03-unmarked', option);
  // Enter takes the first option: the title search, as before the query language came to the header
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(new RegExp(`/o/${seed.org}/tasks#q=topic`));
  expect(page.url()).not.toContain('query=');
  expect(await focused(page)).not.toBe('body');
});

test('a refused query is said, announced and marked, nothing covers it, and it is never led on', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  const box = await openSearch(page, info);
  const search = box.getByTestId('work.search.field');
  await search.focus();
  await page.keyboard.type('status = Doen');
  const status = box.getByTestId('work.search.status');
  await expect(status).toHaveText('This is no query: No such name (status). 1 result. Press Enter to open it.');
  await expect(search).toHaveAttribute('aria-invalid', 'true');
  await expect(box.getByTestId('work.search.option')).toHaveText([
    'Search the titles of all tasks for "status = Doen"',
  ]);
  // announced once the typing rests
  await expect(box.getByTestId('work.search.live')).toContainText('This is no query: No such name (status).');
  await status.scrollIntoViewIfNeeded();
  expect(await uncovered(page, status, 'work.search.status')).toBe(true);
  await checks(page);
  await search.focus();
  await picture(page, info, '02-refused', box.getByTestId('work.search.option'));
  // a text the parser refuses is said with the character it concerns
  await search.fill('status =');
  await expect(status).toContainText('This is no query: The query ends where more must follow (at character');
  // Escape closes the listbox only: the field keeps the text and its mark, a phone's dialog stays open
  await search.press('Escape');
  await expect(search).toHaveAttribute('aria-expanded', 'false');
  await expect(search).toHaveValue('status =');
  await expect(search).toHaveAttribute('aria-invalid', 'true');
  if (phone(info)) await expect(page.getByTestId('work.search.dialog')).toBeVisible();
  // Enter takes the title search of the same text, never the query field
  await search.press('Enter');
  await expect(page).toHaveURL(new RegExp(`/o/${seed.org}/tasks#q=status`));
  expect(page.url()).not.toContain('query=');
  expect(await focused(page)).not.toBe('body');
});
