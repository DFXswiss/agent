// The lists of the one overview of the situations (KOR-39, ADR-076, 06-web.md section 4.0; their sub-page
// `/o/:org/situation`, linked from Home as "Situations") against the real hub and the
// device double, on the desktop and on the phones (`MOBILE_DEVICE_SPECS`): an agent's question waits under "Needs a
// decision" and is answered from the page; an approval with a comment; a missing GitHub connection, a refused action
// and a failed session under their tiles with their next step; the agent tree of a running task; a member never sees a
// task of a workgroup they cannot read, not even in a tile. The hub derives every category; the browser only shows it. The
// `task.attention` notification is not produced here (the device double applies transitions without the hub's
// notification signals); its text and target are covered in `tests/ui/attention.test.tsx`.
import { expect, type Page } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { addAuthenticator } from '../helpers/authenticator.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { openDetail, openSituations, showTile } from '../helpers/home.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { joinWithCode } from '../helpers/members.ts';
import { onboard } from '../helpers/onboard.ts';
import { operation } from '../helpers/operations.ts';
import { childSession, workingChild } from '../helpers/sessions.ts';
import { freshUser, openChat, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';
import { openPage } from '../helpers/nav.ts';

/** Opens the situations the way a user does: Home through the bottom bar on a phone, else the main navigation, then
 *  its link "Situations". */
async function home(page: Page): Promise<void> {
  const bottom = page.getByTestId('shell.bottom.home');
  if (await bottom.isVisible()) await bottom.click();
  else await page.getByTestId('shell.nav.home').click();
  await openSituations(page);
  await expect(page.getByTestId('overview')).toBeVisible();
}

/** Shows the list of one tile of the overview (every tile stands in "More situations", open on the sub-page). */
const show = (
  page: Page,
  tile: 'answer' | 'person' | 'merge' | 'decision' | 'stuck' | 'result' | 'pending' | 'working' | 'done',
): Promise<void> => showTile(page, tile);

const tile = (page: Page, name: string) => page.getByTestId(`overview.count.${name}`);

/** Opens `path` with a reload: the identity is locked again and unlocks with the passkey. */
async function visit(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new RegExp(`${path}$`));
}

/** The task's main session, started and working (as the runner reports it; the director walks in the background). */
async function working(task: string): Promise<string> {
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working']);
  await expect.poll(async () => (await mainSession(task)).state, { timeout: 20_000 }).toBe('working');
  return main.session_id;
}

/** The main session asked a person with `type` before the rule that no session asks (ADR-2911), and ended its turn. */
async function ask(session: string, type: 'human.question' | 'human.approval', question: string): Promise<void> {
  await operation(session, type, { question }, { state: 'succeeded', result: {} });
  await walk(session, ['idle']);
}

/** An entry of the list of a situation (HOT-53: `situation:<tile>`). */
const entryIn = (page: Page, situation: string, title: string) =>
  page.getByTestId(`attention.group.situation:${situation}`).getByTestId('attention.item').filter({ hasText: title });

test('a question waits under "Waiting for an answer" and is answered from the page', async ({ page, baseURL }) => {
  test.setTimeout(120_000);
  const user = await freshUser(page, baseURL!);
  await expect(page.getByTestId('composer.chips')).toBeVisible();
  const task = await sendPrompt(page, 'Prepare the release notes');
  await ask(await working(task), 'human.question', 'Which version should the notes cover?');
  await home(page);
  const entry = entryIn(page, 'answer', 'Prepare the release notes');
  await expect(entry.getByTestId('attention.item.state')).toHaveText('Question for you');
  // the entry is one line: the question, the answer and the other columns of the task are its detail, closed until
  // it is asked for – its control names the next step
  await expect(entry.getByTestId('attention.question')).toHaveCount(0);
  await expect(entry.getByTestId('attention.item.detail.toggle')).toHaveText('Next step');
  await openDetail(entry);
  await expect(entry.getByTestId('attention.question')).toHaveText('Which version should the notes cover?');
  await expect(entry.getByTestId('tasks.row.owner')).toHaveText('Ada Lovelace');
  await expect(tile(page, 'answer')).toHaveAttribute('data-count', '1');
  await expect(page.locator('[data-testid="shell.badge.attention"]:visible')).toHaveAttribute('data-count', '1');
  expect(await layoutProblems(page)).toEqual([]);
  await entry.getByTestId('attention.answer').fill('Version 2.4');
  await entry.getByTestId('attention.answer.send').click();
  // the answer is the task's next prompt: the hub moves the task out of the list and the browser follows its frame
  await expect(page.getByTestId('attention.group.situation:answer').getByTestId('attention.item')).toHaveCount(0);
  await expect(tile(page, 'answer')).toHaveAttribute('data-count', '0');
  await expect(page.getByTestId('shell.badge.attention')).toHaveCount(0);
  await visit(page, `/o/${user.org}/t/${task}`);
  await openChat(page); // the plain link opens "Details" (ADR-105 addendum of 2026-12-02); the prompts are in the chat
  // the chat shows its newest item first (the DFX Work design)
  await expect(page.getByTestId('chat.prompt.text').first()).toHaveText('Version 2.4');
});

