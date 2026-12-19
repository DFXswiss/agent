// Task overview of an organization (KOR-32) against the real hub: the "Tasks" entry directly below Home (sidebar on
// the desktop, bottom bar on the phones), all tasks of the workgroups the user can read newest activity first with
// their workgroup, the filters (workgroup, "My tasks" by the hub, title search), a click opens the task, and the empty state says
// how a task is created. Two workgroups with different rights: a member reads "Research" but has no access to
// "Secret" – Secret's tasks never appear, it is not offered as a filter and the browser never requests it.
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { addAuthenticator } from '../helpers/authenticator.ts';
import { joinWithCode } from '../helpers/members.ts';
import { onboard } from '../helpers/onboard.ts';
import { closeMoreFilters, freshUser, openMoreFilters, sendPrompt } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';
import { openPage } from '../helpers/nav.ts';

/**
 * Opens "Tasks" the way a user does: the bottom bar on a phone, else the main navigation. It is the calm landing page
 * of the tasks (ADR-796): the summary and the first ten tasks.
 */
async function openTasks(page: Page): Promise<void> {
  const bottom = page.getByTestId('shell.bottom.tasks');
  if (await bottom.isVisible()) await bottom.click();
  else await openPage(page, 'tasks');
  await expect(page).toHaveURL(/\/o\/[0-9a-f-]{36}\/tasks$/);
  await expect(page.getByTestId('tasks.landing')).toBeVisible();
}

