// The status board of a topic (ADR-906 sections 3 and 10; work package WM-20) against the suite's test hub, which runs
// with every feature on (`scripts/hub_test_server.py`), on the desktop and both phones, with the data of
// `helpers/work.ts` (`seedBoard`: the board "Delivery" with a WIP limit and quick filters, the board "By epic" with the
// epic as its swimlane, and more cards in "To do" than the board shows):
// - the board as a calm page: the hub's figures, the columns with the hub's counts and the mark over a WIP limit, the
//   first ten cards of a column and "Show all", the quick filters, and a filter the hub cannot apply said in words;
// - a card moved by keyboard: the pending mark until the hub answers, then the hub's columns; a move the hub refuses at
//   its old place with the refusal in words; the focus stays on the handle;
// - the swimlanes closed with the hub's counts and named (an epic by its key and title), one opened on request;
// - the sub-pages: the full list of a column and the list of the lanes, each with the notice of a refused filter;
// - with the switch off none of it is a page or a read.
//
// With `DESIGN_ACCEPTANCE=<dir>` the tests also take the pictures of the design acceptance (rule 8 of
// work-management-work-packages.md) in the light and the dark theme into that directory.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import type { Locator, Page, Route, TestInfo } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations, layoutProblems } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { seedBoard, type BoardSeed } from './helpers/work.ts';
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

async function setUp(page: Page, baseURL: string): Promise<BoardSeed> {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL });
  const user = await PageUser.open(page, ada.recoveryCode);
  return seedBoard(user, ada.org);
}

/** The card of a task on the board. */
const card = (page: Page, task: string): Locator => page.locator(`[data-testid="board.card"][data-task="${task}"]`);
/** A column of the board by its ID. */
const column = (page: Page, id: string): Locator => page.locator(`[data-testid="board.column"][data-column="${id}"]`);
/** The hub's count in the head of a column. */
const count = (page: Page, id: string): Locator => column(page, id).getByTestId('board.column.count');

/** The board of the seed's topic, read. */
async function openBoard(page: Page, seed: BoardSeed, search = ''): Promise<void> {
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/board${search}`);
  await expect(page.getByTestId('board.body')).toHaveAttribute('data-read', 'true');
}

test('with the switch off there is no board, no sub-page and nothing of it is read', async ({ page, baseURL }) => {
  await page.route('**/v1/config', async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as { features?: Record<string, boolean> };
    await route.fulfill({ response, json: { ...body, features: { ...body.features, work_management: false } } });
  });
  const reads: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'GET' && /\/boards(\/|$|\?)/.test(new URL(request.url()).pathname)) {
      reads.push(request.url());
    }
  });
  const seed = await setUp(page, baseURL!);
  for (const path of ['board', `board/columns/${seed.todoColumn}`, 'board/lanes']) {
    await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/${path}`);
    await expect(page.getByTestId('notfound.page')).toBeVisible();
    await expect(page.getByTestId('board')).toHaveCount(0);
  }
  expect(reads).toEqual([]);
});

