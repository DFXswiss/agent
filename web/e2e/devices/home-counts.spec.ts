// The one overview of all tasks (06-web.md section 4.0, `core/attention/tiles.ts`) at the sub-page of the situations
// (`/o/:org/situation`), which Home links once ("Situations"), against the real hub and the device double, on the
// desktop and on the phones (`MOBILE_DEVICE_SPECS`): Home itself shows the five task states of the organization card as
// its summary and no situation; one tile per situation (HOT-53: "Waiting for an answer", "Stuck", "Result ready",
// "Running", …) counts every open task exactly once (the hub reads them from the attention records) and they add up to
// the organization's open tasks; "Finished today" (the tasks closed today) stands beside them. Every situation stands
// with its number and name in "More situations", open on the sub-page, and what each means behind its (i); a tile shows
// exactly its tasks in the list below; the tiles and the list follow the live channel without a reload. What the page
// says is checked as text only, never with a screenshot (E-46).
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { openDetail, openMoreTiles, openSituations, showTile } from '../helpers/home.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { navigateInApp } from '../helpers/onboard.ts';
import { operation } from '../helpers/operations.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

/** The task's main session, started and working (as the runner reports it). */
async function working(task: string): Promise<string> {
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working']);
  await expect.poll(async () => (await mainSession(task)).state, { timeout: 20_000 }).toBe('working');
  return main.session_id;
}

const tile = (page: Page, name: string) => page.getByTestId(`overview.count.${name}`);

/** The (i) `testId` opens an explanation with `text`; it is closed again. */
async function explains(page: Page, testId: string, text: string): Promise<void> {
  await page.getByTestId(testId).click();
  await expect(page.getByTestId(`${testId}.text`)).toContainText(text);
  await page.getByTestId(`${testId}.close`).click();
}

/** The line of a situation in "More situations": its number and its name. */
const line = (page: Page, name: string) =>
  page
    .getByTestId('overview.more.panel')
    .getByRole('listitem')
    .filter({ has: tile(page, name) });

/**
 * The numbers of the tiles that hold tasks here (the others are 0) and "Finished today". Every situation stands in
 * "More situations", which the step opens when it is closed.
 */
async function counts(
  page: Page,
  numbers: { answer: number; stuck: number; result: number; working: number },
  today: number,
): Promise<void> {
  const wait = { timeout: 20_000 };
  await openMoreTiles(page);
  for (const [name, count] of Object.entries(numbers))
    await expect(tile(page, name)).toHaveAttribute('data-count', String(count), wait);
  for (const name of ['person', 'merge', 'decision', 'paused', 'pull', 'todo', 'unknown', 'pending'])
    await expect(tile(page, name)).toHaveAttribute('data-count', '0');
  await expect(tile(page, 'done')).toHaveAttribute('data-count', String(today), wait);
}

/**
 * Every tile of "More situations" in its order: the situations that need a person first, then the others with the wait
 * that ends by itself and the device that does not answer (ADR-4759), and "Finished today".
 */
const ALL_TILES = [
  'answer',
  'person',
  'merge',
  'decision',
  'stuck',
  'result',
  'paused',
  'pull',
  'todo',
  'unknown',
  'pending',
  'working',
  'done',
];

/** The names of the tiles "More situations" shows. */
const shownTiles = (page: Page) =>
  page
    .getByTestId('overview.more.panel')
    .locator('button[data-count]')
    .evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-testid')!.replace('overview.count.', '')));

const titles = (page: Page, list: string) =>
  page.getByTestId(`attention.group.${list}`).getByTestId('attention.item').getByTestId('tasks.row.title');

// The entries' titles of the first test: the suite's hub has work management on, so each names its task by the handle
// before the title (06-web.md section 12.3a, "The part that names a task"), in the order the test creates them.
const ASK = '#1 Ask about the release';
const CRASH = '#2 Crash on start';
const REST = '#3 Rest after the work';
const CLOSE = '#4 Close the finished task';
const NIGHTLY = '#5 Run the nightly build';

