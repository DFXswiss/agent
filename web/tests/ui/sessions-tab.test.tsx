// The Sessions tab in jsdom (06-web.md section 5.3): the ten newest sessions with the hub's number of all of them, the
// rows live from the store; one selector delivers the task's sessions and usage; the presence of the task's devices is
// read once for the list (KOR-40 facts kept).
import { act, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { createI18n } from '../../src/core/i18n';
import { I18nProvider } from '../../src/ui/i18n';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { describe, expect, it } from 'vitest';
import { putSession, putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { putUsage, type SessionUsage } from '../../src/core/store/slices/usage';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { SessionFacts, selectTaskSessions, startedText } from '../../src/ui/task-tabs/sessions/SessionsTab';
import { sessionRow, SMALL_FIGURES, taskRow, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';
import { appStandIn } from './app-stand-in';
import { closeSessionSheet, sessionSheet } from './session-sheet';

const OTHER_TASK = '0190f000-0000-7000-8000-000000000002';

const id = (n: number) => `0190f000-0000-7000-8000-${n.toString(16).padStart(12, '0')}`;
const at = (n: number) => new Date(Date.UTC(2026, 10, 21, 12) + n * 1000).toISOString();

const usage = (input: number): SessionUsage => ({
  requests: 1,
  input_tokens: input,
  output_tokens: 1,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  thinking_tokens: 0,
  cost_micro_usd: 10,
  cost_basis: 'provider',
  context_used_tokens: 0,
  context_window_tokens: 0,
  last_provider: null,
  updated_at: at(0),
});

async function world() {
  const t = await taskWorld();
  const task = taskRow(t) as TaskRow;
  putTasks(t.store, [task]);
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return t;
}

describe('sessions tab under volume', () => {
  it('shows the ten newest of many and links to all with the number of the hub', async () => {
    const t = await world();
    const COUNT = 400;
    const CHILD = id(1001);
    const row = (n: number) => sessionRow(t, { session_id: id(n), created_at: at(n), state: 'stopped' });
    // the store holds an old one the range has not reached (the session page read it)
    putSession(t.store, row(1) as never, [], 0);
    t.client.on(`GET /v1/tasks/${TASK}/sessions`, () => ({
      sessions: Array.from({ length: 10 }, (_, n) => ({
        session:
          n === 0
            ? sessionRow(t, {
                session_id: CHILD,
                parent_session_id: id(1),
                depth: 2,
                agent_path: '1.1',
                created_at: at(2000),
              })
            : row(COUNT - n),
        usage: null,
        children: 0,
      })),
      next_before: 'c1',
      total: COUNT,
    }));
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=sessions`);
    const link = await screen.findByTestId('sessions.overview.show-all');
    expect(link).toHaveTextContent('Show all 400');
    expect(link).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/sessions`);
    const nodes = screen.getAllByTestId('sessions.node');
    expect(nodes.map((node) => node.dataset.session)).toEqual([
      CHILD,
      ...Array.from({ length: 9 }, (_, n) => id(COUNT - n - 1)),
    ]);
    // a subagent is named by its place, its parent needs no row
    expect(nodes[0]).toHaveTextContent('Subagent 1.1');
    expect(t.client.of(`GET /v1/tasks/${TASK}/sessions`)[0]!.target).toBe(`/v1/tasks/${TASK}/sessions?limit=10`);
  });

  it('shows every session of the page read when they were started within one millisecond', async () => {
    const t = await world();
    // the hub orders by the microsecond and names the millisecond: its order is not the one of the IDs
    const row = (n: number) => sessionRow(t, { session_id: id(n), created_at: at(5), state: 'stopped' });
    const listed = [14, 11, 19, 12, 17, 13, 18, 16, 10, 15];
    // the same moment, but not read: it stays away until the range reaches it
    putSession(t.store, row(9) as never, [], 0);
    t.client.on(`GET /v1/tasks/${TASK}/sessions`, () => ({
      sessions: listed.map((n) => ({ session: row(n), usage: null, children: 0 })),
      next_before: 'c1',
      total: 39,
    }));
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=sessions`);
    await screen.findByTestId('sessions.overview.show-all');
    const nodes = screen.getAllByTestId('sessions.node').map((node) => node.dataset.session);
    expect(nodes).toHaveLength(10);
    expect(new Set(nodes)).toEqual(new Set(listed.map(id)));
  });

  it('shows a subagent whose place nobody names yet: neither its row nor its parent, which is not read', async () => {
    const t = await world();
    // an older hub, whose rows name no place: the ten newest are subagents, the main session that started them is the
    // eleventh and stands on the next page
    const child = (n: number) =>
      sessionRow(t, {
        session_id: id(n),
        parent_session_id: id(1),
        depth: 1,
        created_at: at(n),
        state: 'stopped',
      });
    const newest = Array.from({ length: 10 }, (_, n) => 20 - n);
    t.client.on(`GET /v1/tasks/${TASK}/sessions`, () => ({
      sessions: newest.map((n) => ({ session: child(n), usage: null, children: 0 })),
      next_before: 'c1',
      total: 11,
    }));
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=sessions`);
    const nodes = await screen.findAllByTestId('sessions.node');
    expect(nodes.map((node) => node.dataset.session)).toEqual(newest.map(id));
    for (const node of nodes) {
      expect(node).toHaveAttribute('data-depth', '1');
      // no number of its own invention
      expect(within(node).getByTestId('sessions.link').textContent!.trim()).toBe('Subagent');
    }
  });

  it('updates only the changed row and ignores other tasks', async () => {
    const t = await world();
    putSession(t.store, sessionRow(t, { state: 'working' }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=sessions`);
    const node = await screen.findByTestId('sessions.node');
    const sheet = sessionSheet(node);
    act(() => putUsage(t.store, TASK, MAIN, usage(1234)));
    expect(within(sheet).getByTestId('session.usage')).toHaveTextContent('1,234 in');
    act(() => putSession(t.store, sessionRow(t, { session_id: id(77), task_id: OTHER_TASK }) as never, [], 0));
    expect(screen.getAllByTestId('sessions.node')).toHaveLength(1);
    expect(screen.getByTestId('sessions.node')).toBe(node);
    closeSessionSheet();
    expect(screen.queryByTestId('sessions.sheet')).toBeNull();
  });
});

describe('selectTaskSessions', () => {
  it('keeps its value while the task sessions and their usage are the same', async () => {
    const t = await world();
    const select = selectTaskSessions(TASK);
    const empty = select(t.store.getState());
    expect(empty.sessions).toEqual({});
    expect(select(t.store.getState())).toBe(empty);
    putSession(t.store, sessionRow(t) as never, [], 0);
    const one = select(t.store.getState());
    expect(Object.keys(one.sessions)).toEqual([MAIN]);
    expect(one.usage).toEqual({ [MAIN]: null });
    // another task's session: same value
    putSession(t.store, sessionRow(t, { session_id: id(5), task_id: OTHER_TASK }) as never, [], 0);
    expect(select(t.store.getState())).toBe(one);
    // another session's usage: same value
    putUsage(t.store, OTHER_TASK, id(5), usage(1));
    expect(select(t.store.getState())).toBe(one);
    // own usage: the sessions stay, the usage is new
    putUsage(t.store, TASK, MAIN, usage(2));
    const used = select(t.store.getState());
    expect(used.sessions).toBe(one.sessions);
    expect(used.usage[MAIN]?.input_tokens).toBe(2);
    // own session: new sessions, the usage stays
    putSession(t.store, sessionRow(t, { state: 'working' }) as never, [], 0);
    const working = select(t.store.getState());
    expect(working.sessions).not.toBe(used.sessions);
    expect(working.usage).toBe(used.usage);
  });
});

const DEVICE = '0190f000-0000-7000-8000-0000000000d1';
const hubDevice = (online: boolean) => ({
  device_id: DEVICE,
  kind: 'platform',
  state: 'active',
  online,
  last_seen_at: null,
  agent_version: '1',
  capacity: { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, pool_ready: 0 },
  capacity_low: false,
  ...SMALL_FIGURES,
  assigned_wgs: [],
});

describe('facts of the windowed rows', () => {
  it('reads the presence of the task devices once for all rows', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/devices`, () => ({ devices: [hubDevice(true)], next_before: null }));
    for (let n = 1; n <= 30; n += 1)
      putSession(t.store, sessionRow(t, { session_id: id(n), created_at: at(n), state: 'working' }) as never, [], 0);
    putSession(
      t.store,
      sessionRow(t, { session_id: id(99), device_id: null, state: 'stopped', created_at: at(99) }) as never,
      [],
      0,
    );
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=sessions`);
    await screen.findByTestId('sessions.overview');
    const node = (session: string) =>
      screen.getAllByTestId('sessions.node').find((item) => item.dataset.session === session)!;
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/devices`)).toHaveLength(1));
    // the sheet of a row reads what the list read for all rows
    let sheet = sessionSheet(node(id(30)));
    await waitFor(() => expect(within(sheet).getByTestId('session.device.reachable')).toBeInTheDocument());
    expect(within(sheet).getByTestId('session.runtime')).toBeInTheDocument();
    closeSessionSheet();
    sheet = sessionSheet(node(id(99)));
    expect(within(sheet).getByTestId('session.device')).toHaveTextContent('No device');
    expect(t.client.of(`GET /v1/orgs/${t.org}/devices`)).toHaveLength(1);
  });

  it('shows the facts of one session on the session screens', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/devices`, () => ({ devices: [hubDevice(false)], next_before: null }));
    const show = (row: Record<string, unknown>) =>
      render(
        <AppEnvProvider
          value={{ app: appStandIn({ store: t.store, tasks: t.context }), credentials: {} as never, origin: '' }}
        >
          <I18nProvider value={createI18n('en')}>
            <MemoryRouter>
              <SessionFacts node={{ entry: { row: sessionRow(t, row), transitions: [] } as never }} />
            </MemoryRouter>
          </I18nProvider>
        </AppEnvProvider>,
      );
    const view = show({ state: 'stopped', ended_at: '2026-11-21T12:05:00.000Z' });
    expect(await screen.findByTestId('session.device.reachable')).toHaveAttribute('data-reachable', 'false');
    const none = screen.getByTestId('session.usage').textContent;
    expect(screen.queryByTestId('session.end-waits')).toBeNull();
    view.unmount();
    // a finished subagent whose end waits for a job says so
    const meaning = { kind: 'wait', cause: 'running_job', since: '2026-11-21T12:00:00.000Z' };
    const waits = show({ state: 'stopping', meaning });
    expect(screen.getByTestId('session.end-waits')).toHaveTextContent('its end waits for a running job');
    waits.unmount();
    // a session with usage in the store shows its counter
    putUsage(t.store, TASK, 'facts-session', usage(4321));
    show({ session_id: 'facts-session', device_id: null, state: 'stopped' });
    expect(screen.getByTestId('session.device')).toHaveTextContent('No device');
    expect(screen.queryByTestId('session.device.reachable')).toBeNull();
    expect(screen.getByTestId('session.usage')).not.toHaveTextContent(none!);
    expect(screen.getByTestId('session.usage')).toHaveTextContent('4,321');
  });
});

describe('how many subagents a session started', () => {
  it('names the number, and more than a hundred as more than the hub counts', () => {
    const { t } = createI18n('en');
    expect(startedText(t, 100, 'en')).toBe('Started 100 subagents');
    expect(startedText(t, 101, 'en')).toBe('Started more than 100 subagents');
  });
});
