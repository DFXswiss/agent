// The part "Made on production by your agents" of the settings section "Connected agents" (ADR-5312 section 12) in
// jsdom against a scripted client: every row names its agent and says that the agent acted for the person, an
// approval or a signature says whether it counts after the reader's check of the verified log, the person takes a
// device over or opens the dialog that disconnects the agent from a row's menu, each kind shows its newest ten rows,
// a hub that does not answer is shown with its own reason and never as a missing right, and nothing is asked while
// no agent is active.
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { sealLabel } from '../../src/core/crypto/agent';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import { AgentsSection } from '../../src/ui/settings/sections/agents';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { agentKey, approvalRow, deviceRow, madeAnswer, ORG, signatureRow, TARGET } from '../core/agents/made';
import { AGENT, agentWorld, answerOf, type Handler, OTHER, USER } from '../core/agents/world';
import { appStandIn } from './app-stand-in';

// the labels are sealed with real WebCrypto: allow them time on a loaded machine
configure({ asyncUtilTimeout: 10_000 });

const T = '2026-11-23T12:00:00.000Z';
const THIRD = '01a1ee56-5e00-7aaa-8d68-1fafbfc5d917';
const ELSEWHERE = '01930001-0000-7000-8000-0000000000e1';
const UNREAD = '01930001-0000-7000-8000-0000000000e2';
const MADE = 'GET /v1/me/approval-passkeys';
const ASK = `PUT /v1/deploy-targets/${TARGET}/ask`;

type Verdict = 'none' | 'proven' | 'unproven' | 'unread';
const logs = vi.hoisted(() => ({ byOrg: {} as Record<string, Verdict> }));

// what the verified logs of the reader say of a key is the subject of tests/core/deploy/approval.test.ts
vi.mock('../../src/core/deploy/approval', async (original) => {
  const real = await original<typeof import('../../src/core/deploy/approval')>();
  return { ...real, agentsOf: (_context: unknown, org: string) => async () => logs.byOrg[org] ?? 'unread' };
});

afterEach(() => {
  cleanup();
  logs.byOrg = {};
});

type World = Awaited<ReturnType<typeof agentWorld>>;

async function world(routes: Record<string, Handler>) {
  return agentWorld((method, target, body) => {
    const handler = routes[`${method} ${target.split('?')[0]}`];
    if (handler === undefined) throw new HubError('not_found', 404);
    return handler(method, target, body);
  });
}

