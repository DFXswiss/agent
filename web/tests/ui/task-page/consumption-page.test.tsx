// U-WEB-task-consumption-page (06-web.md section 5.2c; calm pages C4): the two full lists of what a task has consumed -
// its sessions, read page by page as the list is scrolled, and its work VMs with its test runs in one order - with a
// failed further page said above them and read again, a failed first read instead of the list, and an empty list.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putEvents } from '../../../src/core/store/slices/events';
import { setPage } from '../../../src/core/store/slices/pages';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { ConsumptionMachinesScreen, ConsumptionSessionsScreen } from '../../../src/ui/screens/task/ConsumptionScreen';
import { consumptionBody } from '../../core/consumption/world';
import { taskRow } from '../../core/tasks/world';
import { verified } from '../chat-world';
import { readOn, toEnd } from '../reach';
import { meta, mountPath, TASK, ticketWorld } from '../ticketing-kit';

afterEach(() => vi.restoreAllMocks());

const CONSUMPTION = `GET /v1/tasks/${TASK}/consumption`;
const body = consumptionBody(TASK);
const [SESSION] = body.sessions as Record<string, unknown>[];
const [VM] = body.workvms as Record<string, unknown>[];
const session = (id: string) => ({ ...SESSION, session_id: id });
const vm = (id: string, lastAt: string) => ({ ...VM, workvm_id: id, last_at: lastAt });
const run = (id: string, startedAt: string) => ({
  run_id: id,
  operation_id: '0190f000-0000-7000-8000-000000000001',
  kind: 'unit',
  command: 'npm test',
  cwd: '/workspace',
  size: 'standard',
  state: 'passed',
  exit_code: 0,
  started_at: startedAt,
  ended_at: startedAt,
  duration_ms: 0,
  ready_ms: 0,
  summary: null,
  log: null,
  tail: '',
  reason: null,
});

async function world() {
  const { t } = await ticketWorld();
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow]);
  meta(t, 10, TASK, { title: 'Own task' });
  t.client.on(CONSUMPTION, () => body);
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, next_before: null, head: 0 }));
  return t;
}
type World = Awaited<ReturnType<typeof world>>;

const show = (t: World, list: 'sessions' | 'machines') =>
  mountPath(
    t,
    `/o/:org/t/:task/consumption/${list}`,
    list === 'sessions' ? <ConsumptionSessionsScreen /> : <ConsumptionMachinesScreen />,
    `/o/${t.org}/t/${TASK}/consumption/${list}`,
  );

/** The live channel connects again: what was missed is read. */
const reconnect = (t: World) =>
  act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));

