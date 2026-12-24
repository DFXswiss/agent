// The timeline of a topic and the dates of a task (ADR-906 sections 5 and 10; work package WM-22) against the suite's
// test hub, which runs with every feature on (`scripts/hub_test_server.py`), on the desktop and both phones, with the
// data of `helpers/work.ts` (`seedTimeline`: five epics of the topic "Payments" with their dates from today, a late
// `blocks` link, a span from the children, an overdue epic and one without dates):
// - the timeline as a calm page: the hub's figures, the period by zoom with "Earlier", "Today" and "Later", the first
//   epics with their bars and the arrow of the late link, an epic's children on request, the full list below it;
// - a bar moved by keyboard: the pending mark until the hub answers, then the hub's dates; a move the hub refuses at its
//   old place with the refusal in words; the focus stays on the handle, never on the body;
// - the dates on the task page (the form says an order the hub would refuse) and in "Create";
// - with the switch off none of it is a page, a field or a read.
//
// With `DESIGN_ACCEPTANCE=<dir>` the tests also take the pictures of the design acceptance (rule 8 of
// work-management-work-packages.md) in the light and the dark theme into that directory.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import type { Locator, Page, Route, TestInfo } from '@playwright/test';
import { addDays, formatDay } from '../src/core/work/days';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations, layoutProblems } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { seedTimeline, type TimelineSeed } from './helpers/work.ts';
import { calmCheck } from './volume/calm.ts';

test.describe.configure({ timeout: 150_000 });

const SHOTS = process.env.DESIGN_ACCEPTANCE ?? '';

/** The pictures of the design acceptance: the viewport, light and dark, named by the project's device. */
async function picture(page: Page, info: TestInfo, name: string, part?: Locator): Promise<void> {
  if (SHOTS === '' || info.project.name === 'mobile-iphone') return;
  mkdirSync(SHOTS, { recursive: true });
  const device = info.project.name.startsWith('mobile') ? 'phone' : 'desktop';
  if (part !== undefined) await part.scrollIntoViewIfNeeded();
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await expect(page.locator('html')).toHaveAttribute('data-theme', scheme);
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

async function setUp(page: Page, baseURL: string): Promise<TimelineSeed> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  return seedTimeline(user, ada.org);
}

/** The row of a task on the timeline. */
const row = (page: Page, task: string): Locator => page.locator(`[data-testid="timeline.row"][data-task="${task}"]`);

