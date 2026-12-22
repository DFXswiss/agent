// The query field of the task overview and its saved filters (ADR-906 sections 6 and 10; work package WM-11) against
// the suite's test hub, which runs with every feature on (`scripts/hub_test_server.py`), on the desktop and both
// phones, with the data of the hub's own routes (`helpers/work.ts`, `seedWork`).
// - The completion offers the names of the organization the browser opened, and an option replaces the word at the
//   caret.
// - A text that is no query is refused in words, announced, with the field marked invalid; such a text cannot be saved.
// - A query the hub ran is saved as a filter of the person, applied by its name, and deleted after a confirmation.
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
import { WEB_DIR } from './fixtures/env.ts';
import { readCalm } from './volume/calm-allow.ts';
import { CALM, calmCheck, MAX_ROWS } from './volume/calm.ts';

// seeding through the hub's routes takes longer than a test's default time beside the other projects
test.describe.configure({ timeout: 150_000 });

const SHOTS = process.env.DESIGN_ACCEPTANCE ?? '';

/** The pictures of the design acceptance: the viewport, light and dark, named by the project's device. */
async function picture(page: Page, info: TestInfo, name: string, part?: Locator): Promise<void> {
  if (SHOTS === '' || info.project.name === 'mobile-iphone') return;
  mkdirSync(SHOTS, { recursive: true });
  const device = info.project.name.startsWith('mobile') ? 'phone' : 'desktop';
  // the part in the middle of the viewport, clear of the phone's page bar at the bottom
  if (part !== undefined) await part.evaluate((node) => node.scrollIntoView({ block: 'center' }));
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await expect(page.locator('html')).toHaveAttribute('data-theme', scheme);
    await page.screenshot({ path: join(SHOTS, `${name}-${scheme}-${device}.png`) });
  }
  await page.emulateMedia({ colorScheme: 'light' });
}

/** The page passes the checks of the app: no axe violation in both themes, no layout problem, no sideways scroll. */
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
  await navigateInApp(page, `/o/${seed.org}/tasks`);
  await expect(page.getByTestId('query.input')).toBeVisible();
  return seed;
}

/** Writes `text` into the query field and applies it. */
async function apply(page: Page, text: string): Promise<void> {
  await page.getByTestId('query.input').fill(text);
  await page.getByTestId('query.apply').click();
}

test('the task overview with the empty query field stays a calm landing page (ADR-796 C2, C3)', async ({
  page,
  baseURL,
}, info) => {
  await setUp(page, baseURL!);
  expect(await calmCheck(page, info, 'route:/o/:org/tasks')).toEqual([]);
  // the guard reads the overview as a full list (its `Page` marks it so), which C2 and C3 do not judge: the figures of
  // the field at rest are held to the bounds of a landing page here
  const record = readCalm(WEB_DIR)
    .filter((item) => item.project === info.project.name)
    .at(-1)!;
  for (const size of ['desktop', 'phone'] as const) {
    expect(record[size].height).toBeLessThanOrEqual(CALM[size].max);
    expect(record[size].rows).toBeLessThanOrEqual(MAX_ROWS);
    expect(record[size].list ?? '').not.toMatch(/query/);
  }
});

