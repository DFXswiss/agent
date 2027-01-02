// "Connected agents" in the settings and its "Security activity" (06-web.md section 8.3, 11-agent-access.md sections
// 5.3 and 7) in jsdom against a scripted client: loading, failure and retry, every orchestrator (ADR-432: several at
// once, local and on the platform, each disconnected on its own) and the earlier agents with opened labels (unknown
// agent, never used), no orchestrator,
// the `?agent=` hint, the dialogs of "Disconnect" and "Disconnect all agents" with a refused attempt, and the account
// audit with its agent markers.
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { Prefs } from '../../src/core/account/prefs';
import { loadAgents } from '../../src/core/agents/list';
import { revokeAgent } from '../../src/core/agents/revoke';
import { sealLabel } from '../../src/core/crypto/agent';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import { PRESENCE_REFRESH_MS } from '../../src/ui/screens/devices/presence';
import { SecurityActivity } from '../../src/ui/settings/sections/agents/SecurityActivity';
import { AgentsSection, section } from '../../src/ui/settings/sections/agents';
import { AgentsScreen } from '../../src/ui/settings/sections/agents/AgentsScreen';
import { SecurityActivityScreen } from '../../src/ui/settings/sections/agents/SecurityActivityScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { ensureOrg } from '../../src/core/store/slices/orgs';
import { AGENT, agentWorld, answerOf, type Handler, OTHER, USER } from '../core/agents/world';
import { appStandIn } from './app-stand-in';
import { readOn, toEnd } from './reach';

// the passkey flows run real WebCrypto: allow them time on a loaded machine
configure({ asyncUtilTimeout: 10_000 });

// the entry itself is tested in `tests/core/agents/grant.test.ts`
const grant = vi.hoisted(() => ({
  grantable: vi.fn((_store: unknown, _agentId: string) => false),
  grantFullAccess: vi.fn(async (_context: unknown, _agents: readonly string[]) => undefined),
  carryFullAccess: vi.fn(async () => false),
}));
vi.mock('../../src/core/agents/grant', () => grant);

const T = '2026-11-23T12:00:00.000Z';
const THIRD = '01a1ee56-5e00-7aaa-8d68-1fafbfc5d917';

/** "Disconnect" of an agent's row: the row's menu opened first (the card table's row menu). */
function disconnectIn(item: HTMLElement): HTMLElement {
  fireEvent.click(within(item).getByTestId('agents.item.menu.more'));
  return within(item).getByTestId('agents.item.disconnect');
}

/** Whether the row's menu, opened for it, has "Confirm full access"; one menu is open at a time. */
function offersFullAccess(item: HTMLElement): boolean {
  disconnectIn(item);
  return within(item).queryByTestId('agents.item.full-access') !== null;
}

type World = Awaited<ReturnType<typeof agentWorld>>;

/** The cards "Connected agents" and "Security activity" of the page "Account" (two sections of the registry). */
function AccountCards() {
  return (
    <>
      <AgentsSection />
      <SecurityActivity />
    </>
  );
}

/** Preferences of a browser that keeps what it is given. */
function browserPrefs(): Prefs {
  const kept = new Map<string, string>();
  return new Prefs({
    getItem: (key) => kept.get(key) ?? null,
    setItem: (key, value) => void kept.set(key, value),
    removeItem: (key) => void kept.delete(key),
  });
}

function mount(w: World, element: ReactNode, path = '/settings', prefs: Prefs = browserPrefs()) {
  const router = createMemoryRouter(
    [
      { path: '/settings', element },
      { path: '/settings/agents', element: <AgentsScreen /> },
      { path: '/settings/activity', element: <SecurityActivityScreen /> },
    ],
    { initialEntries: [path] },
  );
  const tasks = { ...w.context, now: () => Date.parse(T) };
  const app = appStandIn({ store: w.store, tasks, client: w.client, prefs });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return prefs;
}

const auditRow = (seq: number, agent_id?: string) => ({
  seq,
  at: T,
  actor_id: USER,
  actor_kind: 'user',
  action: 'agent.confirm',
  result: 'ok',
  org_id: null,
  wg_id: null,
  task_id: null,
  session_id: null,
  device_id: null,
  target_kind: null,
  target_id: null,
  detail: {},
  event_id: null,
  ...(agent_id !== undefined && { agent_id }),
});

/** Twelve orchestrators and sixty earlier agents of the user, as the hub lists them. */
async function manyAgents(w: World): Promise<unknown[]> {
  return Promise.all(
    Array.from({ length: 72 }, async (_, i) => {
      const agent_id = `01a1ee56-5e00-7000-8000-${String(i).padStart(12, '0')}`;
      return {
        agent_id,
        state: i < 12 ? 'active' : 'revoked',
        label_ct: await sealLabel(w.identity.kemPublic(), agent_id, USER, { name: `Agent ${i}`, host: 'Mac' }),
        created_at: T,
        confirmed_at: T,
        claimed_at: T,
        last_used_at: T,
        revoked_at: i < 12 ? null : T,
        replaces: null,
      };
    }),
  );
}

