// The head of the task page with the task at a glance (`GET /v1/tasks/{task}/glance`, contracts/changes/TASK-GLANCE.md,
// 06-web.md sections 12.3a and 12.3c) against the real hub with the device double, on the desktop and both phones. The
// pull requests and their stages are the rows the pull reader and the job `glance.stages` would write, seeded by the
// director (`POST /tasks/<id>/glance`, scripts/hub_test_glance.py): no pull request, one open, several, merged on
// develop only, on staging, on production, reverted and every reason of an unknown stage. A new state seeded while the
// page is open shows without a reload (the director publishes the task's frame, as the stage job does). A question and
// an approval of the agent are the most prominent part of the head and are answered right there. Without a glance - the
// suite's hub has the switch `task_glance` on, so the browser is given a failed first read - the page keeps the head of
// before.
import { expect, type Page } from '@playwright/test';
import { directorOrigin } from '../fixtures/env.ts';
import { test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { navigateInApp } from '../helpers/onboard.ts';
import { operation } from '../helpers/operations.ts';
import { freshUser, openChat, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

type Scenario = 'none' | 'open' | 'several' | 'many' | 'develop' | 'staging' | 'production' | 'reverted' | 'unknown';

/** The reasons of an unknown stage the director writes (`REASONS` of scripts/hub_test_glance.py). */
const REASONS = [
  'reader_not_configured',
  'throttled',
  'not_installed',
  'forbidden',
  'compare_failed',
  'merge_commit_unknown',
  'history_rewritten',
  'carrier_unknown',
  'not_checked',
  'base_not_listed',
] as const;

/** The axe finding of the shell's navigation link "Home" while it shows the attention badge (src/ui/shell/Nav.tsx). */
const SHELL_HOME_BADGE = 'label-content-name-mismatch (serious): a[title="Home"]';

/** The director writes the pull requests of `scenario` for `task` and publishes the task's frame. */
async function seed(task: string, scenario: Scenario, reason?: string): Promise<number[]> {
  const response = await fetch(`${directorOrigin()}/tasks/${task}/glance`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ scenario, ...(reason !== undefined && { reason }) }),
  });
  const data = (await response.json()) as { numbers: number[] };
  if (!response.ok) throw new Error(`director glance ${scenario}: ${JSON.stringify(data)}`);
  return data.numbers;
}

/** Opens the task page in the app (no reload: the identity stays unlocked) and waits for the glance. */
async function openTask(page: Page, org: string, task: string): Promise<void> {
  await navigateInApp(page, `/o/${org}/t/${task}`);
  await expect(page.getByTestId('task.screen')).toHaveAttribute('data-glance', 'ready');
  await expect(page.getByTestId('glance')).toBeVisible();
}

/** The task's main session, started and working (as the runner reports it). */
async function working(task: string): Promise<string> {
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working']);
  await expect.poll(async () => (await mainSession(task)).state, { timeout: 20_000 }).toBe('working');
  return main.session_id;
}

/** The main session asks a person with `type` and ends its turn. */
async function ask(session: string, type: 'human.question' | 'human.approval', question: string): Promise<void> {
  await operation(session, type, { question }, { state: 'succeeded', result: {} });
  await walk(session, ['idle']);
}

/** The states of the stages of the pull request `pull`, as `[branch, state]`. */
const stagesOf = async (pull: ReturnType<Page['getByTestId']>) =>
  pull
    .getByTestId('glance.stage')
    .evaluateAll((nodes) =>
      nodes.map((node) => [(node as HTMLElement).dataset.branch, (node as HTMLElement).dataset.state]),
    );

