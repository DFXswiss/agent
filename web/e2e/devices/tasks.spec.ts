// Task list of a workgroup (06-web.md section 5.1) against the real hub: newest first with decrypted titles, state
// and last activity; the state filter; endless scrolling over more than one page; a reader sees no composer;
// an unknown workgroup is "not found".
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { scrollToListEnd } from '../helpers/lists.ts';
import { navigateInApp } from '../helpers/onboard.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

/** The second task's row and heading: its handle before its title (work management on in the suite's hub). */
const SECOND = '#2 Second question';

test('lists the tasks newest first with title, state, owner and activity, filters by state', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const first = await sendPrompt(page, 'First question\nwith a second line');
  const session = await mainSession(first);
  await walk(session.session_id, [...START_STEPS, 'working']);
  await page.getByTestId('shell.nav.home').click();
  // the organization has a task now: the composer stands behind "New task with agent" (`sendPrompt` opens it)
  await expect(page.getByTestId('home.new')).toHaveAttribute('data-open', 'false');
  await sendPrompt(page, 'Second question');
  await page.getByTestId('shell.nav.home').click();
  // the default workgroup's task list
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = ((await api.request('GET', `/v1/orgs/${user.org}`)) as { default_wg: string }).default_wg;
  await navigateInApp(page, `/o/${user.org}/w/${wg}`);
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/w/[0-9a-f-]{36}$`));
  const landing = page.url();
  await expect(page.getByTestId('tasks.screen')).toBeVisible();
  await expect(page.getByTestId('tasks.title')).toHaveText('Tasks of Privat Ada Lovelace');
  // the summary of the hub's counters: both tasks
  await expect(page.getByTestId('tasks.summary.figure.total')).toContainText('2');
  // "New task" is one control that opens the composer and "Capture task" (`?new=1` names it in the address)
  await expect(page.getByTestId('tasks.new')).toHaveAttribute('data-open', 'false');
  await expect(page.getByTestId('composer')).toHaveCount(0);
  await page.getByTestId('tasks.new.toggle').click();
  await expect(page).toHaveURL(/\?new=1$/);
  await expect(page.getByTestId('composer')).toBeVisible();
  await expect(page.getByTestId('tickets.capture.open')).toBeVisible();
  await page.getByTestId('tasks.new.toggle').click();
  await expect(page.getByTestId('composer')).toHaveCount(0);
  const rows = page.getByTestId('tasks.row');
  // newest activity first (KOR-32): the working session of the first task may still report activity after the second
  // task was created, so the rows are checked by their title, not by their place (the order has its own tests)
  await expect(rows).toHaveCount(2);
  const firstRow = rows.filter({ hasText: 'First question' });
  const secondRow = rows.filter({ hasText: 'Second question' });
  // the agent of the second task has not started: a start is a wait, never shown as running (ADR-4759)
  await expect(secondRow.getByTestId('tasks.row.state')).toHaveText('Goes on by itself');
  await expect(firstRow.getByTestId('tasks.row.state')).toHaveText('Running');
  // the rows carry the prototype's cells (title, workgroup, state, last activity) and no person
  // (`TaskCardTable`)
  await expect(rows.getByTestId('tasks.row.owner')).toHaveCount(0);
  // the last activity is a relative time without milliseconds; a press on it – it is a button beside the row's link,
  // reachable by keyboard and by touch – shows the exact local time (C7)
  const activity = secondRow.getByTestId('tasks.row.activity');
  const exactTime = activity.getByTestId('tasks.row.activity.toggle');
  await expect(exactTime).toHaveText(/^(now|\d+ min ago)$/);
  await expect(activity.locator('time')).toHaveAttribute('datetime', /^\d{4}-\d{2}-\d{2}T/);
  await expect(secondRow.locator('a button')).toHaveCount(0);
  const box = (await exactTime.boundingBox())!;
  expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44);
  await exactTime.focus();
  await page.keyboard.press('Enter');
  await expect(activity.getByTestId('tasks.row.activity.exact')).toHaveText(/^\d{2}\/\d{2}\/\d{4}, \d{2}:\d{2}$/);
  await expect(page).toHaveURL(landing);
  await page.keyboard.press('Enter');
  await expect(activity.getByTestId('tasks.row.activity.exact')).toBeHidden();
  // the title stands once in a row: the agent's automatic name is not repeated; the suite's hub has work management
  // on, so the handle stands before the title and the agent's label leaves its own `#2` out - the number is shown once
  // (06-web.md section 12.3a, "The part that names a task")
  await expect(secondRow.getByTestId('tasks.row.title')).toHaveText(SECOND);
  await expect(secondRow.getByTestId('tasks.row.key')).toHaveText('#2');
  await expect(secondRow.getByTestId('tasks.row.key')).toHaveAttribute('data-kind', 'handle');
  await expect(secondRow.getByTestId('tasks.row.agent.name')).toHaveCount(0);
  await expect(secondRow.getByTestId('tasks.row.agent.handle')).toHaveCount(0);
  // ten tasks or fewer: the landing page shows them all, so no "Show all {n}" - the plain link leads to the full list
  await expect(page.getByTestId('tasks.summary.show-all')).toHaveCount(0);
  await expect(page.getByTestId('tasks.summary.remainder')).toHaveText('Show all tasks');
  await expect(page.getByTestId('tasks.summary.remainder')).toHaveAttribute('href', /\/all$/);
  // the full list of the workgroup (a link of its own: a reload unlocks again) holds the filters
  await page.goto(`${new URL(landing).pathname}/all`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('tasks.all')).toBeVisible();
  await expect(page.getByTestId('tasks.all.title')).toHaveText('All tasks of Privat Ada Lovelace');
  await expect(rows).toHaveCount(2);
  const state = page.locator('[data-testid="calm.filter.select"][data-key="state"]');
  await state.selectOption('working');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText(['#1 First question']);
  await state.selectOption('closed');
  await expect(page.getByTestId('tasks.empty')).toBeVisible();
  // "Reset" of the bar clears the state filter
  await expect(page).toHaveURL(/\/all\?state=closed$/);
  await page.getByTestId('calm.filter.reset').click();
  await expect(state).toHaveValue('');
  await expect(rows).toHaveCount(2);
  await expect(page).toHaveURL(/\/all$/);
  // the order of the list, kept in the address (`?sort=`); the latest activity is the default and names no parameter
  const sort = page.getByTestId('tasks.all.sort');
  await expect(sort).toHaveValue('activity');
  await sort.selectOption('created');
  await expect(page).toHaveURL(/\/all\?sort=created$/);
  await expect(rows).toHaveCount(2);
  await sort.selectOption('activity');
  await expect(page).toHaveURL(/\/all$/);
  // back to the landing page of the workgroup
  await page.getByTestId('tasks.all.back').click();
  await expect(page).toHaveURL(landing);
  await expect(page.getByTestId('tasks.screen')).toBeVisible();
  // a row shows its task in the preview (beside the table from 1100 px, its dialog below), whose "Open task" leads to it
  await secondRow.getByTestId('tasks.row.select').click();
  await page.getByTestId('tasks.preview.open').click();
  await expect(page.getByTestId('task.title')).toHaveText(SECOND);
});

