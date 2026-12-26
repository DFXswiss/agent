// The backlog and the sprints of a topic (ADR-906 sections 4 and 10; work package WM-21) against the suite's test hub,
// which runs with every feature on (`scripts/hub_test_server.py`), on the desktop and both phones, with the data of
// `helpers/work.ts` (`seedBacklog`: the Scrum board "Sprints" in story points with the active sprint "Checkout sprint",
// the planned sprint "Fraud checks", a planned sprint without a name, and more tasks in the backlog than it shows):
// - the backlog as a calm page: the sprints by name, state, days, the hub's figures and goal, the active one open (else
//   the first planned one) and the further ones one at a time through their choice, the backlog proper with its first
//   ten tasks and "Show all", and the full lists of the backlog and of a sprint;
// - the fullest backlog the page can show (`seedBacklog` fullest: six tasks in the active sprint, the hub's twenty open
//   sprints): calm on every device;
// - a task planned by its menu: the pending mark at its drop place until the hub answers, then the hub's parts; a full
//   sprint at its old place with the refusal in words;
// - the acts on a sprint: "Create sprint", "Complete sprint" into the backlog, "Start sprint", "Archive";
// - the board's sprint choice and sprint health, the sprint and points of a task on its page and in "Create";
// - with the switch off none of it is a page or a read.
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
import { pick } from './helpers/picker.ts';
import { PageUser } from './helpers/user.ts';
import { seedBacklog, type BacklogSeed } from './helpers/work.ts';
import { calmCheck } from './volume/calm.ts';
import { explained } from './helpers/explained';

test.describe.configure({ timeout: 180_000 });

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

async function setUp(page: Page, baseURL: string, fullest = false): Promise<BacklogSeed> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  return seedBacklog(user, ada.org, { fullest });
}

/** The texts of the choice of the further sprints. */
const further = (page: Page): Promise<string[]> =>
  page.getByTestId('backlog.further.choice').locator('option').allTextContents();

/** A part of the backlog: a sprint by its ID, or the backlog proper. */
const part = (page: Page, id: string): Locator => page.locator(`[data-testid="backlog.part"][data-part="${id}"]`);
/** A task of the backlog. */
const item = (page: Page, task: string): Locator => page.locator(`[data-testid="backlog.task"][data-task="${task}"]`);

/** The backlog of the seed's topic, read. */
async function openBacklog(page: Page, seed: BacklogSeed): Promise<void> {
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/backlog`);
  await expect(page.getByTestId('backlog.body')).toHaveAttribute('data-read', 'true');
}

/** Plans `task` into `target` (a sprint or `backlog`) with its menu "Move to …". */
async function planByMenu(page: Page, task: string, target: string): Promise<void> {
  await item(page, task).getByTestId('backlog.task.menu').click();
  await page.locator(`[data-testid="backlog.task.menu.item"][data-target="${target}"]`).click();
}

test('with the switch off there is no backlog, no sub-page and nothing of it is read', async ({ page, baseURL }) => {
  await page.route('**/v1/config', async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as { features?: Record<string, boolean> };
    await route.fulfill({ response, json: { ...body, features: { ...body.features, work_management: false } } });
  });
  const reads: string[] = [];
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname;
    if (request.method() === 'GET' && (/\/backlog(\/|$)/.test(path) || /\/sprints(\/|$)/.test(path))) {
      reads.push(request.url());
    }
  });
  const seed = await setUp(page, baseURL!);
  for (const path of ['backlog', `backlog/sprints/${seed.active}`, 'backlog/tasks']) {
    await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/${path}`);
    await expect(page.getByTestId('notfound.page')).toBeVisible();
    await expect(page.getByTestId('backlog')).toHaveCount(0);
  }
  expect(reads).toEqual([]);
});

