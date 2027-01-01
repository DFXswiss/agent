// Task overview of an organization (KOR-32) against the real hub: the "Tasks" entry directly below Home (sidebar on
// the desktop, bottom bar on the phones), all tasks of the workgroups the user can read newest activity first with
// their workgroup, the filters (workgroup, "My tasks" by the hub, title search), a click opens the task, and the empty state says
// how a task is created. Two workgroups with different rights: a member reads "Research" but has no access to
// "Secret" – Secret's tasks never appear, it is not offered as a filter and the browser never requests it.
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { addAuthenticator } from '../helpers/authenticator.ts';
import { scrollToListEnd } from '../helpers/lists.ts';
import { joinWithCode } from '../helpers/members.ts';
import { navigateInApp, onboard } from '../helpers/onboard.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { closeMoreFilters, freshUser, openMoreFilters, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';
import { openPage } from '../helpers/nav.ts';
import { explained } from '../helpers/explained';

/**
 * Opens "Tasks" the way a user does: the bottom bar on a phone, else the main navigation. Since the DFX Work design
 * (#1608) it is the one task page with the full list and every filter (`OverviewScreen`), no landing page with a
 * summary and the first ten tasks before it.
 */
async function openTasks(page: Page): Promise<void> {
  const bottom = page.getByTestId('shell.bottom.tasks');
  if (await bottom.isVisible()) await bottom.click();
  else await openPage(page, 'tasks');
  await expect(page).toHaveURL(/\/o\/[0-9a-f-]{36}\/tasks$/);
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
}

/** The address of the full list of before (`/o/:org/tasks/all`), which shows the same page. */
async function openAll(page: Page): Promise<void> {
  const org = /\/o\/([0-9a-f-]{36})/.exec(page.url())![1]!;
  await navigateInApp(page, `/o/${org}/tasks/all`);
  await expect(page).toHaveURL(/\/o\/[0-9a-f-]{36}\/tasks\/all$/);
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
}

/** Opens `path` with a reload: the identity is locked again and unlocks with the passkey. */
async function visit(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new RegExp(`${path}$`));
}

// The rows and the task page name a task by its handle before its title: the suite's hub has work management on
// (06-web.md section 12.3a, "The part that names a task"). The handles count per organization in creation order.
const INVOICES = '#1 Summarize the open invoices';
const LAUNCH = '#1 Plan the product launch';
const MARKET = '#3 Market report for Switzerland';
const WEEKLY = '#4 Weekly report for the team';

/** The board's columns: the seven states of the DFX Work design (#1608, ADR-4759, `WORK_STATES`) with their words. */
const BOARD = [
  ['merge', 'Waiting for merge'],
  ['waiting', 'Waiting'],
  ['working', 'Running'],
  ['pending', 'Goes on by itself'],
  ['unknown', 'Not known'],
  ['noagent', 'No agent'],
  ['done', 'Finished'],
] as const;
type BoardColumn = (typeof BOARD)[number][0];

async function showBoardCard(page: Page, title: string, column: BoardColumn) {
  const chooser = page.getByRole('group', { name: 'Board column' });
  // the chooser stands below `md` (768 px)
  const phone = page.viewportSize()!.width < 768;
  if (phone) {
    await expect(chooser).toBeVisible();
    const label = BOARD.find(([id]) => id === column)![1];
    await chooser.getByRole('button', { name: label, exact: true }).click();
  } else {
    await expect(chooser).toBeHidden();
  }
  return page.getByTestId(`tasks.board.column.${column}`).getByTestId('tasks.board.card').filter({ hasText: title });
}