test('the board: figures, columns, WIP mark, quick filters and the full list of a column, calm on every device', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}`);
  // the view in the topic's navigation: the sidebar on the desktop, the page bar of the topic on a phone
  const entry = phone(info) ? page.getByTestId('topic.views.board') : page.getByTestId('shell.sidebar.view.board');
  await entry.click();
  await expect(page).toHaveURL(new RegExp(`/topics/${seed.topic}/board$`));
  await expect(page.getByTestId('board.body')).toHaveAttribute('data-read', 'true');
  await expect(page.getByTestId('board.head')).toContainText('Delivery');
  await expect(page.getByTestId('board.choice')).toHaveValue(seed.board);
  await expect(count(page, seed.todoColumn)).toHaveText('12');
  await expect(count(page, seed.doingColumn)).toHaveText('2');
  await expect(count(page, seed.doneColumn)).toHaveText('1');
  await expect(column(page, seed.doingColumn).getByTestId('board.column.wip')).toHaveAttribute('data-over', 'true');
  await expect(column(page, seed.todoColumn).getByTestId('board.card')).toHaveCount(10);
  await expect(column(page, seed.todoColumn).getByTestId('board.column.all')).toHaveText('Show all 12');
  await expect(card(page, seed.bug).getByTestId('board.card.link')).toContainText('Login fails on Safari');
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/board')).toEqual([]);
  await picture(page, info, '01-board');
  // the WIP mark of "In progress" (on a phone its column is chosen first)
  if (phone(info)) {
    await page.getByTestId(`board.columns.choice.${seed.doingColumn}`).click();
  }
  await expect(column(page, seed.doingColumn).getByTestId('board.column.wip')).toBeVisible();
  await picture(page, info, '02-board-wip', column(page, seed.doingColumn));
  // a quick filter the hub applies: its figures for the filter, the switch in the address
  const filter = (id: string) => page.locator(`[data-testid="board.filter"][data-filter="${id}"]`);
  await filter(seed.urgentFilter).click();
  await expect(filter(seed.urgentFilter)).toHaveAttribute('data-applied', 'true');
  await expect(count(page, seed.todoColumn)).toHaveText('1');
  // a filter with a part only the browser could evaluate: said in words, the switch marked as not applied
  await filter(seed.refusedFilter).click();
  const notice = page.getByTestId('board.filters.refused');
  await expect(notice).toBeVisible();
  await expect(filter(seed.refusedFilter)).toHaveAttribute('data-applied', 'false');
  await expect(filter(seed.refusedFilter)).toHaveAttribute('aria-pressed', 'true');
  await expect(count(page, seed.todoColumn)).toHaveText('12');
  await checks(page);
  await picture(page, info, '03-board-filter-refused', notice);
  // the full list of the column on its sub-page, with the same notice
  if (phone(info)) {
    await page.getByTestId(`board.columns.choice.${seed.todoColumn}`).click();
  }
  await column(page, seed.todoColumn).getByTestId('board.column.all').click();
  await expect(page).toHaveURL(new RegExp(`/board/columns/${seed.todoColumn}\\?`));
  await expect(page.getByTestId('board.page.intro').getByTestId('board.filters.refused')).toBeVisible();
  await expect(page.getByTestId('board.page.item')).toHaveCount(12);
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/board/columns/:column')).toEqual([]);
  await picture(page, info, '04-column-all');
  await page.getByTestId('board.page.back').click();
  await expect(page.getByTestId('board.body')).toHaveAttribute('data-read', 'true');
});

test('a card moved by keyboard waits for the hub, then shows its answer; a refusal at the old place in words', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await openBoard(page, seed);
  // the next write of the fields waits here until the test answers it
  let waiting: Route | null = null;
  let holding = false;
  await page.route('**/v1/tasks/*/fields', async (route) => {
    if (route.request().method() !== 'PUT' || !holding) return route.fallback();
    holding = false;
    waiting = route;
  });
  const handle = card(page, seed.research).getByTestId('board.card.handle');
  await handle.focus();
  await page.keyboard.press('Space');
  await page.keyboard.press('ArrowRight');
  holding = true;
  await page.keyboard.press('Enter');
  await expect.poll(() => waiting !== null).toBe(true);
  // the drop place with the pending mark; the hub's counts stay as they were until it answers
  await expect(column(page, seed.doingColumn).locator(`[data-task="${seed.research}"]`)).toHaveAttribute(
    'data-pending',
    'true',
  );
  await expect(count(page, seed.doingColumn)).toHaveText('2');
  expect(await focused(page)).toBe('board.card.handle');
  await checks(page);
  await picture(page, info, '05-move-pending', card(page, seed.research));
  await waiting!.continue();
  await expect(card(page, seed.research)).toHaveAttribute('data-pending', 'false');
  await expect(count(page, seed.doingColumn)).toHaveText('3');
  await expect(page.getByTestId('board.columns.live')).toContainText('Card fees research');
  expect(await focused(page)).toBe('board.card.handle');
  // "Done" needs a person: the hub refuses the bug without one, the card stays in "To do" with the refusal in words (a
  // phone shows "In progress" after the move above, so "To do" is chosen first)
  if (phone(info)) {
    await page.getByTestId(`board.columns.choice.${seed.todoColumn}`).click();
  }
  const bug = card(page, seed.bug).getByTestId('board.card.handle');
  await bug.focus();
  await page.keyboard.press('Space');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('Enter');
  const refused = card(page, seed.bug).getByTestId('board.card.refused');
  await expect(refused).toBeVisible();
  await expect(column(page, seed.todoColumn).locator(`[data-task="${seed.bug}"]`)).toHaveCount(1);
  await expect(count(page, seed.doneColumn)).toHaveText('1');
  await checks(page);
  await picture(page, info, '06-move-refused', refused);
});

test('the swimlanes: closed with their counts and names, one opened on request, and the list of the lanes', async ({
  page,
  baseURL,
}, info) => {
  const seed = await setUp(page, baseURL!);
  await openBoard(page, seed, `?board=${seed.byEpic}`);
  await expect(page.getByTestId('board.head')).toContainText('By epic');
  const lane = (key: string) => page.locator(`[data-testid="board.lane.item"][data-lane="${key}"]`);
  await expect(lane(seed.epic).getByTestId('board.lane.toggle')).toContainText('Payments revamp');
  await expect(lane('none').getByTestId('board.lane.toggle')).toContainText('No epic');
  await expect(page.getByTestId('board.card')).toHaveCount(0);
  await checks(page);
  await picture(page, info, '07-board-lanes');
  const toggle = lane(seed.epic).getByTestId('board.lane.toggle');
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(lane(seed.epic).locator(`[data-testid="board.card"][data-task="${seed.story}"]`)).toBeAttached();
  await checks(page);
  await picture(page, info, '08-lane-open', lane(seed.epic));
  // the list of the lanes on its sub-page, opened directly: every name read, never a raw key
  await navigateInApp(page, `/o/${seed.org}/topics/${seed.topic}/board/lanes?board=${seed.byEpic}`);
  const rows = page.getByTestId('board.lanes.row');
  await expect(rows.filter({ hasText: 'Payments revamp' })).toHaveCount(1);
  await expect(rows.filter({ hasText: 'No epic' })).toHaveCount(1);
  await expect(page.getByTestId('board.lanes.page')).not.toContainText('tasks.');
  await expect(page.getByTestId('board.lanes.page')).not.toContainText('board.');
  await checks(page);
  expect(await calmCheck(page, info, 'route:/o/:org/topics/:topic/board/lanes')).toEqual([]);
  await picture(page, info, '09-lanes-all');
});