test('an approval is given with a comment and starts with exactly "Approved."', async ({ page, baseURL }) => {
  test.setTimeout(120_000);
  const user = await freshUser(page, baseURL!);
  const task = await sendPrompt(page, 'Deploy the website');
  await ask(await working(task), 'human.approval', 'May I deploy version 3 to production?');
  await home(page);
  const entry = entryIn(page, 'answer', 'Deploy the website');
  await expect(entry.getByTestId('attention.item.reason')).toHaveText('The agent asks for your approval');
  await openDetail(entry);
  await expect(entry.getByTestId('attention.question')).toHaveText('May I deploy version 3 to production?');
  await expect(entry.getByTestId('attention.decline')).toBeVisible();
  await entry.getByTestId('attention.comment').fill('Only after 18:00');
  await entry.getByTestId('attention.approve').click();
  await expect(page.getByTestId('attention.group.situation:answer').getByTestId('attention.item')).toHaveCount(0);
  await visit(page, `/o/${user.org}/t/${task}`);
  await openChat(page); // the plain link opens "Details" (ADR-105 addendum of 2026-12-02); the prompts are in the chat
  await expect(page.getByTestId('chat.prompt.text').first()).toHaveText(/^Approved\.\s+Only after 18:00$/);
});

test('a missing connection, a refused action and a failed session show under their tiles with the next step', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(150_000);
  const user = await freshUser(page, baseURL!);
  const first = await sendPrompt(page, 'Open the pull request');
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;
  const [refused, failing] = await api.createTasks(user.org, wg, ['Push the hotfix', 'Build the site']);
  const pr = await working(first);
  await operation(
    pr,
    'github.create_pull_request',
    { repo: 'dfx/agent', head: 'fix-1', base: 'main', title: 'Fix it' },
    { state: 'failed', error: { code: 'github_not_connected', retryable: false } },
  );
  await walk(pr, ['idle']);
  const push = await working(refused!);
  await operation(
    push,
    'github.push',
    { repo: 'dfx/agent', branch: 'main', commit_sha: 'a'.repeat(40) },
    { state: 'failed', error: { code: 'branch_protected', retryable: false } },
  );
  await walk(push, ['idle']);
  const build = await working(failing!);
  // a failure of the session's own work: the platform does not start it again (ADR-371 §1 starts `agent_exited` again
  // by itself), so the task stays failed under "Stuck"
  await walk(build, ['failed'], { reason: 'oom' });
  await home(page);
  await show(page, 'decision');
  const connect = entryIn(page, 'decision', 'Open the pull request');
  await expect(connect.getByTestId('attention.item.reason')).toHaveText('GitHub is not connected');
  await show(page, 'stuck');
  const blocked = entryIn(page, 'stuck', 'Push the hotfix');
  await expect(blocked.getByTestId('attention.item.reason')).toHaveText('An action was refused');
  // a refused action has no other next step than opening the task: its detail (named "Details", not "Next step")
  // holds no action, and the title is the link to the task
  await expect(blocked.getByTestId('attention.item.detail.toggle')).toHaveText('Details');
  await openDetail(blocked);
  await expect(blocked.getByTestId('attention.item.toggle')).toBeVisible();
  await expect(blocked.getByTestId('attention.actions')).toHaveCount(0);
  await expect(blocked.getByTestId('attention.open')).toBeVisible();
  const crashed = entryIn(page, 'stuck', 'Build the site');
  await expect(crashed.getByTestId('attention.item.reason')).toHaveText('The agent stopped with an error');
  await expect(tile(page, 'stuck')).toHaveAttribute('data-count', '2');
  // "Try again" sends the newest prompt again: a new main session starts and the task leaves "Stuck"
  await expect(crashed.getByTestId('attention.item.detail.toggle')).toHaveText('Next step');
  await openDetail(crashed);
  await crashed.getByTestId('attention.retry').click();
  await expect(entryIn(page, 'stuck', 'Build the site')).toHaveCount(0);
  // the new session has not started yet: a start is a wait that ends by itself, never "Running" (ADR-4759)
  await show(page, 'pending');
  await expect(entryIn(page, 'pending', 'Build the site')).toBeVisible();
  await show(page, 'decision');
  await openDetail(connect);
  await connect.getByTestId('attention.connect').click();
  // GitHub is connected on the settings page of the connections (06-web.md section 2.4, #642)
  await expect(page).toHaveURL(/\/settings\/connections$/);
});

