// Home screen and the first task (06-web.md sections 4.0-4.3) against the real hub and the device double: the first
// task assigns a platform device, chips fill and never send, the workgroup choice lists only writable workgroups. The
// composer stands behind "New task with agent" right below the head (calm pages, ADR-796), open while the organization
// has no task yet; the situations, at their sub-page, have their own spec (`attention.spec.ts`).
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { openSituations, showTile, tileOf } from '../helpers/home.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

test('the first task assigns a platform device and lands on the task page', async ({ page, baseURL }) => {
  const posts: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST') posts.push(new URL(request.url()).pathname);
  });
  const user = await freshUser(page, baseURL!);
  await expect(page.getByTestId('home.screen')).toBeVisible();
  await expect(page.getByTestId('home.org')).toHaveText('Privat Ada Lovelace');
  await expect(page.getByTestId('home.wg')).toHaveValue(/.+/);
  // a new organization: the organization card counts no open task, and "New task with agent" stands open with the
  // suggestions
  await expect(page.getByTestId('home.org-card.open')).toHaveAttribute('data-count', '0');
  await expect(page.getByTestId('home.new')).toHaveAttribute('data-open', 'true');
  await expect(page.getByTestId('home.new.toggle')).toHaveText('New task with agent');
  await expect(page.getByTestId('composer.chips')).toBeVisible();
  const task = await sendPrompt(page, 'What is 2+2?', 'terminal');
  expect(posts).toEqual(expect.arrayContaining([`/v1/orgs/${user.org}/log`, '/v1/wraps', '/v1/tasks']));
  expect(posts.indexOf(`/v1/orgs/${user.org}/log`)).toBeLessThan(posts.indexOf('/v1/tasks'));
  // the heading names the task by its handle before its title (work management on in the suite's hub; 06-web.md
  // section 12.3a), also in the slim bar of "Claude Code"
  await expect(page.getByTestId('task.title')).toHaveText('#1 What is 2+2?');
  // the task opens on "Claude Code" (KONZEPT E-43, E-46): the start as lines of the TUI, the Claude Code input below
  await expect(page.getByTestId('task.tabs.terminal')).toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('terminal.start.step.requested')).toBeVisible();
  await expect(page.getByTestId('terminal.input')).toBeVisible();
  const session = await mainSession(task);
  expect(session.device_id).toBe(user.device);
  await walk(session.session_id, [...START_STEPS, 'working'], { intervalMs: 50 });
  // once the session works, the start gives way to its text protocol
  await expect(page.getByTestId('terminal.start')).toHaveCount(0);
  await expect(page.getByTestId('task.terminal.protocol')).toContainText('What is 2+2?');
  // the chat keeps the prompt and the summary of the start
  await page.getByTestId('task.tabs.chat').click();
  await expect(page.getByTestId('chat.prompt.text')).toHaveText('What is 2+2?');
  await expect(page.getByTestId('countdown.summary')).toContainText('Ready in');
  // the second task needs no assignment
  await page.getByTestId('shell.nav.home').click();
  // the task runs: the situations (their sub-page, linked from Home) count it under "Running", whose list shows it
  await openSituations(page);
  await expect(await tileOf(page, 'working')).toHaveAttribute('data-count', '1');
  await showTile(page, 'working');
  await expect(page.getByTestId('attention.item')).toHaveCount(1);
  await expect(page.getByTestId('attention.item').getByTestId('tasks.row.title')).toHaveText('#1 What is 2+2?');
  await page.getByTestId('home.situation.back').click();
  await expect(page.getByTestId('home.screen')).toBeVisible();
  // with a task the composer waits behind "New task with agent" (`?new=1` names it in the address) …
  await expect(page.getByTestId('home.new')).toHaveAttribute('data-open', 'false');
  await expect(page.getByTestId('composer.prompt')).toHaveCount(0);
  await page.getByTestId('home.new.toggle').click();
  await expect(page).toHaveURL(/[?&]new=1(&|$)/);
  await expect(page.getByTestId('composer.prompt')).toBeVisible();
  // … and the suggestions behind their toggle
  await expect(page.getByTestId('composer.chips')).toHaveCount(0);
  await page.getByTestId('home.suggestions').click();
  await expect(page.getByTestId('composer.chips')).toBeVisible();
  posts.length = 0;
  await page.getByTestId('composer.prompt').fill('And 3+3?');
  await page.keyboard.press('Control+Enter');
  await expect(page.getByTestId('task.title')).toHaveText('#2 And 3+3?');
  expect(posts).toEqual(['/v1/tasks']);
});

