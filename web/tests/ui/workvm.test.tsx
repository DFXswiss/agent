// U-WEB-ui-workvm: the work VM time of the session page's overview (`useWorkvmTimes` of `WorkvmRuntime.tsx`, sums over
// the session's and the task's work VMs, ticking while one is created) and every branch of the chat items `workvm.run` and `workvm.state`, rendered
// on their own, and the session's work VM panel (`WorkvmPanel`: none, starting with countdown, running, deleted; its
// runs are the chat items since ADR-642).
// The chat timeline with these items is covered by `chat.test.tsx`.
import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { putEvents, type EventEntry } from '../../src/core/store/slices/events';
import { type OperationRow, putOperations } from '../../src/core/store/slices/operations';
import { chatItem as runItem } from '../../src/ui/chat-items/workvm.run';
import { chatItem as stateItem } from '../../src/ui/chat-items/workvm.state';
import { I18nProvider } from '../../src/ui/i18n';
import { WorkvmPanel } from '../../src/ui/screens/session/WorkvmPanel';
import { useWorkvmTimes } from '../../src/ui/screens/session/WorkvmRuntime';
import { formatRuntime } from '../../src/core/chat/workvm';
import { type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';
import { infoText } from './calm/info-text';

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

/** The figures of the tile "Work VM time" of the session page's overview, as one line. */
function Times({ wg }: { readonly wg: string }) {
  const times = useWorkvmTimes(wg, TASK, MAIN);
  if (times === null) return null;
  return (
    <span data-testid="session.workvm-runtime" data-running={times.running}>
      {`${formatRuntime(times.sessionMs)} | ${formatRuntime(times.taskMs)}`}
    </span>
  );
}

async function header() {
  const t = await taskWorld();
  mount(t, [{ path: '/s', element: <Times wg={t.wg} /> }], '/s');
  return t;
}

const put = (t: TaskWorld, ...entries: EventEntry[]) => act(() => putEvents(t.store, t.wg, entries));

describe('work VM time of the session page (the tile of its overview)', () => {
  it('shows nothing while the task had no work VM', async () => {
    const t = await header();
    expect(screen.queryByTestId('session.workvm-runtime')).toBeNull();
    // other kinds, other tasks, unverified entries and invalid bodies do not count
    const ofOtherTask = verified(t, 'workvm.state', vm(), { session: MAIN });
    const unverified = verified(t, 'workvm.state', vm(), { session: MAIN });
    put(
      t,
      verified(t, 'prompt', { text: 'hi' }, { session: MAIN }),
      verified(t, 'workvm.state', 'odd', { session: MAIN }),
      { ...ofOtherTask, header: { ...ofOtherTask.header!, task: 'other' } },
      { ...unverified, status: 'unverifiable', code: 'signature_invalid' } as EventEntry,
    );
    expect(screen.queryByTestId('session.workvm-runtime')).toBeNull();
  });

  it('sums the deleted VMs of the session and of the whole task', async () => {
    const t = await header();
    put(
      t,
      // a VM of this session: created, then deleted after 1 h 2 min 3 s
      verified(t, 'workvm.state', vm(), { session: MAIN }),
      verified(t, 'workvm.state', vm({ state: 'deleted', reason: 'released', runtime_ms: 3_723_000 }), {
        session: MAIN,
      }),
      // a VM of another session of the task: 5 min
      verified(t, 'workvm.state', vm({ workvm_id: 'wvm-0000000b', scope: 'task', implicit: true }), {
        session: OTHER,
      }),
      verified(
        t,
        'workvm.state',
        vm({ workvm_id: 'wvm-0000000b', state: 'deleted', reason: 'idle', runtime_ms: 300_000 }),
        { session: OTHER },
      ),
    );
    const runtime = screen.getByTestId('session.workvm-runtime');
    expect(runtime).toHaveAttribute('data-running', 'false');
    expect(runtime.textContent).toBe('1 h 2 min 3 s | 1 h 7 min 3 s');
  });

  it('ticks every second while a VM is created and not deleted', async () => {
    const t = await header();
    vi.useFakeTimers({ now: START + 65_000 });
    put(
      t,
      verified(t, 'workvm.state', vm({ workvm_id: 'wvm-0000000b' }), { session: OTHER }),
      verified(t, 'workvm.state', vm({ workvm_id: 'wvm-0000000b', state: 'deleted', runtime_ms: 4000 }), {
        session: OTHER,
      }),
      verified(t, 'workvm.state', vm(), { session: MAIN }),
    );
    act(() => vi.advanceTimersByTime(1000));
    const runtime = screen.getByTestId('session.workvm-runtime');
    expect(runtime).toHaveAttribute('data-running', 'true');
    expect(runtime.textContent).toBe('1 min 6 s | 1 min 10 s');
    act(() => vi.advanceTimersByTime(2000));
    expect(runtime.textContent).toBe('1 min 8 s | 1 min 12 s');
  });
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

async function panel(locale: 'en' | 'de' = 'en') {
  const t = await taskWorld();
  t.client.on(`GET /v1/tasks/${TASK}/operations`, () => ({ operations: [], next_before: null }));
  mount(t, [{ path: '/s', element: <WorkvmPanel wg={t.wg} task={TASK} session={MAIN} /> }], '/s', locale);
  await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/operations`)).toHaveLength(1));
  return t;
}

describe('work VM panel of the session', () => {
  it('shows that the session has no work VM yet', async () => {
    await panel();
    const box = screen.getByTestId('workvm.panel');
    expect(box).toHaveAttribute('data-phase', 'none');
    expect(screen.getByTestId('workvm.panel.state')).toHaveTextContent('none');
    expect(screen.getByTestId('workvm.panel.state')).toHaveTextContent('none');
    expect(screen.queryByTestId('workvm.panel.runs')).toBeNull();
    expect(screen.queryByTestId('workvm.panel.countdown')).toBeNull();
  });

  it('counts down while the request is open, then shows the running VM ticking every second', async () => {
    const t = await panel();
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
    act(() => {
      putEvents(t.store, t.wg, [verified(t, 'workvm.state', vm(), { session: MAIN })]);
      putOperations(t.store, [request(t, { state: 'succeeded' })]);
    });
    expect(screen.getByTestId('workvm.panel')).toHaveAttribute('data-phase', 'running');
    expect(screen.getByTestId('workvm.panel.state')).toHaveTextContent('running');
    expect(screen.getByTestId('workvm.panel.resources')).toHaveTextContent('Standard: 4 CPU, 8 GiB RAM, 50 GiB disk');
    expect(screen.getByTestId('workvm.panel.runtime')).toHaveTextContent('Runtime 11 s');
    act(() => vi.advanceTimersByTime(2_000));
    expect(screen.getByTestId('workvm.panel.runtime')).toHaveTextContent('Runtime 13 s');
    expect(infoText('workvm.panel.info')).toContain('releases it when it is done');
  });

  it('shows the deleted VM with its reason; the runs are the chat items of the session only (ADR-642)', async () => {
    const t = await panel('de');
    put(
      t,
      verified(t, 'workvm.state', vm(), { session: MAIN }),
      verified(t, 'workvm.run', job(), { session: MAIN }),
      verified(
        t,
        'workvm.run',
        job({ state: 'exited', exit_code: 1, ended_at: '2026-11-21T12:00:03.000Z', duration_ms: 2000 }),
        { session: MAIN },
      ),
      verified(
        t,
        'workvm.run',
        job({ job_id: 'j-00000000000b', command: 'npm ci', started_at: '2026-11-21T12:01:00.000Z' }),
        { session: MAIN },
      ),
      verified(t, 'workvm.run', job({ job_id: 'j-00000000000c' }), { session: OTHER }),
      verified(t, 'workvm.state', vm({ state: 'deleted', reason: 'idle', runtime_ms: 1_800_000 }), {
        session: MAIN,
      }),
    );
    expect(screen.getByTestId('workvm.panel')).toHaveAttribute('data-phase', 'deleted');
    expect(screen.getByTestId('workvm.panel.state')).toHaveTextContent('Arbeits-VM gelöscht (inaktiv)');
    expect(screen.getByTestId('workvm.panel.runtime')).toHaveTextContent('Laufzeit 30 min');
    expect(screen.queryByTestId('workvm.panel.runs')).toBeNull();
    expect(screen.queryAllByTestId('chat.workvm.run')).toHaveLength(0);
  });

  it('shows a deletion without a reason', async () => {
    const t = await panel();
    put(
      t,
      verified(t, 'workvm.state', vm(), { session: MAIN }),
      verified(t, 'workvm.state', vm({ state: 'deleted', runtime_ms: 1000 }), { session: MAIN }),
    );
    expect(screen.getByTestId('workvm.panel.state')).toHaveTextContent('Work VM deleted');
  });

  it('stays usable when the operations cannot be loaded', async () => {
    const t = await taskWorld();
    mount(t, [{ path: '/s', element: <WorkvmPanel wg={t.wg} task={TASK} session={MAIN} /> }], '/s');
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/operations`)).toHaveLength(1));
    expect(screen.getByTestId('workvm.panel')).toHaveAttribute('data-phase', 'none');
  });
});