test('the backlog: its sprints and the backlog proper, and the full list of the backlog, calm on every device', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}`);
  // the view in the topic's navigation: the sidebar on the desktop, the page bar of the topic on a phone
  const entry = phone(info) ? page.getByTestId('topic.views.backlog') : page.getByTestId('shell.sidebar.view.backlog');
  await entry.click();
  await expect(page).toHaveURL(new RegExp(`/topics/${seed.topic}/backlog$`));
  await expect(page.getByTestId('backlog.body')).toHaveAttribute('data-read', 'true');
  await expect(page.getByTestId('backlog.head')).toContainText('Sprints');
  // the sprints by their sealed names, the one without a name by its number; the active one open, the planned closed
  const active = part(page, seed.active);
  await expect(active).toHaveAttribute('data-state', 'active');
  await expect(active.getByTestId('backlog.sprint.name')).toHaveText('Checkout sprint');
  await expect(active.getByTestId('backlog.sprint.goal')).toContainText('Ship the new checkout');
  // its days by the language, never raw (06-web.md §12.3c)
  await expect(active.getByTestId('backlog.sprint.days')).toHaveText(
    `${formatDay(seed.today, 'en')} to ${formatDay(addDays(seed.today, 13), 'en')}`,
  );
  await expect(active.getByTestId('backlog.sprint.toggle')).toHaveAttribute('aria-expanded', 'true');
  // its first three tasks by rank - the story and its two sub-tasks -, the bug fourth on its full list
  await expect(active.getByTestId('backlog.task')).toHaveCount(3);
  await expect(item(page, seed.story).getByTestId('backlog.task.points')).toHaveText('5 story points');
  await expect(item(page, seed.bug)).toHaveCount(0);
  await expect(active.getByTestId('backlog.part.all')).toHaveText('Show all 4');
  // the further sprints one at a time through their choice, the first of them shown closed
  expect(await further(page)).toEqual(['Fraud checks (Planned)', 'Sprint 3 (Planned)']);
  const planned = part(page, seed.planned);
  await expect(planned.getByTestId('backlog.sprint.name')).toHaveText('Fraud checks');
  await expect(planned.getByTestId('backlog.sprint.toggle')).toHaveAttribute('aria-expanded', 'false');
  // "Start sprint" is off while a sprint is active, and the page says why in a sentence the button names
  await expect(planned.getByTestId('backlog.sprint.start')).toHaveAttribute('aria-disabled', 'true');
  await expect(page.getByTestId('backlog.start.active')).toHaveText(
    'The board has an active sprint: complete it first.',
  );
  await expect(planned.getByTestId('backlog.sprint.start')).toHaveAttribute('aria-describedby', 'backlog-start-active');
  await expect(part(page, seed.unnamed)).toHaveCount(0);
  // the backlog proper: its first ten of eleven, and "Show all"
  const backlog = part(page, 'backlog');
  await expect(backlog.getByTestId('backlog.task')).toHaveCount(10);
  await expect(backlog.getByTestId('backlog.part.all')).toHaveText('Show all 11');
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/backlog')).toEqual([]);
  await picture(page, info, '01-backlog');
  // the full list of the backlog proper on its sub-page
  await backlog.getByTestId('backlog.part.all').click();
  await expect(page).toHaveURL(new RegExp(`/backlog/tasks$`));
  await expect(page.getByTestId('backlog.page.item')).toHaveCount(11);
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/backlog/tasks')).toEqual([]);
  await picture(page, info, '02-backlog-all');
  // the full list of a sprint, opened directly by its address: its name read
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/backlog/sprints/${seed.active}`);
  await expect(page.getByTestId('backlog.page.item')).toHaveCount(4);
  await expect(page.locator(`[data-testid="backlog.page.item"][data-task="${seed.bug}"]`)).toContainText(
    '3 story points',
  );
  await expect(page.getByTestId('backlog.page')).toContainText('Checkout sprint');
  await expect(page.getByTestId('backlog.page')).not.toContainText('backlog.');
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/backlog/sprints/:sprint')).toEqual([]);
  await picture(page, info, '12-sprint-all');
  await page.getByTestId('backlog.page.back').click();
  await expect(page.getByTestId('backlog.body')).toHaveAttribute('data-read', 'true');
});