describe('the full list of the sessions of a task with their consumption', () => {
  const PATH = `${CONSUMPTION}/sessions`;
  const PAGE = 'task.consumption.sessions.page';

  it('reads the further pages while scrolling and says a failed one with Read again', async () => {
    const t = await world();
    let fail = true;
    t.client.on(PATH, (_body, target) => {
      if (!target.includes('before='))
        return {
          sessions: Array.from({ length: 100 }, (_, n) => session(`s${String(n).padStart(7, '0')}`)),
          next_before: 'c1',
          total: 101,
        };
      if (fail) throw new HubError('unavailable', 503);
      return { sessions: [session('zlast000')], next_before: null, total: 101 };
    });
    show(t, 'sessions');
    expect((await screen.findAllByTestId('consumption.session'))[0]).toHaveTextContent('Subagent (level 1) s0000000');
    expect(screen.getByTestId(`${PAGE}.title`)).toHaveTextContent('Consumption per session of Own task');
    expect(screen.getByTestId(`${PAGE}.back`)).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=consumption`);
    // the end is watched once the page is settled
    await waitFor(() => toEnd(`${PAGE}.rows`));
    await waitFor(() => readOn(`${PAGE}.rows`));
    const failed = await screen.findByTestId(`${PAGE}.more-failed`);
    fail = false;
    fireEvent.click(within(failed).getByTestId(`${PAGE}.more-failed.retry`));
    await waitFor(() => expect(screen.queryByTestId(`${PAGE}.more-failed`)).toBeNull());
    expect(t.client.of(PATH).map((call) => call.target.split('?')[1])).toEqual([
      'limit=100',
      'before=c1&limit=100',
      'before=c1&limit=100',
    ]);
  });

  it('keeps the rows beside a failed read after a reconnect and reads the list again from its start', async () => {
    const t = await world();
    let fail = false;
    t.client.on(PATH, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { sessions: [session('s0000001')], next_before: 'c1', total: 12 };
    });
    show(t, 'sessions');
    expect(await screen.findAllByTestId('consumption.session')).toHaveLength(1);
    fail = true;
    reconnect(t);
    const failed = await screen.findByTestId(`${PAGE}.more-failed`);
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('consumption.session')).toHaveLength(1);
    fail = false;
    const asked = t.client.of(PATH).length;
    fireEvent.click(within(failed).getByTestId(`${PAGE}.more-failed.retry`));
    await waitFor(() => expect(screen.queryByTestId(`${PAGE}.more-failed`)).toBeNull());
    expect(t.client.of(PATH)[asked]!.target.split('?')[1]).toBe('limit=100');
  });

  it('says a failed first read instead of the list, then that the task has no sessions', async () => {
    const t = await world();
    let fail = true;
    t.client.on(PATH, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { sessions: [], next_before: null, total: 0 };
    });
    show(t, 'sessions');
    const failed = await screen.findByTestId(`${PAGE}.failed`);
    fail = false;
    fireEvent.click(within(failed).getByTestId(`${PAGE}.failed.retry`));
    await waitFor(() => expect(screen.getByTestId(`${PAGE}.empty`)).toHaveTextContent('No sessions yet.'));
  });
});

describe('the full list of the work VMs and test runs of a task', () => {
  const PATH = `${CONSUMPTION}/workvms`;
  const PAGE = 'task.consumption.machines.page';
  const order = () =>
    [
      ...screen
        .getByTestId(`${PAGE}.rows`)
        .querySelectorAll<HTMLElement>('[data-testid="consumption.workvm"], [data-testid="consumption.test-run"]'),
    ].map((node) => node.dataset.workvm ?? node.dataset.run);

  it('shows both in one order and holds an older test run back until the work VMs above it are read', async () => {
    const t = await world();
    let release: (() => void) | undefined;
    t.client.on(PATH, (_body, target) =>
      target.includes('before=')
        ? new Promise((resolve) => {
            release = () =>
              resolve({ workvms: [vm('wvm-0000000a', '2026-11-21T09:00:00.000Z')], next_before: null, total: 2 });
          })
        : { workvms: [vm('wvm-0000000b', '2026-11-21T11:00:00.000Z')], next_before: 'c1', total: 2 },
    );
    show(t, 'machines');
    await screen.findByTestId('consumption.workvm');
    act(() =>
      putEvents(t.store, t.wg, [
        verified(t, 'test.run', run('tr-000000000001', '2026-11-21T08:00:00.000Z'), { seq: 21 }),
        verified(t, 'test.run', run('tr-000000000002', '2026-11-21T10:00:00.000Z'), { seq: 22 }),
        verified(t, 'test.run', run('tr-000000000003', '2026-11-21T12:00:00.000Z'), { seq: 23 }),
      ]),
    );
    await waitFor(() => expect(order()).toEqual(['tr-000000000003', 'wvm-0000000b']));
    if (release === undefined) readOn(`${PAGE}.rows`);
    await waitFor(() => expect(release).toBeDefined());
    await act(async () => release!());
    await waitFor(() =>
      expect(order()).toEqual([
        'tr-000000000003',
        'wvm-0000000b',
        'tr-000000000002',
        'wvm-0000000a',
        'tr-000000000001',
      ]),
    );
  });

  it('says that the test runs could not be read beside the work VMs it knows', async () => {
    const t = await world();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(PATH, () => ({ workvms: body.workvms, next_before: null, total: 1 }));
    show(t, 'machines');
    await waitFor(() => expect(screen.getByTestId(`${PAGE}.runs`)).toHaveTextContent('could not be read'));
    expect(screen.getByTestId('consumption.workvm')).toBeVisible();
  });

  it('keeps the work VMs beside a failed read after a reconnect and reads them again', async () => {
    const t = await world();
    let fail = false;
    t.client.on(PATH, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { workvms: body.workvms, next_before: null, total: 1 };
    });
    show(t, 'machines');
    await screen.findByTestId('consumption.workvm');
    fail = true;
    reconnect(t);
    const failed = await screen.findByTestId(`${PAGE}.more-failed`);
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('consumption.workvm')).toBeVisible();
    fail = false;
    fireEvent.click(within(failed).getByTestId(`${PAGE}.more-failed.retry`));
    await waitFor(() => expect(screen.queryByTestId(`${PAGE}.more-failed`)).toBeNull());
    expect(screen.getByTestId('consumption.workvm')).toBeVisible();
  });

  it('says that older test runs are missing: beyond the pages it reads, and dropped by the event store', async () => {
    const t = await world();
    // every page of the hub has an older one
    let next = 5000;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      next -= 1;
      return { events: [], next_after: null, next_before: next, head: 5000 };
    });
    t.client.on(PATH, () => ({ workvms: body.workvms, next_before: null, total: 1 }));
    const page = show(t, 'machines');
    expect(await screen.findByTestId('consumption.machines-cut')).toBeVisible();
    expect(screen.queryByTestId('consumption.machines-evicted')).toBeNull();
    page.view.unmount();
    // the task has few test runs, but the bounded event store dropped one of them while the page was open
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({
      events: [],
      next_after: null,
      next_before: null,
      head: 5000,
    }));
    show(t, 'machines');
    await screen.findByTestId('consumption.workvm');
    await waitFor(() => expect(screen.queryByTestId(`${PAGE}.runs`)).toBeNull());
    expect(screen.queryByTestId('consumption.machines-evicted')).toBeNull();
    act(() => setPage(t.store, `consumption ${t.wg} ${TASK}`, { before: 30 }));
    expect(await screen.findByTestId('consumption.machines-evicted')).toBeVisible();
    expect(screen.queryByTestId('consumption.machines-cut')).toBeNull();
  });

  it('says that there is neither', async () => {
    const t = await world();
    t.client.on(PATH, () => ({ workvms: [], next_before: null, total: 0 }));
    show(t, 'machines');
    await waitFor(() => expect(screen.getByTestId(`${PAGE}.empty`)).toHaveTextContent('No work VM was measured'));
    await waitFor(() => expect(screen.queryByTestId(`${PAGE}.runs`)).toBeNull());
  });
});
