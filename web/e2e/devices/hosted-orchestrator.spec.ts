// The user's one hosted orchestrator behind the menu entry "Orchestrator" (ADR-320, ADR-763) against the real hub, the
// session's device played by the device double: opening the menu entry creates it in the private organization on first
// use, the session starts, the device registers its keys and the page approves them in the background (no dialog, no
// passkey gesture), hands over and waits for the claim, then opens the orchestrator's task (Claude Code view); opening
// the menu entry again opens the same task without a new pairing; a pause of the session keeps the orchestrator;
// closing its task keeps it the same one, and the next opening reopens it; the task's profile `orchestrator` holds only
// its lookups, comments, issues and the labels and draft state of pull requests (ADR-2807), withholds the development
// types and can never be changed; a failed read offers "Try again". (The hub's refusal of a second one
// is tested in tests/platform/hub/agents/test_hosted.py and against the real hub in
// tests/platform/tool/realhub/test_hosted_realhub.py: the page offers no way to create one.)
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { TestAgent } from '../helpers/agent.ts';
import { mainSession, orchestratorView, registerOrchestrator, walk } from '../helpers/director.ts';
import { navigateInApp } from '../helpers/onboard.ts';
import { freshUser, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

interface Hosted {
  readonly task_id: string;
  readonly org_id: string;
  readonly task_state: string;
  readonly session: { readonly session_id: string; readonly state: string } | null;
  readonly agent: { readonly agent_id: string; readonly state: string } | null;
}

async function named(user: PageUser): Promise<Hosted | null> {
  return ((await user.request('GET', '/v1/me/orchestrator')) as { orchestrator: Hosted | null }).orchestrator;
}

/** The user's hosted orchestrator once its newest main session is not `skip` (null: any session) and has a device:
 *  the hub places a session after its answer, and only a session's device reports its states. */
async function withSession(
  user: PageUser,
  skip: string | null = null,
): Promise<Hosted & { session: NonNullable<Hosted['session']> }> {
  let found: Hosted | null = null;
  await expect
    .poll(
      async () => {
        found = await named(user);
        const session = found?.session ?? null;
        return session !== null && session.session_id !== skip;
      },
      { timeout: 20_000 },
    )
    .toBe(true);
  const hosted = found! as Hosted & { session: NonNullable<Hosted['session']> };
  await mainSession(hosted.task_id);
  return hosted;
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

/** The orchestrator's own address, on its tab "Claude Code": it belongs to no organization (owner's order 2026-12-16). */
const HOSTED_URL = /\/orchestrator\?tab=terminal$/;

/** The running orchestrator's page (the DFX Work design: its card and its conversation at `/orchestrator`), then its
 *  tab "Claude Code" opened from the page's head. */
async function openClaudeCode(page: Page, timeout?: number): Promise<void> {
  // an address that names the tab already (a reload of it) shows the task page there
  if (HOSTED_URL.test(page.url())) return;
  await expect(page.getByTestId('hosted.conversation')).toBeVisible(timeout === undefined ? {} : { timeout });
  await expect(page).toHaveURL(/\/orchestrator$/);
  await page.getByTestId('hosted.terminal').click();
  await expect(page).toHaveURL(HOSTED_URL);
}

/** Sends `text` from the orchestrator's "Claude Code" input and waits until its protocol shows it. The input is named
 *  by its tab: the conversation of the page before holds one of the same name, stands a moment longer than the address
 *  that already names the tab, and takes Enter as a new line. */
async function prompt(page: Page, text: string): Promise<void> {
  const field = page.getByTestId('terminal.input').getByTestId('chat.composer.prompt');
  await field.fill(text);
  const sent = page.waitForRequest(
    (request) => request.method() === 'POST' && /\/v1\/tasks\/[^/]+\/prompts$/.test(request.url()),
  );
  await field.press('Enter');
  await sent;
  await expect(page.getByTestId('task.terminal.protocol')).toContainText(text);
}

test('the menu entry always opens the same hosted orchestrator, created on first use and reopened after a close', async ({
  page,
  baseURL,
}) => {
  const origin = baseURL!;
  const ada = await freshUser(page, origin, { poolReady: 2 });
  const user = await PageUser.open(page, ada.recoveryCode);
  expect(await named(user)).toBeNull();

  // opening the menu entry creates it in the background: only the progress, no dialog, no list
  await openFromMenu(page);
  await expect(page.getByTestId('hosted.progress')).toBeVisible();
  await expect(page.getByTestId('hosted.about')).toHaveCount(0);
  await expect(page.getByTestId('hosted.new')).toHaveCount(0);
  const found = await withSession(user);
  expect(found.org_id).toBe(ada.org);
  await expect(page.getByTestId('hosted.phase')).toHaveAttribute('data-phase', 'starting');
  await expect(page.getByTestId('hosted.progress')).toContainText('Starting the orchestrator…');
  await expect(page.getByTestId('hosted.state.step')).toHaveAttribute('data-step', 'requested');
  await walk(found.session.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  const agent = await approve(origin, user, found.session.session_id);
  await openClaudeCode(page);
  // starting an agent opens its tab "Claude Code" (ADR-105 addendum "The plain link opens the task"), in the page
  // frame with the app's header and navigation; the whole window only on request (pull request #1014)
  await expect(page.getByTestId('task.tabs.terminal')).toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('task.screen')).toHaveAttribute('data-frame', 'framed');
  await expect(page.getByTestId('shell.header')).toBeInViewport();
  await expect(page.getByTestId('shell.nav.orchestrator')).toBeInViewport();
  await page.getByTestId('task.fullscreen').click();
  await expect(page.getByTestId('task.screen')).toHaveAttribute('data-frame', 'full');
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('task.screen')).toHaveAttribute('data-frame', 'framed');
  await expect(page.getByTestId('orchestrator.dialog')).toHaveCount(0);
  expect((await named(user))?.agent).toMatchObject({ agent_id: agent.id, state: 'active' });
  // the session's agent is one of Ada's orchestrators, acting with its own key
  expect((await agent.request('GET', `/v1/orgs/${ada.org}`)).status).toBe(200);

  // it orchestrates (ADR-2807): the fixed profile holds exactly its lookups, comments, issues and the labels and draft
  // state of pull requests, no write of code, no work VM and not the right browser.input, and it never changes
  const task = (await user.request('GET', `/v1/tasks/${found.task_id}`)) as {
    task: { agent_profile: { name: string; operations: string[] } };
  };
  expect(task.task.agent_profile.name).toBe('orchestrator');
  expect(task.task.agent_profile.operations).toEqual([
    'browser.close',
    'browser.open',
    'github.checkout',
    'github.comment',
    'github.create_issue',
    'github.get_checks',
    'github.get_issue',
    'github.get_job_logs',
    'github.get_pull_request',
    'github.list_commits',
    'github.list_issues',
    'github.list_pull_requests',
    'github.list_repositories',
    'github.list_reviews',
    'github.release_rules',
    'github.update_issue',
    'github.update_pull_request',
    'pull.note',
    'pull.note_list',
  ]);
  for (const type of ['github.commit', 'github.push', 'test.run', 'workvm.request', 'browser.input', 'web.request']) {
    expect(task.task.agent_profile.operations).not.toContain(type);
  }
  await expect(
    user.request('PUT', `/v1/tasks/${found.task_id}/agent-profile`, { profile: 'development' }),
  ).rejects.toThrow(/403/);

  // a pause keeps it: suspended and resumed, the same agent goes on, no new approval
  await walk(found.session.session_id, ['idle', 'suspended', 'resuming', 'working']);
  expect((await agent.request('GET', '/v1/agent/me')).status).toBe(200);

  // the menu entry opens the same orchestrator again, directly
  await navigateInApp(page, `/o/${ada.org}`);
  await openFromMenu(page);
  await openClaudeCode(page);
  expect(await named(user)).toMatchObject({ task_id: found.task_id, agent: { agent_id: agent.id, state: 'active' } });

  // closing its task ends its session; the next opening reopens the same task with a new main session
  await user.request('POST', `/v1/tasks/${found.task_id}/close`, {});
  expect(await named(user)).toMatchObject({ task_id: found.task_id, task_state: 'closed' });
  await navigateInApp(page, `/o/${ada.org}`);
  await openFromMenu(page);
  const reopened = await withSession(user, found.session.session_id);
  expect(reopened.task_id).toBe(found.task_id);
  await walk(reopened.session.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  await approve(origin, user, reopened.session.session_id);
  await openClaudeCode(page);
  expect((await named(user))?.task_id).toBe(found.task_id);
});

test('a paused orchestrator is never shown as starting: the page says why and goes on once it continues', async ({
  page,
  baseURL,
}) => {
  const origin = baseURL!;
  const ada = await freshUser(page, origin, { poolReady: 2 });
  const user = await PageUser.open(page, ada.recoveryCode);
  await openFromMenu(page);
  const found = await withSession(user);
  await walk(found.session.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  await approve(origin, user, found.session.session_id);
  await openClaudeCode(page);

  // paused because the organization's credit ran out: only new credit ends it, so no "Continue now"
  await walk(found.session.session_id, ['idle', 'suspended'], { reason: 'credit_exhausted' });
  await navigateInApp(page, `/o/${ada.org}`);
  await openFromMenu(page);
  await expect(page.getByTestId('hosted.held')).toBeVisible();
  await expect(page.getByTestId('hosted.phase')).toHaveAttribute('data-phase', 'paused');
  await expect(page.getByTestId('hosted.reason')).toHaveAttribute('data-reason', 'credit_exhausted');
  await expect(page.getByTestId('hosted.screen')).not.toContainText('Starting the orchestrator');
  await expect(page.getByTestId('hosted.resume')).toHaveCount(0);
  // the pause ends (the device resumes it): the held page follows live and opens the orchestrator by itself
  await walk(found.session.session_id, ['resuming', 'working']);
  await openClaudeCode(page, 30_000);
});

test('the orchestrator belongs to no organization: opening and using it keeps the selected one', async ({
  page,
  baseURL,
}) => {
  const origin = baseURL!;
  const ada = await freshUser(page, origin, { poolReady: 2 });
  const user = await PageUser.open(page, ada.recoveryCode);
  const switcher = page.getByTestId('org-switcher.current');
  const own = (await switcher.textContent())!;
  const streams: string[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname === '/v1/stream') streams.push(url.searchParams.get('org')!);
  });
  // the organization Ada works in, next to her private one that holds the orchestrator
  await switcher.click();
  await page.getByTestId('org-switcher.create.open').click();
  await page.getByTestId('org-switcher.create.name').fill('Acme AG');
  await page.getByTestId('org-switcher.create.confirm').click();
  await expect(page).not.toHaveURL(new RegExp(`/o/${ada.org}$`));
  const acme = /\/o\/([0-9a-f-]{36})$/.exec(page.url())![1]!;
  await expect(switcher).toHaveText('Acme AG');

  // opened from Acme: the page has its own address, Acme stays selected, the private org's channel only runs
  await openFromMenu(page);
  const found = await withSession(user);
  expect(found.org_id).toBe(ada.org);
  await walk(found.session.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  await approve(origin, user, found.session.session_id);
  await openClaudeCode(page);
  await expect(page.getByTestId('task.tabs.terminal')).toHaveAttribute('aria-current', 'page');
  await expect(switcher).toHaveText('Acme AG');
  await expect.poll(() => streams.at(-1)).toBe(ada.org);
  // the chat works from Acme
  await prompt(page, 'Hello from Acme');
  await expect(switcher).toHaveText('Acme AG');
  // going back shows Acme as before, and its channel runs again
  await page.goBack();
  await expect(page).toHaveURL(new RegExp(`/o/${acme}$`));
  await expect(switcher).toHaveText('Acme AG');
  await expect.poll(() => streams.at(-1)).toBe(acme);

  // an old link to the orchestrator below the private org opens its own address and keeps Acme selected
  await navigateInApp(page, `/o/${ada.org}/t/${found.task_id}?tab=chat`);
  await expect(page).toHaveURL(/\/orchestrator\?tab=chat$/);
  await expect(page.getByTestId('task.tabs.chat')).toHaveAttribute('aria-current', 'page');
  await expect(switcher).toHaveText('Acme AG');
  // a link of the page to its own task (Details -> "Pull requests") stays at the page's address: no new start, the
  // private org's channel keeps running, Acme stays selected
  await page.getByTestId('task.tabs.details').click();
  await page.getByTestId('task.tabs.pulls').click();
  await expect(page).toHaveURL(/\/orchestrator\?tab=pulls$/);
  await expect(page.getByTestId('task.tabs.pulls')).toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('hosted.progress')).toHaveCount(0);
  await expect(switcher).toHaveText('Acme AG');
  expect(streams.at(-1)).toBe(ada.org);
  // "Back" of "Claude Code" leads to the start page of the selected org, never into the private one
  await page.getByTestId('task.tabs.terminal').click();
  await page.getByTestId('task.back').click();
  await expect(page).toHaveURL(new RegExp(`/o/${acme}`));
  await expect(switcher).toHaveText('Acme AG');

  // opened from the private org it keeps that one selected, and the chat works there too
  await switcher.click();
  await page.getByTestId('org-switcher.item').filter({ hasText: own }).click();
  await expect(switcher).toHaveText(own);
  await openFromMenu(page);
  await openClaudeCode(page);
  await expect(switcher).toHaveText(own);
  await prompt(page, 'Hello from the private org');
  await expect(switcher).toHaveText(own);
});

test('a failed read says so; "Try again" then starts the one orchestrator', async ({ page, baseURL }) => {
  const origin = baseURL!;
  const ada = await freshUser(page, origin, { poolReady: 2 });
  const user = await PageUser.open(page, ada.recoveryCode);
  let blocked = 1;
  await page.route('**/v1/me/orchestrator', async (route) => {
    if (blocked-- > 0) return route.abort();
    return route.fallback();
  });
  await openFromMenu(page);
  await expect(page.getByTestId('hosted.error')).toBeVisible();
  expect(await named(user)).toBeNull(); // nothing was created
  await page.getByTestId('hosted.retry').click();
  await expect(page.getByTestId('hosted.progress')).toBeVisible();
  const found = await withSession(user);
  await walk(found.session.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  await approve(origin, user, found.session.session_id);
  await openClaudeCode(page);
});