test('the completion offers the names of the organization, and an option replaces the word at the caret', async ({
  page,
  baseURL,
}, info) => {
  await setUp(page, baseURL!);
  // every address the page asks for, the page itself on a reload included
  const sent: string[] = [];
  page.on('request', (request) => sent.push(decodeURIComponent(request.url())));
  const input = page.getByTestId('query.input');
  await input.fill('topic = Pay');
  const suggestions = page.getByTestId('query.suggestions');
  await expect(suggestions.getByTestId('query.suggestion')).toHaveText(['Payments']);
  // on a phone the field has a row of its own, its buttons below it
  const field = (await input.boundingBox())!;
  const applyBox = (await page.getByTestId('query.apply').boundingBox())!;
  if (info.project.name.startsWith('mobile')) expect(applyBox.y).toBeGreaterThanOrEqual(field.y + field.height);
  else expect(applyBox.x).toBeGreaterThanOrEqual(field.x + field.width);
  await checks(page);
  await picture(page, info, '01-completion', page.getByTestId('query'));
  await suggestions.getByTestId('query.suggestion').click();
  await expect(input).toHaveValue('topic = Payments');
  await expect(input).toBeFocused();
  // the hub part goes to the hub as the list's tree of IDs
  const listed = page.waitForRequest((request) => /\/tasks\?.*query=/.test(request.url()));
  await page.getByTestId('query.apply').click();
  await listed;
  // the text stands in the fragment, which the browser never sends: no request of the page names it
  await expect(page).toHaveURL(/#(.*&)?query=topic/);
  expect(new URL(page.url()).search).not.toContain('query');
  expect(sent.filter((url) => /Payments|topic(\+| )=/.test(url))).toEqual([]);
  await expect(page.getByTestId('query.problem')).toHaveCount(0);
});

test('a text that is no query is refused in words, announced, and cannot be saved', async ({ page, baseURL }, info) => {
  await setUp(page, baseURL!);
  // a mistyped query applied by Enter, the focus staying in the field: its options close, so nothing covers the refusal
  const input = page.getByTestId('query.input');
  await input.fill('status = tod');
  await expect(page.getByTestId('query.suggestion')).toHaveText(['todo']);
  await input.press('Enter');
  const problem = page.getByTestId('query.problem');
  await expect(problem).toHaveText('No such name (status)');
  await expect(problem).toHaveAttribute('role', 'alert');
  await expect(input).toBeFocused();
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  await expect(page.getByTestId('query.suggestions')).toHaveCount(0);
  await problem.scrollIntoViewIfNeeded();
  const box = (await problem.boundingBox())!;
  const seen = await page.evaluate(
    ([x, y]) => document.elementFromPoint(x!, y!)?.closest('[data-testid="query.problem"]') != null,
    [box.x + box.width / 2, box.y + box.height / 2],
  );
  expect(seen).toBe(true);
  await expect(page.getByTestId('query.filters.save-as')).toHaveCount(0);
  await checks(page);
  await picture(page, info, '02-refusal', page.getByTestId('query'));
  // the next input opens the options again, and Escape closes them without touching the text
  await input.press('End');
  await input.press('o');
  await expect(page.getByTestId('query.suggestion')).toHaveText(['todo']);
  await input.press('Escape');
  await expect(page.getByTestId('query.suggestions')).toHaveCount(0);
  await expect(input).toHaveValue('status = todo');
  await expect(input).toBeFocused();
  await apply(page, 'title ~');
  await expect(problem).toContainText('character');
  await expect(page.getByTestId('query.filters.save-as')).toHaveCount(0);
});

test('a query is saved as a filter, applied by its name, and deleted after a confirmation', async ({
  page,
  baseURL,
}, info) => {
  await setUp(page, baseURL!);
  await apply(page, 'topic = Payments AND urgency = high');
  await expect(page.getByTestId('query.filters.save-as')).toBeVisible();
  await page.getByTestId('query.filters.save-as').click();
  const form = page.getByTestId('query.filters.form');
  await page.getByTestId('query.filters.name').fill('Urgent payments');
  await page.getByTestId('query.filters.shared').check();
  await checks(page);
  await picture(page, info, '03-save-form', form);
  await page.getByTestId('query.filters.submit').click();
  await expect(page.getByTestId('query.filters.applied')).toHaveText('Applied: Urgent payments (shared)');
  await expect(form).toHaveCount(0);
  await picture(page, info, '04-applied', page.getByTestId('query.filters'));
  await page.getByTestId('query.filters.delete').click();
  const confirm = page.getByTestId('query.filters.confirm');
  await expect(confirm).toContainText('Delete the filter Urgent payments?');
  await checks(page);
  await picture(page, info, '05-delete-confirm', confirm);
  await page.getByTestId('query.filters.confirm-delete').click();
  await expect(confirm).toHaveCount(0);
  await expect(page.getByTestId('query.filters.applied')).toHaveCount(0);
  await expect(page.getByTestId('query.filters.none')).toBeVisible();
});
