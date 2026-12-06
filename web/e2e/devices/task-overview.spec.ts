// Task overview of an organization (KOR-32) against the real hub: the "Tasks" entry directly below Home (sidebar on
// the desktop, bottom bar on the phones), all tasks of the workgroups the user can read newest activity first with
// their workgroup, the filters (workgroup, only mine, title search), a click opens the task, and the empty state says
// how a task is created. Two workgroups with different rights: a member reads "Research" but has no access to
// "Secret" – Secret's tasks never appear, it is not offered as a filter and the browser never requests it.
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { addAuthenticator } from '../helpers/authenticator.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { joinWithCode } from '../helpers/members.ts';
import { phoneShell } from '../helpers/navigation.ts';
import { onboard } from '../helpers/onboard.ts';
import { operation } from '../helpers/operations.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

/** Opens the overview the way a user does: the bottom bar on a phone, else the main navigation. */
async function openTasks(page: Page): Promise<void> {
  const bottom = page.getByTestId('shell.bottom.tasks');
  if (await phoneShell(page)) await bottom.click();
  else await page.getByTestId('shell.nav.tasks').click();
  await expect(page).toHaveURL(/\/o\/[0-9a-f-]{36}\/tasks$/);
  await expect(page.getByTestId('tasks.overview')).toBeVisible();
}

/** Opens `path` with a reload: the identity is locked again and unlocks with the passkey. */
async function visit(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new URL(path, page.url()).toString());
}