test('suggestion chips fill the composer and never send; the GitHub chip offers "Connect GitHub"', async ({
  page,
  baseURL,
}) => {
  await freshUser(page, baseURL!);
  let tasks = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/v1/tasks')) tasks += 1;
  });
  const prompt = page.getByTestId('composer.prompt');
  await page.getByTestId('composer.chip.research').click();
  await expect(prompt).toHaveValue('Summarize the current state of ');
  await expect(prompt).toBeFocused();
  await expect(page.getByTestId('composer.github-hint')).toHaveCount(0);
  await page.getByTestId('composer.chip.github').click();
  await expect(prompt).toHaveValue('Open a pull request that ');
  await expect(page.getByTestId('composer.github-hint').getByTestId('github.connect')).toHaveText('Connect GitHub');
  await page.getByTestId('composer.chip.explain').click();
  await expect(prompt).toHaveValue('Explain this repository: ');
  await page.getByTestId('composer.chip.plan').click();
  await expect(prompt).toHaveValue('Write a short plan for ');
  await expect(page.getByTestId('composer.github-hint')).toHaveCount(0);
  await prompt.fill('   ');
  await expect(page.getByTestId('composer.send')).toBeDisabled();
  expect(tasks).toBe(0);
  // connecting starts right below the composer
  await page.getByTestId('composer.chip.github').click();
  await page.getByTestId('composer.github-hint').getByTestId('github.connect').click();
  await expect(page.getByTestId('composer.github-hint').getByTestId('github.flow')).toBeVisible();
});

test('the workgroup choice lists only writable workgroups and the task lands in the chosen one', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  const research = await api.createWorkgroup(user.org, 'Research');
  await api.createWorkgroup(user.org, 'Archive readers', 'read');
  // the `log` frame brings the new workgroups (log and wrap jobs) without a reload
  const select = page.getByTestId('home.wg');
  await expect(select.locator('option')).toHaveText(['Privat Ada Lovelace', 'Research']);
  await select.selectOption(research);
  const task = await sendPrompt(page, 'A research task');
  const session = await mainSession(task);
  expect(session.device_id).toBe(user.device);
  const row = (await api.request('GET', `/v1/tasks/${task}`)) as { task: { wg_id: string } };
  expect(row.task.wg_id).toBe(research);
});

test('the composer says "Offline" without network and sends nothing', async ({ page, context, baseURL }) => {
  await freshUser(page, baseURL!);
  await page.getByTestId('composer.prompt').fill('Offline question');
  await context.setOffline(true);
  await expect(page.getByTestId('composer.send')).toHaveText('Offline');
  await expect(page.getByTestId('composer.send')).toBeDisabled();
  await context.setOffline(false);
  await expect(page.getByTestId('composer.send')).toHaveText('Send');
});

test('while the membership log is not verified, home and task list say so instead of guessing rights', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!);
  await page.route(`**/v1/orgs/${user.org}/log**`, (route) =>
    route.fulfill({ status: 503, json: { error: 'unavailable' } }),
  );
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('home.loading')).toBeVisible();
  await expect(page.getByTestId('composer')).toHaveCount(0);
  await page.goto(`/o/${user.org}/w/${user.org}`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('tasks.loading')).toBeVisible();
});