test('the overview explains how to create a task, then lists it; Tasks sits directly below Home', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!);
  if (await page.getByTestId('shell.nav').isVisible()) {
    // the entries are the links of the navigation: `[data-testid^="shell.nav."]` would also match the parts inside a
    // link (`shell.nav.<id>.anchor`, `.badges`, `.label`)
    const entries = page.getByTestId('shell.nav').getByRole('link');
    await expect(entries.nth(0)).toHaveAttribute('data-testid', 'shell.nav.home');
    await expect(entries.nth(1)).toHaveAttribute('data-testid', 'shell.nav.work');
    // Home is the current page only on its own path
    await expect(page.getByTestId('shell.nav.home')).toHaveAttribute('aria-current', 'page');
  }
  await openTasks(page);
  const nav = page.getByTestId('shell.bottom.tasks').or(page.getByTestId('shell.nav.work'));
  await expect(nav.filter({ visible: true })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('shell.nav.home')).not.toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('tasks.empty')).toContainText('There are no tasks yet.');
  expect(await explained(page, 'tasks.overview.info')).toContain('To create a task, open Home');
  await page.getByTestId('tasks.overview.create').click();
  await sendPrompt(page, 'Summarize the open invoices');
  await openTasks(page);
  const rows = page.getByTestId('tasks.row');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([INVOICES]);
  await expect(rows.getByTestId('tasks.row.wg')).toHaveText(['Privat Ada Lovelace']);
  // the address of the full list of before shows the same page and row
  await openAll(page);
  await expect(page.getByTestId('tasks.overview').getByRole('heading', { level: 1 })).toHaveText('Tasks');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([INVOICES]);
  await expect(rows.getByTestId('tasks.row.wg')).toHaveText(['Privat Ada Lovelace']);
  // the overview is a link of its own: a reload unlocks again and shows it after the log is verified
  await visit(page, `/o/${user.org}/tasks`);
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([INVOICES]);
  // the row's title as a person taps it: on the Tasks page it shows the task in the preview (beside the table from
  // 1100 px, else its dialog), whose "Open task" leads to the task (the card table of the DFX Work design, #1608)
  await rows.first().getByTestId('tasks.row.select').click();
  await page.getByTestId('tasks.preview.open').click();
  await expect(page.getByTestId('task.title')).toHaveText(INVOICES);
});