test('the fullest backlog the page can show stays calm: one further sprint at a time, three tasks of a sprint', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!, true);
  await openBacklog(page, seed);
  // the hub's twenty open sprints: the active one and one further one, never twenty headings
  await expect(page.getByTestId('backlog.part')).toHaveCount(3);
  // more than ten: the choice is searched, ten of them at a time
  const choice = page.getByTestId('backlog.further.choice');
  await choice.click();
  await expect(page.getByTestId('backlog.further.choice.option')).toHaveCount(10);
  await expect(page.getByTestId('backlog.further.choice.more')).toContainText('Showing 10 of 19');
  await choice.press('Escape');
  await expect(page.getByTestId('backlog.further')).toContainText('Further sprints (19)');
  await expect(page.getByTestId('backlog.create.full')).toBeVisible();
  // six tasks in the active sprint, the hub's first five answered, three shown and "Show all"
  const active = part(page, seed.active);
  await expect(active.getByTestId('backlog.task')).toHaveCount(3);
  await expect(active.getByTestId('backlog.part.all')).toHaveText('Show all 6');
  await expect(part(page, 'backlog').getByTestId('backlog.task')).toHaveCount(10);
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/backlog')).toEqual([]);
  await picture(page, info, '13-backlog-fullest');
  // a further sprint chosen: it shows open instead of the first further one
  await pick(page, 'backlog.further.choice', 'Sprint 20 (Planned)');
  await expect(part(page, seed.further.at(-1)!).getByTestId('backlog.sprint.toggle')).toHaveAttribute(
    'aria-expanded',
    'true',
  );
  await expect(part(page, seed.planned)).toHaveCount(0);
  await expect(page.getByTestId('backlog.part')).toHaveCount(3);
});

test('a task planned by its menu waits for the hub, then shows its answer; a full sprint at the old place in words', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await openBacklog(page, seed);
  // the next write of the fields waits here until the test answers it
  let waiting: Route | null = null;
  let holding = false;
  let full = false;
  await page.route('**/v1/tasks/*/fields', async (route) => {
    if (route.request().method() !== 'PUT') return route.fallback();
    if (full) {
      full = false;
      // a sprint of 50 tasks, answered as the hub answers it (the data hold no sprint of 50 tasks)
      return route.fulfill({
        status: 413,
        json: { error: 'quota_exceeded', detail: { quota: { scope: 'sprint', limit: 50, used: 50 } } },
      });
    }
    if (!holding) return route.fallback();
    holding = false;
    waiting = route;
  });
  const task = seed.more[0]!;
  holding = true;
  await planByMenu(page, task, seed.planned);
  await expect.poll(() => waiting !== null).toBe(true);
  // the drop place with the pending mark: the closed sprint opens to show it
  await expect(part(page, seed.planned).locator(`[data-task="${task}"]`)).toHaveAttribute('data-pending', 'true');
  await checks(page);
  await picture(page, info, '03-plan-pending', part(page, seed.planned));
  await waiting!.continue();
  await expect(item(page, task)).toHaveAttribute('data-pending', 'false');
  await expect(part(page, seed.planned).locator(`[data-task="${task}"]`)).toHaveCount(1);
  await expect(page.getByTestId('backlog.live')).toContainText('Payment method 1');
  // a full sprint: the task stays in the backlog with the refusal in words
  const other = seed.more[1]!;
  full = true;
  await planByMenu(page, other, seed.active);
  const refused = item(page, other).getByTestId('backlog.task.refused');
  await expect(refused).toContainText('at most 50 tasks');
  await expect(part(page, 'backlog').locator(`[data-task="${other}"]`)).toHaveCount(1);
  await checks(page);
  await picture(page, info, '04-plan-refused', refused);
});