/** The timeline of the seed's topic, read. */
async function openTimeline(page: Page, seed: TimelineSeed, search = ''): Promise<void> {
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/timeline${search}`);
  await expect(page.getByTestId('timeline')).toHaveAttribute('data-read', 'true');
}

test('with the switch off there is no timeline, no dates field and nothing of it is read', async ({
  page,
  baseURL,
}) => {
  await page.route('**/v1/config', async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as { features?: Record<string, boolean> };
    await route.fulfill({ response, json: { ...body, features: { ...body.features, work_management: false } } });
  });
  const reads: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'GET' && new URL(request.url()).pathname.endsWith('/timeline')) reads.push(request.url());
  });
  const seed = await setUp(page, baseURL!);
  for (const path of [`topics/${seed.topic}/timeline`, `topics/${seed.topic}/timeline/all`]) {
    await navigateInApp(page, `/o/${seed.org}/${path}`);
    await expect(page.getByTestId('notfound.page')).toBeVisible();
    await expect(page.getByTestId('timeline')).toHaveCount(0);
  }
  await navigateInApp(page, `/o/${seed.org}/t/${seed.epic}?tab=details`);
  await expect(page.getByTestId('task.title')).toBeVisible();
  await expect(page.getByTestId('task.dates')).toHaveCount(0);
  await navigateInApp(page, `/o/${seed.org}/tasks`);
  await page.getByTestId('tickets.capture.open').click();
  await expect(page.getByTestId('tickets.capture')).toBeVisible();
  await expect(page.getByTestId('tickets.capture.start')).toHaveCount(0);
  await expect(page.getByTestId('tickets.capture.due')).toHaveCount(0);
  expect(reads).toEqual([]);
});

test('the timeline: figures, period, bars, arrows, children and its full list, calm on every device', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}`);
  // the view in the topic's navigation: the sidebar on the desktop, the page bar of the topic on a phone
  const entry = phone(info)
    ? page.getByTestId('topic.views.timeline')
    : page.getByTestId('shell.sidebar.view.timeline');
  await entry.click();
  await expect(page).toHaveURL(new RegExp(`/topics/${seed.topic}/timeline$`));
  await expect(page.getByTestId('timeline')).toHaveAttribute('data-read', 'true');
  await expect(page.getByTestId('timeline.head')).toContainText('Timeline of Payments');
  await expect(page.getByTestId('timeline.summary.epics')).toContainText('5');
  await expect(page.getByTestId('timeline.summary.late')).toContainText('1');
  await expect(page.getByTestId('timeline.row')).toHaveCount(5);
  await expect(row(page, seed.epic).getByTestId('timeline.row.link')).toHaveText('PAY-1 Payments revamp');
  await expect(row(page, seed.derived).getByTestId('timeline.row.dates')).toContainText('from its children');
  await expect(row(page, seed.derived).getByTestId('timeline.bar')).toHaveAttribute('data-from-children', 'true');
  await expect(row(page, seed.undated).getByTestId('timeline.row.dates')).toHaveText('No dates yet');
  await expect(row(page, seed.overdue).getByTestId('timeline.row.overdue')).toHaveText('Overdue');
  await expect(row(page, seed.overdue).getByTestId('timeline.row.before')).toBeVisible();
  await expect(row(page, seed.epic).getByTestId('timeline.row.late')).toBeVisible();
  await expect(row(page, seed.epic).getByTestId('timeline.row.links')).toHaveText(
    /^Blocks PAY-\d+ Checkout redesign, and ends after it starts\.$/,
  );
  await expect(page.getByTestId('timeline.arrow')).toHaveCount(1);
  await expect(page.getByTestId('timeline.arrow')).toHaveAttribute('data-late', 'true');
  await expect(page.getByTestId('timeline.axis.today').first()).toBeAttached();
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/timeline')).toEqual([]);
  await picture(page, info, '01-timeline-month');
  // the week view of the same day, by the zoom: the period in the address
  const query = (name: string) => new URL(page.url()).searchParams.get(name);
  await page.getByTestId('timeline.zoom').getByRole('button', { name: 'Weeks' }).click();
  await expect.poll(() => [query('zoom'), query('from')]).toEqual(['week', seed.today]);
  await expect(page.getByTestId('timeline')).toHaveAttribute('data-zoom', 'week');
  await expect(page.getByTestId('timeline.window')).toContainText(' to ');
  await checks(page);
  await picture(page, info, '02-timeline-week');
  // a later period by "Later", and back by "Today": no sideways scroll, whole periods
  await page.getByTestId('timeline.later').click();
  await expect.poll(() => query('from')).toBe(addDays(seed.today, 28));
  // "Today": the hub's window of the reader's day, in the week view
  await page.getByTestId('timeline.today').click();
  await expect.poll(() => [query('zoom'), query('from')]).toEqual(['week', seed.today]);
  await page.getByTestId('timeline.zoom').getByRole('button', { name: 'Quarters' }).click();
  await expect(page.getByTestId('timeline')).toHaveAttribute('data-zoom', 'quarter');
  await expect(row(page, seed.derived).getByTestId('timeline.bar')).toBeVisible();
  await picture(page, info, '03-timeline-quarter');
  // the children of an epic on request
  const toggle = row(page, seed.epic).getByTestId('timeline.row.toggle');
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(row(page, seed.story).getByTestId('timeline.row.link')).toHaveText('PAY-2 Checkout page');
  await checks(page);
  await picture(page, info, '04-timeline-children', row(page, seed.epic));
  // the full list below the timeline
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/timeline/all`);
  await expect(page.getByTestId('timeline.page.rows').getByTestId('timeline.page.item')).toHaveCount(5);
  await expect(page.getByTestId('timeline.page.title')).toHaveText('Epics of Payments');
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/timeline/all')).toEqual([]);
  await picture(page, info, '05-timeline-all');
  await page.getByTestId('timeline.page.back').click();
  await expect(page.getByTestId('timeline')).toHaveAttribute('data-read', 'true');
});

test('a bar moved by keyboard waits for the hub, then shows its answer; a refusal at the old place in words', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await openTimeline(page, seed);
  // the next write of the fields waits here until the test answers it
  let waiting: Route | null = null;
  let holding = false;
  await page.route('**/v1/tasks/*/fields', async (route) => {
    if (route.request().method() !== 'PUT' || !holding) return route.fallback();
    holding = false;
    waiting = route;
  });
  const handle = row(page, seed.epic).getByTestId('timeline.move');
  await handle.focus();
  await page.keyboard.press('Space');
  await expect(handle).toHaveAttribute('aria-pressed', 'true');
  for (let step = 0; step < 7; step += 1) await page.keyboard.press('ArrowRight');
  holding = true;
  await page.keyboard.press('Space');
  await expect.poll(() => waiting !== null).toBe(true);
  // the drop place with the pending mark: nothing the hub has not answered
  await expect(row(page, seed.epic).getByTestId('timeline.row.pending')).toBeVisible();
  expect(await focused(page)).toBe('timeline.move');
  await checks(page);
  await picture(page, info, '06-move-pending', row(page, seed.epic));
  await waiting!.continue();
  await expect(row(page, seed.epic).getByTestId('timeline.row.pending')).toHaveCount(0);
  await expect(page.getByTestId('timeline.live')).toContainText('Moved PAY-1 Payments revamp (dates)');
  expect(await focused(page)).toBe('timeline.move');
  // the hub's dates: a week later, start and due
  await expect(row(page, seed.epic).getByTestId('timeline.row.dates')).toHaveText(
    `${formatDay(addDays(seed.today, 14), 'en')} to ${formatDay(addDays(seed.today, 41), 'en')}`,
  );
  // the due date before the start: the hub refuses it, the bar stays where the hub has it
  const due = row(page, seed.blocked).getByTestId('timeline.due');
  const before = await row(page, seed.blocked).getByTestId('timeline.row.dates').innerText();
  await due.focus();
  await page.keyboard.press('Space');
  for (let step = 0; step < 40; step += 1) await page.keyboard.press('ArrowLeft');
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('timeline.refused')).toContainText(
    new RegExp(
      `^PAY-\\d+ Checkout redesign \\(due date\\) was not moved to ${formatDay(addDays(seed.today, 20), 'en')}: ` +
        'the start would come after the due date\\.',
    ),
  );
  await expect(row(page, seed.blocked).getByTestId('timeline.row.dates')).toHaveText(before);
  expect(await focused(page)).toBe('timeline.due');
  await checks(page);
  await picture(page, info, '07-move-refused', page.getByTestId('timeline.refused'));
});

test('the dates on the task page and in "Create": an order the hub would refuse is said before anything is sent', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/t/${seed.overdue}?tab=details`);
  const dates = page.getByTestId('task.dates');
  await expect(dates.getByTestId('task.dates.overdue')).toHaveText('Overdue');
  await expect(dates.getByTestId('task.dates.start')).toContainText('Start:');
  await checks(page);
  await picture(page, info, '08-task-dates', dates);
  await dates.getByTestId('task.dates.change').click();
  const form = dates.getByTestId('task.dates.form');
  await expect(form).toHaveAccessibleName(/^The dates of PAY-\d+ Legacy cleanup$/);
  await expect(form.getByTestId('task.dates.start.input')).toBeFocused();
  await form.getByTestId('task.dates.due.input').fill(addDays(seed.today, -40));
  await expect(form.getByTestId('task.dates.problem')).toHaveText('The start date must not be after the due date.');
  await checks(page);
  await picture(page, info, '09-task-dates-form', form);
  await form.getByTestId('task.dates.due.input').fill(addDays(seed.today, 10));
  await form.getByTestId('task.dates.save').click();
  await expect(dates.getByTestId('task.dates.live')).toContainText('Saved the dates of');
  await expect(dates.getByTestId('task.dates.overdue')).toHaveCount(0);
  expect(await focused(page)).toBe('task.dates.change');
  // "Create" with the dates of the new task
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/timeline`);
  await page.getByTestId('work.create').click();
  const dialog = page.getByTestId('work.create.dialog');
  await dialog.getByTestId('tickets.capture.title').fill('Wallet payments');
  await dialog.getByTestId('tickets.capture.type').selectOption('epic ');
  await dialog.getByTestId('tickets.capture.start').fill(addDays(seed.today, 14));
  await dialog.getByTestId('tickets.capture.due').fill(addDays(seed.today, 7));
  await expect(dialog.getByTestId('tickets.capture.dates.problem')).toHaveText(
    'The start date must not be after the due date.',
  );
  await expect(dialog.getByTestId('tickets.capture.submit')).toBeDisabled();
  await checks(page);
  await picture(page, info, '10-create-dates', dialog.getByTestId('tickets.capture.start'));
  await dialog.getByTestId('tickets.capture.due').fill(addDays(seed.today, 42));
  await dialog.getByTestId('tickets.capture.submit').click();
  await expect(dialog.getByTestId('work.create.done')).toHaveText('The task is captured.');
  await dialog.getByTestId('work.create.close').click();
  // the new epic on the timeline at the next visit, with the dates the hub holds
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}`);
  await expect(page.getByTestId('topic.summary')).toBeVisible();
  await openTimeline(page, seed);
  await expect(page.getByTestId('timeline.row.link').filter({ hasText: 'Wallet payments' })).toHaveCount(1);
});
