// The facts of the session page (06-web.md section 5.5): the head with the task's verified title and who started a
// subagent, the card "Overview" (the device with the session's VM and whether the hub reaches it, the tokens, the cost
// with its basis, the runtime or the measured time of the work VMs) and the VM of the tab "Details" - each as the hub
// names it, and in words where it names nothing.
import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { SessionScreen } from '../../src/ui/screens/session/SessionScreen';
import { consumptionBody } from '../core/consumption/world';
import { sessionRow, SMALL_FIGURES, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';

const DEVICE = '0190f000-0000-7000-8000-0000000000d1';
const CHILD = '0190f000-0000-7000-8000-0000000000a2';
const GRANDCHILD = '0190f000-0000-7000-8000-0000000000a3';
const VM = 'vm-0a1b2c3d';

const USAGE = {
  requests: 4,
  input_tokens: 1200,
  output_tokens: 300,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  thinking_tokens: 0,
  cost_micro_usd: 2_500_000,
  cost_basis: 'list_price',
  context_used_tokens: 0,
  context_window_tokens: 200_000,
  last_provider: null,
  updated_at: '2026-11-21T12:00:05.000Z',
};

interface Options {
  readonly session?: Record<string, unknown>;
  /** Whether the hub reaches the session's device; absent: its list does not name the device. */
  readonly online?: boolean;
  readonly usage?: unknown;
  /** Further sessions of the task. */
  readonly others?: readonly Record<string, unknown>[];
  readonly task?: Record<string, unknown>;
  readonly before?: (t: TaskWorld) => void;
  readonly search?: string;
}

/** The page of one session as the hub answers it. */
async function page(options: Options = {}): Promise<TaskWorld> {
  const t = await taskWorld();
  const task = taskRow(t, options.task) as TaskRow;
  const row = sessionRow(t, { session_id: MAIN, state: 'working', ...options.session });
  putTasks(t.store, [task]);
  const sessions = [row, ...(options.others ?? []).map((other) => sessionRow(t, other))];
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task,
    sessions: sessions.map((session) => ({
      session,
      transitions: [],
      usage: session === row ? (options.usage ?? null) : null,
    })),
  }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
  t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [], shared: [] }));
  t.client.on(`GET /v1/sessions/${row.session_id}`, () => ({ session: row }));
  t.client.on(`GET /v1/orgs/${t.org}/devices`, () => ({
    devices: options.online === undefined ? [] : [device(options.online)],
    next_before: null,
  }));
  options.before?.(t);
  mount(
    t,
    [{ path: '/o/:org/s/:session', element: <SessionScreen /> }],
    `/o/${t.org}/s/${row.session_id}${options.search ?? ''}`,
  );
  await screen.findByTestId('session.overview');
  return t;
}

const device = (online: boolean) => ({
  device_id: DEVICE,
  kind: 'platform',
  state: 'active',
  online,
  last_seen_at: null,
  agent_version: '1',
  capacity: { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, vm_slots_total: 1, vm_slots_free: 1, pool_ready: 0 },
  capacity_low: false,
  ...SMALL_FIGURES,
  assigned_wgs: [],
});

const tile = (id: string) => screen.getByTestId(`session.tile.${id}`);

describe('the model of the overview', () => {
  it.each([
    [{ model_id: 'model-x-1', model_label: 'Model X 1' }, 'Model X 1'],
    [{ model_id: 'model-x-1' }, 'model-x-1'],
  ])('is named by the hub, else by its ID', async (session, shown) => {
    await page({ session });
    expect(screen.getByTestId('session.model').textContent).toBe(shown);
  });
});