test('the acts on a sprint: create, complete into the backlog and start, each said in words', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await openBacklog(page, seed);
  // "Create sprint" with a name and a goal
  await page.getByTestId('backlog.create').click();
  const create = page.getByTestId('backlog.create.dialog');
  await create.getByTestId('backlog.create.name').fill('Release sprint');
  await create.getByTestId('backlog.create.goal').fill('Everything for the release');
  await checks(page);
  await picture(page, info, '05-create');
  await create.getByTestId('backlog.create.dialog.save').click();
  await expect(page.getByTestId('backlog.done')).toHaveText('Release sprint was created.');
  await expect.poll(() => further(page)).toContain('Release sprint (Planned)');
  // "Complete sprint" of the active sprint: its open tasks to the backlog
  await part(page, seed.active).getByTestId('backlog.sprint.complete').click();
  const complete = page.getByTestId('backlog.complete.dialog');
  await expect(complete.getByTestId('backlog.complete.to')).toHaveValue('backlog');
  await checks(page);
  await picture(page, info, '06-complete');
  await complete.getByTestId('backlog.complete.dialog.save').click();
  await expect(page.getByTestId('backlog.done')).toContainText('Checkout sprint was completed');
  await expect(part(page, seed.active)).toHaveCount(0);
  await expect(part(page, 'backlog').locator(`[data-task="${seed.bug}"]`)).toHaveCount(1);
  await checks(page);
  await picture(page, info, '07-completed', page.getByTestId('backlog.done'));
  // "Start sprint" of "Fraud checks", two weeks from today as proposed
  await part(page, seed.planned).getByTestId('backlog.sprint.start').click();
  const start = page.getByTestId('backlog.start.dialog');
  await expect(start.getByTestId('backlog.start.first')).toHaveValue(seed.today);
  // the hub's days are UTC days, and the (i) of the first day says so with the UTC day it proposes
  expect(await explained(page, 'backlog.start.utc')).toContain(`today is ${formatDay(seed.today, 'en')} in UTC`);
  await checks(page);
  await picture(page, info, '08-start');
  await start.getByTestId('backlog.start.dialog.save').click();
  await expect(page.getByTestId('backlog.done')).toHaveText('Fraud checks was started.');
  await expect(part(page, seed.planned)).toHaveAttribute('data-state', 'active');
  // "Archive" of the sprint without a name, chosen among the further sprints: its tasks would go to the backlog
  await page.getByTestId('backlog.further.choice').selectOption(seed.unnamed);
  await part(page, seed.unnamed).getByTestId('backlog.sprint.archive').click();
  const archive = page.getByTestId('backlog.archive.dialog');
  await expect(archive).toContainText('Nothing is deleted.');
  await checks(page);
  await picture(page, info, '14-archive');
  await archive.getByTestId('backlog.archive.dialog.save').click();
  await expect(page.getByTestId('backlog.done')).toHaveText('Sprint 3 was archived: 0 tasks to the backlog.');
  await expect(part(page, seed.unnamed)).toHaveCount(0);
});

test("the board's sprint choice and health, and the sprint and points of a task on its page and in Create", async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/board`);
  await expect(page.getByTestId('board.body')).toHaveAttribute('data-read', 'true');
  const health = page.getByTestId('board.sprint.health');
  await expect(health.getByTestId('board.sprint.health.name')).toHaveText('Checkout sprint');
  await expect(health.getByTestId('board.sprint.health.goal')).toContainText('Ship the new checkout');
  await expect(page.getByTestId('board.sprint.choice')).toHaveValue('');
  await expect(page.getByTestId('board.backlog')).toBeVisible();
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/board')).toEqual([]);
  await picture(page, info, '09-board-sprint', health);
  // a planned sprint chosen: the address keeps it, the health is that sprint's
  await page.getByTestId('board.sprint.choice').selectOption(seed.planned);
  await expect(page).toHaveURL(new RegExp(`sprint=${seed.planned}`));
  await expect(health.getByTestId('board.sprint.health.name')).toHaveText('Fraud checks');
  // the task page: the story's sprint and points, changed in one form
  await navigateInApp(page, `/o/${seed.org}/t/${seed.research}`);
  const field = page.getByTestId('task.sprint');
  await expect(field.getByTestId('task.sprint.value')).toContainText('Fraud checks');
  await expect(field.getByTestId('task.sprint.points')).toContainText('2');
  await field.getByTestId('task.sprint.change').click();
  await field.getByTestId('task.sprint.input').selectOption(seed.active);
  await field.getByTestId('task.sprint.points.input').fill('8');
  await checks(page);
  await picture(page, info, '10-task-sprint', field);
  await field.getByTestId('task.sprint.save').click();
  await expect(field.getByTestId('task.sprint.value')).toContainText('Checkout sprint');
  await expect(field.getByTestId('task.sprint.points')).toContainText('8');
  // "Create": the sprint of a task of the topic and its points
  await navigateInApp(page, `/o/${seed.org}/tasks`);
  await page.getByTestId('tickets.capture.open').click();
  const form = page.getByTestId('tickets.capture');
  await form.getByTestId('tickets.capture.title').fill('Wallet payments');
  await form.getByTestId('tickets.capture.handling.todo').check();
  await form.getByTestId('tickets.capture.topic').selectOption({ label: 'Payments' });
  await form.getByTestId('tickets.capture.sprint').selectOption(seed.active);
  await form.getByTestId('tickets.capture.points').fill('5');
  await checks(page);
  await picture(page, info, '11-capture-plan', form.getByTestId('tickets.capture.points'));
});
