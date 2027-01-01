// The Sessions tab (06-web.md section 5.3) and the session detail (section 5.5) against the real hub: the tree of main
// session and subagents (depth ≤ 2) with state, device and model; a node opens the detail with the tabs Chat (default:
// this session's outputs only, subagent output indented in the task chat), Children and Browser.
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { childSession, sessionEvents, workingChild } from '../helpers/sessions.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';

const output = (text: string) => ({
  kind: 'session.output',
  body: { message_id: text, role: 'assistant', turn: 1, text },
});

test('shows the session tree and the detail of a subagent', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const task = await sendPrompt(page, 'Split the work');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  const child = await workingChild(main.session_id, { model: 'claude-sonnet' });
  const grandchild = await childSession(child, { state: 'idle' });
  await sessionEvents(main.session_id, [output('Main says hello')]);
  await sessionEvents(child, [output('Child reports')]);
  // the subagent output is indented and labelled in the task chat
  const subagent = page.locator('[data-testid="chat.item"][data-kind="session.output"]', { hasText: 'Child reports' });
  await expect(subagent.getByTestId('chat.item.subagent')).toHaveText('Subagent 1');
  await page.getByTestId('task.tabs.sessions').click();
  await expect(page).toHaveURL(/\?tab=sessions$/);
  const nodes = page.getByTestId('sessions.node');
  await expect(nodes).toHaveCount(3);
  expect(await nodes.evaluateAll((items) => items.map((item) => item.getAttribute('data-depth')))).toEqual([
    '2',
    '1',
    '0',
  ]);
  const childNode = page.locator(`[data-testid="sessions.node"][data-session="${child}"]`);
  await expect(childNode.getByTestId('sessions.model')).toHaveText('claude-sonnet');
  await expect(childNode.getByTestId('session.state').first()).toHaveAttribute('data-state', 'working');
  // the row's sheet ("Details" of its menu): the model and the device in words
  await childNode.getByTestId('sessions.menu.more').click();
  await childNode.getByTestId('sessions.details').click();
  const sheet = page.getByTestId('sessions.sheet');
  await expect(sheet.getByTestId('session.model')).toHaveText('Model claude-sonnet');
  // the device has no `device.profile` label here: a sentence, never an ID (KOR-05, B-23, ADR-073)
  await expect(sheet.getByTestId('session.device')).toHaveText('On Device without a name (reachable)');
  await page.getByTestId('sessions.sheet.dismiss').click();
  await childNode.getByTestId('sessions.link').first().click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/s/${child}$`));
  await expect(page.getByTestId('session.title')).toContainText('Subagent 1');
  // the detail opens on the chat, the session's text protocol (KONZEPT E-46)
  await expect(page.getByTestId('session.tabs.chat')).toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('chat.output')).toHaveCount(1);
  await expect(page.getByTestId('chat.output')).toContainText('Child reports');
  await page.getByTestId('session.tabs.children').click();
  await expect(page.getByTestId('session.child')).toHaveCount(1);
  await page.getByTestId('session.child').locator('a').click();
  await expect(page).toHaveURL(new RegExp(`/s/${grandchild}$`));
  await expect(page.getByTestId('session.title')).toContainText('Subagent 1.1');
  await page.getByTestId('session.tabs.children').click();
  await expect(page.getByTestId('session.children.empty')).toBeVisible();
  await page.getByTestId('session.back').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/t/${task}$`));
});

test('every session that runs has "Start tmux" in its row menu with its own link (E-56, 2026-12-04)', async ({
  page,
  baseURL,
}) => {
  await freshUser(page, baseURL!, { poolReady: 2 });
  const task = await sendPrompt(page, 'Attach to every session');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  const child = await childSession(main.session_id, { state: 'idle' });
  const ended = await childSession(main.session_id, { state: 'stopped' });
  await page.getByTestId('task.tabs.sessions').click();
  await expect(page.getByTestId('sessions.node')).toHaveCount(3);
  const node = (session: string) => page.locator(`[data-testid="sessions.node"][data-session="${session}"]`);
  const entry = async (session: string) => {
    await node(session).getByTestId('sessions.menu.more').click();
    return node(session).getByTestId('sessions.tmux');
  };
  for (const session of [main.session_id, child]) {
    await expect(await entry(session)).toHaveText('Start tmux');
    await page.keyboard.press('Escape');
  }
  await expect(await entry(ended)).toHaveCount(0); // an ended subagent has no pane any more
  await page.keyboard.press('Escape');
  // the entry follows the session's own link; no handler takes it (none is installed in this browser): the row names
  // the install command
  await page.evaluate(() => {
    (window as unknown as { followed: string[] }).followed = [];
    document.addEventListener('click', (event) => {
      const target = event.target;
      if (target instanceof HTMLAnchorElement && target.href.startsWith('dfx-agent:')) {
        (window as unknown as { followed: string[] }).followed.push(target.getAttribute('href')!);
        event.preventDefault();
      }
    });
  });
  await (await entry(child)).click();
  expect(await page.evaluate(() => (window as unknown as { followed: string[] }).followed)).toEqual([
    `dfx-agent://open?task=${task}&session=${child}`,
  ]);
  await expect(
    page.locator(`[data-testid="sessions.node"][data-session="${child}"]`).getByTestId('sessions.tmux.missing'),
  ).toHaveText('No terminal opened? Run this once in Terminal on your Mac: agent-platform window install');
});

test('an unknown session is an error', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  await page.goto(`/o/${user.org}/s/0190f000-0000-7000-8000-000000000000`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('session.error')).toBeVisible();
});
