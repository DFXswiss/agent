// "Connected agents" in the settings and its "Security activity" (06-web.md section 8.3, 11-agent-access.md sections
// 5.3 and 7) in jsdom against a scripted client: loading, failure and retry, every orchestrator (ADR-432: several at
// once, local and on the platform, each disconnected on its own) and the earlier agents with opened labels (unknown
// agent, never used), no orchestrator,
// the `?agent=` hint, the dialogs of "Disconnect" and "Disconnect all agents" with a refused attempt, and the account
// audit with its agent markers.
import { act, configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { sealLabel } from '../../src/core/crypto/agent';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import { PRESENCE_REFRESH_MS } from '../../src/ui/screens/devices/presence';
import { SecurityActivity } from '../../src/ui/settings/sections/agents/SecurityActivity';
import { AgentsSection, section } from '../../src/ui/settings/sections/agents';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { ensureOrg } from '../../src/core/store/slices/orgs';
import { AGENT, agentWorld, type Handler, OTHER, USER } from '../core/agents/world';
import { appStandIn } from './app-stand-in';

// the passkey flows run real WebCrypto: allow them time on a loaded machine
configure({ asyncUtilTimeout: 10_000 });

const T = '2026-11-23T12:00:00.000Z';
const THIRD = '01a1ee56-5e00-7aaa-8d68-1fafbfc5d917';

/** "Disconnect" of an agent's row: the row's menu opened first (the card table's row menu). */
function disconnectIn(item: HTMLElement): HTMLElement {
  fireEvent.click(within(item).getByTestId('agents.item.menu.more'));
  return within(item).getByTestId('agents.item.disconnect');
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

function mount(w: World, element: ReactNode, path = '/settings') {
  const router = createMemoryRouter([{ path: '/settings', element }], { initialEntries: [path] });
  const app = appStandIn({ store: w.store, tasks: { ...w.context, now: () => Date.parse(T) }, client: w.client });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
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
        'GET /v1/me/agents': () => {
          reads += 1;
          return { agents: [] };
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

  it('lists the agents, disconnects one and all, and shows the account audit', async () => {
    let agents: unknown[] = [];
    let failRevoke = true;
    const w = await world({
      'GET /v1/me/agents': () => ({ agents }),
      [`DELETE /v1/me/agents/${AGENT}`]: () => {
        if (failRevoke) {
          failRevoke = false;
          throw new HubError('unavailable', 503);
        }
        return {};
      },
      'DELETE /v1/me/agents': () => ({ revoked: 1 }),
      'GET /v1/me/audit': (_m, target) =>
        target.includes('before=')
          ? { rows: [auditRow(1, THIRD)], next_before: null }
          : { rows: [auditRow(3), auditRow(2, AGENT)], next_before: 'c' },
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
    const items = await screen.findAllByTestId('agents.item');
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

    // the account audit: by you, by a known agent, "load more", by an unknown agent
    const who = await screen.findAllByTestId('agents.activity.row.who');
    expect(who.map((item) => item.textContent)).toEqual(['by you', 'by agent Claude Code']);
    fireEvent.click(screen.getByTestId('agents.activity.more'));
    await waitFor(() => expect(screen.getAllByTestId('agents.activity.row.who')).toHaveLength(3));
    expect(screen.getAllByTestId('agents.activity.row.who')[2]).toHaveTextContent('by agent');
    expect(screen.queryByTestId('agents.activity.more')).toBeNull();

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
      'GET /v1/me/agents': () => ({ agents }),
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
      await row(AGENT, { own_identity: true, gen: 2 }),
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
    expect(screen.getAllByTestId('agents.item')).toHaveLength(1);
    await act(async () => {
      fireEvent.click(screen.getByTestId('agents.disconnect-all'));
    });
    expect(screen.queryByTestId('agents.dialog.held')).toBeNull();
  });

  it('shows failures with a retry and an empty account audit', async () => {
    let fail = true;
    const w = await world({
      'GET /v1/me/agents': () => {
        if (fail) throw new HubError('unavailable', 503);
        return { agents: [] };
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
      'GET /v1/me/agents': () => ({ agents }),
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
    expect(within(screen.getByTestId('agents.history')).getByTestId('agents.item')).toHaveAttribute(
      'data-agent',
      OTHER,
    );
  });

  it('shows the history without an orchestrator', async () => {
    let agents: unknown[] = [];
    const w = await world({
      'GET /v1/me/agents': () => ({ agents }),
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

  it('windows a long account audit and pages with the cursor (ADR-086 section 1)', async () => {
    let answer: (target: string) => unknown = (target) =>
      target.includes('before=')
        ? { rows: Array.from({ length: 30 }, (_, i) => auditRow(30 - i)), next_before: null }
        : { rows: Array.from({ length: 120 }, (_, i) => auditRow(1000 - i)), next_before: 'c1' };
    const w = await world({
      'GET /v1/me/agents': () => ({ agents: [] }),
      'GET /v1/me/audit': (_method, target) => answer(target),
    });
    mount(w, <AccountCards />);
    const rows = () => screen.getAllByTestId('agents.activity.row');
    await waitFor(() => expect(rows()).toHaveLength(100));
    const list = screen.getByTestId('agents.activity.rows');
    expect(list.closest('[data-list]')).toHaveAttribute('data-list', 'settings.agents.activity');
    expect(screen.queryByTestId('agents.activity.more')).toBeNull();
    fireEvent.click(screen.getByTestId('agents.activity.rows.older'));
    expect(rows()).toHaveLength(120);
    // a page that is still on its way disables the button
    const release: { done: () => void } = { done: () => undefined };
    const first = answer;
    answer = (target) => new Promise((resolve) => (release.done = () => resolve(first(target))));
    fireEvent.click(screen.getByTestId('agents.activity.more'));
    await waitFor(() => expect(screen.getByTestId('agents.activity.more')).toBeDisabled());
    await act(async () => release.done());
    await waitFor(() => expect(rows()).toHaveLength(150));
    expect(screen.queryByTestId('agents.activity.more')).toBeNull();
  });

  it('reports an account audit that does not load', async () => {
    const w = await world({ 'GET /v1/me/agents': () => ({ agents: [] }) });
    mount(w, <AccountCards />, '/settings?agent=other');
    expect(await screen.findByTestId('agents.activity.load-failed')).toHaveAttribute('data-code', 'not_found');
    expect(screen.queryByTestId('agents.hint.other')).toBeNull();
  });
});