/** The test IDs of the page's sections in the order they appear. */
const sections = (page: Page) =>
  page
    .getByTestId('home.screen')
    .evaluate((node) => [...node.children].map((child) => child.getAttribute('data-testid') ?? ''));

test('the situations show one overview of all tasks, each counted once, a tile lists its tasks and follows them live', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(180_000);
  const user = await freshUser(page, baseURL!);
  // the first task from the composer (it places the workgroup on the new platform device), the others by the API
  const asking = await working(await sendPrompt(page, 'Ask about the release'));
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;
  // one task after the other, each created once the one before ended its turn (the workgroup's VMs are few)
  const task = async (title: string) => (await api.createTasks(user.org, wg, [title]))[0]!;
  await operation(asking, 'human.question', { question: 'Which release?' }, { state: 'succeeded', result: {} });
  await walk(asking, ['idle']);
  // a failure of the session's own work: the platform does not start it again (ADR-371 §1), the task stays failed
  await walk(await working(await task('Crash on start')), ['failed'], { reason: 'oom' });
  await walk(await working(await task('Rest after the work')), ['idle']);
  const done = await task('Close the finished task');
  await walk(await working(done), ['idle']);
  // a closed task is not open: it counts in no open tile, only in "Finished today"
  await api.request('POST', `/v1/tasks/${done}/close`, {});
  const running = await working(await task('Run the nightly build'));

  // after the sign-in: Home, whose summary is the organization card with its task states; no situation stands there
  await page.goto('/app');
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
  await expect(page.getByTestId('home.screen')).toBeVisible();
  await expect(page.getByTestId('home.org-card.tiles').getByRole('link')).toHaveCount(5);
  // the organization's open tasks, the sum the situations split
  await expect(page.getByTestId('home.org-card.open')).toHaveAttribute('data-count', '4', { timeout: 20_000 });
  await expect(page.getByTestId('overview')).toHaveCount(0);
  await expect(page.getByTestId('attention.item')).toHaveCount(0);
  // the page is an overview (ADR-3861): the tile of the deploy requests first, no single task; the period of its charts
  // stands in the header (ADR-4707)
  await expect(page.getByTestId('shell.header').getByTestId('home.filters')).toHaveCount(1);
  expect(await sections(page)).toEqual([
    'home.head',
    'home.deploys.first',
    'home.new',
    'home.org-card',
    'home.work',
    'home.availability',
    'home.links',
  ]);
  await expect(page.getByTestId('home.deploys')).toHaveAttribute('data-count', '0');
  await expect(page.getByTestId('tasks.row.title')).toHaveCount(0);
  // "New task with agent" (closed: the organization has tasks) opens the composer in place, below the head
  await expect(page.getByTestId('home.new')).toHaveAttribute('data-open', 'false');
  await expect(page.getByTestId('attention.compose')).toHaveCount(0);
  await page.getByTestId('home.new.toggle').click();
  await expect(page.getByTestId('home.new').getByTestId('attention.compose')).toBeVisible();
  await expect(page.getByTestId('composer.prompt')).toBeVisible();
  await page.getByTestId('home.new.toggle').click();
  await expect(page.getByTestId('attention.compose')).toHaveCount(0);
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
  expect(await layoutProblems(page)).toEqual([]);

  // the situations: one set of tiles, every situation and "Finished today" in "More situations", open here; what waits
  // for an answer is shown first
  await openSituations(page);
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/situation$`));
  await counts(page, { answer: 1, stuck: 1, result: 1, working: 1 }, 1);
  await expect(page.getByTestId('attention.counters')).toHaveCount(0);
  expect(await shownTiles(page)).toEqual(ALL_TILES);
  await expect(tile(page, 'answer')).toHaveAttribute('aria-pressed', 'true');
  await expect(titles(page, 'situation:answer')).toHaveText([ASK]);
  expect(await layoutProblems(page)).toEqual([]);
  // what the page says at this point, as text (no screenshot, E-46): a situation its number and its name in one
  // line (the number's accessible name says both), and what the situations mean behind the (i) of each heading
  await expect(line(page, 'answer')).toContainText('Waiting for an answer');
  await expect(tile(page, 'answer')).toHaveAttribute('aria-label', 'Waiting for an answer: 1');
  await explains(page, 'home.situation.info', 'A question or an approval of the agent');
  await expect(line(page, 'stuck')).toContainText('Stuck');
  await expect(tile(page, 'stuck')).toHaveAttribute('aria-label', 'Stuck: 1');
  await expect(line(page, 'result')).toContainText('Result ready');
  await expect(line(page, 'working')).toContainText('Running');
  await explains(page, 'overview.more.info', 'Running: An agent is working or a machine is running its action');
  // a wait is never counted as running (ADR-4759): it has a situation of its own, and so has a device that is silent
  await expect(line(page, 'pending')).toContainText('Goes on by itself');
  await explains(
    page,
    'overview.more.info',
    'Goes on by itself: Nothing of it works now: it waits for something other than a person',
  );
  await expect(line(page, 'unknown')).toContainText('Not known');
  await explains(page, 'overview.more.info', 'Not known: Its computer does not say whether it works');
  await expect(line(page, 'done')).toContainText('Finished today');
  await explains(page, 'overview.more.info', 'Finished today: Since midnight – not among the open ones');

  // a tile shows exactly its tasks
  await showTile(page, 'stuck');
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/situation\\?show=stuck$`));
  await expect(titles(page, 'situation:stuck')).toHaveText([CRASH]);
  await explains(page, 'home.situation.info', 'Failed, or not known to be finished – somebody has to look at it');
  await expect(page.getByTestId('attention.group.situation:answer')).toHaveCount(0);
  expect(await layoutProblems(page)).toEqual([]);
  await showTile(page, 'result');
  await expect(titles(page, 'situation:result')).toHaveText([REST]);
  await showTile(page, 'working');
  await expect(titles(page, 'situation:working')).toHaveText([NIGHTLY]);
  await expect(page.getByTestId('overview.more')).toHaveAttribute('data-open', 'true');
  await showTile(page, 'done');
  await expect(titles(page, 'closed')).toHaveText([CLOSE]);

  // live: the running task ends its turn and lies idle – it moves from "Running" to "Result ready" without a reload
  await showTile(page, 'working');
  await walk(running, ['idle']);
  await counts(page, { answer: 1, stuck: 1, result: 2, working: 0 }, 1);
  await expect(titles(page, 'situation:working')).toHaveCount(0);
  await showTile(page, 'result');
  await expect(titles(page, 'situation:result')).toHaveText([NIGHTLY, REST]);
  // two entries: the hub has no further page
  await expect(page.getByTestId('attention.list.older')).toHaveCount(0);

  // the list of a situation: a search over the titles and the order by title, and the way back to Home
  const all = page.getByTestId('home.situation');
  await expect(all.getByTestId('home.situation.title')).toHaveText('Result ready');
  await all.getByTestId('calm.filter.search').fill('nightly');
  await expect(titles(page, 'situation:result')).toHaveText([NIGHTLY]);
  await all.getByTestId('calm.filter.search').fill('no such title');
  await expect(all.getByTestId('attention.none')).toBeVisible();
  await all.getByTestId('calm.filter.search').fill('');
  await all.getByTestId('home.situation.sort').selectOption('title');
  await expect(page).toHaveURL(/[?&]sort=title(&|$)/);
  await expect(titles(page, 'situation:result')).toHaveText([REST, NIGHTLY]);
  expect(await layoutProblems(page)).toEqual([]);
  // an address of the situation view of before leads to the sub-page of its situation
  await navigateInApp(page, `/o/${user.org}?show=result`);
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/situation\\?show=result$`));
  await expect(tile(page, 'result')).toHaveAttribute('aria-pressed', 'true');
  await all.getByTestId('home.situation.back').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
  await expect(page.getByTestId('home.screen')).toBeVisible();
  // the situations open on the first tile: the address names none
  await openSituations(page);
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/situation$`));
  await expect(tile(page, 'answer')).toHaveAttribute('aria-pressed', 'true');
  await expect(titles(page, 'situation:answer')).toHaveText([ASK]);
});