async function world(routes: Record<string, Handler>) {
  return agentWorld((method, target, body) => {
    const key = `${method} ${target.split('?')[0]}`;
    const handler = routes[key];
    if (handler === undefined) throw new HubError('not_found', 404);
    return handler(method, target, body);
  });
}

describe('AgentsSection', () => {
  it('is registered in the settings', () => {
    expect(section).toMatchObject({ id: 'agents', titleKey: 'agents.title' });
    // no number beside the title: the connected orchestrators would be a count of the listed agents by their state,
    // a figure the hub does not send (rule E-58)
    expect(section.Count).toBeUndefined();
  });

  it('reads the agents again while the section is open (owner rule 2026-12-10)', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      let reads = 0;
      const w = await world({
        'GET /v1/me/agents': (_m, target) => {
          if (target.includes('state=live')) reads += 1;
          return answerOf([], target);
        },
        'GET /v1/me/audit': () => ({ rows: [], next_before: null }),
      });
      mount(w, <AccountCards />);
      await waitFor(() => expect(reads).toBe(1));
      act(() => vi.advanceTimersByTime(PRESENCE_REFRESH_MS));
      await waitFor(() => expect(reads).toBe(2));
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows an agent as disconnected at once when the banner of the shell disconnected it', async () => {
    let state = 'active';
    let reads = 0;
    const row = () => ({
      agent_id: AGENT,
      state,
      label_ct: '',
      created_at: T,
      confirmed_at: T,
      claimed_at: T,
      last_used_at: T,
      revoked_at: null,
      replaces: null,
    });
    const w = await world({
      'GET /v1/me/agents': (_m, target) => {
        if (target.includes('state=live')) reads += 1;
        return answerOf([row()], target);
      },
      [`DELETE /v1/me/agents/${AGENT}`]: () => {
        state = 'revoked';
        return {};
      },
    });
    mount(w, <AgentsSection />);
    expect(await screen.findByTestId('agents.item')).toHaveAttribute('data-state', 'active');
    // the first load of the whole list and one that brings the same agents are no reason to read again
    await act(() => loadAgents(w.context));
    await act(() => loadAgents(w.context));
    expect(reads).toBe(1);
    await act(() => revokeAgent({ ...w.context, refreshLog: async () => true }, AGENT));
    await waitFor(() => expect(screen.getByTestId('agents.item')).toHaveAttribute('data-state', 'revoked'));
    expect(reads).toBe(2);
    expect(within(screen.getByTestId('agents.history')).getByTestId('agents.item')).toBeInTheDocument();
  });

  it('lists the agents, disconnects one and all, and shows the account audit', async () => {
    let agents: unknown[] = [];
    let failRevoke = true;
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      [`DELETE /v1/me/agents/${AGENT}`]: () => {
        if (failRevoke) {
          failRevoke = false;
          throw new HubError('unavailable', 503);
        }
        return {};
      },
      'DELETE /v1/me/agents': () => ({ revoked: 1 }),
      'GET /v1/me/audit': () => ({
        rows: [auditRow(3), auditRow(2, AGENT), auditRow(1, USER)],
        next_before: null,
        total: 3,
      }),
    });
    const kem = w.identity.kemPublic();
    const base = { created_at: T, confirmed_at: T, claimed_at: T, revoked_at: null, last_used_at: T };
    agents = [
      {
        ...base,
        agent_id: AGENT,
        state: 'active',
        label_ct: await sealLabel(kem, AGENT, USER, { name: 'Claude Code', host: 'Mac' }),
        replaces: THIRD,
      },
      {
        ...base,
        agent_id: OTHER,
        state: 'confirmed',
        label_ct: await sealLabel(kem, OTHER, 'someone-else', { name: 'x', host: 'y' }),
        replaces: null,
        last_used_at: null,
      },
      {
        ...base,
        agent_id: THIRD,
        state: 'expired',
        label_ct: await sealLabel(kem, THIRD, USER, { name: 'Helper', host: 'Mac' }),
        replaces: OTHER,
      },
    ];
    mount(w, <AccountCards />, '/settings?agent=failed');
    expect(screen.getByTestId('agents.hint.failed')).toBeInTheDocument();
    expect(screen.getByTestId('agents.loading')).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByTestId('agents.item')).toHaveLength(3));
    const items = screen.getAllByTestId('agents.item');
    expect(items.map((item) => within(item).getByTestId('agents.item.name').textContent)).toEqual([
      'Claude Code',
      'Unknown agent',
      'Helper',
    ]);
    // every live agent is one of the orchestrators (ADR-432); the rest is history; no agent names one it replaced
    expect(within(screen.getByTestId('agents.main')).getAllByTestId('agents.item')).toEqual([items[0], items[1]]);
    expect(screen.getByTestId('agents.main')).toHaveTextContent('Orchestrators');
    expect(within(screen.getByTestId('agents.history')).getAllByTestId('agents.item')).toEqual([items[2]]);
    expect(screen.queryByTestId('agents.item.replaces')).toBeNull();
    expect(screen.getByTestId('agents.section')).not.toHaveTextContent('Replace');
    expect(within(items[0]!).getByTestId('agents.item.kind')).toHaveTextContent('Local');
    expect(within(items[1]!).getByTestId('agents.item.last-used')).toHaveTextContent('Not used yet');
    expect(within(items[1]!).queryByTestId('agents.item.host')).toBeNull();
    expect(within(items[2]!).queryByTestId('agents.item.disconnect')).toBeNull();
    expect(within(items[1]!).getByTestId('agents.item.state')).toHaveTextContent('Waiting for the agent');

    // the account audit: by you, by a known agent, by an unknown agent; every row is shown, so no link to its list page
    await waitFor(() =>
      expect(screen.getAllByTestId('agents.activity.row.who').map((item) => item.textContent)).toEqual([
        'by you',
        'by agent Claude Code',
        'by agent',
      ]),
    );
    expect(screen.queryByTestId('agents.activity.newest.show-all')).toBeNull();
    expect(screen.queryByTestId('agents.main.newest.show-all')).toBeNull();

    // disconnect one: refused first, then done; the unknown agent's dialog names it so
    fireEvent.click(disconnectIn(items[1]!));
    expect(screen.getByTestId('agents.dialog')).toHaveTextContent('Disconnect Unknown agent?');
    fireEvent.click(screen.getByTestId('agents.dialog.cancel'));
    fireEvent.click(disconnectIn(items[0]!));
    expect(screen.getByTestId('agents.dialog')).toHaveTextContent('Disconnect Claude Code?');
    fireEvent.click(screen.getByTestId('agents.dialog.confirm'));
    expect(await screen.findByTestId('agents.dialog.failed')).toHaveAttribute('data-code', 'unavailable');
    fireEvent.click(screen.getByTestId('agents.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('agents.dialog')).toBeNull());

    // disconnect all
    fireEvent.click(screen.getByTestId('agents.disconnect-all'));
    expect(screen.getByTestId('agents.dialog.body')).toHaveTextContent('Every agent loses all access at once:');
    agents = [];
    fireEvent.click(screen.getByTestId('agents.dialog.confirm'));
    expect(await screen.findByTestId('agents.empty')).toHaveTextContent('No AI agent is connected.');
    expect(screen.queryByTestId('agents.disconnect-all')).toBeNull();
  });

  it('marks own-identity and held-identity agents, says what a held copy keeps, and cleans up the logs', async () => {
    const label = (id: string, w: World) => sealLabel(w.identity.kemPublic(), id, USER, { name: 'Bot', host: 'Mac' });
    let agents: unknown[] = [];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      [`DELETE /v1/me/agents/${AGENT}`]: () => ({}),
      'DELETE /v1/me/agents': () => ({ revoked: 1 }),
      'GET /v1/me/audit': () => ({ rows: [], next_before: null }),
    });
    const row = async (agent_id: string, extra: Record<string, unknown>) => ({
      agent_id,
      state: 'active',
      label_ct: await label(agent_id, w),
      created_at: T,
      confirmed_at: T,
      claimed_at: T,
      last_used_at: null,
      revoked_at: null,
      replaces: null,
      remote: false,
      own_identity: false,
      held_identity: false,
      gen: null,
      revoked_reason: null,
      ...extra,
    });
    agents = [
      await row(AGENT, {
        own_identity: true,
        gen: 2,
        passkeys: [{ credential_id: 'AAAA', created_at: T, last_used_at: null }],
      }),
      await row(OTHER, { held_identity: true }),
      await row(THIRD, { own_identity: true, remote: true, gen: 1, state: 'revoked' }),
    ];
    ensureOrg(w.store, 'org-a');
    let release: (() => void) | null = null;
    const refreshLog = () => new Promise<boolean>((resolve) => (release = () => resolve(true)));
    const router = createMemoryRouter([{ path: '/settings', element: <AccountCards /> }], {
      initialEntries: ['/settings'],
    });
    const app = { store: w.store, tasks: { ...w.context, refreshLog, now: () => Date.parse(T) }, client: w.client };
    render(
      <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    const items = await screen.findAllByTestId('agents.item');
    expect(within(items[0]!).getByTestId('agents.item.runs')).toHaveTextContent(
      'Runs on its computer with its own key',
    );
    expect(within(items[0]!).queryByTestId('agents.item.held')).toBeNull();
    expect(within(items[0]!).getByTestId('agents.item.passkeys')).toHaveTextContent(
      'Passkeys of its own, which end with it: 1',
    );
    expect(within(items[1]!).queryByTestId('agents.item.passkeys')).toBeNull();
    expect(within(items[1]!).getByTestId('agents.item.held')).toHaveTextContent('Received a copy of your account key');
    expect(within(items[1]!).queryByTestId('agents.item.runs')).toBeNull();
    expect(within(items[2]!).queryByTestId('agents.item.runs')).toBeNull();
    // an own-identity agent: no word about a copy of the account key
    fireEvent.click(disconnectIn(items[0]!));
    expect(screen.getByTestId('agents.dialog.body')).toHaveTextContent('it is removed from every organization');
    expect(screen.queryByTestId('agents.dialog.held')).toBeNull();
    fireEvent.click(screen.getByTestId('agents.dialog.cancel'));
    // a held copy keeps opening what is encrypted for the user
    fireEvent.click(disconnectIn(items[1]!));
    expect(screen.getByTestId('agents.dialog.held')).toHaveTextContent(
      'That copy keeps opening what is encrypted for you',
    );
    fireEvent.click(screen.getByTestId('agents.dialog.cancel'));
    fireEvent.click(screen.getByTestId('agents.disconnect-all'));
    expect(screen.getByTestId('agents.dialog.held')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('agents.dialog.cancel'));
    // the disconnect waits for the log clean-up
    const only = [await row(AGENT, { own_identity: true, gen: 2 })];
    agents = only;
    fireEvent.click(disconnectIn(items[0]!));
    fireEvent.click(screen.getByTestId('agents.dialog.confirm'));
    expect(await screen.findByTestId('agents.dialog.cleaning')).toHaveTextContent('Removing the agent');
    // the clean-up starts after the revocation and the reload of the list
    await waitFor(() => expect(release).not.toBeNull());
    act(() => release!());
    await waitFor(() => expect(screen.queryByTestId('agents.dialog')).toBeNull());
    await waitFor(() => expect(screen.getAllByTestId('agents.item')).toHaveLength(1));
    await act(async () => {
      fireEvent.click(screen.getByTestId('agents.disconnect-all'));
    });
    expect(screen.queryByTestId('agents.dialog.held')).toBeNull();
  });

  it('shows failures with a retry and an empty account audit', async () => {
    let fail = true;
    const w = await world({
      'GET /v1/me/agents': (_m, target) => {
        if (fail) throw new HubError('unavailable', 503);
        return answerOf([], target);
      },
      'GET /v1/me/audit': () => ({ rows: [], next_before: null }),
    });
    mount(w, <AccountCards />, '/settings?agent=connected');
    expect(screen.getByTestId('agents.hint.connected')).toBeInTheDocument();
    expect(await screen.findByTestId('agents.load-failed')).toHaveTextContent('The agents could not be loaded');
    fail = false;
    await act(async () => fireEvent.click(screen.getByTestId('agents.retry')));
    expect(await screen.findByTestId('agents.empty')).toBeInTheDocument();
    expect(await screen.findByTestId('agents.activity.empty')).toBeInTheDocument();
  });

  it('lists two orchestrators, a local one and one on the platform, and disconnects only the chosen one', async () => {
    let agents: unknown[] = [];
    const revoked: string[] = [];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      [`DELETE /v1/me/agents/${AGENT}`]: () => {
        revoked.push(AGENT);
        return {};
      },
      [`DELETE /v1/me/agents/${OTHER}`]: () => {
        revoked.push(OTHER);
        return {};
      },
      'GET /v1/me/audit': () => ({ rows: [], next_before: null }),
    });
    const kem = w.identity.kemPublic();
    const base = { created_at: T, confirmed_at: T, claimed_at: T, revoked_at: null, replaces: null, state: 'active' };
    const platform = {
      ...base,
      agent_id: AGENT,
      label_ct: await sealLabel(kem, AGENT, USER, { name: 'Orchestrator', host: 'DFX' }),
      last_used_at: '2026-11-23T11:00:00.000Z',
      own_identity: true,
      gen: 2,
      session_id: THIRD,
    };
    const local = {
      ...base,
      agent_id: OTHER,
      label_ct: await sealLabel(kem, OTHER, USER, { name: 'Claude Code', host: 'Laptop' }),
      last_used_at: null,
      own_identity: true,
      gen: 1,
    };
    agents = [platform, local];
    mount(w, <AccountCards />);
    await waitFor(() =>
      expect(within(screen.getByTestId('agents.main')).getAllByTestId('agents.item')).toHaveLength(2),
    );
    const items = within(screen.getByTestId('agents.list')).getAllByTestId('agents.item');
    expect(items.map((item) => item.getAttribute('data-kind'))).toEqual(['platform', 'local']);
    expect(within(items[0]!).getByTestId('agents.item.name')).toHaveTextContent('Orchestrator');
    expect(within(items[0]!).getByTestId('agents.item.kind')).toHaveTextContent('On the platform');
    expect(within(items[0]!).getByTestId('agents.item.session')).toHaveAttribute('data-session', THIRD);
    expect(within(items[0]!).getByTestId('agents.item.last-used')).toHaveAttribute(
      'title',
      expect.stringMatching(/^Last used /),
    );
    expect(within(items[1]!).getByTestId('agents.item.name')).toHaveTextContent('Claude Code');
    expect(within(items[1]!).getByTestId('agents.item.kind')).toHaveTextContent('Local');
    expect(within(items[1]!).getByTestId('agents.item.host')).toHaveTextContent('on Laptop');
    expect(within(items[1]!).getByTestId('agents.item.last-used')).toHaveTextContent('Not used yet');
    expect(screen.queryByTestId('agents.history')).toBeNull();
    // "Disconnect" on the local one revokes only it; the orchestrator on the platform stays in the list
    fireEvent.click(disconnectIn(items[1]!));
    expect(screen.getByTestId('agents.dialog')).toHaveTextContent('Disconnect Claude Code?');
    agents = [platform, { ...local, state: 'revoked', revoked_at: T }];
    fireEvent.click(screen.getByTestId('agents.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('agents.dialog')).toBeNull());
    expect(revoked).toEqual([OTHER]);
    await waitFor(() =>
      expect(within(screen.getByTestId('agents.list')).getAllByTestId('agents.item')).toHaveLength(1),
    );
    expect(within(screen.getByTestId('agents.list')).getByTestId('agents.item')).toHaveAttribute('data-agent', AGENT);
    // the history is a read of its own and may come after the list
    expect(within(await screen.findByTestId('agents.history')).getByTestId('agents.item')).toHaveAttribute(
      'data-agent',
      OTHER,
    );
  });

  it('states the full access the person confirmed here before, without a word, when the list opens', async () => {
    const FOURTH = '01a1ee56-5e00-7bbb-8d68-1fafbfc5d917';
    grant.grantable.mockImplementation(() => true);
    grant.grantFullAccess.mockReset().mockResolvedValue(undefined);
    const agents = [
      {
        ...{ agent_id: FOURTH, state: 'active', label_ct: '', created_at: T, confirmed_at: T, claimed_at: T },
        ...{ last_used_at: T, revoked_at: null, replaces: null, own_identity: true, gen: 1, full_access: true },
      },
    ];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      'GET /v1/me/audit': () => ({ rows: [], next_before: null }),
    });
    const prefs = browserPrefs();
    prefs.addStatedFull(USER, [FOURTH]);
    mount(w, <AccountCards />, '/settings', prefs);
    const [item] = await screen.findAllByTestId('agents.item');
    // a log still owes it (an organization that did not take it, or one joined since): written, and nobody is asked
    await waitFor(() => expect(grant.grantFullAccess.mock.calls.map(([, asked]) => asked)).toEqual([[FOURTH]]));
    expect(screen.queryByTestId('agents.full.notice')).toBeNull();
    expect(offersFullAccess(item!)).toBe(false);
    expect(screen.queryByTestId('agents.full')).toBeNull();
    grant.grantable.mockImplementation(() => false);
  });

  it('names the agents that wait in one line, takes one confirmation and never asks again after a refusal', async () => {
    grant.grantable.mockImplementation((_store, agentId) => agentId !== THIRD);
    grant.grantFullAccess.mockReset().mockRejectedValueOnce(new HubError('peer_outdated', 409));
    const row = (agent_id: string, extra: Record<string, unknown>) => ({
      ...{ agent_id, state: 'active', label_ct: '', created_at: T, confirmed_at: T, claimed_at: T, last_used_at: T },
      ...{ revoked_at: null, replaces: null, own_identity: true, gen: 1, ...extra },
    });
    const agents = [
      row(AGENT, { full_access: true }),
      row(OTHER, { full_access: false, session_id: THIRD }), // made from a session
      row(THIRD, { full_access: true }), // its logs name the kind already
    ];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      'GET /v1/me/audit': () => ({ rows: [], next_before: null }),
    });
    const prefs = mount(w, <AccountCards />);
    const items = await screen.findAllByTestId('agents.item');
    expect(items.map(offersFullAccess)).toEqual([true, false, false]);
    // the one line above the list says that an agent waits, and opens the same dialog as the row's menu
    expect(screen.getAllByTestId('agents.full.notice')).toHaveLength(1);
    expect(screen.getByTestId('agents.full.notice')).toHaveTextContent('one-time confirmation of full access');
    fireEvent.click(screen.getByTestId('agents.full.notice.open'));
    expect(screen.getByTestId('agents.full.body')).toHaveTextContent('with your own account');
    fireEvent.click(screen.getByTestId('agents.full.confirm'));
    expect(await screen.findByTestId('agents.full.failed')).toHaveAttribute('data-code', 'peer_outdated');
    // the confirmation is given and remembered: the rest follows by itself, and nothing offers it a second time
    expect(screen.getByTestId('agents.full.failed')).toHaveTextContent('you need not confirm again');
    expect(screen.queryByTestId('agents.full.confirm')).toBeNull();
    expect(prefs.statedFull(USER)).toEqual([AGENT]);
    fireEvent.click(screen.getByTestId('agents.full.cancel'));
    await waitFor(() => expect(screen.queryByTestId('agents.full')).toBeNull());
    expect(screen.queryByTestId('agents.full.notice')).toBeNull();
    expect(items.map(offersFullAccess)).toEqual([false, false, false]);
    expect(grant.grantFullAccess.mock.calls.map(([, agents]) => agents)).toEqual([[AGENT]]);
  });

  it('confirms the full access of every waiting agent of the person with one confirmation', async () => {
    grant.grantable.mockImplementation(() => true);
    grant.grantFullAccess.mockClear();
    const row = (agent_id: string, extra: Record<string, unknown>) => ({
      ...{ agent_id, state: 'active', label_ct: '', created_at: T, confirmed_at: T, claimed_at: T, last_used_at: T },
      ...{ revoked_at: null, replaces: null, own_identity: true, gen: 1, ...extra },
    });
    const agents = [
      row(AGENT, { full_access: true }),
      row(THIRD, { full_access: true }),
      row(OTHER, { full_access: false, session_id: THIRD }), // made from a session: never part of it
    ];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      'GET /v1/me/audit': () => ({ rows: [], next_before: null }),
    });
    await loadAgents(w.context); // the person's whole list, as the shell holds it
    mount(w, <AccountCards />);
    const items = await screen.findAllByTestId('agents.item');
    const offering = items.filter(offersFullAccess);
    expect(offering).toHaveLength(2);
    disconnectIn(offering[0]!);
    fireEvent.click(within(offering[0]!).getByTestId('agents.item.full-access'));
    fireEvent.click(screen.getByTestId('agents.full.confirm'));
    await waitFor(() => expect(screen.queryByTestId('agents.full')).toBeNull());
    // one call for both, none for the agent of a session
    expect(grant.grantFullAccess.mock.calls.map(([, asked]) => [...asked].sort())).toEqual([[AGENT, THIRD].sort()]);
    grant.grantable.mockImplementation(() => false);
  });

  it('shows the history without an orchestrator', async () => {
    let agents: unknown[] = [];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      'GET /v1/me/audit': () => ({ rows: [], next_before: null }),
    });
    const kem = w.identity.kemPublic();
    const base = { created_at: T, confirmed_at: T, claimed_at: T, last_used_at: T, revoked_at: T, state: 'revoked' };
    agents = [
      {
        ...base,
        agent_id: AGENT,
        label_ct: await sealLabel(kem, AGENT, USER, { name: 'Helper', host: 'Mac' }),
        replaces: OTHER,
      },
      {
        ...base,
        agent_id: OTHER,
        label_ct: await sealLabel(kem, OTHER, USER, { name: 'Claude Code', host: 'Mac' }),
        replaces: null,
      },
    ];
    mount(w, <AccountCards />);
    expect(await screen.findByTestId('agents.main.none')).toHaveTextContent('No orchestrator is connected.');
    const items = within(screen.getByTestId('agents.history')).getAllByTestId('agents.item');
    expect(items).toHaveLength(2);
    expect(screen.queryByTestId('agents.item.replaces')).toBeNull();
    expect(screen.queryByTestId('agents.disconnect-all')).toBeNull();
  });

  it('shows ten agents of each half and ten rows of the audit, with the totals and the links', async () => {
    let agents: unknown[] = [];
    const targets: string[] = [];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => {
        targets.push(target);
        return answerOf(agents, target);
      },
      'GET /v1/me/audit': (_m, target) => {
        targets.push(target);
        return { rows: Array.from({ length: 10 }, (_, i) => auditRow(1000 - i)), next_before: 'c1', total: 412 };
      },
    });
    agents = await manyAgents(w);
    mount(w, <AccountCards />);
    await waitFor(() => expect(screen.getAllByTestId('agents.item')).toHaveLength(20));
    await waitFor(() => expect(screen.getAllByTestId('agents.activity.row')).toHaveLength(10));
    const links = ['agents.main.newest', 'agents.history.newest', 'agents.activity.newest'].map((id) =>
      screen.getByTestId(`${id}.show-all`),
    );
    expect(links.map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
      ['Show all 12', '/settings/agents?state=live'],
      ['Show all 60', '/settings/agents?state=ended'],
      ['Show all 412', '/settings/activity'],
    ]);
    // nothing past the ten is asked for; the whole list without a parameter is read once for the names of the agents
    expect(targets.filter((target) => target.includes('?')).every((target) => target.includes('limit=10'))).toBe(true);
  });

  it('lists every agent on its page, filtered by the hub, and disconnects one there', async () => {
    let agents: unknown[] = [];
    const first = '01a1ee56-5e00-7000-8000-000000000000';
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      [`DELETE /v1/me/agents/${first}`]: () => ({}),
      'GET /v1/me/audit': () => ({ rows: [], next_before: null }),
    });
    agents = await manyAgents(w);
    mount(w, <AccountCards />, '/settings/agents?state=live');
    expect(await screen.findByTestId('agents.all.title')).toHaveTextContent('Connected agents');
    expect(screen.getByTestId('agents.all.back')).toHaveAttribute('href', '/settings');
    await waitFor(() => expect(screen.getAllByTestId('agents.item')).toHaveLength(12));
    fireEvent.click(disconnectIn(screen.getAllByTestId('agents.item')[0]!));
    agents = agents.slice(1);
    fireEvent.click(screen.getByTestId('agents.dialog.confirm'));
    await waitFor(() => expect(screen.getAllByTestId('agents.item')).toHaveLength(11));
    expect(screen.queryByTestId('agents.dialog')).toBeNull();
  });

  it('shows the earlier agents without a menu, and says so when a page of the list does not load', async () => {
    let agents: unknown[] = [];
    let fail = true;
    const w = await world({
      'GET /v1/me/agents': (_m, target) => {
        if (fail) throw new HubError('unavailable', 503);
        return answerOf(agents, target);
      },
    });
    agents = await manyAgents(w);
    mount(w, <AccountCards />, '/settings/agents?state=ended');
    expect(await screen.findByTestId('agents.load-failed')).toHaveTextContent('The agents could not be loaded');
    fail = false;
    fireEvent.click(screen.getByTestId('agents.retry'));
    await waitFor(() => expect(screen.getAllByTestId('agents.item').length).toBeGreaterThan(0));
    toEnd('agents.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('agents.item')).toHaveLength(60));
    expect(screen.queryByTestId('agents.item.menu.more')).toBeNull();
  });

  it('lists every agent, live and earlier, on its page without a filter', async () => {
    let agents: unknown[] = [];
    const targets: string[] = [];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => {
        targets.push(target);
        return answerOf(agents, target);
      },
    });
    agents = await manyAgents(w);
    mount(w, <AccountCards />, '/settings/agents');
    await waitFor(() => expect(screen.getAllByTestId('agents.item').length).toBeGreaterThan(0));
    // the hub is asked for no half of the list
    expect(targets.every((target) => !target.includes('state='))).toBe(true);
    toEnd('agents.all.rows');
    const states = screen.getAllByTestId('agents.item').map((item) => item.dataset.state);
    expect(states).toHaveLength(72);
    expect(states.filter((state) => state === 'active')).toHaveLength(12);
    expect(states.filter((state) => state === 'revoked')).toHaveLength(60);
  });

  it('has the hub list the agents oldest first, also of one half, and offers no such order without it', async () => {
    let agents: unknown[] = [];
    const targets: string[] = [];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => {
        targets.push(target);
        const oldest = target.includes('sort=oldest');
        return answerOf(oldest ? [...agents].reverse() : agents, target);
      },
    });
    agents = await manyAgents(w);
    mount(w, <AccountCards />, '/settings/agents?state=live');
    const shown = () => screen.getAllByTestId('agents.item').map((item) => item.dataset.agent);
    await waitFor(() => expect(shown()).toHaveLength(12));
    const newest = shown();
    const sort = screen.getByTestId('agents.all.sort') as HTMLSelectElement;
    fireEvent.change(sort, { target: { value: 'oldest' } });
    // the control stays while the order is read
    expect(screen.getByTestId('agents.all.sort')).toHaveValue('oldest');
    await waitFor(() => expect(shown()).toEqual([...newest].reverse()));
    expect(targets.at(-1)).toBe('/v1/me/agents?limit=100&state=live&sort=oldest');
    // under a filter the browser counts nothing: no number above the list, and none in the rows
    expect(screen.queryByTestId('agents.all.count')).toBeNull();
    const sizes = screen
      .getAllByTestId('agents.item')
      .map((item) => item.closest('[aria-setsize]')!.getAttribute('aria-setsize'));
    expect(new Set(sizes)).toEqual(new Set(['-1']));
    cleanup();
    const before = await world({
      'GET /v1/me/agents': (_m, target) => {
        if (target.includes('sort=')) throw new HubError('request_invalid', 400);
        return answerOf(agents, target);
      },
    });
    agents = await manyAgents(before);
    mount(before, <AccountCards />, '/settings/agents?state=live&sort=oldest');
    await waitFor(() => expect(shown()).toEqual(newest));
    const options = [...(screen.getByTestId('agents.all.sort') as HTMLSelectElement).options];
    expect(options.map((option) => option.value)).toEqual(['newest', 'name']);
  });

  it('orders by name and searches only once every agent is read', async () => {
    let agents: unknown[] = [];
    let fail = false;
    let release: () => void = () => undefined;
    let gate = Promise.resolve();
    const hold = () => {
      gate = new Promise((resolve) => (release = resolve));
    };
    const w = await world({
      'GET /v1/me/agents': async (_m, target) => {
        if (target.includes('before=')) {
          await gate;
          if (fail) throw new HubError('unavailable', 503);
        }
        // two pages of the 72 agents
        return answerOf(agents, target.replace('limit=100', 'limit=50'));
      },
    });
    const made = (await manyAgents(w)) as Record<string, unknown>[];
    const id = (at: number) => made[at]!.agent_id;
    // the first page holds no name that comes first, and one label that does not open: it has no name to order by
    agents = made.map((agent, at) => (at === 5 ? { ...agent, label_ct: 'AAAA' } : agent)).reverse();
    const shown = () => screen.getAllByTestId('agents.item').map((item) => item.dataset.agent);
    hold();
    mount(w, <AccountCards />, '/settings/agents?sort=name');
    expect(await screen.findByTestId('agents.all.reading')).toHaveTextContent('once every agent is loaded');
    // the order of the hub, although the address names the other one
    expect(shown().slice(0, 2)).toEqual([id(71), id(70)]);
    const sort = screen.getByTestId('agents.all.sort') as HTMLSelectElement;
    expect([...sort.options].map((option) => option.value)).toEqual(['newest', 'oldest', 'name']);
    release();
    await waitFor(() => expect(shown()[0]).toBe(id(0)));
    expect(screen.queryByTestId('agents.all.reading')).toBeNull();
    toEnd('agents.all.rows');
    expect(shown().at(-1)).toBe(id(5));
    cleanup();

    hold();
    fail = true;
    mount(w, <AccountCards />, '/settings/agents');
    await waitFor(() => expect(screen.getAllByTestId('agents.item').length).toBeGreaterThan(0));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search by name or computer' }), {
      target: { value: 'agent 0' },
    });
    // neither a result nor that there is none, not even when the next page does not load
    const silent = () => {
      for (const part of ['agents.item', 'agents.empty', 'agents.all.none', 'agents.all.none-loaded'])
        expect(screen.queryByTestId(part), part).toBeNull();
    };
    expect(screen.getByTestId('agents.all.reading')).toBeVisible();
    silent();
    release();
    expect(await screen.findByTestId('agents.load-failed')).toBeVisible();
    // the error does not replace why the search shows nothing
    expect(screen.getByTestId('agents.all.reading')).toBeVisible();
    silent();
    fail = false;
    fireEvent.click(screen.getByTestId('agents.retry'));
    await waitFor(() => expect(shown()).toEqual([id(0)]));
    // by the computer as well; the agent without an open label is not found, and what the hub can read is not searched
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'mac' } });
    await waitFor(() => expect(shown().length).toBeGreaterThan(1));
    toEnd('agents.all.rows');
    expect(shown()).toHaveLength(71);
    expect(shown()).not.toContain(id(5));
    // the name is sealed, so the client searches; a number of the hits is still none of its own to make (E-101)
    expect(screen.queryByTestId('agents.all.count')).toBeNull();
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'disconnected' } });
    expect(await screen.findByTestId('agents.all.none')).toBeVisible();
  });

  it('lists the whole account audit on its page and reads on with the cursor', async () => {
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf([], target),
      'GET /v1/me/audit': (_method, target) =>
        target.includes('before=')
          ? { rows: Array.from({ length: 30 }, (_, i) => auditRow(30 - i)), next_before: null, total: 130 }
          : { rows: Array.from({ length: 100 }, (_, i) => auditRow(1000 - i)), next_before: 'c1', total: 130 },
    });
    mount(w, <AccountCards />, '/settings/activity');
    const rows = () => screen.getAllByTestId('agents.activity.row');
    await waitFor(() => expect(rows()).toHaveLength(50));
    // the number of the hub, while a further page follows
    expect(screen.getByTestId('agents.activity.all.count')).toHaveTextContent('130 entries');
    expect(screen.getByTestId('agents.activity.all.rows').closest('[data-list]')).toHaveAttribute(
      'data-list',
      'settings.agents.activity',
    );
    expect(screen.getByTestId('agents.activity.all.back')).toHaveAttribute('href', '/settings');
    readOn('agents.activity.all.rows');
    expect(rows()).toHaveLength(75);
    readOn('agents.activity.all.rows');
    expect(rows()).toHaveLength(100);
    readOn('agents.activity.all.rows');
    await waitFor(() => expect(rows()).toHaveLength(125));
  });

  it('has the hub list the account audit oldest first, without a search', async () => {
    const targets: string[] = [];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf([], target),
      'GET /v1/me/audit': (_method, target) => {
        targets.push(target);
        const rows = [auditRow(2), auditRow(1)];
        return { rows: target.includes('sort=oldest') ? rows.reverse() : rows, next_before: null, total: 2 };
      },
    });
    mount(w, <AccountCards />, '/settings/activity?sort=oldest');
    expect(await screen.findAllByTestId('agents.activity.row')).toHaveLength(2);
    expect(targets).toEqual(['/v1/me/audit?limit=100&sort=oldest']);
    const sort = screen.getByTestId('agents.activity.all.sort') as HTMLSelectElement;
    expect(sort.value).toBe('oldest');
    expect(screen.queryByRole('searchbox')).toBeNull();
    fireEvent.change(sort, { target: { value: 'newest' } });
    await waitFor(() => expect(targets.at(-1)).toBe('/v1/me/audit?limit=100&sort=newest'));
    expect(await screen.findByTestId('agents.activity.all.count')).toHaveTextContent('2 entries');
  });

  it('says on the page of the account audit that there is none, or that it does not load', async () => {
    let fail = true;
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf([], target),
      'GET /v1/me/audit': () => {
        if (fail) throw new HubError('unavailable', 503);
        return { rows: [], next_before: null, total: 0 };
      },
    });
    mount(w, <AccountCards />, '/settings/activity');
    expect(await screen.findByTestId('agents.activity.failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('agents.activity.reload'));
    expect(await screen.findByTestId('agents.activity.empty')).toHaveTextContent('No security activity yet.');
  });

  it('reports an account audit that does not load', async () => {
    const w = await world({ 'GET /v1/me/agents': (_m, target) => answerOf([], target) });
    mount(w, <AccountCards />, '/settings?agent=other');
    expect(await screen.findByTestId('agents.activity.load-failed')).toHaveAttribute('data-code', 'not_found');
    expect(screen.queryByTestId('agents.hint.other')).toBeNull();
  });
});
