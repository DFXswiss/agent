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

test('the completion offers the names of the organization, and an option replaces the word at the caret', async ({
  page,
  baseURL,
}, info) => {
  await setUp(page, baseURL!);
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
  await page.getByTestId('query.apply').click();
  await expect(page).toHaveURL(/[?&]query=topic/);
  await expect(page.getByTestId('query.problem')).toHaveCount(0);
});

test('a text that is no query is refused in words, announced, and cannot be saved', async ({ page, baseURL }, info) => {
  await setUp(page, baseURL!);
  await apply(page, 'assignee = Nobody');
  const problem = page.getByTestId('query.problem');
  await expect(problem).toHaveText('No such name (assignee)');
  await expect(problem).toHaveAttribute('role', 'alert');
  await expect(page.getByTestId('query.input')).toHaveAttribute('aria-invalid', 'true');
  await expect(page.getByTestId('query.filters.save-as')).toHaveCount(0);
  await checks(page);
  await picture(page, info, '02-refusal', page.getByTestId('query'));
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