describe('the device of the overview', () => {
  it('names the VM of the session and that the hub reaches the device', async () => {
    await page({ session: { device_id: DEVICE, vm_id: VM }, online: true });
    const reachable = await screen.findByTestId('session.device.reachable');
    expect(reachable).toHaveAttribute('data-reachable', 'true');
    expect(reachable).not.toHaveClass('text-red-800');
    expect(tile('device')).toHaveTextContent(`${VM} · reachable`);
    expect(screen.getByTestId('session.device')).toHaveAttribute('data-vm', VM);
  });

  it('says in red that the hub does not reach the device, without a VM no separator before it', async () => {
    await page({ session: { device_id: DEVICE }, online: false });
    const reachable = await screen.findByTestId('session.device.reachable');
    expect(reachable).toHaveTextContent(/^not reachable$/);
    expect(reachable).toHaveClass('text-red-800');
    expect(tile('device')).not.toHaveTextContent('·');
  });

  it('names the VM alone while the hub does not list the device', async () => {
    const t = await page({ session: { device_id: DEVICE, vm_id: VM } });
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/devices`)).not.toHaveLength(0));
    expect(tile('device')).toHaveTextContent(new RegExp(`${VM}$`));
    expect(screen.queryByTestId('session.device.reachable')).toBeNull();
  });

  it('says that a session has no device yet and asks the hub for none', async () => {
    const t = await page({ session: { device_id: null } });
    expect(screen.getByTestId('session.device')).toHaveTextContent('No device');
    expect(tile('device')).toHaveTextContent(/^Runs onNo device$/);
    expect(t.client.of(`GET /v1/orgs/${t.org}/devices`)).toHaveLength(0);
  });
});

describe('the state of the overview', () => {
  it('says what the end of a finished subagent waits for, and since when', async () => {
    const meaning = { kind: 'wait', cause: 'running_job', since: '2026-11-21T12:00:00.000Z' };
    await page({ session: { state: 'stopping', meaning } });
    expect(tile('state')).toHaveTextContent('Ends after the running job');
    expect(within(tile('state')).getByTestId('session.end-waits')).toHaveTextContent('its end waits for a running job');
    expect(within(tile('state')).getByTestId('session.end-waits.since')).toBeInTheDocument();
  });

  it('names no wait for a session that just ends', async () => {
    await page({ session: { state: 'stopping', meaning: { kind: 'end', cause: null, since: null } } });
    expect(tile('state')).toHaveTextContent(/Stopping$/);
    expect(screen.queryByTestId('session.end-waits')).toBeNull();
  });
});

describe('the figures of the overview', () => {
  it('adds the tokens in and out, names both, and the cost with its basis', async () => {
    await page({ usage: USAGE });
    await waitFor(() => expect(screen.getByTestId('session.usage')).toHaveTextContent(/^1,500$/));
    expect(tile('tokens')).toHaveTextContent('1,200 in · 300 out');
    expect(tile('cost')).toHaveTextContent('$2.50');
    expect(tile('cost')).toHaveTextContent('list price');
  });

  it('shows no figure the hub does not name: no usage, no cost, no runtime', async () => {
    await page({ session: { runtime_ms: null, runtime_since: null } });
    expect(screen.getByTestId('session.usage')).toHaveTextContent('No usage yet');
    expect(tile('cost')).toHaveTextContent(/^Cost–$/);
    expect(tile('runtime')).toHaveTextContent(/^Runtime–$/);
    expect(screen.queryByTestId('session.runtime')).toBeNull();
  });

  it('shows the measured time of the work VMs in place of the runtime, with that of the whole task', async () => {
    const measured = consumptionBody(TASK);
    const [workvm] = measured.workvms as Record<string, unknown>[];
    await page({
      before: (t) =>
        t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => ({
          ...measured,
          workvms: [{ ...workvm, session_id: MAIN, measured_ms: 45_000 }],
        })),
    });
    expect(await screen.findByTestId('session.workvm-runtime')).toHaveTextContent(/^45 s$/);
    expect(screen.getByTestId('session.workvm-runtime.task')).toHaveTextContent('1 min in the task');
    expect(screen.queryByTestId('session.tile.runtime')).toBeNull();
  });
});

describe('the VM of the tab "Details"', () => {
  it('is its ID in the monospace, and "None" in words', async () => {
    await page({ session: { vm_id: VM }, search: '?tab=details' });
    const vm = within(screen.getByTestId('session.facts')).getByTestId('session.facts.vm');
    expect(vm).toHaveTextContent(VM);
    expect(vm).toHaveClass('font-mono');
  });

  it('says "None" for a session without a VM', async () => {
    await page({ search: '?tab=details' });
    const vm = screen.getByTestId('session.facts.vm');
    expect(vm).toHaveTextContent('None');
    expect(vm).not.toHaveClass('font-mono');
  });
});

describe('the head of the session page', () => {
  const title = (t: TaskWorld) => verified(t, 'task.meta', { title: 'Review the invoices' }, { seq: 1 });

  it("shows the task's verified title", async () => {
    await page({ task: { title_event_id: 'id-1' }, before: (t) => putEvents(t.store, t.wg, [title(t)]) });
    expect(screen.getByTestId('session.task-title')).toHaveTextContent('Review the invoices');
  });

  it('says that a title does not verify, with its code and never its text', async () => {
    await page({
      task: { title_event_id: 'id-1' },
      before: (t) => putEvents(t.store, t.wg, [{ ...title(t), status: 'unverifiable', code: 'sig_invalid' }]),
    });
    expect(screen.getByTestId('session.task-title')).toHaveTextContent('Unverifiable title (sig_invalid)');
    expect(screen.getByTestId('session.task-title')).not.toHaveTextContent('Review the invoices');
  });

  it('names the subagent that started a subagent', async () => {
    await page({
      session: { session_id: GRANDCHILD, parent_session_id: CHILD, depth: 2 },
      others: [{ session_id: MAIN }, { session_id: CHILD, parent_session_id: MAIN, depth: 1 }],
    });
    await waitFor(() => expect(screen.getByTestId('session.started-by')).toHaveTextContent(/^started by subagent 1$/));
    expect(screen.getByTestId('session.title')).toHaveTextContent('Subagent 1.1');
  });
});