test('a running task shows its phase and opens its agent tree with the subagents below their parent', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(120_000);
  await freshUser(page, baseURL!);
  const task = await sendPrompt(page, 'Review the repository');
  const main = await working(task);
  const reviewer = await workingChild(main);
  await childSession(main, { state: 'idle' });
  await workingChild(reviewer);
  await home(page);
  await show(page, 'working');
  const entry = entryIn(page, 'working', 'Review the repository');
  await expect(entry.getByTestId('attention.item.state')).toHaveText('Agent is working');
  await expect(entry.getByTestId('attention.item.since')).toContainText('Running for');
  await expect(entry.getByTestId('attention.tree')).toHaveCount(0);
  // the agent tree is asked for in the entry's detail
  await openDetail(entry);
  await expect(entry.getByTestId('attention.tree')).toHaveCount(0);
  await entry.getByTestId('attention.item.toggle').click();
  const nodes = entry.getByTestId('attention.tree.node');
  await expect(nodes).toHaveCount(4);
  expect(await nodes.evaluateAll((items) => items.map((item) => (item as HTMLElement).dataset.depth))).toEqual([
    '0',
    '1',
    '2',
    '1',
  ]);
  await expect(nodes.getByTestId('attention.tree.state')).toHaveText(['Running', 'Running', 'Running', 'Resting']);
  // the handle: task #1, the first child's first child (ADR-095)
  await expect(nodes.nth(2)).toContainText('Subagent #1.1.1');
  await expect(entry.getByTestId('attention.item.toggle')).toHaveAttribute('aria-expanded', 'true');
});

test('a member never sees a task of a workgroup they cannot read, not even in a counter', async ({
  page,
  baseURL,
  newContext,
}) => {
  test.setTimeout(180_000);
  const origin = baseURL!;
  const adaPage = await (
    await newContext({ viewport: { width: 1280, height: 720 }, isMobile: false, hasTouch: false })
  ).newPage();
  const ada = await freshUser(adaPage, origin);
  await sendPrompt(adaPage, 'Plan the product launch');
  const adaUser = await PageUser.open(adaPage, ada.recoveryCode);
  await openPage(adaPage, 'members');
  await adaPage.getByTestId('members.invite.open').click();
  await adaPage.getByTestId('members.invite.name').fill('Bob Member');
  await adaPage.getByTestId('members.invite.submit').click();
  const code = (await adaPage.getByTestId('members.invite.code').textContent())!;
  await adaPage.getByTestId('members.invite.done').click();
  await addAuthenticator(page);
  const bob = await onboard(page, { origin, name: 'Bob Member' });
  const bobUser = await PageUser.open(page, bob.recoveryCode);
  await joinWithCode(bobUser, origin, code, 'Bob Member');
  const research = await adaUser.createWorkgroup(ada.org, 'Research', 'write', {
    readers: [bobUser.userId],
    assignDevices: true,
  });
  const secret = await adaUser.createWorkgroup(ada.org, 'Secret', 'write', { assignDevices: true });
  const [hidden] = await adaUser.createTasks(ada.org, secret, ['Salary list of the secret team']);
  const [shown] = await adaUser.createTasks(ada.org, research, ['Market report for Switzerland']);
  // both ask a question: only the readable one reaches Bob's view (without controls: Bob only reads Research)
  await ask(await working(hidden!), 'human.question', 'Which salaries?');
  await ask(await working(shown!), 'human.question', 'Which markets?');

  const requested: string[] = [];
  page.on('request', (request) => requested.push(request.url()));
  await visit(page, `/o/${ada.org}/situation`);
  const decisions = page.getByTestId('attention.group.situation:answer').getByTestId('attention.item');
  await expect(decisions).toHaveCount(1);
  // the handle before the title (work management on in the suite's hub, 06-web.md section 12.3a): the organization's
  // third task, after Ada's prompt (#1) and the hidden one (#2) - whose number tells Bob nothing more than its absence
  await expect(decisions.getByTestId('tasks.row.title')).toHaveText('#3 Market report for Switzerland');
  // a reader has no next step: the detail is named "Details" and holds the task's columns without any action
  await expect(decisions.getByTestId('attention.item.detail.toggle')).toHaveText('Details');
  await openDetail(decisions);
  await expect(decisions.getByTestId('tasks.row.wg')).toHaveText('Research');
  await expect(decisions.getByTestId('tasks.row.owner')).toHaveText('Ada Lovelace');
  await expect(decisions.getByTestId('attention.item.toggle')).toBeVisible();
  await expect(decisions.getByTestId('attention.actions')).toHaveCount(0);
  await expect(decisions.getByTestId('attention.open')).toBeVisible();
  // the tile counts only the task Bob reads
  await expect(tile(page, 'answer')).toHaveAttribute('data-count', '1');
  await expect(page.getByText('Salary list of the secret team')).toHaveCount(0);
  expect(requested.filter((url) => url.includes(secret) || url.includes(hidden!))).toEqual([]);
  // Ada sees both, owns both, and may answer
  await home(adaPage);
  await expect(adaPage.getByTestId('attention.group.situation:answer').getByTestId('attention.item')).toHaveCount(2);
  await expect(tile(adaPage, 'answer')).toHaveAttribute('data-count', '2');
  const adaEntries = adaPage.getByTestId('attention.group.situation:answer').getByTestId('attention.item');
  for (const index of [0, 1]) await openDetail(adaEntries.nth(index));
  await expect(adaPage.getByTestId('attention.answer')).toHaveCount(2);
});