test('the overview explains how to create a task, then lists it; Tasks sits directly below Home', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!);
  if (await page.getByTestId('shell.nav').isVisible()) {
    const entries = page.getByTestId('shell.nav').locator('[data-testid^="shell.nav."]');
    await expect(entries.nth(0)).toHaveAttribute('data-testid', 'shell.nav.home');
    await expect(entries.nth(1)).toHaveAttribute('data-testid', 'shell.nav.tasks');
    // Home is the current page only on its own path
    await expect(page.getByTestId('shell.nav.home')).toHaveAttribute('aria-current', 'page');
  }
  await openTasks(page);
  const nav = page.getByTestId('shell.bottom.tasks').or(page.getByTestId('shell.nav.tasks'));
  await expect(nav.filter({ visible: true })).toHaveAttribute('aria-current', 'page');
  const home = page.getByTestId('shell.bottom.home').or(page.getByTestId('shell.nav.home'));
  await expect(home.filter({ visible: true })).not.toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('tasks.empty')).toContainText('To create a task, open Home');
  await page.getByTestId('tasks.overview.create').click();
  await sendPrompt(page, 'Summarize the open invoices');
  await openTasks(page);
  const rows = page.getByTestId('tasks.row');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText(['Summarize the open invoices']);
  await expect(rows.getByTestId('tasks.row.wg')).toHaveText(['Privat Ada Lovelace']);
  // the overview is a link of its own: a reload unlocks again and shows it after the log is verified
  await visit(page, `/o/${user.org}/tasks`);
  await expect(rows.getByTestId('tasks.row.title')).toHaveText(['Summarize the open invoices']);
  await page.getByTestId('tasks.view.board').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/tasks\\?view=board$`));
  const stage = page.getByTestId('tasks.board.stage-select');
  if (await stage.isVisible()) await expect(stage).toHaveValue('working');
  const card = page.getByTestId('tasks.board.card');
  await expect(card.getByTestId('tasks.row.title')).toHaveText(['Summarize the open invoices']);
  await card.getByTestId('tasks.board.card.title').click();
  await page.getByTestId('tasks.preview.modal').getByTestId('tasks.preview.open').click();
  await expect(page.getByTestId('task.title')).toHaveText('Summarize the open invoices');
});

test('a cold board reload puts a real pending question only in Waiting', async ({ page, baseURL }) => {
  test.setTimeout(120_000);
  const user = await freshUser(page, baseURL!);
  const task = await sendPrompt(page, 'Prepare the release notes');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working']);
  await expect.poll(async () => (await mainSession(task)).state, { timeout: 20_000 }).toBe('working');
  await operation(
    main.session_id,
    'human.question',
    { question: 'Which version should the notes cover?' },
    { state: 'succeeded', result: {} },
  );
  await walk(main.session_id, ['idle']);

  // Reload the board directly: this passkey session has never populated Home's per-task attention collection.
  await visit(page, `/o/${user.org}/tasks?view=board`);
  const select = page.getByTestId('tasks.board.stage-select');
  const waiting = page.getByTestId('tasks.board.stage.waiting');
  const card = waiting.locator(`[data-task="${task}"]`);
  await expect(card).toHaveCount(1);
  await card.getByTestId('tasks.board.card.title').click();
  await expect(page.getByTestId('tasks.preview.state')).toHaveAttribute('data-agent', 'question');
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('tasks.preview.modal')).toHaveCount(0);
  if (await select.isVisible()) {
    await select.selectOption('working');
    await expect(page.getByTestId('tasks.board.stage.working').locator(`[data-task="${task}"]`)).toHaveCount(0);
    await select.selectOption('waiting');
    await expect(page.getByTestId('tasks.board.stage.waiting').locator(`[data-task="${task}"]`)).toHaveCount(1);
  } else {
    await expect(page.getByTestId('tasks.board.stage.working').locator(`[data-task="${task}"]`)).toHaveCount(0);
  }
});

test('a member sees the tasks of the workgroups they can read, never those of another one @R-8.4', async ({
  page,
  baseURL,
  newContext,
}) => {
  test.setTimeout(150_000);
  const origin = baseURL!;
  // Ada (an admin at a desktop, also in the phone projects): a private org with a platform device; her first task
  // assigns it to the default workgroup
  const adaPage = await (
    await newContext({ viewport: { width: 1280, height: 720 }, isMobile: false, hasTouch: false })
  ).newPage();
  const ada = await freshUser(adaPage, origin);
  await sendPrompt(adaPage, 'Plan the product launch');
  const adaUser = await PageUser.open(adaPage, ada.recoveryCode);
  await adaPage.getByTestId('shell.nav.members').click();
  await adaPage.getByTestId('members.invite.open').click();
  await adaPage.getByTestId('members.invite.name').fill('Invited person');
  await adaPage.getByTestId('members.invite.submit').click();
  const code = (await adaPage.getByTestId('members.invite.code').textContent())!;
  await adaPage.getByTestId('members.invite.done').click();
  // Bob (this test's page and viewport) joins Ada's org as a member: write in the default workgroup only
  await addAuthenticator(page);
  const bob = await onboard(page, { origin, name: 'Bob Member' });
  const bobUser = await PageUser.open(page, bob.recoveryCode);
  await joinWithCode(bobUser, origin, code, 'Bob Member');
  // Research: Bob may read; Secret: Bob has no access. Both have the device and one task each.
  const research = await adaUser.createWorkgroup(ada.org, 'Research', 'write', {
    readers: [bobUser.userId],
    assignDevices: true,
  });
  const secret = await adaUser.createWorkgroup(ada.org, 'Secret', 'write', { assignDevices: true });
  await adaUser.createTasks(ada.org, secret, ['Salary list of the secret team']);
  await adaUser.createTasks(ada.org, research, ['Market report for Switzerland']);

  const requested: string[] = [];
  page.on('request', (request) => requested.push(new URL(request.url()).pathname));
  await visit(page, `/o/${ada.org}`);
  await sendPrompt(page, 'Weekly report for the team');
  await openTasks(page);
  const rows = page.getByTestId('tasks.row');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([
    'Weekly report for the team',
    'Market report for Switzerland',
    'Plan the product launch',
  ]);
  // Bob is in two organizations (his own and Ada's): the dashboard names the organization of each row (ADR-108); a
  // default workgroup is named like its organization (#334)
  const adaDefault = 'Privat Ada Lovelace · Privat Ada Lovelace';
  await expect(rows.getByTestId('tasks.row.wg')).toHaveText([adaDefault, 'Privat Ada Lovelace · Research', adaDefault]);
  await expect(rows.getByTestId('tasks.row.owner')).toHaveCount(0);
  for (const [title, owner] of [
    ['Weekly report for the team', 'Bob Member'],
    ['Market report for Switzerland', 'Ada Lovelace'],
    ['Plan the product launch', 'Ada Lovelace'],
  ] as const) {
    const row = rows.filter({ hasText: title });
    await row.getByTestId('tasks.row.preview').click();
    await expect(page.getByTestId('tasks.preview').getByTestId('tasks.row.owner')).toHaveText(owner);
    const close = page.getByTestId('tasks.preview.close');
    if (await close.isVisible()) await close.click();
  }
  // Ada's readable workgroups (the route's organization first), then Bob's own; never "Secret"
  await expect(page.getByTestId('tasks.filter.wg').locator('option')).toHaveText([
    'All workgroups',
    adaDefault,
    'Privat Ada Lovelace · Research',
    'Privat Bob Member · Privat Bob Member',
  ]);
  await expect(page.getByTestId('tasks.filter.org').locator('option')).toHaveCount(3);
  expect(requested).toContain(`/v1/workgroups/${research}/tasks`);
  expect(requested.filter((path) => path.includes(secret))).toEqual([]);

  // only mine, the title search and the workgroup filter
  await page.getByTestId('tasks.filter.mine').check();
  await expect(rows.getByTestId('tasks.row.title')).toHaveText(['Weekly report for the team']);
  await page.getByTestId('tasks.filter.mine').uncheck();
  await page.getByTestId('tasks.search').fill('report');
  await expect(rows.getByTestId('tasks.row.title')).toHaveText([
    'Weekly report for the team',
    'Market report for Switzerland',
  ]);
  await page.getByTestId('tasks.filter.wg').selectOption(research);
  await expect(rows.getByTestId('tasks.row.title')).toHaveText(['Market report for Switzerland']);
  await page.getByTestId('tasks.search').fill('launch');
  await expect(page.getByTestId('tasks.empty')).toContainText('No task matches the filters.');
  await page.getByTestId('tasks.filter.reset').click();
  await expect(rows).toHaveCount(3);
  await rows.filter({ hasText: 'Market report' }).getByTestId('tasks.row.preview').click();
  await page.getByTestId('tasks.preview.open').click();
  await expect(page.getByTestId('task.title')).toHaveText('Market report for Switzerland');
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
  // the first page of Research (50 rows) binds: the older task of Default waits until Research's next page is loaded
  await expect(rows).toHaveCount(50);
  await expect(rows.first().getByTestId('tasks.row.title')).toHaveText('Research 55');
  await expect(rows.first().getByTestId('tasks.row.wg')).toHaveText('Research');
  // no infinite scroll (ADR-086 section 1): the next page loads on "Load more"
  await page.getByTestId('tasks.more').click();
  await expect(rows).toHaveCount(56);
  await expect(rows.last().getByTestId('tasks.row.title')).toHaveText('Task 0');
  await expect(rows.last().getByTestId('tasks.row.wg')).toHaveText('Privat Ada Lovelace');
  await expect(page.getByTestId('tasks.more')).toHaveCount(0);
});