test('a member sees the tasks of the workgroups they can read, never those of another one @R-8.4', async ({
  page,
  baseURL,
  newContext,
}) => {
  test.setTimeout(150_000);
  const origin = baseURL!;
  // The hub caps "Privat <display name>" at 80 characters; this keeps the derived name long without truncating it.
  const bobName = `Bob${'M'.repeat(70)}`;
  const longTitle = `Weeklyreport${'X'.repeat(108)}`;
  // Ada (an admin at a desktop, also in the phone projects): a private org with a platform device; her first task
  // assigns it to the default workgroup
  const adaPage = await (
    await newContext({ viewport: { width: 1280, height: 720 }, isMobile: false, hasTouch: false })
  ).newPage();
  const ada = await freshUser(adaPage, origin);
  await sendPrompt(adaPage, 'Plan the product launch');
  const adaUser = await PageUser.open(adaPage, ada.recoveryCode);
  await openPage(adaPage, 'members');
  await adaPage.getByTestId('members.invite.open').click();
  await adaPage.getByTestId('members.invite.name').fill('Invited person');
  await adaPage.getByTestId('members.invite.submit').click();
  const code = (await adaPage.getByTestId('members.invite.code').textContent())!;
  await adaPage.getByTestId('members.invite.done').click();
  // Bob (this test's page and viewport) joins Ada's org as a member: write in the default workgroup only
  await addAuthenticator(page);
  const bob = await onboard(page, { origin, name: bobName });
  const bobUser = await PageUser.open(page, bob.recoveryCode);
  await joinWithCode(bobUser, origin, code, bobName);
  // Research: Bob may read; Secret: Bob has no access. Both have the device and one task each.
  const research = await adaUser.createWorkgroup(ada.org, 'Research', 'write', {
    readers: [bobUser.userId],
    assignDevices: true,
  });
  const secret = await adaUser.createWorkgroup(ada.org, 'Secret', 'write', { assignDevices: true });
  await adaUser.createTasks(ada.org, secret, ['Salary list of the secret team']);
  const [market] = await adaUser.createTasks(ada.org, research, ['Market report for Switzerland']);

  const requested: string[] = [];
  page.on('request', (request) => requested.push(new URL(request.url()).pathname));
  await visit(page, `/o/${ada.org}`);
  // Ada's organization has tasks: the composer of the start page stands behind "New task" (`sendPrompt` opens it)
  await sendPrompt(page, 'Weekly report for the team');
  await openTasks(page);
  const rows = page.getByTestId('tasks.row');
  // Ada's prompt #1, the secret task #2 (never listed), the market report #3, Bob's prompt #4
  const titles = [WEEKLY, MARKET, LAUNCH];
  // the landing page lists the readable tasks only, and so does the full list
  await expect(rows.getByTestId('tasks.row.title')).toHaveText(titles);
  await openAll(page);
  await expect(rows.getByTestId('tasks.row.title')).toHaveText(titles);
  // Bob is in two organizations (his own and Ada's): the row names the workgroup alone, the prototype's column, and the
  // organization of a list of several stands in the preview (the card table of the DFX Work design, #1608; ADR-108); a
  // default workgroup is named like its organization (#334)
  const adaDefault = 'Privat Ada Lovelace · Privat Ada Lovelace';
  await expect(rows.getByTestId('tasks.row.wg')).toHaveText(['Privat Ada Lovelace', 'Research', 'Privat Ada Lovelace']);
  // the card table has exactly the prototype's cells (`TaskCardTable`, #1608): no owner
  await expect(rows.getByTestId('tasks.row.owner')).toHaveCount(0);
  // the filter card of the DFX Work design (#1608): Ada's readable workgroups (the route's organization first), then
  // Bob's own; never "Secret"; the organizations behind "More filters and counts"
  const workgroups = page.getByTestId('tasks.filter.wg');
  await expect(workgroups.locator('option')).toHaveText([
    'All',
    adaDefault,
    'Privat Ada Lovelace · Research',
    `Privat ${bobName} · Privat ${bobName}`,
  ]);
  await openMoreFilters(page);
  await expect(page.getByTestId('tasks.filter.org').locator('option')).toHaveCount(3);
  await closeMoreFilters(page);
  expect(requested).toContain(`/v1/workgroups/${research}/tasks`);
  expect(requested.filter((path) => path.includes(secret))).toEqual([]);

  // "Only my tasks" of the filter card narrows the dashboard to the tasks Bob created or is assigned to - the hub's
  // list and the hub's counters of the same set; then the title search and the workgroup filter
  const mine = page.getByTestId('tasks.filter.mine');
  await expect(mine).not.toBeChecked();
  const listed: string[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (/\/v1\/workgroups\/[0-9a-f-]{36}\/tasks$/.test(url.pathname)) listed.push(url.search);
  });
  await mine.check();
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([WEEKLY]);
  await expect(page).toHaveURL(/[?&]mine=1(&|$)/);
  expect(listed.length).toBeGreaterThan(0);
  expect(listed.every((query) => new URLSearchParams(query).get('mine') === '1')).toBe(true);
  // the request names no person: the hub knows the reader from the signed request
  expect(listed.some((query) => query.includes(bobUser.userId))).toBe(false);
  // the counters per status of the reader's tasks stand behind "More filters and counts": the page has no second row
  // of figures
  await openMoreFilters(page);
  await expect(page.getByTestId('dashboard.counts')).toHaveCount(1);
  await expect(page.getByTestId('dashboard.counts.own')).toHaveCount(0);
  const own = page.getByTestId('dashboard.counts');
  await expect(own.getByTestId('dashboard.count.status.inProgress')).toHaveAttribute('data-count', '1');
  await expect(own.getByTestId('dashboard.count.status.todo')).toHaveAttribute('data-count', '0');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  // a task Ada created and assigns to Bob is his as well - in a workgroup he only reads; the list asks the hub again
  // on the task's frame (the change is its latest activity, so it comes first)
  await adaUser.request('PUT', `/v1/tasks/${market}/fields`, { assignee_id: bobUser.userId });
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([MARKET, WEEKLY]);
  await expect(own.getByTestId('dashboard.count.status.inProgress')).toHaveAttribute('data-count', '2');
  // one click on a status filters by it; a second one clears it
  await own.getByTestId('dashboard.count.status.todo').click();
  await expect(page.getByTestId('tasks.empty')).toContainText('No task matches the filters.');
  await own.getByTestId('dashboard.count.status.todo').click();
  await expect(rows).toHaveCount(2);
  await closeMoreFilters(page);
  // a reload of the address keeps the choice
  await page.goto(`/o/${ada.org}/tasks/all?mine=1`);
  await page.getByTestId('login.submit').click();
  await expect(mine).toBeChecked();
  await expect(rows).toHaveCount(2);
  // the address of before the full list had its own one shows the same page with the choice
  await page.goto(`/o/${ada.org}/tasks?mine=1`);
  await page.getByTestId('login.submit').click();
  await expect(mine).toBeChecked();
  await expect(rows).toHaveCount(2);
  // the same filter in the board and the table
  for (const mode of ['board', 'table', 'list'] as const) {
    await page.getByTestId(`tasks.mode.${mode}`).click();
    await expect(page.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', mode);
    await expect(mine).toBeChecked();
    await expect(page.getByTestId('dashboard.counts.own')).toHaveCount(0);
  }
  await expect(rows).toHaveCount(2);
  await mine.uncheck();
  await expect(page).not.toHaveURL(/[?&]mine=/);
  await expect(rows).toHaveCount(3);
  const search = page.getByTestId('tasks.filter.search');
  await search.fill('report');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([MARKET, WEEKLY]);
  await workgroups.selectOption(research);
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([MARKET]);
  await search.fill('launch');
  await expect(page.getByTestId('tasks.empty')).toContainText('No task matches the filters.');
  // the state of the list stands in its address: the workgroup in the query, the search text in the fragment, which
  // a browser never sends; a reload (the identity is locked again and unlocks with the passkey) shows the same list
  await expect(page).toHaveURL(new RegExp(`[?&]wg=${research}(&|#|$)`));
  await expect(page).toHaveURL(/#q=launch$/);
  expect(new URL(page.url()).search).not.toContain('launch');
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(search).toHaveValue('launch');
  await expect(workgroups).toHaveValue(research);
  await expect(page.getByTestId('tasks.empty')).toContainText('No task matches the filters.');
  // the one "Reset" of the filter card clears the search and every filter
  await expect(page.getByTestId('tasks.filter.reset')).toHaveCount(1);
  await page.getByTestId('tasks.filter.reset').click();
  await expect(rows).toHaveCount(3);
  await expect(search).toHaveValue('');
  await expect(workgroups).toHaveValue('');
  await expect(page.getByTestId('tasks.filter.reset')).toHaveCount(0);
  await expect(page).not.toHaveURL(/[?&]wg=|#q=/);
  await page.getByTestId('tickets.capture.open').click();
  await page.getByTestId('tickets.capture.title').fill(longTitle);
  // a task without an agent (the board's column "No agent"): the form preselects the organization's handling once
  // read, by default "One session", which starts one (ADR-1012 section 4); a to-do is the person's choice
  await page.getByTestId('tickets.capture.handling.todo').check();
  await page.getByTestId('tickets.capture.submit').click();
  await expect(page.getByTestId('tickets.capture.done')).toBeVisible();
  await expect(rows).toHaveCount(4);
  // the agent of the market report really works: only such a task stands in the column "Running" (ADR-4759); Bob's own
  // task, whose agent has not started, goes on by itself
  const session = await mainSession(market!);
  await walk(session.session_id, [...START_STEPS, 'working']);
  await expect.poll(async () => (await mainSession(market!)).state, { timeout: 20_000 }).toBe('working');
  await page.getByTestId('tasks.mode.board').click();
  const columns = BOARD;
  const chooser = page.getByRole('group', { name: 'Board column' });
  const phone = page.viewportSize()!.width < 768;
  if (phone) {
    await expect(chooser).toBeVisible();
    const buttons = chooser.getByRole('button');
    await expect(buttons).toHaveText(columns.map(([, label]) => label));
    for (let index = 0; index < columns.length; index += 1) {
      await buttons.nth(index).click();
      const [id, label] = columns[index]!;
      const column = page.getByTestId(`tasks.board.column.${id}`);
      await expect(column).toBeVisible();
      await expect(column.getByRole('heading')).toContainText(label);
    }
  } else {
    await expect(chooser).toBeHidden();
    await expect(page.locator('[data-testid^="tasks.board.column."]')).toHaveCount(columns.length);
    for (const [id, label] of columns) {
      const column = page.getByTestId(`tasks.board.column.${id}`);
      await expect(column).toBeVisible();
      await expect(column.getByRole('heading')).toContainText(label);
    }
  }
  const workingCard = page
    .getByTestId('tasks.board.column.working')
    .getByTestId('tasks.board.card')
    .filter({ hasText: 'Market report for Switzerland' });
  const noAgentCard = page
    .getByTestId('tasks.board.column.noagent')
    .getByTestId('tasks.board.card')
    .filter({ hasText: longTitle });
  if (phone) {
    await chooser.getByRole('button', { name: /Running/ }).click();
    await expect(workingCard).toContainText('Research');
    await chooser.getByRole('button', { name: /No agent/ }).click();
    await expect(noAgentCard).toContainText(longTitle);
  } else {
    await expect(workingCard).toContainText('Research');
    await expect(noAgentCard).toContainText(longTitle);
  }
  for (const width of [360, 861, 1100]) {
    await page.setViewportSize({ width, height: 900 });
    const card = await showBoardCard(page, longTitle, 'noagent');
    await expect(card).toBeVisible();
    expect(await card.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
  }
  const marketCard = await showBoardCard(page, 'Market report for Switzerland', 'working');
  await expect(marketCard).toBeVisible();
  await expect(await showBoardCard(page, 'Weekly report for the team', 'pending')).toBeVisible();
  await marketCard.click();
  // on the board a card opens the task's preview dialog at every width, whose "Open task" leads to it (#1608)
  const dialog = page.getByTestId('tasks.preview-dialog');
  await expect(dialog).toBeVisible();
  await dialog.getByTestId('tasks.preview.open').click();
  await expect(page).toHaveURL(/\?tab=details$/);
  await expect(page.getByTestId('task.title')).toHaveText(MARKET);
  expect(requested.filter((path) => path.includes(secret))).toEqual([]);
});

test('the overview loads the next page across workgroups when the end of the list becomes visible', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(120_000);
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  await sendPrompt(page, 'Task 0');
  const api = await PageUser.open(page, user.recoveryCode);
  const research = await api.createWorkgroup(user.org, 'Research', 'write', { assignDevices: true });
  await api.createTasks(
    user.org,
    research,
    Array.from({ length: 55 }, (_, index) => `Research ${index + 1}`),
  );
  await visit(page, `/o/${user.org}/tasks`);
  const rows = page.getByTestId('tasks.row');
  // "Tasks" is the full list since the DFX Work design (#1608), no landing page of the first ten tasks before it:
  // the first page of Research (50 rows) binds: the older task of Default waits until Research's next page is loaded
  await expect(rows).toHaveCount(50);
  await expect(rows.first().getByTestId('tasks.row.title')).toHaveText('#56 Research 55');
  await expect(rows.first().getByTestId('tasks.row.wg')).toHaveText('Research');
  // the next page comes by itself at the end of the list, without a control for it
  await expect(page.getByTestId('tasks.more')).toHaveCount(0);
  await scrollToListEnd(page.locator('body'), 'tasks.list', 'older');
  await expect(rows).toHaveCount(56);
  await expect(rows.last().getByTestId('tasks.row.title')).toHaveText('#1 Task 0');
  await expect(rows.last().getByTestId('tasks.row.wg')).toHaveText('Privat Ada Lovelace');
  await expect(page.getByTestId('tasks.list.older')).toHaveCount(0);
});
