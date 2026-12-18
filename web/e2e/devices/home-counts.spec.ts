// The one overview of all tasks at the top of the start page (06-web.md section 4.0, `core/attention/tiles.ts`) against
// the real hub and the device double, on the desktop and on the phones (`MOBILE_DEVICE_SPECS`): right after the sign-in
// it is the first thing of the page and the only set of tiles on it; one tile per situation (HOT-53: "Waiting for an
// answer", "Stuck", "Result ready", "Running", …) counts every open task exactly once (the hub reads them from the
// attention records) and they add up to the open tasks; "Finished today" (the tasks closed today) stands beside them.
// As a calm page (ADR-796) the summary shows six situations as figures and the others behind "More situations"; the
// link to the subscriptions is in its head, "New task" (the composer) right below it; a tile shows exactly its tasks in
// the list below; the tiles and the list follow the live channel without a reload. What the page says is checked as
// text only, never with a screenshot (E-46).
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { openDetail, openMoreTiles, showTile } from '../helpers/home.ts';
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

/** The summary figure of a situation: its name above its number (the six situations that need a person). */
const figure = (page: Page, name: string) => page.getByTestId(`overview.open.figure.${name}`);

/**
 * The numbers of the tiles that hold tasks here (the others are 0) and "Finished today"; and their open sum. Six
 * situations are figures of the summary, the others ("Paused", "No agent started", "Running", "Finished today") stand
 * behind "More situations", which the step opens.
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
  for (const name of ['person', 'merge', 'decision', 'paused', 'todo'])
    await expect(tile(page, name)).toHaveAttribute('data-count', '0');
  await expect(tile(page, 'done')).toHaveAttribute('data-count', String(today), wait);
  const open = numbers.answer + numbers.stuck + numbers.result + numbers.working;
  await expect(page.getByTestId('overview.total')).toHaveAttribute('data-count', String(open));
}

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

test('the start page shows one overview of all tasks, each counted once, a tile lists its tasks and follows them live', async ({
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

  // after the sign-in: the overview is the first thing of the start page and the only set of tiles
  await page.goto('/app');
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
  await expect(page.getByTestId('overview')).toBeVisible();
  await counts(page, { answer: 1, stuck: 1, result: 1, working: 1 }, 1);
  await expect(page.getByTestId('attention.counters')).toHaveCount(0);
  // the summary holds exactly the six situations that need a person, the four others stand behind "More situations"
  await expect(page.getByTestId('overview.open.figures').locator('button[data-count]')).toHaveCount(6);
  await expect(page.getByTestId('overview.more.panel').locator('button[data-count]')).toHaveCount(4);
  // the summary with the link to the subscriptions in its head, then "New task" (closed: the organization has
  // tasks), then what waits for an answer, shown first
  await expect(tile(page, 'answer')).toHaveAttribute('aria-pressed', 'true');
  await expect(titles(page, 'situation:answer')).toHaveText([ASK]);
  const order = (await sections(page)).filter((id) =>
    ['overview', 'home.new', 'attention.group.situation:answer', 'attention.compose', 'home.subscriptions'].includes(
      id,
    ),
  );
  expect(order).toEqual(['overview', 'home.new', 'attention.group.situation:answer']);
  await expect(page.getByTestId('overview').getByTestId('home.subscriptions')).toBeVisible();
  await expect(page.getByTestId('home.new')).toHaveAttribute('data-open', 'false');
  await expect(page.getByTestId('attention.compose')).toHaveCount(0);
  // "New task" opens the composer in place, between the summary and the list
  await page.getByTestId('home.new.toggle').click();
  await expect(page.getByTestId('home.new').getByTestId('attention.compose')).toBeVisible();
  await expect(page.getByTestId('composer.prompt')).toBeVisible();
  await page.getByTestId('home.new.toggle').click();
  await expect(page.getByTestId('attention.compose')).toHaveCount(0);
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
  expect(await layoutProblems(page)).toEqual([]);
  // what the page says at this point, as text (no screenshot, E-46): a figure of the summary its name and its number
  // (the number's accessible name says both), the hint of the shown situation below the heading of its list, and a
  // situation behind "More situations" its number, its name and its hint in one line
  await expect(figure(page, 'answer')).toContainText('Waiting for an answer');
  await expect(tile(page, 'answer')).toHaveAttribute('aria-label', 'Waiting for an answer: 1');
  await expect(page.getByTestId('attention.group.scope')).toHaveText('A question or an approval of the agent');
  await expect(figure(page, 'stuck')).toContainText('Stuck');
  await expect(tile(page, 'stuck')).toHaveAttribute('aria-label', 'Stuck: 1');
  await expect(figure(page, 'result')).toContainText('Result ready');
  const more = page.getByTestId('overview.more.panel').getByRole('listitem');
  await expect(more.filter({ has: tile(page, 'working') })).toContainText('Running');
  await expect(more.filter({ has: tile(page, 'working') })).toContainText('An agent is starting or working');
  await expect(more.filter({ has: tile(page, 'done') })).toContainText('Finished today');
  await expect(more.filter({ has: tile(page, 'done') })).toContainText('Since midnight – not among the open ones');
  await expect(page.getByTestId('overview.total')).toContainText('4 open – across all your organizations');

  // a tile shows exactly its tasks
  await showTile(page, 'stuck');
  await expect(page).toHaveURL(/\?show=stuck$/);
  await expect(titles(page, 'situation:stuck')).toHaveText([CRASH]);
  await expect(page.getByTestId('attention.group.scope')).toHaveText('Failed – somebody has to give it a push');
  await expect(page.getByTestId('attention.group.situation:answer')).toHaveCount(0);
  expect(await layoutProblems(page)).toEqual([]);
  await showTile(page, 'result');
  await expect(titles(page, 'situation:result')).toHaveText([REST]);
  await showTile(page, 'working');
  await expect(titles(page, 'situation:working')).toHaveText([NIGHTLY]);
  // a situation behind "More situations" is shown: that control stays open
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
  // two entries: nothing more to show, so no link to the sub-page of the situation
  await expect(page.getByTestId('attention.overview.show-all')).toHaveCount(0);
  await expect(page.getByTestId('attention.list.load-more')).toHaveCount(0);

  // the sub-page of a situation (`/o/:org/situation?show=…`): the same tasks with a search over their titles and the
  // order by title, and the way back to the start page with the situation shown
  await navigateInApp(page, `/o/${user.org}/situation?show=result`);
  const all = page.getByTestId('home.situation');
  await expect(all.getByTestId('home.situation.title')).toHaveText('Result ready');
  await expect(titles(page, 'situation:result')).toHaveText([NIGHTLY, REST]);
  await all.getByTestId('calm.filter.search').fill('nightly');
  await expect(titles(page, 'situation:result')).toHaveText([NIGHTLY]);
  await all.getByTestId('calm.filter.search').fill('no such title');
  await expect(all.getByTestId('attention.none')).toBeVisible();
  await all.getByTestId('calm.filter.search').fill('');
  await all.getByTestId('home.situation.sort').selectOption('title');
  await expect(page).toHaveURL(/[?&]sort=title(&|$)/);
  await expect(titles(page, 'situation:result')).toHaveText([REST, NIGHTLY]);
  expect(await layoutProblems(page)).toEqual([]);
  await all.getByTestId('home.situation.back').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}\\?show=result$`));
  await expect(tile(page, 'result')).toHaveAttribute('aria-pressed', 'true');
  // back to the first tile: the address names none
  await showTile(page, 'answer');
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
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

test('every card of the start page shows exactly one state in plain words, "Agent is working" only while one works', async ({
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
  await counts(page, { answer: 1, stuck: 1, result: 1, working: 1 }, 0);
  // one organization: the tile and its list count the same, nothing to explain – below the heading of the list stands
  // only what the situation means, without a split over organizations
  await expect(page.getByTestId('attention.group.scope')).toHaveText('A question or an approval of the agent');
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

  // a new task whose agent is still starting reads "Starting", not "Agent is working"
  const starting = await mainSession(await task('Start the deployment'));
  await walk(starting.session_id, START_STEPS);
  await showTile(page, 'working');
  await oneState(page, 'situation:working', 'Start the deployment', 'starting', 'Starting');
});
