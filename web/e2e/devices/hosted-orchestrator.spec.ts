// The hosted orchestrators behind the menu entry "Orchestrator" (ADR-320, ADR-432 section 7) against the real hub, the
// session's device played by the device double: the menu entry lists them and does nothing by itself; "New
// orchestrator" creates the task in the private organization, the session starts, the device registers its keys and the
// page approves them in the background (no dialog, no passkey gesture), hands over and waits for the claim, then opens
// the orchestrator's task (Claude Code view); "Open" opens the same task without a new pairing; a pause of the session
// keeps the orchestrator; a second one is created next to the first, and closing it (after a confirmation) leaves the
// first one running; the task's profile `orchestrator` withholds the development types and can never be changed; a
// failed load offers to load again.
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { TestAgent } from '../helpers/agent.ts';
import { orchestratorView, registerOrchestrator, walk } from '../helpers/director.ts';
import { navigateInApp } from '../helpers/onboard.ts';
import { freshUser, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

interface Hosted {
  readonly task_id: string;
  readonly number: number;
  readonly org_id: string;
  readonly session: { readonly session_id: string; readonly state: string } | null;
  readonly agent: { readonly agent_id: string; readonly state: string } | null;
}

async function listed(user: PageUser): Promise<Hosted[]> {
  return ((await user.request('GET', '/v1/me/orchestrator')) as { orchestrators: Hosted[] }).orchestrators;
}

/** The newest hosted orchestrator once there are `count` and its main session exists. */
async function created(user: PageUser, count: number): Promise<Hosted & { session: NonNullable<Hosted['session']> }> {
  let found: Hosted | null = null;
  await expect
    .poll(
      async () => {
        const all = await listed(user);
        found = all.length === count ? all[0]! : null;
        return found?.session ?? null;
      },
      { timeout: 20_000 },
    )
    .not.toBeNull();
  return found! as Hosted & { session: NonNullable<Hosted['session']> };
}

/** The device registers the session's keys and passes the handover the page stored to the session, which claims. */
async function approve(origin: string, user: PageUser, session: string): Promise<TestAgent> {
  const drawn = await TestAgent.session(origin);
  await expect.poll(async () => (await registerOrchestrator(session, drawn)).status, { timeout: 20_000 }).toBe(200);
  let handover: { ct: string } | null = null;
  await expect
    .poll(async () => {
      const view = (await orchestratorView(session)).body as { pairing: { handover: { ct: string } | null } | null };
      handover = view.pairing?.handover ?? null;
      return handover !== null;
    })
    .toBe(true);
  expect((await drawn.agent.claimSession(handover!.ct, user.userId)).status).toBe(200);
  return drawn.agent;
}

async function openFromMenu(page: Page): Promise<void> {
  await page.getByTestId('shell.nav.orchestrator').click();
}

function item(page: Page, task: string) {
  return page.locator(`[data-testid="hosted.item"][data-task="${task}"]`);
}

test('the menu entry lists the hosted orchestrators; new, open and close act on one of them only', async ({
  page,
  baseURL,
}) => {
  const origin = baseURL!;
  const ada = await freshUser(page, origin, { poolReady: 2 });
  const user = await PageUser.open(page, ada.recoveryCode);
  expect(await listed(user)).toEqual([]);

  // opening the menu entry only lists: nothing is created
  await openFromMenu(page);
  await expect(page.getByTestId('hosted.empty')).toBeVisible();
  expect(await listed(user)).toEqual([]);

  // "New orchestrator": only the progress, no dialog
  await page.getByTestId('hosted.new').click();
  await expect(page.getByTestId('hosted.progress')).toBeVisible();
  const found = await created(user, 1);
  expect(found.number).toBe(1);
  expect(found.org_id).toBe(ada.org);
  await expect(page.getByTestId('hosted.phase')).toHaveAttribute('data-phase', 'starting');
  await expect(page.getByTestId('hosted.progress')).toContainText('Starting the orchestrator…');
  await expect(page.getByTestId('hosted.state.step')).toHaveAttribute('data-step', 'requested');
  await walk(found.session.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  const agent = await approve(origin, user, found.session.session_id);
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}/t/${found.task_id}\\?tab=terminal$`));
  // starting an agent opens its tab "Claude Code" (ADR-105 addendum "The plain link opens the task")
  await expect(page.getByTestId('task.tabs.terminal')).toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('orchestrator.dialog')).toHaveCount(0);
  expect((await listed(user))[0]?.agent).toMatchObject({ agent_id: agent.id, state: 'active' });
  // the session's agent is one of Ada's orchestrators, acting with its own key
  expect((await agent.request('GET', `/v1/orgs/${ada.org}`)).status).toBe(200);

  // it orchestrates only: the fixed profile withholds the development types and never changes
  const task = (await user.request('GET', `/v1/tasks/${found.task_id}`)) as {
    task: { agent_profile: { name: string; operations: string[] } };
  };
  expect(task.task.agent_profile.name).toBe('orchestrator');
  for (const type of ['github.commit', 'github.push', 'github.checkout', 'test.run', 'workvm.request']) {
    expect(task.task.agent_profile.operations).not.toContain(type);
  }
  await expect(
    user.request('PUT', `/v1/tasks/${found.task_id}/agent-profile`, { profile: 'development' }),
  ).rejects.toThrow(/403/);

  // a pause keeps it: suspended and resumed, the same agent goes on, no new approval
  await walk(found.session.session_id, ['idle', 'suspended', 'resuming', 'working']);
  expect((await agent.request('GET', '/v1/agent/me')).status).toBe(200);

  // the list names it with its state and device; "Open" opens the same orchestrator directly
  await navigateInApp(page, `/o/${ada.org}`);
  await openFromMenu(page);
  await expect(item(page, found.task_id)).toBeVisible();
  await expect(item(page, found.task_id).getByTestId('hosted.item.state')).toHaveText('Working');
  await item(page, found.task_id).getByTestId('hosted.item.open').click();
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}/t/${found.task_id}\\?tab=terminal$`));
  expect(await listed(user)).toMatchObject([
    { task_id: found.task_id, agent: { agent_id: agent.id, state: 'active' } },
  ]);

  // a second one next to the first: the first stays connected
  await navigateInApp(page, `/o/${ada.org}`);
  await openFromMenu(page);
  await page.getByTestId('hosted.new').click();
  const second = await created(user, 2);
  expect(second.task_id).not.toBe(found.task_id);
  expect(second.number).toBe(2);
  await walk(second.session.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  const secondAgent = await approve(origin, user, second.session.session_id);
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}/t/${second.task_id}\\?tab=terminal$`));
  expect(secondAgent.id).not.toBe(agent.id);
  expect((await agent.request('GET', '/v1/agent/me')).status).toBe(200);

  // closing the second one asks first and leaves the first one running
  await navigateInApp(page, `/o/${ada.org}`);
  await openFromMenu(page);
  await expect(page.getByTestId('hosted.item')).toHaveCount(2);
  await expect(item(page, found.task_id).getByTestId('hosted.item.title')).toHaveText('Orchestrator');
  await expect(item(page, second.task_id).getByTestId('hosted.item.title')).toHaveText('Orchestrator 2');
  await item(page, second.task_id).getByTestId('hosted.item.close').click();
  await page.getByTestId('hosted.close-dialog.cancel').click();
  await expect(page.getByTestId('hosted.item')).toHaveCount(2);
  await item(page, second.task_id).getByTestId('hosted.item.close').click();
  await expect(page.getByTestId('hosted.close-dialog.body')).toContainText('Your other orchestrators');
  await page.getByTestId('hosted.close-dialog.confirm').click();
  await expect(page.getByTestId('hosted.item')).toHaveCount(1);
  await expect(item(page, found.task_id)).toBeVisible();
  expect((await listed(user)).map((entry) => entry.task_id)).toEqual([found.task_id]);
  expect((await agent.request('GET', '/v1/agent/me')).status).toBe(200);
});

test('a paused orchestrator is never shown as starting: the page says why and goes on once it continues', async ({
  page,
  baseURL,
}) => {
  const origin = baseURL!;
  const ada = await freshUser(page, origin, { poolReady: 2 });
  const user = await PageUser.open(page, ada.recoveryCode);
  await openFromMenu(page);
  await page.getByTestId('hosted.new').click();
  const found = await created(user, 1);
  await walk(found.session.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  await approve(origin, user, found.session.session_id);
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}/t/${found.task_id}\\?tab=terminal$`));

  // paused because the organization's credit ran out: only new credit ends it, so no "Continue now"
  await walk(found.session.session_id, ['idle', 'suspended'], { reason: 'credit_exhausted' });
  await navigateInApp(page, `/o/${ada.org}`);
  await openFromMenu(page);
  await item(page, found.task_id).getByTestId('hosted.item.open').click();
  await expect(page.getByTestId('hosted.held')).toBeVisible();
  await expect(page.getByTestId('hosted.phase')).toHaveAttribute('data-phase', 'paused');
  await expect(page.getByTestId('hosted.reason')).toHaveAttribute('data-reason', 'credit_exhausted');
  await expect(page.getByTestId('hosted.screen')).not.toContainText('Starting the orchestrator');
  await expect(page.getByTestId('hosted.resume')).toHaveCount(0);
  // the pause ends (the device resumes it): the held page follows live and opens the orchestrator by itself
  await walk(found.session.session_id, ['resuming', 'working']);
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}/t/${found.task_id}\\?tab=terminal$`), { timeout: 30_000 });
});

test('a failed load says so and loads again; a new one then starts', async ({ page, baseURL }) => {
  const origin = baseURL!;
  const ada = await freshUser(page, origin, { poolReady: 2 });
  const user = await PageUser.open(page, ada.recoveryCode);
  let blocked = 1;
  await page.route('**/v1/me/orchestrator', async (route) => {
    if (blocked-- > 0) return route.abort();
    return route.fallback();
  });
  await openFromMenu(page);
  await expect(page.getByTestId('hosted.load-failed')).toBeVisible();
  await page.getByTestId('hosted.reload').click();
  await expect(page.getByTestId('hosted.empty')).toBeVisible();
  await page.getByTestId('hosted.new').click();
  await expect(page.getByTestId('hosted.progress')).toBeVisible();
  const found = await created(user, 1);
  await walk(found.session.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  await approve(origin, user, found.session.session_id);
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}/t/${found.task_id}\\?tab=terminal$`));
});