function mount(w: World) {
  const router = createMemoryRouter([{ path: '*', element: <AgentsSection /> }], { initialEntries: ['/settings'] });
  const tasks = { ...w.context, refreshLog: async () => true, now: () => Date.parse(T) };
  const app = appStandIn({ store: w.store, tasks, client: w.client });
  return render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

/** An agent of the user as the hub lists it; `name` null: a label that does not open. */
async function agentRow(w: World, agent_id: string, name: string | null, state = 'active') {
  const label = name === null ? '' : await sealLabel(w.identity.kemPublic(), agent_id, USER, { name, host: 'Mac' });
  return {
    agent_id,
    state,
    label_ct: label,
    created_at: T,
    confirmed_at: T,
    claimed_at: T,
    last_used_at: T,
    revoked_at: state === 'revoked' ? T : null,
    replaces: null,
  };
}

const rowsOf = (kind: string) => screen.queryAllByTestId(`agents.made.${kind}.table.row`);

describe('what the agents of the person made for production', () => {
  it('names the agent of every row, says what counts, and lets the person take over or disconnect', async () => {
    const bot = await agentKey('bot', AGENT);
    const nameless = await agentKey('plain', THIRD);
    let devices: unknown[] = [deviceRow(AGENT)];
    const asked: unknown[] = [];
    const agents: unknown[] = [];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      [MADE]: () =>
        madeAnswer([bot.row, nameless.row], {
          devices,
          devices_more: true,
          approvals: [approvalRow(AGENT, bot.fingerprint)],
          signatures: [
            signatureRow(AGENT, bot.fingerprint, { org_id: ELSEWHERE }),
            signatureRow(THIRD, nameless.fingerprint, { org_id: UNREAD, request_id: 'b'.repeat(64) }),
            // an agent the section does not list, with a key the hub does not name
            signatureRow(OTHER, bot.fingerprint, { request_id: 'c'.repeat(64) }),
          ],
        }),
      [ASK]: (_m, _target, body) => {
        asked.push(body);
        devices = [];
        return { version: 2 };
      },
    });
    agents.push(await agentRow(w, AGENT, 'Claude Code'), await agentRow(w, THIRD, null));
    logs.byOrg = { [ORG]: 'proven', [ELSEWHERE]: 'unproven' };
    mount(w);
    const part = await screen.findByTestId('agents.made');
    expect(part).toHaveTextContent('Made on production by your agents');
    await waitFor(() => expect(rowsOf('signatures')).toHaveLength(3));
    // the act of the agent for the person, never the person's own
    expect(screen.getAllByTestId('agents.made.by').map((item) => item.textContent)).toEqual([
      'Agent Claude Code, acting for you',
      'Agent Unknown agent, acting for you',
      'Agent Claude Code, acting for you',
      'Agent Claude Code, acting for you',
      'Agent Claude Code, acting for you',
      'Agent Unknown agent, acting for you',
      'Agent Unknown agent, acting for you',
    ]);
    expect(part).not.toHaveTextContent(/by you\b/i);
    expect(rowsOf('keys')).toHaveLength(2);
    expect(rowsOf('keys')[0]).toHaveTextContent(bot.fingerprint);
    expect(rowsOf('approvals')[0]).toHaveTextContent('Pull request #42');
    expect(rowsOf('approvals')[0]).toHaveTextContent('Release ordered');
    expect(screen.getAllByTestId('agents.made.standing').map((item) => item.textContent)).toEqual([
      'Counts',
      'Does not count: no verified log proves the agent',
      'Not checked: a log could not be read',
      "Does not count: not this agent's key",
    ]);
    expect(screen.getByTestId('agents.made.devices.more')).toHaveTextContent('The newest 10 are listed');
    expect(screen.queryByTestId('agents.made.signatures.more')).toBeNull();
    // an agent the section does not list has no menu: its row names nothing to disconnect
    expect(within(rowsOf('signatures')[2]!).queryByTestId('agents.made.menu.more')).toBeNull();

    // "Disconnect agent" opens the dialog of the section for the agent of the row
    fireEvent.click(within(rowsOf('approvals')[0]!).getByTestId('agents.made.menu.more'));
    fireEvent.click(screen.getByTestId('agents.made.disconnect'));
    expect(screen.getByTestId('agents.dialog')).toHaveTextContent('Disconnect Claude Code?');
    fireEvent.click(screen.getByTestId('agents.dialog.cancel'));

    // "Take over" is the request of the person at the version the list read; the list is read again
    fireEvent.click(within(rowsOf('devices')[0]!).getByTestId('agents.made.menu.more'));
    fireEvent.click(screen.getByTestId('agents.made.take-over'));
    await waitFor(() => expect(rowsOf('devices')).toHaveLength(0));
    expect(asked).toEqual([{ ask: [], expected_version: 1, take_over: true }]);
    expect(screen.queryByTestId('agents.made.take-over.failed')).toBeNull();
  });

  it('says why a device could not be taken over, and reads the list again', async () => {
    const bot = await agentKey('bot', AGENT);
    let reads = 0;
    const agents: unknown[] = [];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      [MADE]: () => {
        reads += 1;
        return madeAnswer([bot.row], { devices: [deviceRow(AGENT, { version: reads })] });
      },
      [ASK]: () => {
        throw new HubError('version_conflict', 409);
      },
    });
    agents.push(await agentRow(w, AGENT, 'Claude Code'));
    mount(w);
    await waitFor(() => expect(rowsOf('devices')).toHaveLength(1));
    fireEvent.click(within(rowsOf('devices')[0]!).getByTestId('agents.made.menu.more'));
    fireEvent.click(screen.getByTestId('agents.made.take-over'));
    expect(await screen.findByTestId('agents.made.take-over.failed')).toHaveAttribute('data-code', 'version_conflict');
    await waitFor(() => expect(reads).toBe(2));
    expect(rowsOf('devices')).toHaveLength(1);
  });

  it('shows a hub that does not answer with its own reason, never as a missing right', async () => {
    const failures = [
      new HubError('unavailable', 503),
      new HubError('rate_limited', 429),
      new HubError('unavailable', 0),
    ];
    const agents: unknown[] = [];
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      [MADE]: () => {
        const failure = failures.shift();
        if (failure !== undefined) throw failure;
        return madeAnswer([]);
      },
    });
    agents.push(await agentRow(w, AGENT, 'Claude Code'));
    mount(w);
    for (const code of ['unavailable', 'rate_limited', 'unavailable']) {
      const failed = await screen.findByTestId('agents.made.failed');
      await waitFor(() => expect(failed).toHaveAttribute('data-code', code));
      expect(failed).toHaveTextContent('What your agents made could not be loaded');
      expect(failed).not.toHaveTextContent(/forbidden|not allowed|permission/i);
      expect(screen.queryByTestId('agents.made.none')).toBeNull();
      await act(async () => fireEvent.click(screen.getByTestId('agents.made.retry')));
    }
    expect(await screen.findByTestId('agents.made.none')).toHaveTextContent(
      'No agent of yours has made anything for production.',
    );
    expect(screen.queryByTestId('agents.made.failed')).toBeNull();
  });

  it('shows the newest ten rows of a kind and says that there are more', async () => {
    const bot = await agentKey('bot', AGENT);
    const agents: unknown[] = [];
    const signatures = Array.from({ length: 12 }, (_, index) =>
      signatureRow(AGENT, bot.fingerprint, { request_id: index.toString(16).repeat(64), seq: index + 1 }),
    );
    const w = await world({
      'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
      [MADE]: () => madeAnswer([bot.row], { signatures }),
    });
    agents.push(await agentRow(w, AGENT, 'Claude Code'));
    mount(w);
    await waitFor(() => expect(rowsOf('signatures')).toHaveLength(10));
    expect(screen.getByTestId('agents.made.signatures.more')).toBeInTheDocument();
    expect(screen.queryByTestId('agents.made.keys.more')).toBeNull();
    expect(screen.queryByTestId('agents.made.devices')).toBeNull();
  });

  it('asks nothing while no agent of the person is active', async () => {
    const agents: unknown[] = [];
    const w = await world({ 'GET /v1/me/agents': (_m, target) => answerOf(agents, target) });
    agents.push(await agentRow(w, AGENT, 'Claude Code', 'confirmed'), await agentRow(w, OTHER, 'Helper', 'revoked'));
    mount(w);
    await screen.findByTestId('agents.history');
    expect(screen.queryByTestId('agents.made')).toBeNull();
    expect(w.client.request.mock.calls.filter(([, target]) => target.includes('approval-passkeys'))).toEqual([]);
  });

  it('shows that it is loading, and drops an answer that comes after the part is gone', async () => {
    const bot = await agentKey('bot', AGENT);
    for (const settle of ['answer', 'failure'] as const) {
      let release: (() => void) | null = null;
      const agents: unknown[] = [];
      const w = await world({
        'GET /v1/me/agents': (_m, target) => answerOf(agents, target),
        [MADE]: () =>
          new Promise((resolve, reject) => {
            release = () => {
              if (settle === 'answer') resolve(madeAnswer([bot.row]));
              else reject(new HubError('unavailable', 503));
            };
          }),
      });
      agents.push(await agentRow(w, AGENT, 'Claude Code'));
      const view = mount(w);
      expect(await screen.findByTestId('agents.made.loading')).toBeInTheDocument();
      await waitFor(() => expect(release).not.toBeNull());
      view.unmount();
      await act(async () => release!());
      expect(screen.queryByTestId('agents.made')).toBeNull();
    }
  });
});
