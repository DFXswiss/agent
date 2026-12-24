// Main agents with names, their people and their actors (KOR-52, ADR-095, 06-web.md section 4.0a) against the real hub
// and the device double, on the desktop and on the phones (`MOBILE_DEVICE_SPECS`):
// - by person: the switch "By person" of the situations leads to the page of every person (`/o/:org/people`), the
//   user's own row first ("You") with the counts, the agents as calm
//   lines (the task's handle `#1`, `#2` and title as the link - the suite's hub has work management on, WM-06;
//   ADR-796) with, in their detail, a name only when a person gave one, the GitHub identity they act as
//   ("Automatic"; a chosen account is covered by E2E-71 with the runner), their helpers and the agent tree with the
//   subagent's handle and purpose;
// - rename: the task page names the agent `<name> #<number>`, "Rename" seals `task.agent_name` (the hub holds the
//   header only), the name survives a reload and follows into the person view, "Automatic name" goes back;
// - actor: the audit names the main agent and the subagent as actors ("Main agent <name> #1 …", "Subagent #1.1 of
//   <name> #1 …") and filters by the person they acted for.
import { expect, type Page } from '@playwright/test';
import { automaticName } from '../../src/core/agents/name';
import { test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { openDetail, openSituations } from '../helpers/home.ts';
import { layoutProblems, MIN_TARGET, touchViewport } from '../helpers/layout-checks.ts';
import { operation } from '../helpers/operations.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';
import { navigateInApp, visit } from '../helpers/whiteboard.ts';

const LOGIN_TITLE = 'Fix the login bug in the old customer portal';
const NOTES_TITLE = 'Draft the release notes';

/** Opens Home the way a user does: the bottom bar on a phone, else the main navigation. */
async function home(page: Page): Promise<void> {
  const bottom = page.getByTestId('shell.bottom.home');
  if (await bottom.isVisible()) await bottom.click();
  else await page.getByTestId('shell.nav.home').click();
  await expect(page.getByTestId('home.screen')).toBeVisible();
}

/** The task's main session, started and working (as the runner reports it). */
async function working(task: string): Promise<string> {
  const main = await mainSession(task);
  for (const state of [...START_STEPS, 'working']) await walk(main.session_id, [state]);
  await expect.poll(async () => (await mainSession(task)).state, { timeout: 20_000 }).toBe('working');
  return main.session_id;
}

/** A subagent of `session` requested with `purpose`, started and working; returns its session. */
async function subagent(session: string, purpose: string): Promise<string> {
  const sub = await operation(session, 'subagent.request', { purpose, prompt: `${purpose}.` }, { state: 'succeeded' });
  const child = sub.child_session_id!;
  for (const state of [...START_STEPS, 'working']) await walk(child, [state]);
  return child;
}

/** The device of each test: it reports its free memory as a current runner does (`cpuUsePct`), because the hub places
 *  a subagent only on a device whose free RAM covers it (switch `child_anywhere`, `capacity.room.has_room`); a device
 *  without that figure has no room, and the request of a subagent is denied. */
const DEVICE = { cpuUsePct: 10 };

const agentRow = (page: Page, task: string) => page.locator(`[data-testid="agents.item"][data-task="${task}"]`);

/** The height of each visible element of `testIds` is at least `MIN_TARGET` below `md` (from `md` the design's sizes
 *  apply, 06-web.md section 12.3a). */
async function targetsFit(page: Page, testIds: readonly string[]): Promise<void> {
  if (!touchViewport(page)) return;
  for (const id of testIds) {
    const box = await page.getByTestId(id).first().boundingBox();
    expect(box, id).not.toBeNull();
    expect(box!.height, id).toBeGreaterThanOrEqual(MIN_TARGET);
  }
}

test('groups the situation by person with the agents, their handles, identities and helpers', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(180_000);
  const user = await freshUser(page, baseURL!, DEVICE);
  const api = await PageUser.open(page, user.recoveryCode);
  await home(page);
  const login = await sendPrompt(page, LOGIN_TITLE);
  // the task page names the agent by its automatic name (the first words of the title) in the card "Agent" of the tab
  // "Details"; the task's number is the head's sub-line (the DFX Work design)
  await page.getByTestId('task.tabs.details').click();
  await expect(page.getByTestId('task.agent.name')).toHaveText(automaticName(LOGIN_TITLE));
  await expect(page.getByTestId('task.subline')).toContainText('#1');
  const main = await working(login);
  await subagent(main, 'Review the login form');
  await home(page);
  const notes = await sendPrompt(page, NOTES_TITLE);
  await home(page);

  // the situations (their sub-page, linked from Home) group by situation; "By person" leads to every person
  await openSituations(page);
  await expect(page.getByTestId('agents.switch')).toHaveAttribute('data-by', 'situation');
  await targetsFit(page, ['agents.switch.person']);
  await page.getByTestId('agents.switch.person').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/people$`));
  await expect(page.getByTestId('home.people')).toBeVisible();
  const me = page.locator(`[data-testid="agents.person"][data-owner="${api.userId}"]`);
  await expect(page.getByTestId('agents.person').first()).toHaveAttribute('data-owner', api.userId);
  await expect(me.getByTestId('agents.person.name')).toHaveText('You');
  await expect(me.getByTestId('agents.person.count.agents')).toHaveText('2');
  await me.getByTestId('agents.person.toggle').click();
  await expect(me.getByTestId('agents.item')).toHaveCount(2);
  // an agent is one line: the task's handle and title once, as the link to the task (the suite's hub has work
  // management on: the handle stands before the title, 06-web.md section 12.3a "The part that names a task", WM-06);
  // the identity and the helpers are its detail, closed until it is asked for
  const first = agentRow(page, login);
  await expect(first.getByTestId('agents.item.open')).toHaveText(`#1 ${LOGIN_TITLE}`);
  await expect(first.getByTestId('agents.item.open').getByTestId('tasks.row.key')).toHaveText('#1');
  await expect(first.getByTestId('agents.item.open').getByTestId('tasks.row.key')).toHaveAttribute(
    'data-kind',
    'handle',
  );
  await expect(first.getByTestId('agents.item.open')).toHaveAttribute('href', `/o/${user.org}/t/${login}`);
  await expect(first.getByTestId('agents.item.handle')).toHaveCount(0);
  await expect(first.getByTestId('agents.item.detail.toggle')).toHaveText('Details');
  await openDetail(first, 'agents.item');
  // the automatic name is the title again (its first words): it is not shown a second time beside the title, only
  // a name a person gave is (the second test); the handle stands before the title, so the agent's label in the
  // detail leaves its own `#1` out - the number is shown once
  await expect(first.getByTestId('agents.item.name')).toHaveAttribute('data-status', 'automatic');
  await expect(first.getByTestId('agents.item.name')).toHaveText('');
  await expect(first.getByTestId('agents.item.handle')).toHaveCount(0);
  await expect(first.getByTestId('agents.item.identity')).toHaveText('GitHub: Automatic');
  await expect(first.getByTestId('agents.item.subagents')).toHaveAttribute('data-total', '1');
  const second = agentRow(page, notes);
  await expect(second.getByTestId('agents.item.open')).toHaveText(`#2 ${NOTES_TITLE}`);
  await expect(second.getByTestId('agents.item.open').getByTestId('tasks.row.key')).toHaveText('#2');
  await openDetail(second, 'agents.item');
  await expect(second.getByTestId('agents.item.name')).toHaveText('');
  await expect(second.getByTestId('agents.item.handle')).toHaveCount(0);
  await expect(second.getByTestId('agents.item.identity')).toHaveText('GitHub: Automatic');
  // the agent tree names the subagent by its handle with the purpose its main agent gave
  await first.getByTestId('agents.item.toggle').click();
  const nodes = first.getByTestId('attention.tree.node');
  await expect(nodes).toHaveCount(2);
  expect(await nodes.evaluateAll((items) => items.map((item) => (item as HTMLElement).dataset.handle))).toEqual([
    '#1',
    '#1.1',
  ]);
  await expect(nodes.nth(1)).toContainText('Subagent #1.1');
  await expect(nodes.nth(1).getByTestId('children.purpose')).toHaveText('Purpose: Review the login form');
  await targetsFit(page, [
    'agents.person.toggle',
    'agents.item.open',
    'agents.item.detail.toggle',
    'agents.item.toggle',
    'agents.item.rename',
  ]);
  expect(await layoutProblems(page)).toEqual([]);
  // the page of every person survives a reload (its own address), and the address of the view by person of before
  // leads there
  await visit(page, `/o/${user.org}/people`);
  await expect(page.getByTestId('home.people')).toBeVisible();
  await expect(page.getByTestId('agents.person')).toHaveCount(1);
  await navigateInApp(page, `/o/${user.org}?by=person`);
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/people$`));
  await expect(page.getByTestId('agents.person')).toHaveCount(1);
});

test('renames an agent, keeps the name across a reload and names the agents as actors in the audit', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(180_000);
  const user = await freshUser(page, baseURL!, DEVICE);
  const api = await PageUser.open(page, user.recoveryCode);
  const task = await sendPrompt(page, 'Prepare the quarterly report');
  await page.getByTestId('task.tabs.details').click();
  await expect(page.getByTestId('task.agent.name')).toHaveText('Prepare the quarterly report');
  await expect(page.getByTestId('task.subline')).toContainText('#1');
  await page.getByTestId('task.agent.rename').click();
  await expect(page.getByTestId('task.agent.rename.input')).toHaveValue('Prepare the quarterly report');
  await page.getByTestId('task.agent.rename.input').fill('x'.repeat(81));
  await expect(page.getByTestId('task.agent.rename.save')).toBeDisabled();
  await page.getByTestId('task.agent.rename.input').fill('Report writer');
  await page.getByTestId('task.agent.rename.save').click();
  await expect(page.getByTestId('task.agent.name')).toHaveText('Report writer');
  await expect(page.getByTestId('task.agent.rename.input')).toHaveCount(0);
  // the hub stores the sealed event: the name comes back after a reload (the task row names the event)
  await visit(page, `/o/${user.org}/t/${task}`);
  // the agent's name stands in the card "Agent" of the tab "Details" (the DFX Work design)
  await page.getByTestId('task.tabs.details').click();
  await expect(page.getByTestId('task.agent.name')).toHaveText('Report writer');
  // back to the automatic name and to a given one again
  await page.getByTestId('task.agent.rename').click();
  await page.getByTestId('task.agent.rename.automatic').click();
  await expect(page.getByTestId('task.agent.name')).toHaveText('Prepare the quarterly report');
  await page.getByTestId('task.agent.rename').click();
  await page.getByTestId('task.agent.rename.input').fill('Report writer');
  await page.getByTestId('task.agent.rename.save').click();
  await expect(page.getByTestId('task.agent.name')).toHaveText('Report writer');
  // the task list row shows the name with the handle
  await navigateInApp(page, `/o/${user.org}/people`);
  await page.getByTestId('agents.person.toggle').click();
  // a given name is shown in the agent's detail; the line itself shows the task's handle and title (work management
  // on: the handle before the title, so the detail leaves its own `#1` out, 06-web.md section 12.3a)
  await expect(agentRow(page, task).getByTestId('agents.item.open')).toHaveText('#1 Prepare the quarterly report');
  await expect(agentRow(page, task).getByTestId('agents.item.open').getByTestId('tasks.row.key')).toHaveText('#1');
  await openDetail(agentRow(page, task), 'agents.item');
  await expect(agentRow(page, task).getByTestId('agents.item.name')).toHaveText('Report writer');
  await expect(agentRow(page, task).getByTestId('agents.item.handle')).toHaveCount(0);

  // the main agent and its subagent act: the audit names them as actors
  const main = await working(task);
  const child = await subagent(main, 'Collect the figures');
  await operation(child, 'human.question', { question: 'Which quarter?' }, { state: 'succeeded', result: {} });
  await visit(page, `/o/${user.org}/audit?task=${task}&action=operation`);
  const mainActor = page.locator('[data-testid="audit.row.actor"][data-actor-kind="main_agent"]').first();
  await expect(mainActor).toHaveText(/^Main agent Report writer #1 (on behalf of .+|\(no single person\))$/, {
    timeout: 30_000,
  });
  const subActor = page.locator('[data-testid="audit.row.actor"][data-actor-kind="subagent"]').first();
  await expect(subActor).toHaveText(/^Subagent #1\.1 of Report writer #1 (on behalf of .+|\(no single person\))$/);
  // the filter "On behalf of" goes into the URL and the hub's query
  const requested: string[] = [];
  page.on('request', (request) => requested.push(request.url()));
  // "More filters" stands open while one of its filters is set (here the task of the address)
  const more = page.getByTestId('audit.filter.more');
  if ((await more.getAttribute('open')) === null) await more.locator('summary').click();
  await page.getByTestId('audit.filter.on_behalf_of').selectOption(api.userId);
  await expect(page).toHaveURL(new RegExp(`on_behalf_of=${api.userId}`));
  await expect
    .poll(() => requested.some((url) => url.includes('/audit?') && url.includes(`on_behalf_of=${api.userId}`)))
    .toBe(true);
  await expect(page.getByTestId('audit.rows').or(page.getByTestId('audit.empty'))).toBeVisible();
  expect(await layoutProblems(page)).toEqual([]);
});
