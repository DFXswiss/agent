// U-WEB-ui-workvm: the measured work VMs of a session (`useSessionWorkvms` of `WorkvmRuntime.tsx`: read once, every
// minute while the session runs, after a failure never "none"), the session's work VM panel (`WorkvmPanel`: none,
// loading, not readable, starting with countdown, measured; a work VM is not logged, ADR-3022), and every branch of the
// chat items `workvm.run` and `workvm.state` of events written before that, rendered on their own.
// The chat timeline with these items is covered by `chat.test.tsx`.
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import type { SessionEntry } from '../../src/core/store/slices/tasks';
import { type OperationRow, putOperations } from '../../src/core/store/slices/operations';
import { chatItem as runItem } from '../../src/ui/chat-items/workvm.run';
import { chatItem as stateItem } from '../../src/ui/chat-items/workvm.state';
import { I18nProvider } from '../../src/ui/i18n';
import { SessionOverview } from '../../src/ui/screens/session/SessionOverview';
import { WorkvmPanel } from '../../src/ui/screens/session/WorkvmPanel';
import { REFRESH_MS, useSessionWorkvms } from '../../src/ui/screens/session/WorkvmRuntime';
import { consumptionBody } from '../core/consumption/world';
import { type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';
import { explained } from './explained';

afterEach(() => vi.useRealTimers());

const OTHER = '0190f000-0000-7000-8000-0000000000b2';
const START = Date.parse('2026-11-21T12:00:00.000Z');

const vm = (overrides: Record<string, unknown> = {}) => ({
  workvm_id: 'wvm-0123abcd',
  state: 'created',
  scope: 'session',
  size: 'standard',
  cpus: 4,
  memory_mib: 8192,
  disk_gib: 50,
  implicit: false,
  reason: null,
  started_at: '2026-11-21T12:00:00.000Z',
  ended_at: null,
  runtime_ms: 0,
  ...overrides,
});

const job = (overrides: Record<string, unknown> = {}) => ({
  workvm_id: 'wvm-0123abcd',
  job_id: 'j-0123456789ab',
  kind: 'exec',
  command: 'make test',
  state: 'running',
  exit_code: null,
  started_at: '2026-11-21T12:00:01.000Z',
  ended_at: null,
  duration_ms: 0,
  output: 'line 1\n',
  output_bytes: 7,
  ...overrides,
});

function renderItem(item: typeof runItem, body: unknown, at = START) {
  const { Component } = item;
  return render(
    <I18nProvider value={createI18n('en')}>
      <Component item={{ key: 'k', kind: item.kind, at, seq: 1, sessionId: MAIN, author: null, body }} />
    </I18nProvider>,
  );
}

describe('chat item workvm.run', () => {
  it.each([
    ['running', null, 'Running', 'false'],
    ['exited', 0, 'Exited', 'false'],
    ['exited', 1, 'Exited', 'true'],
    ['killed', 137, 'Killed', 'true'],
    ['timed_out', null, 'Timed out', 'true'],
    ['lost', null, 'Lost', 'true'],
  ])('shows state %s with exit code %s', async (state, exitCode, label, failed) => {
    const ended = state === 'running' ? {} : { ended_at: '2026-11-21T12:00:04.000Z', duration_ms: 3000 };
    renderItem(runItem, job({ state, exit_code: exitCode, ...ended }));
    const run = screen.getByTestId('chat.workvm.run');
    expect(run).toHaveAttribute('data-state', state);
    const badge = screen.getByTestId('chat.workvm.run.state');
    expect(badge).toHaveTextContent(label);
    expect(badge).toHaveAttribute('data-failed', failed);
    if (exitCode === null) expect(screen.queryByTestId('chat.workvm.run.exit')).toBeNull();
    else expect(screen.getByTestId('chat.workvm.run.exit')).toHaveTextContent(`Exit code ${exitCode}`);
    if (state === 'running') expect(screen.queryByTestId('chat.workvm.run.duration')).toBeNull();
    else expect(screen.getByTestId('chat.workvm.run.duration')).toHaveTextContent('3.0 s');
    // JOB-TIMELINE: an ended job offers its memory timeline (a lazy chunk), a running one not yet
    if (state === 'running') expect(screen.queryByTestId('job.memory.open')).toBeNull();
    else expect(await screen.findByTestId('job.memory.open')).toHaveTextContent('Memory timeline');
  });

  it('offers no memory timeline for an ended job of a dedicated Mac, which records none', async () => {
    // a work VM's job first, so the lazy chunk of the button is loaded
    const { unmount } = renderItem(
      runItem,
      job({ state: 'exited', exit_code: 0, ended_at: '2026-11-21T12:00:04.000Z' }),
    );
    await screen.findByTestId('job.memory.open');
    unmount();
    renderItem(
      runItem,
      job({ workvm_id: 'mac-0000000a', state: 'exited', exit_code: 0, ended_at: '2026-11-21T12:00:04.000Z' }),
    );
    expect(screen.getByTestId('chat.workvm.run')).toHaveAttribute('data-state', 'exited');
    expect(screen.queryByTestId('job.memory.open')).toBeNull();
  });

  it('shows the output, its tail marker only when truncated, and a note without output', () => {
    const { unmount } = renderItem(runItem, job({ kind: 'browse', output: 'ä', output_bytes: 2 }));
    expect(screen.getByText('Browser')).toBeInTheDocument();
    expect(screen.getByTestId('chat.workvm.run.text').textContent).toBe('ä');
    expect(screen.queryByTestId('chat.workvm.run.tail')).toBeNull();
    unmount();
    const second = renderItem(runItem, job({ output: 'tail', output_bytes: 9999 }));
    expect(screen.getByTestId('chat.workvm.run.tail')).toHaveTextContent('Last part of 9,999 bytes');
    second.unmount();
    renderItem(runItem, job({ output: '', output_bytes: 0 }), 0);
    expect(screen.getByTestId('chat.workvm.run.no-output')).toHaveTextContent('No output.');
    expect(screen.queryByTestId('chat.workvm.run.output')).toBeNull();
    expect(screen.queryByTestId('chat.item.time')).toBeNull();
  });

  it('says nothing about the output of a job that still runs', () => {
    const { output: _, ...running } = job({ state: 'running', exit_code: null, ended_at: null });
    renderItem(runItem, running);
    expect(screen.queryByTestId('chat.workvm.run.not-stored')).toBeNull();
    expect(screen.queryByTestId('chat.workvm.run.no-output')).toBeNull();
  });

  it('says the output is not stored for a job the hub keeps without it (2026-12-12)', () => {
    const { output: _, ...stored } = job({
      state: 'exited',
      exit_code: 0,
      ended_at: '2026-11-21T12:00:02.000Z',
      duration_ms: 1000,
      output_bytes: 40,
      command: '',
    });
    renderItem(runItem, stored);
    expect(screen.getByTestId('chat.workvm.run.command')).toHaveTextContent('command not stored');
    expect(screen.getByTestId('chat.workvm.run.not-stored')).toHaveTextContent(
      'Output not stored: the platform keeps no file contents, and the session got the output.',
    );
    expect(screen.queryByTestId('chat.workvm.run.output')).toBeNull();
    expect(screen.queryByTestId('chat.workvm.run.tail')).toBeNull();
  });

  it.each([
    [
      { declared: null, size: 'standard', reason: 'not_declared' },
      'No resource declaration – Standard',
      'text-amber-800',
    ],
    [
      {
        declared: { cpus: 8, memory_mib: 16384, disk_gib: null, sources: ['ci.sh:2'] },
        size: 'large',
        reason: 'declared',
      },
      'Declared in ci.sh:2 (8 CPU, 16 GiB RAM) – Large',
      'text-gray-600',
    ],
    [
      {
        declared: { cpus: 12, memory_mib: 1536, disk_gib: 150, sources: ['a.sh:1', 'Makefile:9'] },
        size: 'xlarge',
        reason: 'enlarged',
      },
      'Declared in a.sh:1, Makefile:9 (12 CPU, 1.5 GiB RAM, 150 GiB disk) – enlarged to Extra large',
      'text-gray-600',
    ],
  ])('shows the size the job got and why (ADR-390): %o', (given, text, colour) => {
    renderItem(runItem, job({ resources: { ...given, message: 'x' } }));
    const line = screen.getByTestId('chat.workvm.resources');
    expect(line.textContent).toBe(text);
    expect(line).toHaveAttribute('data-reason', given.reason);
    expect(line).toHaveAttribute('data-size', given.size);
    expect(line.className).toContain(colour);
  });

  it('names the cores of a job on a VM of the packages, which has no size name', () => {
    const given = { declared: null, cpus: 2, memory_mib: 4096, disk_gib: 30, reason: 'not_declared', message: 'x' };
    renderItem(runItem, job({ resources: given }));
    const line = screen.getByTestId('chat.workvm.resources');
    expect(line.textContent).toBe('No resource declaration – 2 × package');
    expect(line).toHaveAttribute('data-size', '2');
  });

  it('shows no size line for a job without resources and a neutral row for invalid ones', () => {
    const { unmount } = renderItem(runItem, job());
    expect(screen.queryByTestId('chat.workvm.resources')).toBeNull();
    unmount();
    renderItem(runItem, job({ resources: { declared: null, size: 'huge', reason: 'not_declared', message: 'x' } }));
    expect(screen.getByTestId('chat.workvm.invalid')).toBeInTheDocument();
  });

  it('shows a neutral row for a body that does not follow the contract', () => {
    renderItem(runItem, { ...job(), extra: 1 });
    expect(screen.getByTestId('chat.workvm.invalid')).toHaveTextContent('Unverifiable item (body_invalid)');
    expect(screen.queryByTestId('chat.workvm.run')).toBeNull();
  });
});

describe('chat item workvm.state', () => {
  it('shows a created VM with its resources and no runtime', () => {
    renderItem(stateItem, vm({ implicit: true, size: 'xlarge', memory_mib: 1536 }));
    const row = screen.getByTestId('chat.workvm.state');
    expect(row).toHaveAttribute('data-state', 'created');
    expect(row).toHaveAttribute('data-workvm', 'wvm-0123abcd');
    expect(screen.getByTestId('chat.workvm.state.title').textContent).toBe('Work VM created');
    expect(screen.getByTestId('chat.workvm.state.resources').textContent).toBe(
      'Extra large: 4 CPU, 1.5 GiB RAM, 50 GiB disk',
    );
    expect(screen.queryByTestId('chat.workvm.state.runtime')).toBeNull();
  });

  it.each([
    ['released', 'Work VM deleted (released)'],
    ['session_ended', 'Work VM deleted (session ended)'],
    ['task_closed', 'Work VM deleted (task closed)'],
    ['failed', 'Work VM deleted (failed)'],
    ['restart', 'Work VM deleted (restart)'],
    ['resized', 'Work VM deleted (replaced by a larger one)'],
    [null, 'Work VM deleted'],
  ])('shows a deleted VM with reason %s and its runtime', (reason, title) => {
    renderItem(stateItem, vm({ state: 'deleted', reason, ended_at: '2026-11-21T12:04:00.000Z', runtime_ms: 240_000 }));
    expect(screen.getByTestId('chat.workvm.state')).toHaveAttribute('data-state', 'deleted');
    expect(screen.getByTestId('chat.workvm.state.title').textContent).toBe(title);
    expect(screen.getByTestId('chat.workvm.state.runtime').textContent).toBe('Runtime 4 min');
  });

  it('shows a neutral row for a body that does not follow the contract', () => {
    renderItem(stateItem, vm({ cpus: 0 }));
    expect(screen.getByTestId('chat.workvm.invalid')).toBeInTheDocument();
    expect(screen.queryByTestId('chat.workvm.state')).toBeNull();
  });
});

const request = (t: TaskWorld, overrides: Partial<OperationRow> = {}): OperationRow => ({
  operation_id: '0190f000-0000-7000-8000-00000000c001',
  org_id: t.org,
  wg_id: t.wg,
  task_id: TASK,
  session_id: MAIN,
  device_id: 'd1',
  actor_id: 'd1',
  type: 'workvm.request',
  state: 'executing',
  error_code: null,
  retryable: false,
  duplicate_of: null,
  attempt: 1,
  params_event_id: null,
  result_event_id: null,
  created_at: '2026-11-21T12:00:00.000Z',
  decided_at: null,
  started_at: null,
  finished_at: null,
  ...overrides,
});

const measured = (workvmId: string, session: string, ms: number, lastAt: string, rest: object = {}) => ({
  workvm_id: workvmId,
  session_id: session,
  measured_ms: ms,
  first_at: '2026-11-21T11:00:00.000Z',
  last_at: lastAt,
  cpu: null,
  memory: null,
  ...rest,
});

/** The task's consumption with the given measured work VMs, and `more` of a minute each the hub's list left out. */
const answer = (workvms: readonly { measured_ms: number }[], more = 0) => {
  const body = consumptionBody(TASK, { workvms });
  const total = body.total as Record<string, unknown>;
  const ms = workvms.reduce((sum, row) => sum + row.measured_ms, more * 60_000);
  return { ...body, total: { ...total, workvms: workvms.length + more, workvm_measured_ms: ms } };
};

/** The session of the tile "Work VM time". */
const ENTRY = {
  row: {
    session_id: MAIN,
    task_id: TASK,
    org_id: 'o1',
    device_id: null,
    state: 'working',
    model_id: null,
    runtime_since: null,
    runtime_seconds: null,
  },
} as unknown as SessionEntry;

/** The panel and the tile with the hook that reads their figures, as the session page joins them. */
function Panel({ state }: { readonly state: string }) {
  const runtime_since = state === 'closed' ? null : '2026-11-21T11:00:00.000Z';
  const workvms = useSessionWorkvms({ task_id: TASK, session_id: MAIN, state, runtime_since } as SessionEntry['row']);
  return (
    <>
      <span data-testid="times">{`${workvms.status} ${workvms.sessionMs} ${workvms.taskMs} ${workvms.vms}`}</span>
      <WorkvmPanel task={TASK} session={MAIN} workvms={workvms} />
      <SessionOverview entry={ENTRY} workvms={workvms} />
    </>
  );
}

async function panel(read: () => unknown, locale: 'en' | 'de' = 'en', state = 'working') {
  const t = await taskWorld();
  t.client.on(`GET /v1/tasks/${TASK}/operations`, () => ({ operations: [], next_before: null }));
  t.client.on(`GET /v1/tasks/${TASK}/consumption`, read);
  mount(t, [{ path: '/s', element: <Panel state={state} /> }], '/s', locale);
  await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/operations`)).toHaveLength(1));
  return t;
}

const phase = (name: string) =>
  waitFor(() => expect(screen.getByTestId('workvm.panel')).toHaveAttribute('data-phase', name));

describe('work VM panel of the session', () => {
  it('says that no work VM was measured, not that the session has none', async () => {
    await panel(() => answer([measured('wvm-0000000b', OTHER, 300_000, '2026-11-21T11:30:00.000Z')]));
    await phase('none');
    expect(screen.getByTestId('workvm.panel.state')).toHaveTextContent('none measured');
    expect(explained('workvm.panel.info')).toContain('requests a work VM as soon as it needs to run something');
    expect(screen.queryByTestId('workvm.panel.countdown')).toBeNull();
    // the other session's VM counts for the task only
    expect(screen.getByTestId('times')).toHaveTextContent('ready 0 300000 1');
  });

  it('says "loading" until the figures are read and when they cannot be read, never "none"', async () => {
    let fail: () => void = () => undefined;
    await panel(
      () =>
        new Promise((_, reject) => {
          fail = () => reject(new HubError('unavailable', 503));
        }),
    );
    await phase('loading');
    expect(screen.getByTestId('workvm.panel.state')).toHaveTextContent('loading …');
    await act(async () => fail());
    await phase('unknown');
    expect(screen.getByTestId('workvm.panel.state')).toHaveTextContent('could not be read');
    expect(explained('workvm.panel.info')).toContain('keeps no log of a work VM');
  });

  it('counts down while the request is open', async () => {
    const t = await panel(() => answer([]));
    await phase('none');
    vi.useFakeTimers({ now: START + 3_000 });
    act(() => putOperations(t.store, [request(t)]));
    expect(screen.getByTestId('workvm.panel')).toHaveAttribute('data-phase', 'starting');
    // the clock ticks every 100 ms while the request is open
    act(() => vi.advanceTimersByTime(100));
    expect(screen.getByTestId('countdown.digits')).toHaveTextContent('6.9');
    expect(screen.getByTestId('workvm.panel.countdown.text')).toHaveTextContent('Starting for 3.1 s');
    act(() => vi.advanceTimersByTime(8_400));
    const text = screen.getByTestId('workvm.panel.countdown.text');
    expect(text).toHaveAttribute('data-overdue', 'true');
    expect(text).toHaveTextContent('Delayed: starting for 11.5 s.');
    expect(screen.getByTestId('countdown.digits')).toHaveTextContent('0.0');
    act(() => putOperations(t.store, [request(t, { state: 'succeeded' })]));
    expect(screen.getByTestId('workvm.panel')).toHaveAttribute('data-phase', 'none');
  });

  it('shows the work VM of the session measured last with its measured use', async () => {
    const cpu = { core_seconds: 90, mean_cores: 0.4, peak_cores: 1, measured_seconds: 75 };
    const memory = { mean_bytes: 2048, peak_bytes: 4096, gib_hours: 0.25, measured_seconds: 75 };
    await panel(
      () =>
        answer([
          measured('wvm-0000000b', OTHER, 300_000, '2026-11-21T11:50:00.000Z'),
          measured('wvm-0000000c', MAIN, 1_800_000, '2026-11-21T11:40:00.000Z', { cpu, memory }),
          measured('wvm-0000000a', MAIN, 60_000, '2026-11-21T11:20:00.000Z'),
        ]),
      'de',
    );
    await phase('measured');
    expect(screen.queryByTestId('workvm.panel.state')).toBeNull();
    expect(screen.getByTestId('workvm.panel.id')).toHaveTextContent('wvm-0000000c');
    expect(screen.getByTestId('workvm.panel.runtime')).toHaveTextContent('Gemessen 30 min');
    expect(screen.getByTestId('workvm.panel.cpu')).toHaveTextContent('CPU 1 min 30 s (Spitze 1,00 Kerne)');
    expect(screen.getByTestId('workvm.panel.memory')).toHaveTextContent('Spitze 4,0 KiB');
    expect(screen.getByTestId('workvm.panel.last').querySelector('time')).toHaveAttribute(
      'datetime',
      '2026-11-21T11:40:00.000Z',
    );
    expect(screen.getByTestId('times')).toHaveTextContent('ready 1860000 2160000 3');
  });

  it('says that the time of the session is the least when the hub cut its list of work VMs', async () => {
    await panel(() => answer([measured('wvm-0000000a', MAIN, 3_600_000, '2026-11-21T11:20:00.000Z')], 1200));
    await phase('measured');
    expect(screen.getByTestId('session.workvm-runtime').textContent).toBe('at least 1 h');
    expect(screen.getByTestId('session.workvm-runtime.task').textContent).toBe(
      '21 h in the task · counted from the 1 measured last',
    );
    cleanup();
    // a whole list: the exact time and no note
    await panel(() => answer([measured('wvm-0000000a', MAIN, 3_600_000, '2026-11-21T11:20:00.000Z')]));
    await phase('measured');
    expect(screen.getByTestId('session.workvm-runtime').textContent).toBe('1 h');
    expect(screen.getByTestId('session.workvm-runtime.task').textContent).toBe('1 h in the task');
  });

  it('never says "none" of a session whose work VMs the cut list may have left out', async () => {
    await panel(() => answer([measured('wvm-0000000b', OTHER, 60_000, '2026-11-21T11:30:00.000Z')], 1200));
    await phase('unlisted');
    expect(screen.getByTestId('workvm.panel.state')).toHaveTextContent('none among the 1 of the task measured last');
    expect(explained('workvm.panel.info')).toContain('keeps no log of a work VM');
    expect(screen.getByTestId('session.workvm-runtime').textContent).toBe('–');
  });

  it('leaves out CPU and memory that were never measured', async () => {
    await panel(() => answer([measured('wvm-0000000a', MAIN, 60_000, '2026-11-21T11:20:00.000Z')]));
    await phase('measured');
    expect(screen.queryByTestId('workvm.panel.cpu')).toBeNull();
    expect(screen.queryByTestId('workvm.panel.memory')).toBeNull();
  });

  it('reads the figures again every minute while the session runs, not once it ended', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const t = await panel(() => answer([]));
    const reads = () => t.client.of(`GET /v1/tasks/${TASK}/consumption`).length;
    await phase('none');
    expect(reads()).toBe(1);
    await act(async () => vi.advanceTimersByTime(REFRESH_MS));
    // not `waitFor` of the testing library: its polling interval is one of the faked timers
    await vi.waitFor(() => expect(reads()).toBe(2));
    cleanup();
    const ended = await panel(() => answer([]), 'en', 'closed');
    await phase('none');
    await act(async () => vi.advanceTimersByTime(3 * REFRESH_MS));
    expect(ended.client.of(`GET /v1/tasks/${TASK}/consumption`)).toHaveLength(1);
  });

  it('drops an answer that arrives after the page closed', async () => {
    let release: () => void = () => undefined;
    await panel(
      () =>
        new Promise((resolve) => {
          release = () => resolve(answer([]));
        }),
    );
    await phase('loading');
    cleanup();
    await act(async () => release());
    expect(screen.queryByTestId('workvm.panel')).toBeNull();
  });

  it('stays usable when the operations cannot be loaded', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => answer([]));
    mount(t, [{ path: '/s', element: <Panel state="working" /> }], '/s');
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/operations`)).toHaveLength(1));
    await phase('none');
  });
});