test('loads the next page when the end of the list becomes visible', async ({ page, baseURL }) => {
  test.setTimeout(90_000);
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  await sendPrompt(page, 'Task 0');
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = ((await api.request('GET', `/v1/orgs/${user.org}`)) as { default_wg: string }).default_wg;
  await api.createTasks(
    user.org,
    wg,
    Array.from({ length: 55 }, (_, index) => `Task ${index + 1}`),
  );
  await page.goto(`/o/${user.org}/w/${wg}`);
  await page.getByTestId('login.submit').click();
  const rows = page.getByTestId('tasks.row');
  // the landing page: the ten tasks with the newest activity, no paging, and the way to all of them with the hub's
  // number
  await expect(rows).toHaveCount(10);
  await expect(rows.first().getByTestId('tasks.row.title')).toHaveText('#56 Task 55');
  await expect(page.getByTestId('tasks.more')).toHaveCount(0);
  await expect(page.getByTestId('tasks.summary.show-all')).toHaveAttribute('data-total', '56');
  await expect(page.getByTestId('tasks.summary.show-all')).toHaveText('Show all 56');
  await page.getByTestId('tasks.summary.show-all').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/w/${wg}/all$`));
  await expect(page.getByTestId('tasks.all')).toBeVisible();
  await expect(rows).toHaveCount(50);
  await expect(rows.first().getByTestId('tasks.row.title')).toHaveText('#56 Task 55');
  // the next page comes by itself at the end of the list, without a control for it
  await expect(page.getByTestId('tasks.more')).toHaveCount(0);
  await scrollToListEnd(page.locator('body'), 'tasks.list', 'older');
  await expect(rows).toHaveCount(56);
  await expect(rows.last().getByTestId('tasks.row.title')).toHaveText('#1 Task 0');
  await expect(page.getByTestId('tasks.list.older')).toHaveCount(0);
});

test('a reader of a workgroup sees its tasks but no composer; an unknown workgroup is not found', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  const readOnly = await api.createWorkgroup(user.org, 'Readers', 'read');
  await page.goto(`/o/${user.org}/w/${readOnly}`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('tasks.title')).toHaveText('Tasks of Readers');
  await expect(page.getByTestId('tasks.empty')).toBeVisible();
  // no "New task" (the composer and "Capture task") and no "Optimize processes" for a reader
  await expect(page.getByTestId('tasks.new')).toHaveCount(0);
  await expect(page.getByTestId('tasks.analysis')).toHaveCount(0);
  await expect(page.getByTestId('composer')).toHaveCount(0);
  await page.goto(`/o/${user.org}/w/0190f000-0000-7000-8000-000000000000`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('tasks.not-found')).toBeVisible();
});