/** From the landing page to the full list with every filter, the table and the board: the figure "All tasks". */
async function openAll(page: Page): Promise<void> {
  await page.getByTestId('tasks.summary.link.total').click();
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

async function showBoardCard(page: Page, title: string, column: 'waiting' | 'working' | 'no_agent' | 'closed') {
  const chooser = page.getByRole('group', { name: 'Board column' });
  const phone = page.viewportSize()!.width < 861;
  if (phone) {
    await expect(chooser).toBeVisible();
    const labels = {
      waiting: /^Decision \(/,
      working: /^Running \(/,
      no_agent: /^No agent \(/,
      closed: /^Done \(/,
    } as const;
    await chooser.getByRole('button', { name: labels[column] }).click();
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
  await expect(page.getByTestId('tasks.empty')).toContainText('To create a task, open Home');
  await page.getByTestId('tasks.overview.create').click();
  await sendPrompt(page, 'Summarize the open invoices');
  await openTasks(page);
  const rows = page.getByTestId('tasks.row');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([INVOICES]);
  await expect(rows.getByTestId('tasks.row.wg')).toHaveText(['Privat Ada Lovelace']);
  await expect(page.getByTestId('tasks.summary.link.total')).toHaveText('1');
  // the full list shows the same row and leads back to the landing page
  await openAll(page);
  await expect(page.getByTestId('tasks.overview.title')).toHaveText('All tasks');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([INVOICES]);
  await expect(rows.getByTestId('tasks.row.wg')).toHaveText(['Privat Ada Lovelace']);
  await page.getByTestId('tasks.overview.back').click();
  await expect(page.getByTestId('tasks.landing')).toBeVisible();
  // the overview is a link of its own: a reload unlocks again and shows it after the log is verified
  await visit(page, `/o/${user.org}/tasks`);
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([INVOICES]);
  // the row's link, as a person taps it: a row below the fold renders its content (`content-visibility: auto`) only
  // once scrolled into view, and a click on the bare row before that follows no link (the controls of ADR-455 put the
  // first row below the fold of a phone)
  await rows.first().getByRole('link').first().click();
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
  // Bob is in two organizations (his own and Ada's): the dashboard names the organization of each row (ADR-108); a
  // default workgroup is named like its organization (#334)
  const adaDefault = 'Privat Ada Lovelace · Privat Ada Lovelace';
  await expect(rows.getByTestId('tasks.row.wg')).toHaveText([adaDefault, 'Privat Ada Lovelace · Research', adaDefault]);
  await expect(rows.getByTestId('tasks.row.owner')).toHaveText([bobName, 'Ada Lovelace', 'Ada Lovelace']);
  // Ada's readable workgroups (the route's organization first), then Bob's own; never "Secret" (the filters by
  // organization and workgroup stand behind "More filters")
  await openMoreFilters(page);
  await expect(page.getByTestId('tasks.filter.wg').locator('option')).toHaveText([
    'All workgroups',
    adaDefault,
    'Privat Ada Lovelace · Research',
    `Privat ${bobName} · Privat ${bobName}`,
  ]);
  await expect(page.getByTestId('tasks.filter.org').locator('option')).toHaveCount(3);
  expect(requested).toContain(`/v1/workgroups/${research}/tasks`);
  expect(requested.filter((path) => path.includes(secret))).toEqual([]);

  // "My tasks": the first filter behind "More filters" narrows the dashboard to the tasks Bob created or is assigned
  // to - the hub's list and the hub's counters of the same set, beside the filter; then the title search and the
  // workgroup filter
  const mine = page.locator('[data-testid="calm.filter.select"][data-key="mine"]');
  const mineChip = page.locator('[data-testid="calm.filter.chip"][data-key="mine"]');
  await expect(page.getByTestId('tasks.filter.mine')).toHaveCount(0);
  await expect(page.getByTestId('calm.filter.sheet').getByTestId('calm.filter.select').first()).toHaveAttribute(
    'data-key',
    'mine',
  );
  await expect(mine).toHaveValue('');
  expect((await mine.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  const listed: string[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (/\/v1\/workgroups\/[0-9a-f-]{36}\/tasks$/.test(url.pathname)) listed.push(url.search);
  });
  await mine.selectOption({ label: 'My tasks' });
  await expect(mine).toHaveValue('1');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([WEEKLY]);
  await expect(page).toHaveURL(/\/tasks\/all\?filters=1&mine=1$/);
  expect(listed.length).toBeGreaterThan(0);
  expect(listed.every((query) => new URLSearchParams(query).get('mine') === '1')).toBe(true);
  // the request names no person: the hub knows the reader from the signed request
  expect(listed.some((query) => query.includes(bobUser.userId))).toBe(false);
  // the counters per status of the reader's tasks are the ones behind "More filters", where the filter stands: the
  // page has no second row of figures
  await expect(page.getByTestId('dashboard.counts')).toHaveCount(1);
  await expect(page.getByTestId('dashboard.counts.own')).toHaveCount(0);
  const own = page.getByTestId('calm.filter.sheet').getByTestId('dashboard.counts');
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
  // the filter is a chip of the bar, and "More filters" counts it
  await closeMoreFilters(page);
  await expect(mineChip).toContainText('My tasks');
  await expect(page.getByTestId('calm.filter.more')).toHaveText('More filters (1 active)');
  await expect(page).toHaveURL(/\/tasks\/all\?mine=1$/);
  // a reload of the address keeps the choice
  await page.goto(`/o/${ada.org}/tasks/all?mine=1`);
  await page.getByTestId('login.submit').click();
  await expect(mineChip).toBeVisible();
  await expect(rows).toHaveCount(2);
  // a link of before the full list had its own address leads there
  await page.goto(`/o/${ada.org}/tasks?mine=1`);
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(/\/tasks\/all\?mine=1$/);
  await expect(mineChip).toBeVisible();
  await expect(rows).toHaveCount(2);
  // the same filter in the board and the table
  for (const mode of ['board', 'table', 'list'] as const) {
    await page.getByTestId(`tasks.mode.${mode}`).click();
    await expect(page.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', mode);
    await expect(mineChip).toHaveCount(1);
    await expect(page.getByTestId('dashboard.counts.own')).toHaveCount(0);
  }
  await expect(rows).toHaveCount(2);
  // its chip removes it
  await mineChip.click();
  await expect(page).toHaveURL(/\/tasks\/all$/);
  await expect(mineChip).toHaveCount(0);
  await expect(rows).toHaveCount(3);
  await page.getByTestId('calm.filter.search').fill('report');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([MARKET, WEEKLY]);
  await openMoreFilters(page);
  await page.getByTestId('tasks.filter.wg').selectOption(research);
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([MARKET]);
  await closeMoreFilters(page);
  // the workgroup filter behind "More filters" is counted there and named as a chip of the bar above the list
  const workgroupChip = page.locator('[data-testid="calm.filter.chip"][data-key="workgroup"]');
  await expect(page.getByTestId('calm.filter.more')).toHaveText('More filters (1 active)');
  await expect(workgroupChip).toContainText('Privat Ada Lovelace · Research');
  await page.getByTestId('calm.filter.search').fill('launch');
  await expect(page.getByTestId('tasks.empty')).toContainText('No task matches the filters.');
  // the state of the list stands in its address: the workgroup in the query, the search text in the fragment, which
  // a browser never sends; a reload (the identity is locked again and unlocks with the passkey) shows the same list
  await expect(page).toHaveURL(new RegExp(`[?&]wg=${research}(&|#|$)`));
  await expect(page).toHaveURL(/#q=launch$/);
  expect(new URL(page.url()).search).not.toContain('launch');
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('calm.filter.search')).toHaveValue('launch');
  await expect(workgroupChip).toContainText('Privat Ada Lovelace · Research');
  await expect(page.getByTestId('tasks.empty')).toContainText('No task matches the filters.');
  // the one "Reset" of the bar clears the search and every filter
  await expect(page.getByTestId('calm.filter.reset')).toHaveCount(1);
  await page.getByTestId('calm.filter.reset').click();
  await expect(rows).toHaveCount(3);
  await expect(page.getByTestId('calm.filter.search')).toHaveValue('');
  await expect(page.getByTestId('calm.filter.chip')).toHaveCount(0);
  await expect(page.getByTestId('calm.filter.more')).toHaveText('More filters');
  await expect(page).not.toHaveURL(/[?&]wg=|#q=/);
  await page.getByTestId('tickets.capture.open').click();
  await page.getByTestId('tickets.capture.title').fill(longTitle);
  // a task without an agent (the board's column "No agent"): the form preselects the organization's handling once
  // read, by default "One session", which starts one (ADR-1012 section 4); a to-do is the person's choice
  await page.getByTestId('tickets.capture.handling.todo').check();
  await page.getByTestId('tickets.capture.submit').click();
  await expect(page.getByTestId('tickets.capture.done')).toBeVisible();
  await expect(rows).toHaveCount(4);
  await page.getByTestId('tasks.mode.board').click();
  const columns = [
    ['waiting', 'Needs a decision'],
    ['working', 'Running'],
    ['no_agent', 'No agent'],
    ['closed', 'Completed'],
  ] as const;
  const chooser = page.getByRole('group', { name: 'Board column' });
  const phone = page.viewportSize()!.width < 861;
  if (phone) {
    await expect(chooser).toBeVisible();
    const buttons = chooser.getByRole('button');
    for (let index = 0; index < columns.length; index += 1) {
      await buttons.nth(index).click();
      const [id, label] = columns[index]!;
      const column = page.getByTestId(`tasks.board.column.${id}`);
      await expect(column).toBeVisible();
      await expect(column.getByRole('heading')).toContainText(label);
    }
  } else {
    await expect(chooser).toBeHidden();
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
    .getByTestId('tasks.board.column.no_agent')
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
    const card = await showBoardCard(page, longTitle, 'no_agent');
    await expect(card).toBeVisible();
    expect(await card.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
  }
  const marketCard = await showBoardCard(page, 'Market report for Switzerland', 'working');
  await expect(marketCard).toBeVisible();
  await marketCard.click();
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
  // the landing page shows the ten tasks with the newest activity and the way to all of them, with the hub's number
  await expect(rows).toHaveCount(10);
  await expect(rows.first().getByTestId('tasks.row.title')).toHaveText('#56 Research 55');
  await expect(page.getByTestId('tasks.more')).toHaveCount(0);
  await expect(page.getByTestId('tasks.summary.show-all')).toHaveAttribute('data-total', '56');
  await page.getByTestId('tasks.summary.show-all').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/tasks/all$`));
  // the first page of Research (50 rows) binds: the older task of Default waits until Research's next page is loaded
  await expect(rows).toHaveCount(50);
  await expect(rows.first().getByTestId('tasks.row.title')).toHaveText('#56 Research 55');
  await expect(rows.first().getByTestId('tasks.row.wg')).toHaveText('Research');
  // no infinite scroll (ADR-086 section 1): the next page loads on "Load more"
  await page.getByTestId('tasks.more').click();
  await expect(rows).toHaveCount(56);
  await expect(rows.last().getByTestId('tasks.row.title')).toHaveText('#1 Task 0');
  await expect(rows.last().getByTestId('tasks.row.wg')).toHaveText('Privat Ada Lovelace');
  await expect(page.getByTestId('tasks.more')).toHaveCount(0);
});