/** The card of `title` in the list `list`. */
const card = (page: Page, list: string, title: string) =>
  page.getByTestId(`attention.group.${list}`).getByTestId('attention.item').filter({ hasText: title });

/** The card shows exactly one state, `text`, and none of the other state labels of a task row. */
async function oneState(page: Page, list: string, title: string, state: string, text: string): Promise<void> {
  const entry = card(page, list, title);
  await expect(entry.getByTestId('attention.item.state')).toHaveCount(1);
  await expect(entry.getByTestId('attention.item.state')).toHaveAttribute('data-state', state, { timeout: 20_000 });
  await expect(entry.getByTestId('attention.item.state')).toHaveText(text);
  // also the entry's detail (the other columns of the task row) names no second state
  await openDetail(entry);
  await expect(entry.getByTestId('tasks.row.owner')).toBeVisible();
  for (const other of ['tasks.row.status', 'tasks.row.state', 'attention.item.agent'])
    await expect(entry.getByTestId(other)).toHaveCount(0);
}

test('every card of the situations shows exactly one state in plain words, "Agent is working" only while one works', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(180_000);
  const user = await freshUser(page, baseURL!);
  const asking = await working(await sendPrompt(page, 'Ask about the release'));
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;
  const task = async (title: string) => (await api.createTasks(user.org, wg, [title]))[0]!;
  await operation(asking, 'human.question', { question: 'Which release?' }, { state: 'succeeded', result: {} });
  await walk(asking, ['idle']);
  // a failure of the session's own work: the platform does not start it again (ADR-371 §1), the task stays failed
  await walk(await working(await task('Crash on start')), ['failed'], { reason: 'oom' });
  // the owner's case (2026-12-01): a started task whose agent ended its turn – no agent works on it
  await walk(await working(await task('Rest after the work')), ['idle']);
  const running = await working(await task('Run the nightly build'));

  await page.goto('/app');
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
  await openSituations(page);
  await counts(page, { answer: 1, stuck: 1, result: 1, working: 1 }, 0);
  // one organization: the tile and its list count the same, nothing to explain – above the list stands only what the
  // situation means, without a split over organizations
  await explains(page, 'home.situation.info', 'A question or an approval of the agent');
  await expect(page.getByTestId('overview.elsewhere')).toHaveCount(0);
  await oneState(page, 'situation:answer', 'Ask about the release', 'question', 'Question for you');

  await showTile(page, 'result');
  await oneState(page, 'situation:result', 'Rest after the work', 'result', 'Result ready – waiting for you');
  await showTile(page, 'stuck');
  await oneState(page, 'situation:stuck', 'Crash on start', 'failed', 'Failed · The agent stopped with an error');
  // nothing under "Stuck" reads as if an agent worked on it
  const list = page.getByTestId('attention.group.situation:stuck');
  for (const word of ['In progress', 'Begun', 'Agent is working', 'Idle', 'Main agent'])
    await expect(list.getByText(word)).toHaveCount(0);

  await showTile(page, 'working');
  await oneState(page, 'situation:working', 'Run the nightly build', 'working', 'Agent is working');

  // live: the agent ends its turn – its card leaves "Running" and reads "Result ready" under "Result ready"
  await walk(running, ['idle']);
  await counts(page, { answer: 1, stuck: 1, result: 2, working: 0 }, 0);
  await showTile(page, 'result');
  await oneState(page, 'situation:result', 'Run the nightly build', 'result', 'Result ready – waiting for you');

  // a new task whose agent is still starting reads "Starting", not "Agent is working": a start is a wait that ends by
  // itself (ADR-4759 section 2), so its card stands under "Goes on by itself" and "Running" counts nothing
  const starting = await mainSession(await task('Start the deployment'));
  await walk(starting.session_id, START_STEPS);
  await showTile(page, 'pending');
  await oneState(page, 'situation:pending', 'Start the deployment', 'starting', 'Starting');
  await expect(tile(page, 'pending')).toHaveAttribute('data-count', '1', { timeout: 20_000 });
  await expect(tile(page, 'working')).toHaveAttribute('data-count', '0');
});
