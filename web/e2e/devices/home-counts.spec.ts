// The one overview of all tasks at the start of the DFX Work page content (06-web.md section 4.0,
// `core/attention/tiles.ts`) against the real hub and the device double, on the desktop and on the phones
// (`MOBILE_DEVICE_SPECS`): after the page title it is the first content and the only set of tiles; one tile per
// situation (HOT-53: "Waiting for an
// answer", "Stuck", "Result ready", "Running", …) counts every open task exactly once (the hub reads them from the
// attention records) and they add up to the open tasks; "Finished today" (the tasks closed today) stands beside them;
// a tile shows exactly its tasks in the list right below; then the composer and
// the subscriptions; the tiles and the list follow the live channel without a reload. What the page says is checked as
// text only, never with a screenshot (E-46).
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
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

/** The numbers of the tiles that hold tasks here (the others are 0) and "Finished today"; and their open sum. */
async function counts(
  page: Page,
  numbers: { answer: number; stuck: number; result: number; working: number },
  today: number,
): Promise<void> {
  const wait = { timeout: 20_000 };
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

/** The test IDs of the page's sections in the order they appear. */
const sections = (page: Page) =>
  page
    .getByTestId('home.content')
    .evaluate((node) =>
      [...node.children].map(
        (child) =>
          child
            .querySelector('[data-testid^="attention.group."], [data-testid="subscriptions.card"]')
            ?.getAttribute('data-testid') ??
          child.getAttribute('data-testid') ??
          '',
      ),
    );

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

  // After sign-in the DFX Work page head is first; the overview is the first content and the only set of tiles.
  await page.goto('/app');
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
  expect(
    await page.getByTestId('home.screen').evaluate((node) => node.firstElementChild?.getAttribute('data-testid')),
  ).toBe('home.head');
  expect(
    await page.getByTestId('home.content').evaluate((node) => node.firstElementChild?.getAttribute('data-testid')),
  ).toBe('overview');
  await expect(page.getByTestId('overview')).toBeVisible();
  await counts(page, { answer: 1, stuck: 1, result: 1, working: 1 }, 1);
  await expect(page.getByTestId('attention.counters')).toHaveCount(0);
  // what needs a decision is shown first, right below the tiles; then the composer and the subscriptions
  await expect(tile(page, 'answer')).toHaveAttribute('aria-pressed', 'true');
  await expect(titles(page, 'situation:answer')).toHaveText(['Ask about the release']);
  const order = (await sections(page)).filter((id) =>
    ['overview', 'attention.group.situation:answer', 'attention.compose', 'subscriptions.card'].includes(id),
  );
  expect(order).toEqual(['overview', 'attention.group.situation:answer', 'attention.compose', 'subscriptions.card']);
  expect(await layoutProblems(page)).toEqual([]);
  // what the page says at this point, as text (no screenshot, E-46): each tile its number, its name and its one hint
  await expect(tile(page, 'answer')).toContainText('Waiting for an answer');
  await expect(tile(page, 'answer')).toContainText('A question or an approval of the agent');
  await expect(tile(page, 'stuck')).toContainText('Stuck');
  await expect(tile(page, 'stuck')).toContainText('Failed – somebody has to give it a push');
  await expect(tile(page, 'result')).toContainText('Result ready');
  await expect(tile(page, 'working')).toContainText('Running');
  await expect(tile(page, 'done')).toContainText('Closed since midnight – by a person, the system or the agent');
  await expect(page.getByTestId('overview.total')).toContainText('4 open – across all your organizations');

  // a tile shows exactly its tasks
  await tile(page, 'stuck').click();
  await expect(page).toHaveURL(/\?show=stuck$/);
  await expect(titles(page, 'situation:stuck')).toHaveText(['Crash on start']);
  await expect(page.getByTestId('attention.group.situation:answer')).toHaveCount(0);
  expect(await layoutProblems(page)).toEqual([]);
  await tile(page, 'result').click();
  await expect(titles(page, 'situation:result')).toHaveText(['Rest after the work']);
  await tile(page, 'working').click();
  await expect(titles(page, 'situation:working')).toHaveText(['Run the nightly build']);
  await tile(page, 'done').click();
  await expect(titles(page, 'closed')).toHaveText(['Close the finished task']);

  // live: the running task ends its turn and lies idle – it moves from "Running" to "Result ready" without a reload
  await tile(page, 'working').click();
  await walk(running, ['idle']);
  await counts(page, { answer: 1, stuck: 1, result: 2, working: 0 }, 1);
  await expect(titles(page, 'situation:working')).toHaveCount(0);
  await tile(page, 'result').click();
  await expect(titles(page, 'situation:result')).toHaveText(['Run the nightly build', 'Rest after the work']);
  // back to the first tile: the address names none
  await tile(page, 'answer').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}$`));
  await expect(titles(page, 'situation:answer')).toHaveText(['Ask about the release']);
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
  // one organization: the tile and its list count the same, nothing to explain
  await expect(page.getByTestId('attention.group.scope')).toHaveCount(0);
  await oneState(page, 'situation:answer', 'Ask about the release', 'question', 'Question for you');

  await tile(page, 'result').click();
  await oneState(page, 'situation:result', 'Rest after the work', 'result', 'Result ready – waiting for you');
  await tile(page, 'stuck').click();
  await oneState(page, 'situation:stuck', 'Crash on start', 'failed', 'Failed · The agent stopped with an error');
  // nothing under "Stuck" reads as if an agent worked on it
  const list = page.getByTestId('attention.group.situation:stuck');
  for (const word of ['In progress', 'Begun', 'Agent is working', 'Idle', 'Main agent'])
    await expect(list.getByText(word)).toHaveCount(0);

  await tile(page, 'working').click();
  await oneState(page, 'situation:working', 'Run the nightly build', 'working', 'Agent is working');

  // live: the agent ends its turn – its card leaves "Running" and reads "Result ready" under "Result ready"
  await walk(running, ['idle']);
  await counts(page, { answer: 1, stuck: 1, result: 2, working: 0 }, 0);
  await tile(page, 'result').click();
  await oneState(page, 'situation:result', 'Run the nightly build', 'result', 'Result ready – waiting for you');

  // a new task whose agent is still starting reads "Starting", not "Agent is working"
  const starting = await mainSession(await task('Start the deployment'));
  await walk(starting.session_id, START_STEPS);
  await tile(page, 'working').click();
  await oneState(page, 'situation:working', 'Start the deployment', 'starting', 'Starting');
});