test('the head shows the pull requests and where each change is, and follows a new state without a reload', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(240_000);
  const user = await freshUser(page, baseURL!);
  // the first task from the composer (it gives the workgroup its computer), the others through the API
  const first = await sendPrompt(page, 'Glance none');
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;
  const names = ['none', 'open', 'several', 'develop', 'staging', 'production', 'reverted'] as const;
  const tasks = [
    first,
    ...(await api.createTasks(
      user.org,
      wg,
      names.slice(1).map((name) => `Glance ${name}`),
    )),
  ];
  const task = Object.fromEntries(names.map((name, index) => [name, tasks[index]!])) as Record<
    (typeof names)[number],
    string
  >;
  // each task's session runs (placed on the user's device and working, as the runner reports it)
  for (const name of names) await working(task[name]);
  for (const name of names) await seed(task[name], name);

  // what the task is, its state and figures; no pull request yet
  await openTask(page, user.org, task.none);
  await expect(page.getByTestId('task.title')).toContainText('Glance none');
  await expect(page.getByTestId('glance.key')).toHaveText(/^Task #\d+$/);
  await expect(page.getByTestId('glance.owner')).toHaveText(/^Started by /);
  await expect(page.getByTestId('glance.state.word')).toHaveText('Working');
  await expect(page.getByTestId('glance.facts')).toBeVisible();
  await expect(page.getByTestId('glance.waiting')).toHaveCount(0);
  await expect(page.getByTestId('glance.pulls.count')).toHaveText('none yet');
  await expect(page.getByTestId('glance.pulls.none')).toHaveText('This task has no pull request yet.');
  expect(await layoutProblems(page)).toEqual([]);

  // live: a pull request opened while the page is open shows without a reload
  const [opened] = await seed(task.none, 'open');
  const pull = page.getByTestId('glance.pull');
  await expect(pull).toHaveCount(1, { timeout: 20_000 });
  await expect(pull).toHaveAttribute('data-number', String(opened));
  await expect(page.getByTestId('glance.pulls.count')).toHaveText('1 pull request');
  await expect(page.getByTestId('glance.pulls.none')).toHaveCount(0);

  // one open pull request: Review 1 done on its head, CI running, a conflict; no stages. The tab "Pull requests" does
  // not list it (the director links it in the hub's tables only, no pull-request link), so the card is the one place of
  // its state, conflict state and author (Review 1 of #1245)
  await openTask(page, user.org, task.open);
  const open = page.getByTestId('glance.pull');
  await expect(open).toHaveCount(1);
  await expect(open).toHaveAttribute('data-state', 'open');
  await expect(open.getByTestId('glance.pull.name')).toHaveText(/^dfxswiss\/agent#\d+$/);
  await expect(open.getByTestId('glance.pull.title')).toHaveText('Open change');
  await expect(open.getByTestId('glance.pull.review1')).toHaveText('Review 1 passed');
  await expect(open.getByTestId('glance.pull.review2')).toHaveText('Review 2 not yet');
  await expect(open.getByTestId('glance.pull.ci')).toHaveText('CI running');
  await expect(open).toHaveAttribute('data-tab', 'no');
  await expect(open.getByTestId('glance.pull.mergeable')).toHaveText('Conflict');
  await expect(open.getByTestId('glance.pull.state')).toHaveText('Open');
  await expect(open.getByTestId('glance.pull.author')).toHaveText('by glance-e2e');
  await expect(open.getByTestId('glance.stages')).toHaveCount(0);
  // no model among the figures: its one place is the head of the conversation
  await expect(page.getByTestId('glance.model')).toHaveCount(0);
  // a person links it on the tab "Pull requests": its row there now holds the state, so the card shows it no more
  const number = await open.getAttribute('data-number');
  await navigateInApp(page, `/o/${user.org}/t/${task.open}?tab=pulls`);
  await page.getByTestId('pulls.link.input').fill(`https://github.com/dfxswiss/agent/pull/${number}`);
  await page.getByTestId('pulls.link.submit').click();
  await expect(page.getByTestId('pulls.link.created')).toBeVisible();
  await expect(open).toHaveAttribute('data-tab', 'yes', { timeout: 20_000 });
  await expect(open.getByTestId('glance.pull.state')).toHaveCount(0);
  await expect(open.getByTestId('glance.pull.mergeable')).toHaveCount(0);
  await expect(open.getByTestId('glance.pull.author')).toHaveCount(0);
  await expect(page.getByTestId('pulls.item')).toHaveCount(1);
  expect(await layoutProblems(page)).toEqual([]);
  expect(await layoutProblems(page)).toEqual([]);

  // several: a draft, one ready to merge, a closed one
  await openTask(page, user.org, task.several);
  await expect(page.getByTestId('glance.pulls.count')).toHaveText('3 pull requests');
  const several = page.getByTestId('glance.pull');
  await expect(several).toHaveCount(3);
  expect(await several.evaluateAll((nodes) => nodes.map((node) => (node as HTMLElement).dataset.state).sort())).toEqual(
    ['closed', 'draft', 'open'],
  );
  await expect(page.getByTestId('glance.pull.ready')).toHaveText('Ready to merge');

  // merged on develop only: staging and main outstanding, the open release pull request into staging
  await openTask(page, user.org, task.develop);
  const develop = page.getByTestId('glance.pull');
  await expect(develop).toHaveAttribute('data-state', 'merged');
  expect(await stagesOf(develop)).toEqual([
    ['develop', 'reached'],
    ['staging', 'outstanding'],
    ['main', 'outstanding'],
  ]);
  await expect(develop.getByTestId('glance.stage.release')).toHaveText(/^Release #\d+ open$/);
  await expect(develop.getByTestId('glance.stage').nth(2).getByTestId('glance.stage.none')).toHaveText(
    'No release open',
  );
  // a stage not reached says when the hub last checked it
  await expect(develop.getByTestId('glance.stage.checked')).toHaveCount(2);
  expect(await layoutProblems(page)).toEqual([]);

  // on staging with the merged release, main outstanding
  await openTask(page, user.org, task.staging);
  const staging = page.getByTestId('glance.pull');
  expect(await stagesOf(staging)).toEqual([
    ['develop', 'reached'],
    ['staging', 'reached'],
    ['main', 'outstanding'],
  ]);
  await expect(staging.getByTestId('glance.stage').nth(1).getByTestId('glance.stage.word')).toHaveText('Contained');

  // on production
  await openTask(page, user.org, task.production);
  const production = page.getByTestId('glance.pull');
  expect(await stagesOf(production)).toEqual([
    ['develop', 'reached'],
    ['staging', 'reached'],
    ['main', 'reached'],
  ]);
  await expect(production.getByTestId('glance.stage.word')).toHaveText(['Contained', 'Contained', 'Contained']);

  // reverted: the pull request that took it back
  await openTask(page, user.org, task.reverted);
  const reverted = page.getByTestId('glance.pull.reverted');
  await expect(reverted).toContainText('The change was taken back');
  await expect(reverted.getByTestId('glance.pull.reverted.link')).toHaveText(/^Reverted by #\d+$/);

  // live again: the change of the first task reaches develop while its page is open
  await openTask(page, user.org, task.none);
  await expect(page.getByTestId('glance.pull')).toHaveCount(1);
  await seed(task.none, 'develop');
  await expect(page.getByTestId('glance.pull')).toHaveCount(2, { timeout: 20_000 });
  await expect(page.getByTestId('glance.stages')).toHaveCount(1);
});

test('more than ten pull requests: the head shows ten and "Show all" opens their full list', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(180_000);
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;
  const [task] = await api.createTasks(user.org, wg, ['Glance many']);
  const numbers = await seed(task!, 'many');
  await openTask(page, user.org, task!);
  await expect(page.getByTestId('glance.pulls.count')).toHaveText(`${numbers.length} pull requests`);
  await expect(page.getByTestId('glance.pull')).toHaveCount(10);
  // calm pages C3/C4: a link to the sub-page with its own address, never a disclosure on the landing page
  await expect(page.getByTestId('glance.pulls.more.toggle')).toHaveCount(0);
  const all = page.getByTestId('glance.pulls.overview.show-all');
  await expect(all).toHaveText(`Show all ${numbers.length}`);
  await all.click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/t/${task}/pulls$`));
  const list = page.getByTestId('glance.pulls.page');
  await expect(list).toHaveAttribute('data-calm-page', 'full-list');
  await expect(list.getByTestId('glance.pull')).toHaveCount(numbers.length);
  await expect(page.getByTestId('glance.pulls.page.count')).toHaveAttribute('data-count', String(numbers.length));
  expect(await layoutProblems(page)).toEqual([]);
  // the search over the titles (its text stands in the fragment of the address)
  await page.getByRole('searchbox').fill(`Change 1 of ${numbers.length}`);
  await expect(list.getByTestId('glance.pull')).toHaveCount(1);
  await expect(list.getByTestId('glance.pull')).toHaveAttribute('data-number', String(numbers[0]));
  await page.getByTestId('glance.pulls.page.back').click();
  await expect(page.getByTestId('glance')).toBeVisible();
});

test('an unknown stage names its reason in words', async ({ page, baseURL }) => {
  test.setTimeout(240_000);
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;
  const tasks = await api.createTasks(
    user.org,
    wg,
    REASONS.map((reason) => `Unknown ${reason.replaceAll('_', ' ')}`),
  );
  for (const [index, reason] of REASONS.entries()) await seed(tasks[index]!, 'unknown', reason);
  for (const [index, reason] of REASONS.entries()) {
    await openTask(page, user.org, tasks[index]!);
    const pull = page.getByTestId('glance.pull');
    await expect(pull).toHaveCount(1);
    await expect(pull).toHaveAttribute('data-state', 'merged');
    if (reason === 'base_not_listed') {
      // a base outside the release flow: one unknown stage with the reason
      await expect(pull.getByTestId('glance.stage.reason')).not.toHaveCount(0);
    } else {
      expect((await stagesOf(pull)).slice(1).every(([, state]) => state === 'unknown')).toBe(true);
    }
    for (const text of await pull.getByTestId('glance.stage.reason').allTextContents()) {
      expect(text).not.toBe('');
      expect(text).not.toMatch(/_/);
    }
  }
});

test('a question of the agent is answered right in the head', async ({ page, baseURL }) => {
  test.setTimeout(180_000);
  const user = await freshUser(page, baseURL!);
  const task = await sendPrompt(page, 'Prepare the release notes');
  await ask(await working(task), 'human.question', 'Which version should the notes cover?');
  await openTask(page, user.org, task);
  const card = page.getByTestId('glance.waiting');
  await expect(card).toHaveAttribute('data-action', 'answer');
  await expect(card.getByTestId('glance.waiting.title')).toHaveText('The agent asks a question');
  await expect(card.getByTestId('glance.waiting.person')).toContainText('It waits for you');
  await expect(card.getByTestId('attention.question')).toHaveText('Which version should the notes cover?');
  await expect(page.getByTestId('glance.state.word')).toHaveText('Waiting');
  // the card is the first part below the title, before the state
  const order = await page
    .getByTestId('glance')
    .locator('[data-testid]')
    .evaluateAll((nodes) => nodes.map((node) => (node as HTMLElement).dataset.testid));
  expect(order.indexOf('glance.waiting')).toBeLessThan(order.indexOf('glance.state'));
  // the shell's "Home" link with its attention badge is a finding of the navigation outside this page (attention.spec.ts
  // meets it as well); everything of the page itself is checked
  expect((await layoutProblems(page)).filter((problem) => problem !== SHELL_HOME_BADGE)).toEqual([]);
  await card.getByTestId('attention.answer').fill('Version 2.4');
  await card.getByTestId('attention.answer.send').click();
  // the answer is the task's next prompt; the hub ends the wait and the head follows without a reload
  await expect(page.getByTestId('glance.waiting')).toHaveCount(0, { timeout: 20_000 });
  await openChat(page);
  await expect(page.getByTestId('chat.prompt.text').last()).toHaveText('Version 2.4');
});

test('an approval is given right in the head with exactly "Approved."', async ({ page, baseURL }) => {
  test.setTimeout(180_000);
  const user = await freshUser(page, baseURL!);
  const task = await sendPrompt(page, 'Deploy the website');
  await ask(await working(task), 'human.approval', 'May I deploy version 3 to production?');
  await openTask(page, user.org, task);
  const card = page.getByTestId('glance.waiting');
  await expect(card).toHaveAttribute('data-action', 'approve');
  await expect(card.getByTestId('glance.waiting.title')).toHaveText('The agent asks for an approval');
  await expect(card.getByTestId('attention.question')).toHaveText('May I deploy version 3 to production?');
  await expect(card.getByTestId('attention.decline')).toBeVisible();
  await card.getByTestId('attention.approve').click();
  await expect(page.getByTestId('glance.waiting')).toHaveCount(0, { timeout: 20_000 });
  await openChat(page);
  await expect(page.getByTestId('chat.prompt.text').last()).toHaveText(/^Approved\.$/);
});

test('without a glance the page keeps the head of before', async ({ page, baseURL }) => {
  test.setTimeout(120_000);
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;
  const [task] = await api.createTasks(user.org, wg, ['Without a glance']);
  await seed(task!, 'open');
  let reads = 0;
  await page.route('**/v1/tasks/*/glance', async (route) => {
    reads += 1;
    await route.fulfill({
      status: 503,
      contentType: 'application/json',
      body: JSON.stringify({ error: 'unavailable' }),
    });
  });
  await navigateInApp(page, `/o/${user.org}/t/${task}`);
  await expect(page.getByTestId('task.screen')).toHaveAttribute('data-glance', 'off');
  expect(reads).toBeGreaterThan(0);
  await expect(page.getByTestId('glance')).toHaveCount(0);
  await expect(page.getByTestId('task.title')).toContainText('Without a glance');
  await expect(page.getByTestId('task.state')).toBeVisible();
  // the tab "Details" keeps its fields of before
  await expect(page.getByTestId('task.details.summary')).toBeVisible();
  await expect(page.getByTestId('task.details.title')).toBeVisible();
  expect(await layoutProblems(page)).toEqual([]);
});
