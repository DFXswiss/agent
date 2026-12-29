// U-WEB-consumption (ADR-477, 06-web.md section 5.2c): the task tab "Consumption" - the summary with tokens, the
// comparison value (the charges are on the tab "Costs" only, ADR-642), runtime of sessions, work VMs and Macs, CPU
// and memory or "not measured", the
// time of the last measurement, the split per model and the breakdown per session and work VM; reloads, failures and
// the cut list - and the consumption figures of a task list row ordered by one of them.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { exactTime } from '../../src/core/calm/time';
import { localTimeZone } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import { refreshShown, skips } from '../../src/core/store/focus';
import { type EventEntry, MAX_EVENTS, putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { taskTabs } from '../../src/ui/registries/task-tabs';
import { TaskEntry, TaskItem, type TaskItemData } from '../../src/ui/screens/tasks/TaskItem';
import { tab } from '../../src/ui/task-tabs/consumption';
import { ConsumptionTab, type Item, newestFirst } from '../../src/ui/task-tabs/consumption/ConsumptionTab';
import { consumptionBody, SHOWN, TOTAL_EQUIVALENT } from '../core/consumption/world';
import { taskRow, taskWorld } from '../core/tasks/world';
import { mount, TASK, verified } from './chat-world';
import { infoTexts } from './explained';

afterEach(() => vi.useRealTimers());

const NO_EVENTS = () => ({ events: [], next_after: null, head: 0 });

/** Every figure of a session in words: the sheet of its row in the session table ("Details" of the row menu). */
function sessionText(session: string): HTMLElement {
  const open = screen.queryByTestId('consumption.session');
  if (open?.dataset.session === session) return open;
  if (open !== null) fireEvent.click(screen.getByTestId('consumption.session.sheet.dismiss'));
  const row = screen.getAllByTestId('consumption.session.row').find((node) => node.dataset.session === session)!;
  fireEvent.click(within(row).getByTestId('consumption.session.menu.more'));
  fireEvent.click(within(row).getByTestId('consumption.session.details'));
  return screen.getByTestId('consumption.session');
}

async function consumptionTab(
  answer: () => unknown,
  locale: 'en' | 'de' = 'en',
  events: (target: string) => unknown = NO_EVENTS,
  state = 'working',
) {
  const t = await taskWorld();
  putTasks(t.store, [taskRow(t, { task_id: TASK, state }) as TaskRow]);
  t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => answer());
  t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => events(target));
  mount(t, [{ path: '/', element: <ConsumptionTab orgId={t.org} taskId={TASK} /> }], '/', locale);
  return t;
}

describe('registration', () => {
  it('registers the tab "Consumption" before "Costs"', () => {
    expect(tab).toMatchObject({ id: 'consumption', order: 34, labelKey: 'consumption.tab' });
    const ids = taskTabs().map((entry) => entry.id);
    expect(ids.indexOf('consumption')).toBe(ids.indexOf('charges') - 1);
  });
});

describe('the order of the breakdown', () => {
  it('puts the newest first and breaks a tie by the key', () => {
    const at = (id: string, createdAt: number) =>
      ({ kind: 'session', row: { sessionId: id, createdAt } }) as unknown as Item;
    const rows = [at('a', 1), at('c', 2), at('b', 2)].sort(newestFirst);
    expect(rows.map((item) => (item.kind === 'session' ? item.row.sessionId : ''))).toEqual(['c', 'b', 'a']);
    expect(newestFirst(at('b', 2), at('c', 2))).toBe(1);
    expect(newestFirst(at('c', 2), at('b', 2))).toBe(-1);
  });
});

describe('the tab Consumption', () => {
  it('shows the summary, the models and the breakdown', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(Date.parse('2026-11-21T12:00:00.000Z'));
    const t = await consumptionTab(() => consumptionBody(TASK));
    expect(await screen.findByTestId('consumption.tokens')).toHaveTextContent(
      '6,500 (1,000 input, 200 output, 5,000 cache read, 300 cache write; 50 thinking) · requests: 4',
    );
    expect(screen.getByTestId('consumption.value').textContent).toMatch(
      /\$2\.50 \(list price, subscription equivalent\)$/,
    );
    // that nothing of it is charged, what a reservation is and what the egress counts: behind the (i) of the card
    expect(screen.queryByText(/none of it is charged|are a reservation/)).toBeNull();
    expect(infoTexts('consumption.info')).toEqual([
      expect.stringMatching(/not money spent, and none of it is charged\.$/),
      'The vCPUs and memory reserved in the USD equivalent are a reservation, not use.',
      "Network egress counts the sessions' model requests and what their work VMs sent.",
    ]);
    // the charges are on the tab "Costs" only (rule E-61, ADR-642)
    expect(screen.queryByTestId('consumption.charged')).toBeNull();
    // the USD equivalent at market prices (ADR-477 section 7): per resource, what had no price named and left out
    expect(screen.getByTestId('consumption.equivalent')).toHaveTextContent(
      '$2.62 ($2.50 of it AI tokens) · vCPUs reserved in' +
        ' vCPU-hours: 2, $0.05 · memory reserved in GiB-hours: 4, $0.01 · disk reserved in GiB-months: 0.0137' +
        ' without a price – not in the total · network egress in GiB: 0.5, $0.06 · VM time held: 1 h · network egress' +
        ' not measured: other traffic of the workgroup VMs, dedicated Macs and work VMs without a counter',
    );
    await waitFor(() =>
      expect(screen.getByTestId('consumption.runtime')).toHaveTextContent(
        'Sessions 1 h 20 min · work VMs 1 min measured · dedicated Macs 0 s',
      ),
    );
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`).length).toBeGreaterThan(0);
    expect(screen.getByTestId('consumption.cpu')).toHaveTextContent('1 min 30 s core time · mean 1.20 cores');
    expect(screen.getByTestId('consumption.memory')).toHaveTextContent('mean 2.0 KiB · peak 4.0 KiB · 0.25 GiB-hours');
    expect(screen.getByTestId('consumption.measured-at')).not.toHaveTextContent('no measurement yet');
    expect(screen.getAllByTestId('consumption.model').map((node) => node.textContent)).toEqual([
      'tokens: 6,500 · requests: 4 · comparison value $2.00',
      'tokens: 6,500 · requests: 4 · comparison value $0.50',
    ]);
    expect(screen.getByText('Model not reported')).toBeVisible();
    expect(screen.getAllByText('Claude Opus 5.5').length).toBeGreaterThan(1); // the figures per model and the session table
    expect(screen.queryByText('claude-opus-5-5')).toBeNull();
    // the session table: Session, Model, State, Tokens, Runtime; every figure in words in the sheet of its row
    const sessions = screen.getAllByTestId('consumption.session.row');
    expect(sessions.map((node) => node.dataset.role)).toEqual(['subagent', 'main']);
    expect(within(sessions[1]!).getByTestId('consumption.session.name')).toHaveTextContent('Main session');
    expect(within(sessions[1]!).getByTestId('consumption.session.tokens')).toHaveTextContent('6,500');
    expect(within(sessions[1]!).getByTestId('consumption.session.runtime')).toHaveTextContent('1 h');
    expect(within(sessions[1]!).getByTestId('session.state')).toHaveTextContent('Running');
    const sub = sessionText(sessions[0]!.dataset.session!);
    expect(sub).toHaveTextContent('Subagent (level 1) 0190f000 · no model · Finished');
    expect(sub).toHaveTextContent('CPU not measured · memory not measured');
    const main = sessionText(sessions[1]!.dataset.session!);
    expect(main).toHaveTextContent('Main session 0190f000 · Claude Opus 5.5 · Running · 1 h');
    expect(main).toHaveTextContent('USD equivalent $2.12 · tokens: 6,500');
    expect(main).toHaveTextContent('CPU 1 min 30 s (peak 2.00 cores) · memory peak 4.0 KiB');
    expect(main).not.toHaveTextContent('charged');
    fireEvent.click(screen.getByTestId('consumption.session.sheet.dismiss'));
    expect(screen.getByTestId('consumption.workvm')).toHaveTextContent(
      'Work VM wvm-0a1b2c3d of session 0190f000 · measured 1 min · CPU 1 min 30 s (peak 2.00 cores)',
    );
    // both lists are whole here: no link to a page of either
    expect(screen.queryByTestId('consumption.sessions.overview.show-all')).toBeNull();
    expect(screen.queryByTestId('consumption.breakdown.overview.show-all')).toBeNull();
    // the Macs of the task from their sealed events
    // an assigned Mac runs: its runtime grows from its assignment
    const mac = {
      mac_id: 'mac-0a1b2c3d',
      state: 'assigned',
      scope: 'task',
      purpose: 'Build',
      box: 'mini-01',
      model: null,
      chip: null,
      position: null,
      reason: null,
      until: null,
      started_at: '2026-11-21T11:58:00.000Z',
      ended_at: null,
      runtime_ms: 0,
    };
    act(() => putEvents(t.store, t.wg, [verified(t, 'mac.state', mac, { seq: 2 })]));
    await waitFor(() => expect(screen.getByTestId('consumption.runtime')).toHaveTextContent('dedicated Macs 2 min'));
  });

  it("names a test run's size alone when the hub's sizes do not name it, never as a dedicated Mac", async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(Date.parse('2026-11-21T12:00:00.000Z'));
    const sizes = { standard: { cpus: 4, memory_mib: 8192, disk_gib: 50 } };
    const t = await consumptionTab(() => consumptionBody(TASK, { sizes }));
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('none'));
    const run = {
      run_id: 'tr-000000000003',
      operation_id: '0190f000-0000-7000-8000-000000000003',
      kind: 'unit',
      command: 'npm test',
      cwd: '/workspace',
      size: 'xlarge',
      state: 'passed',
      exit_code: 0,
      started_at: '2026-11-21T11:30:00.000Z',
      ended_at: '2026-11-21T11:31:00.000Z',
      duration_ms: 60_000,
      ready_ms: 1000,
      summary: null,
      log: null,
      tail: '',
      reason: null,
    };
    act(() => putEvents(t.store, t.wg, [verified(t, 'test.run', run, { seq: 1 })]));
    await waitFor(() => expect(screen.getByTestId('consumption.test-run')).toHaveTextContent('passed · xlarge'));
    expect(screen.getByTestId('consumption.test-run')).not.toHaveTextContent('dedicated Mac');
    expect(screen.getByTestId('consumption.test-run')).not.toHaveTextContent('cores');
  });

  it('names the packages of a test run that names its cores and memory, without a size name', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(Date.parse('2026-11-21T12:00:00.000Z'));
    const t = await consumptionTab(() => consumptionBody(TASK));
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('none'));
    const run = {
      run_id: 'tr-000000000004',
      operation_id: '0190f000-0000-7000-8000-000000000004',
      kind: 'unit',
      command: 'npm test',
      cwd: '/workspace',
      cpus: 2,
      memory_mib: 4096,
      disk_gib: 30,
      state: 'passed',
      exit_code: 0,
      started_at: '2026-11-21T11:30:00.000Z',
      ended_at: '2026-11-21T11:31:00.000Z',
      duration_ms: 60_000,
      ready_ms: 1000,
      summary: null,
      log: null,
      tail: '',
      reason: null,
    };
    act(() => putEvents(t.store, t.wg, [verified(t, 'test.run', run, { seq: 1 })]));
    await waitFor(() =>
      expect(screen.getByTestId('consumption.test-run')).toHaveTextContent('passed · 2 × package (2 cores, 4.0 GiB)'),
    );
  });

  it('shows the waiting and run time of test runs and the capacity reserved, never as use', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(Date.parse('2026-11-21T12:00:00.000Z'));
    const t = await consumptionTab(() => consumptionBody(TASK));
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('none'));
    // the reserved capacity is the hub's: its vCPU-hours and GiB-hours stand once, in the USD equivalent; the figure
    // "Reserved capacity" only says what they are, never repeating the numbers
    expect(screen.getByTestId('consumption.reserved')).toHaveTextContent(
      'part of the USD equivalent; the use is under CPU and memory',
    );
    expect(screen.getByTestId('consumption.reserved')).not.toHaveTextContent(/hours/);
    // the owner's case: a test run that waited 12 min 16 s for its VM and ran 9 s (ADR-477 section 6)
    const run = {
      run_id: 'tr-000000000001',
      operation_id: '0190f000-0000-7000-8000-000000000001',
      kind: 'unit',
      command: 'npm test',
      cwd: '/workspace',
      size: 'standard',
      state: 'passed',
      exit_code: 0,
      started_at: '2026-11-21T11:30:00.000Z',
      ended_at: '2026-11-21T11:42:25.000Z',
      duration_ms: 9066,
      ready_ms: 736_065,
      summary: null,
      log: null,
      tail: '',
      reason: null,
    };
    act(() => putEvents(t.store, t.wg, [verified(t, 'test.run', run, { seq: 1 })]));
    await waitFor(() =>
      expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent(
        '1 (passed: 1) · waited 12 min 16 s for a VM · ran 9 s',
      ),
    );
    // reserved: still the hub's figure; the events only name the test VMs, whose use is not measured
    expect(screen.getByTestId('consumption.reserved')).toHaveTextContent(
      'part of the USD equivalent; use not measured inside test VMs: 1',
    );
    expect(screen.getByTestId('consumption.cpu')).toHaveTextContent('1 min 30 s core time');
    expect(screen.getByTestId('consumption.test-run')).toHaveTextContent('Test run tr-000000000001 · requested');
    expect(screen.getByTestId('consumption.test-run')).toHaveTextContent(
      'waited 12 min 16 s · ran 9 s · passed · standard (4 cores, 8.0 GiB)',
    );
    // one order, newest first: the test run (requested 11:17), the work VM (measured last 11:05); the sessions are the table of the card above: the subagent (created 11:00), the main
    // session (10:00)
    const kinds = [
      ...screen
        .getByTestId('consumption.breakdown')
        .querySelectorAll<HTMLElement>('[data-testid="consumption.workvm"], [data-testid="consumption.test-run"]'),
    ].map((node) => node.dataset.testid);
    expect(kinds).toEqual(['consumption.test-run', 'consumption.workvm']);
    expect(screen.getAllByTestId('consumption.session.row').map((node) => node.dataset.role)).toEqual([
      'subagent',
      'main',
    ]);
  });

  it('lets a running test run grow', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(Date.parse('2026-11-21T12:00:00.000Z'));
    const t = await consumptionTab(() => consumptionBody(TASK));
    const run = {
      run_id: 'tr-000000000002',
      operation_id: '0190f000-0000-7000-8000-000000000002',
      kind: 'unit',
      command: 'npm test',
      cwd: '/workspace',
      size: 'standard',
      state: 'running',
      exit_code: null,
      started_at: '2026-11-21T11:58:00.000Z',
      ended_at: null,
      duration_ms: 0,
      ready_ms: 30_000,
      summary: null,
      log: null,
      tail: '',
      reason: null,
    };
    act(() => putEvents(t.store, t.wg, [verified(t, 'test.run', run, { seq: 1 })]));
    await waitFor(() =>
      expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent(
        '1 (running: 1) · waited 30 s for a VM · ran 2 min',
      ),
    );
    // a count names its noun first, so any number reads right ("error: 2", never "2 error")
    const failed = (id: string, seq: number) =>
      verified(
        t,
        'test.run',
        { ...run, run_id: id, state: 'error', ended_at: run.started_at, duration_ms: 1000 },
        { seq },
      );
    act(() => putEvents(t.store, t.wg, [failed('tr-000000000003', 2), failed('tr-000000000004', 3)]));
    await waitFor(() =>
      expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('3 (error: 2, running: 1)'),
    );
  });

  it('shows the jobs stored before work VMs stopped being logged, and that they end there', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(Date.parse('2026-11-21T12:00:00.000Z'));
    const t = await consumptionTab(() => consumptionBody(TASK));
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('none'));
    // a task without stored jobs says nothing of them
    expect(screen.queryByTestId('consumption.jobs')).toBeNull();
    expect(screen.getByRole('heading', { name: 'Per work VM and test run' })).toBeVisible();
    const job = {
      workvm_id: 'wvm-0a1b2c3d',
      job_id: 'j-000000000001',
      kind: 'exec',
      command: 'npm',
      state: 'exited',
      exit_code: 0,
      started_at: '2026-11-21T11:00:00.000Z',
      ended_at: '2026-11-21T11:02:00.000Z',
      duration_ms: 120_000,
      output_bytes: 0,
    };
    // its end is not known: no run time, and nothing of it grows
    const unended = { ...job, job_id: 'j-000000000002', state: 'running', exit_code: null, ended_at: null };
    act(() =>
      putEvents(t.store, t.wg, [
        verified(t, 'workvm.run', job, { seq: 1 }),
        verified(t, 'workvm.run', { ...unended, duration_ms: 0 }, { seq: 2 }),
      ]),
    );
    await waitFor(() =>
      expect(screen.getByTestId('consumption.jobs')).toHaveTextContent(
        '2 (exited: 1, end and run time not known: 1) · ran 2 min · only up to the release that stopped recording them',
      ),
    );
    // one figure: the breakdown keeps its rows, and no job stands there
    expect(screen.getByRole('heading', { name: 'Per work VM and test run' })).toBeVisible();
    expect(screen.getByTestId('consumption.breakdown')).not.toHaveTextContent('j-00000000000');
    expect(screen.queryByTestId('consumption.jobs-unread')).toBeNull();
    // an event this browser cannot read is named, never left out in silence
    act(() => putEvents(t.store, t.wg, [{ ...verified(t, 'workvm.run', null, { seq: 3 }), status: 'locked' }]));
    expect(screen.getByTestId('consumption.jobs-unread')).toHaveTextContent('could not read: 1.');
    expect(screen.getByTestId('consumption.jobs')).toHaveTextContent('2 (exited: 1');
  });

  it('says that the stored jobs could not be read when this browser can open none of them', async () => {
    const t = await consumptionTab(() => consumptionBody(TASK), 'de');
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('keine'));
    const locked = (seq: number): EventEntry => ({ ...verified(t, 'workvm.run', null, { seq }), status: 'locked' });
    act(() => putEvents(t.store, t.wg, [locked(1), locked(2)]));
    expect(screen.getByTestId('consumption.jobs')).toHaveTextContent('konnte nicht gelesen werden');
    expect(screen.getByTestId('consumption.jobs-unread')).toHaveTextContent('nicht lesen konnte: 2.');
  });

  it('reads the stored jobs apart from the test runs and Macs, which they never displace', async () => {
    const reads: string[] = [];
    const t = await consumptionTab(
      () => consumptionBody(TASK),
      'en',
      (target) => {
        const kinds = new URL(target, 'https://hub.example').searchParams.getAll('kinds').join(',');
        reads.push(kinds);
        // endless older jobs, but every test run and Mac on the first page
        if (!kinds.includes('workvm.run')) return { events: [], next_before: null, head: 9 };
        return { events: [], next_before: Math.min(Number(/before=(\d+)/.exec(target)![1]) - 1, 100_000), head: 9 };
      },
    );
    expect(await screen.findByTestId('consumption.jobs-cut')).toHaveTextContent('only the newest stored jobs');
    expect(reads.filter((kinds) => kinds.includes('workvm.run'))).toHaveLength(5);
    expect(reads.filter((kinds) => kinds.includes('test.run'))).toHaveLength(1);
    expect(reads.some((kinds) => kinds.includes('workvm.run') && kinds.includes('test.run'))).toBe(false);
    expect(screen.queryByTestId('consumption.machines-cut')).toBeNull();
    // the event store over its bound: the jobs go, the test run stays, and a line names the missing jobs only
    const entry = (seq: number, kind: string): EventEntry => ({
      org: t.org,
      scopeId: t.wg,
      scopeSeq: seq,
      receivedAt: null,
      event: { header: { kind, task: TASK } },
      status: 'pending',
      code: null,
      header: null,
      body: null,
    });
    act(() => putEvents(t.store, t.wg, [entry(1, 'test.run')]));
    act(() =>
      putEvents(
        t.store,
        t.wg,
        Array.from({ length: 2 * MAX_EVENTS + 1 }, (_, index) => entry(10 + index, 'workvm.run')),
      ),
    );
    expect(t.store.getState().events[t.wg]!.entries.has(1)).toBe(true);
    expect(t.store.getState().events[t.wg]!.entries.has(10)).toBe(false);
    expect(screen.queryByTestId('consumption.machines-evicted')).toBeNull();
    expect(screen.getByTestId('consumption.jobs-cut')).toBeVisible();
  });

  it('says that older stored jobs are missing once the event store dropped some, also while it reads them again', async () => {
    let finish: () => void = () => undefined;
    let wait = false;
    const none = { events: [], next_before: null, head: 9 };
    const t = await consumptionTab(
      () => consumptionBody(TASK),
      'en',
      (target) =>
        wait && target.includes('workvm.run')
          ? new Promise((resolve) => {
              finish = () => resolve(none);
            })
          : none,
    );
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('none'));
    // every job was read
    expect(screen.queryByTestId('consumption.jobs-cut')).toBeNull();
    const jobs = Array.from({ length: MAX_EVENTS + 1 }, (_, index): EventEntry => ({
      org: t.org,
      scopeId: t.wg,
      scopeSeq: 10 + index,
      receivedAt: null,
      event: { header: { kind: 'workvm.run', task: TASK } },
      status: 'pending',
      code: null,
      header: null,
      body: null,
    }));
    act(() => putEvents(t.store, t.wg, jobs));
    expect(screen.getByTestId('consumption.jobs-cut')).toHaveTextContent('only the newest stored jobs');
    // "Reload": the figures miss the dropped jobs until the new read is done
    wait = true;
    const before = t.client.of(`GET /v1/scopes/${t.wg}/events`).length;
    fireEvent.click(screen.getByTestId('consumption.reload'));
    await waitFor(() => expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(before + 2));
    expect(screen.getByTestId('consumption.jobs-cut')).toBeVisible();
    await act(async () => finish());
    await waitFor(() => expect(screen.queryByTestId('consumption.jobs-cut')).toBeNull());
  });

  it('keeps the newer read of the stored jobs when the first one, overtaken after dropped events, fails late', async () => {
    const reads: { readonly finish: () => void; readonly fail: () => void }[] = [];
    const none = { events: [], next_before: null, head: 9 };
    const t = await consumptionTab(
      () => consumptionBody(TASK),
      'en',
      (target) =>
        target.includes('workvm.run')
          ? new Promise((resolve, reject) => {
              reads.push({ finish: () => resolve(none), fail: () => reject(new HubError('unavailable', 503)) });
            })
          : none,
    );
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('none'));
    expect(reads).toHaveLength(1);
    // the event store drops jobs while the first read is still under way; the newest one stays and is readable
    const dropped = Array.from({ length: MAX_EVENTS }, (_, index): EventEntry => ({
      org: t.org,
      scopeId: t.wg,
      scopeSeq: 10 + index,
      receivedAt: null,
      event: { header: { kind: 'workvm.run', task: TASK } },
      status: 'pending',
      code: null,
      header: null,
      body: null,
    }));
    const job = {
      workvm_id: 'wvm-0a1b2c3d',
      job_id: 'j-000000000001',
      kind: 'exec',
      command: 'npm',
      state: 'exited',
      exit_code: 0,
      started_at: '2026-11-21T11:00:00.000Z',
      ended_at: '2026-11-21T11:02:00.000Z',
      duration_ms: 120_000,
      output_bytes: 0,
    };
    const newest = verified(t, 'workvm.run', job, { seq: 10 + MAX_EVENTS });
    act(() => putEvents(t.store, t.wg, [...dropped, newest]));
    expect(t.store.getState().events[t.wg]!.entries.has(10)).toBe(false);
    // nothing was read to its end: no figure and no note of it yet, also not while "Reload" reads anew
    const nothingYet = () => {
      expect(screen.queryByTestId('consumption.jobs')).toBeNull();
      expect(screen.queryByTestId('consumption.jobs-cut')).toBeNull();
    };
    nothingYet();
    fireEvent.click(screen.getByTestId('consumption.reload'));
    await waitFor(() => expect(reads).toHaveLength(2));
    nothingYet();
    await act(async () => reads[1]!.finish());
    const figure = '1 (exited: 1) · ran 2 min · only up to the release that stopped recording them';
    await waitFor(() => expect(screen.getByTestId('consumption.jobs')).toHaveTextContent(figure));
    expect(screen.queryByTestId('consumption.jobs-cut')).toBeNull();
    // the late failure of the first read changes nothing
    await act(async () => reads[0]!.fail());
    expect(screen.getByTestId('consumption.jobs')).toHaveTextContent(figure);
  });

  it('shows a stored job only with the note on where the jobs end, and says when they cannot be read', async () => {
    let fail: () => void = () => undefined;
    const t = await consumptionTab(
      () => consumptionBody(TASK),
      'en',
      (target) =>
        target.includes('workvm.run')
          ? new Promise((_, reject) => {
              fail = () => reject(new HubError('unavailable', 503));
            })
          : NO_EVENTS(),
    );
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('none'));
    // the chat had read this job before the tab opened
    const job = {
      workvm_id: 'wvm-0a1b2c3d',
      job_id: 'j-000000000001',
      kind: 'exec',
      command: 'npm',
      state: 'exited',
      exit_code: 0,
      started_at: '2026-11-21T11:00:00.000Z',
      ended_at: '2026-11-21T11:02:00.000Z',
      duration_ms: 120_000,
      output_bytes: 0,
    };
    act(() => putEvents(t.store, t.wg, [verified(t, 'workvm.run', job, { seq: 1 })]));
    expect(screen.queryByTestId('consumption.jobs')).toBeNull();
    await act(async () => fail());
    expect(screen.getByTestId('consumption.jobs')).toHaveTextContent('could not be read');
    // the test runs do not depend on it
    expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('none');
  });

  it('reads no machine events while the task row is not known', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => consumptionBody(TASK));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, NO_EVENTS);
    mount(t, [{ path: '/', element: <ConsumptionTab orgId={t.org} taskId={TASK} /> }], '/');
    expect(await screen.findAllByTestId('consumption.session.row')).toHaveLength(2);
    expect(screen.queryByTestId('consumption.summary')).toBeNull();
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(0);
  });

  it('names the sessions card and the machines breakdown each by its own title while the task row is not known', async () => {
    const t = await taskWorld();
    // the shared answer holds a work VM, so the breakdown shows beside the sessions card
    t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => consumptionBody(TASK));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, NO_EVENTS);
    mount(t, [{ path: '/', element: <ConsumptionTab orgId={t.org} taskId={TASK} /> }], '/');
    // each card is a region named by its own title (its `<h2>`), never by the other card's
    const card = async (title: string) => {
      const heading = await screen.findByRole('heading', { level: 2, name: title });
      const section = heading.closest('section')!;
      expect(section).toHaveAttribute('aria-labelledby', heading.id);
      expect(within(section).getByRole('heading', { level: 2 })).toBe(heading);
      return section;
    };
    const sessions = await card('Sessions of this task');
    const breakdown = await card('Per work VM and test run');
    expect(sessions).not.toBe(breakdown);
    expect(sessions).toHaveAccessibleName('Sessions of this task');
    expect(breakdown).toHaveAccessibleName('Per work VM and test run');
    const titles = screen.getAllByRole('heading', { level: 2 }).map((heading) => heading.id);
    expect(new Set(titles).size).toBe(titles.length);
  });

  it('reads and shows the ten newest of each list and links to the page of all', async () => {
    const body = consumptionBody(TASK);
    const [session] = body.sessions as Record<string, unknown>[];
    const [vm] = body.workvms as Record<string, unknown>[];
    const id = (n: number) => String(n).padStart(2, '0');
    const answer = (workvms: number) =>
      consumptionBody(TASK, {
        total: { ...(body.total as object), sessions: 1234, workvms },
        sessions: Array.from({ length: 10 }, (_, n) => ({ ...session, session_id: `s${id(n)}` })),
        workvms: Array.from({ length: 10 }, (_, n) => ({ ...vm, workvm_id: `wvm-${id(n)}` })),
      });
    const t = await consumptionTab(() => answer(11));
    expect(await screen.findAllByTestId('consumption.session.row')).toHaveLength(10);
    expect(t.client.of(`GET /v1/tasks/${TASK}/consumption`)[0]!.target).toMatch(/\?limit=10$/);
    // the number of the sessions is the hub's, never that of the rows
    const sessions = screen.getByTestId('consumption.sessions.overview.show-all');
    expect(sessions).toHaveTextContent('Show all 1,234');
    expect(sessions).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/consumption/sessions`);
    // the breakdown holds sealed test runs nobody counts: its link names no number
    expect(screen.getAllByTestId('consumption.workvm')).toHaveLength(10);
    const machines = screen.getByTestId('consumption.breakdown.overview.show-all');
    expect(machines).toHaveTextContent(/^Show all$/);
    expect(machines).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/consumption/machines`);
    cleanup();
    await consumptionTab(() => answer(10));
    expect(await screen.findAllByTestId('consumption.workvm')).toHaveLength(10);
    expect(screen.queryByTestId('consumption.breakdown.overview.show-all')).toBeNull();
  });

  it('says when its page limit left older machine events out', async () => {
    const t = await consumptionTab(
      () => consumptionBody(TASK),
      'en',
      // always an older page, each one further back (a page that leads no further back is refused as `unavailable`)
      (target) => ({
        events: [],
        next_before: Math.min(Number(/before=(\d+)/.exec(target)![1]) - 1, 100_000),
        head: 9,
      }),
    );
    expect(await screen.findByTestId('consumption.machines-cut')).toHaveTextContent(
      'Only the newest 10,000 events of Macs and test runs were read',
    );
    // ten pages of them, five of the stored jobs
    await waitFor(() => expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(15));
    cleanup();
    await consumptionTab(() => consumptionBody(TASK));
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('none'));
    expect(screen.queryByTestId('consumption.machines-cut')).toBeNull();
  });

  it('says "loading" until the machine events are read and when they cannot be read, never 0', async () => {
    let release: () => void = () => undefined;
    let pull: () => Promise<unknown> = () =>
      new Promise((_, reject) => {
        release = () => reject(new HubError('unavailable', 503));
      });
    let pulls = 0;
    const t = await consumptionTab(
      () => consumptionBody(TASK),
      'en',
      (target) => {
        if (target.includes('workvm.run')) return NO_EVENTS();
        pulls += 1;
        return pull();
      },
    );
    expect(await screen.findByTestId('consumption.runtime')).toHaveTextContent(
      'Sessions 1 h 20 min · work VMs 1 min measured · dedicated Macs: loading …',
    );
    expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('loading …');
    expect(screen.getByTestId('consumption.reserved')).toHaveTextContent('loading …');
    await act(async () => release());
    expect(screen.getByTestId('consumption.runtime')).toHaveTextContent(
      'work VMs 1 min measured · dedicated Macs: could not be read',
    );
    expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('could not be read');
    expect(screen.getByTestId('consumption.reserved')).toHaveTextContent('could not be read');
    // "Reload" pulls the machine events again (a failed pull is not kept) ...
    pull = () => Promise.reject(new HubError('unavailable', 503));
    const before = pulls;
    fireEvent.click(screen.getByTestId('consumption.reload'));
    await waitFor(() => expect(pulls).toBe(before + 1));
    expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('could not be read');
    // ... and so does a resync of the live channel (frames may have been lost; the account session refreshes the
    // shown views on it, core/account/session.ts)
    pull = () => Promise.resolve(NO_EVENTS());
    act(() => refreshShown(t.store));
    await waitFor(() => expect(screen.getByTestId('consumption.runtime')).toHaveTextContent('dedicated Macs 0 s'));
    expect(screen.getByTestId('consumption.test-runs')).not.toHaveTextContent('could not be read');
    expect(pulls).toBe(before + 2);
    // a done pull is not reused by "Reload": it reads the events anew
    fireEvent.click(screen.getByTestId('consumption.reload'));
    await waitFor(() => expect(pulls).toBe(before + 3));
    // while the tab is open it shows the task: the live channel stores its test runs (a bulk kind)
    expect(skips(t.store, 'test.run', TASK, null)).toBe(false);
    // an answer of the pull after the tab closed changes nothing; a closed tab shows the task no more
    cleanup();
    expect(skips(t.store, 'test.run', TASK, null)).toBe(true);
    let late: () => void = () => undefined;
    await consumptionTab(
      () => consumptionBody(TASK),
      'en',
      (target) =>
        target.includes('workvm.run')
          ? NO_EVENTS()
          : new Promise((resolve) => {
              late = () => resolve(NO_EVENTS());
            }),
    );
    await screen.findByTestId('consumption.summary');
    cleanup();
    await act(async () => late());
    expect(screen.queryByTestId('consumption.summary')).toBeNull();
  });

  it('keeps its machine events in the bounded event store and says when it still dropped some', async () => {
    const t = await consumptionTab(() => consumptionBody(TASK));
    await waitFor(() => expect(screen.getByTestId('consumption.runtime')).toHaveTextContent('dedicated Macs 0 s'));
    const entry = (seq: number, kind: string): EventEntry => ({
      org: t.org,
      scopeId: t.wg,
      scopeSeq: seq,
      receivedAt: null,
      event: { header: { kind, task: TASK } },
      status: 'pending',
      code: null,
      header: null,
      body: null,
    });
    const many = (from: number, count: number, kind: string) =>
      Array.from({ length: count }, (_, index) => entry(from + index, kind));
    // a test run of the task, then the bulk class over its bound with the task's output: the open tab keeps the run
    act(() => putEvents(t.store, t.wg, [entry(1, 'test.run')]));
    act(() => putEvents(t.store, t.wg, many(10, MAX_EVENTS + 10, 'session.output')));
    expect(t.store.getState().events[t.wg]!.entries.has(1)).toBe(true);
    expect(screen.queryByTestId('consumption.machines-evicted')).toBeNull();
    // beyond twice the bound its own events go as well, oldest first: a note says the figures miss them
    act(() => putEvents(t.store, t.wg, many(100_000, 2 * MAX_EVENTS, 'test.run')));
    expect(t.store.getState().events[t.wg]!.entries.has(1)).toBe(false);
    expect(await screen.findByTestId('consumption.machines-evicted')).toHaveTextContent('dropped older events');
    // a closed tab leaves no list behind
    cleanup();
    expect(Object.keys(t.store.getState().pages).filter((key) => key.startsWith('consumption '))).toEqual([]);
  });

  it('reads the machine events anew each time the tab opens (the closed tab missed them)', async () => {
    let pulls = 0;
    const t = await consumptionTab(
      () => consumptionBody(TASK),
      'en',
      (target) => {
        if (target.includes('workvm.run')) return NO_EVENTS();
        pulls += 1;
        return NO_EVENTS();
      },
    );
    await waitFor(() => expect(pulls).toBe(1));
    cleanup();
    mount(t, [{ path: '/', element: <ConsumptionTab orgId={t.org} taskId={TASK} /> }], '/');
    await waitFor(() => expect(pulls).toBe(2));
    expect(await screen.findByTestId('consumption.runtime')).toHaveTextContent('work VMs 1 min measured');
  });

  it('reads the figures again every minute while the task works, not when it rests', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const t = await consumptionTab(() => consumptionBody(TASK));
    const reads = () => t.client.of(`GET /v1/tasks/${TASK}/consumption`).length;
    await screen.findByTestId('consumption.summary');
    expect(reads()).toBe(1);
    await act(async () => vi.advanceTimersByTime(60_000));
    await waitFor(() => expect(reads()).toBe(2));
    cleanup();
    const idle = await consumptionTab(() => consumptionBody(TASK), 'en', NO_EVENTS, 'idle');
    await screen.findByTestId('consumption.summary');
    await act(async () => vi.advanceTimersByTime(180_000));
    expect(idle.client.of(`GET /v1/tasks/${TASK}/consumption`)).toHaveLength(1);
  });

  it('drops an answer that arrives after the tab closed', async () => {
    let release: () => void = () => undefined;
    await consumptionTab(
      () =>
        new Promise((resolve) => {
          release = () => resolve(consumptionBody(TASK));
        }),
    );
    expect(screen.getByTestId('consumption.tab')).toHaveAttribute('data-state', 'loading');
    cleanup();
    await act(async () => release());
    expect(screen.queryByTestId('consumption.tab')).toBeNull();
  });

  it('says what was never measured, fails and reloads', async () => {
    let answer: () => unknown = () =>
      consumptionBody(TASK, {
        measured_at: null,
        total: {
          ...(consumptionBody(TASK).total as object),
          cpu: null,
          memory: null,
          value_bases: [],
          equivalent: {
            ...TOTAL_EQUIVALENT,
            total_micro_usd: 45_804,
            tokens_micro_usd: 0,
            resources: [
              { resource: 'vcpu', unit: 'vcpu_hour', quantity: 2, amount_micro_usd: 45_804, unpriced_quantity: 0 },
              { resource: 'mac', unit: 'hour', quantity: 1, amount_micro_usd: 0, unpriced_quantity: 1 },
            ],
            held_ms: 0,
            unpriced: ['mac'],
          },
        },
        models: [],
      });
    await consumptionTab(() => answer(), 'de');
    expect(await screen.findByTestId('consumption.cpu')).toHaveTextContent('nicht gemessen');
    expect(screen.getByTestId('consumption.memory')).toHaveTextContent('nicht gemessen');
    expect(screen.getByTestId('consumption.measured-at')).toHaveTextContent('noch keine Messung');
    expect(screen.getByTestId('consumption.value')).toHaveTextContent('–');
    expect(screen.getByTestId('consumption.equivalent')).toHaveTextContent(
      '0,05 $ (davon 0,00 $ KI-Token) · reservierte vCPUs in vCPU-Stunden: 2, 0,05 $ · dedizierte Macs in Stunden: 1' +
        ' ohne Preis – nicht in der Summe · beim Netzwerk-Egress nicht gemessen: übriger Verkehr der' +
        ' Arbeitsgruppen-VMs, dedizierte Macs und Arbeits-VMs ohne Zähler',
    );
    expect(infoTexts('consumption.info')[2]).toMatch(/^Der Netzwerk-Egress zählt die Modellanfragen der Sessions/);
    expect(screen.queryByTestId('consumption.models')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('keine'));
    expect(screen.getByTestId('consumption.reserved')).toHaveTextContent('der Verbrauch steht unter CPU');
    // a failed re-read shows its failure, never the figures of an earlier read as if they were current (owner rule
    // 2026-12-10)
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    fireEvent.click(screen.getByTestId('consumption.reload'));
    expect(await screen.findByTestId('consumption.load-failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('consumption.summary')).toBeNull();
  });

  it('shows the reserved capacity of the shared fixture once, in the equivalent (the tool prints the same)', async () => {
    await consumptionTab(() => ({ ...SHOWN, task_id: TASK }));
    await waitFor(() => expect(screen.getByTestId('consumption.test-runs')).toHaveTextContent('none'));
    const equivalent = screen.getByTestId('consumption.equivalent');
    expect(equivalent).toHaveTextContent('vCPUs reserved in vCPU-hours: 2 without a price');
    expect(equivalent).toHaveTextContent('memory reserved in GiB-hours: 4 without a price');
    expect(screen.getByTestId('consumption.reserved')).not.toHaveTextContent(/hours|\b2\b|\b4\b/);
  });

  it('says when it cannot be read and shows nothing else', async () => {
    let answer: () => unknown = () => {
      throw new HubError('unavailable', 503);
    };
    await consumptionTab(() => answer());
    expect(await screen.findByTestId('consumption.load-failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('consumption.summary')).toBeNull();
    answer = () => consumptionBody(TASK, { sessions: [], workvms: [] });
    fireEvent.click(screen.getByTestId('consumption.reload'));
    expect(await screen.findByTestId('consumption.summary')).toBeVisible();
    expect(screen.queryByTestId('consumption.breakdown')).toBeNull();
  });
});

describe('an overview task list row', () => {
  it('renders an unnamed workgroup as an empty labelled cell without workgroup attributes', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: TASK }) as TaskRow;
    mount(
      t,
      [
        {
          path: '/',
          element: (
            <TaskItem
              item={{
                org: t.org,
                row,
                title: { status: 'verified', text: 'Task' },
                owner: 'Ada',
                workgroup: null,
                now: Date.parse('2026-11-21T12:00:00.000Z'),
                attention: undefined,
                overview: true,
              }}
            />
          ),
        },
      ],
      '/',
    );
    await waitFor(() => expect(screen.getByTestId('tasks.row.title')).toBeVisible());
    const workgroup = document.querySelector('[data-label="Workgroup"]');
    expect(screen.queryByTestId('tasks.row.wg')).toBeNull();
    expect(workgroup).toBeInTheDocument();
    expect(workgroup).not.toHaveAttribute('data-wg');
    expect(workgroup).toHaveAttribute('aria-label', 'Workgroup: ');
  });
});

describe('a task list row ordered by consumption', () => {
  it('shows the figure of the order, the six figures on request, and nothing without them', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: TASK }) as TaskRow;
    const item = (consumption?: unknown, order: TaskItemData['figures'] = 'tokens'): TaskItemData => ({
      org: t.org,
      row: { ...row, consumption },
      title: { status: 'missing' as const },
      owner: null,
      workgroup: null,
      now: Date.parse('2026-11-21T12:00:00.000Z'),
      attention: undefined,
      figures: order,
    });
    const figures = {
      tokens: 6500,
      value: 2_500_000,
      core_time: 90_000,
      memory_peak: 4096,
      runtime: 4_800_000,
      equivalent: 2_558_083,
    };
    // one figure per row: the one the list is ordered by, in every order
    const ordered = [
      ['tokens', 'Tokens: 6,500'],
      ['value', 'Comparison value $2.50'],
      ['core_time', 'CPU 1 min 30 s core time'],
      ['memory_peak', 'Memory peak 4.0 KiB'],
      ['runtime', 'Runtime 1 h 20 min'],
      ['equivalent', 'USD equivalent $2.56'],
    ] as const;
    for (const [order, text] of ordered) {
      mount(t, [{ path: '/', element: <TaskItem item={item(figures, order)} /> }], '/');
      await waitFor(() => expect(screen.getByTestId('tasks.row.consumption')).toHaveAttribute('data-order', order));
      expect(screen.getByTestId('tasks.row.figure').textContent).toBe(text);
      // the other figures are closed until they are asked for
      expect(screen.getByTestId('tasks.row.figures.toggle')).toHaveTextContent('All figures');
      expect(screen.getByTestId('tasks.row.figures.toggle')).toHaveAttribute('aria-expanded', 'false');
      expect(screen.getByTestId('tasks.row.figures.panel')).toBeEmptyDOMElement();
      // the figures stand below the row's link, never inside it
      expect(screen.getByTestId('tasks.row.consumption').closest('a')).toBeNull();
      cleanup();
    }
    mount(t, [{ path: '/', element: <TaskItem item={item(figures)} /> }], '/');
    fireEvent.click(await screen.findByTestId('tasks.row.figures.toggle'));
    expect(screen.getByTestId('tasks.row.figures.toggle')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('tasks.row.figures.panel').textContent).toBe(
      'USD equivalent $2.56 · tokens: 6,500 · comparison value $2.50 · CPU 1 min 30 s core time · memory peak 4.0' +
        ' KiB · runtime 1 h 20 min',
    );
    fireEvent.click(screen.getByTestId('tasks.row.figures.toggle'));
    expect(screen.getByTestId('tasks.row.figures.panel')).toBeEmptyDOMElement();
    cleanup();
    // a CPU and memory never measured say so, never 0
    const unmeasured = { ...figures, core_time: null, memory_peak: null };
    mount(t, [{ path: '/', element: <TaskItem item={item(unmeasured, 'core_time')} /> }], '/');
    expect((await screen.findByTestId('tasks.row.figure')).textContent).toBe('CPU not measured');
    fireEvent.click(screen.getByTestId('tasks.row.figures.toggle'));
    expect(screen.getByTestId('tasks.row.figures.panel')).toHaveTextContent(
      'CPU not measured · memory peak not measured · runtime 1 h 20 min',
    );
    cleanup();
    mount(t, [{ path: '/', element: <TaskItem item={item(unmeasured, 'memory_peak')} /> }], '/');
    expect((await screen.findByTestId('tasks.row.figure')).textContent).toBe('Memory peak not measured');
    cleanup();
    mount(t, [{ path: '/', element: <TaskItem item={item()} /> }], '/');
    await waitFor(() => expect(screen.getByTestId('tasks.row.title')).toBeVisible());
    expect(screen.queryByTestId('tasks.row.consumption')).toBeNull();
    cleanup();
    // a row the store kept the figures of shows none in a list of another order (they are not refreshed there)
    mount(t, [{ path: '/', element: <TaskItem item={item(figures, null)} /> }], '/');
    await waitFor(() => expect(screen.getByTestId('tasks.row.title')).toBeVisible());
    expect(screen.queryByTestId('tasks.row.consumption')).toBeNull();
  });
});

describe('a task list row and the entry of a task outside a list', () => {
  const NOW = Date.parse('2026-11-21T12:00:00.000Z');
  const ACTIVITY = '2026-11-21T11:55:00.000Z';
  const MARKED = '2026-11-21T11:50:00.000Z';
  const exact = (time: string) => exactTime(Date.parse(time), { locale: 'en', timeZone: localTimeZone() });

  it('shows an unverifiable title, the workgroup, "No PR" from its time on and the last activity beside the link', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: TASK, last_activity_at: ACTIVITY, no_pr_at: MARKED }) as TaskRow;
    const item = (overrides: Partial<TaskItemData> = {}): TaskItemData => ({
      org: t.org,
      row,
      title: { status: 'unverifiable', code: 'key_missing' },
      owner: null,
      workgroup: 'Default',
      now: NOW,
      attention: undefined,
      ...overrides,
    });
    mount(t, [{ path: '/', element: <TaskItem item={item()} /> }], '/');
    const title = await screen.findByTestId('tasks.row.title');
    expect(title).toHaveAttribute('data-status', 'unverifiable');
    expect(title.textContent).toBe('Unverifiable title (key_missing)');
    expect(screen.getByRole('link')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=details`);
    expect(screen.getByTestId('tasks.row.wg').textContent).toBe('Default');
    expect(screen.getByTestId('tasks.row.wg')).toHaveAttribute('data-wg', t.wg);
    expect(screen.getByTestId('tasks.row.owner').textContent).toBe('Member');
    // ten minutes after the first change of a repository without a pull request: the badge, a control below the
    // row's link – never inside it – that says what it means and since when on a press (C7: no tooltip)
    const noPr = screen.getByTestId('tasks.row.no_pr');
    expect(noPr.textContent).toBe('No PR');
    expect(noPr.closest('a')).toBeNull();
    expect(noPr).not.toHaveAttribute('title');
    const noPrToggle = screen.getByTestId('tasks.row.no_pr.toggle');
    expect(noPrToggle.tagName).toBe('BUTTON');
    expect(noPrToggle).toHaveAttribute('aria-expanded', 'false');
    expect(noPrToggle).toHaveClass('min-h-11', 'min-w-11');
    expect(screen.getByTestId('tasks.row.no_pr.panel')).toBeEmptyDOMElement();
    fireEvent.click(noPrToggle);
    expect(noPrToggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('tasks.row.no_pr.panel').textContent).toBe(
      `Changes a repository without a pull request (marked since ${exact(MARKED)})`,
    );
    fireEvent.click(noPrToggle);
    expect(screen.queryByTestId('tasks.row.no_pr.text')).toBeNull();
    // the ticket fields share the one wrapping line of the row's facts
    expect(screen.getByTestId('tasks.row.ticket')).toHaveClass('contents');
    expect(screen.getByTestId('tasks.row.ticket').parentElement).toHaveClass('flex-wrap');
    // the last activity (C7): a relative label without milliseconds whose button shows the exact local time, by
    // keyboard and by touch – beside the row's link, never inside it, and no tooltip
    const activity = screen.getByTestId('tasks.row.activity');
    expect(activity.closest('a')).toBeNull();
    expect(screen.getByRole('link').querySelector('button, time')).toBeNull();
    expect(screen.getByRole('link').parentElement).toBe(activity.parentElement!.parentElement);
    expect(activity.querySelector('time')).toHaveAttribute('datetime', ACTIVITY);
    const toggle = screen.getByTestId('tasks.row.activity.toggle');
    expect(toggle.tagName).toBe('BUTTON');
    expect(toggle.textContent).toBe('5 min ago');
    expect(toggle).toHaveAccessibleName('5 min ago – show the exact time');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    // a full touch target
    expect(toggle).toHaveClass('min-h-11', 'min-w-11');
    expect(screen.getByTestId('tasks.row.activity.exact')).toBeEmptyDOMElement();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('tasks.row.activity.exact').textContent).toBe(exact(ACTIVITY));
    expect(activity.parentElement).not.toHaveAttribute('title');
    expect(activity.parentElement).not.toHaveAttribute('aria-label');
    expect(activity.parentElement).not.toHaveAttribute('data-label');
    cleanup();
    // before that time the row carries no badge; a time ahead reads the same way
    mount(t, [{ path: '/', element: <TaskItem item={item({ now: Date.parse('2026-11-21T11:45:00.000Z') })} /> }], '/');
    expect((await screen.findByTestId('tasks.row.activity.toggle')).textContent).toBe('in 10 min');
    expect(screen.queryByTestId('tasks.row.no_pr')).toBeNull();
    cleanup();
    // the overview's row: the time is its last cell, labelled on a phone, outside the link that spans the other cells
    mount(
      t,
      [
        {
          path: '/',
          element: <TaskItem item={item({ overview: true, title: { status: 'verified', text: 'Task' } })} />,
        },
      ],
      '/',
    );
    const cell = (await screen.findByTestId('tasks.row.activity')).parentElement!;
    expect(cell).not.toHaveAttribute('aria-label');
    expect(cell).not.toHaveAttribute('title');
    expect(cell).toHaveAttribute('data-label', 'Last activity');
    expect(cell.closest('a')).toBeNull();
    expect(cell.previousElementSibling).toBe(screen.getByRole('link'));
    expect(screen.getByRole('link')).toHaveClass('md:col-span-4', 'md:[grid-template-columns:subgrid]');
    expect(screen.getByRole('link').children).toHaveLength(4);
    fireEvent.click(screen.getByTestId('tasks.row.activity.toggle'));
    expect(screen.getByTestId('tasks.row.activity.exact').textContent).toBe(exact(ACTIVITY));
    expect(screen.getByTestId('tasks.row.title').textContent).toBe('Task');
    expect(screen.getByTestId('tasks.row.wg')).toHaveAttribute('aria-label', 'Workgroup: Default');
  });

  it('shows the entry as one line with its detail closed, the time there with its exact time on request', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, NO_EVENTS);
    const row = taskRow(t, { task_id: TASK, last_activity_at: ACTIVITY, status: 'todo', no_pr_at: MARKED }) as TaskRow;
    const entry = (props: { testId?: string; openId?: string; detail?: string }) => (
      <ul>
        <TaskEntry
          org={t.org}
          row={row}
          directory={EMPTY_DIRECTORY}
          now={NOW}
          workgroup="Default"
          summary={<span data-testid="entry.summary">Waiting</span>}
          {...props}
        >
          <p data-testid="entry.child">Next step</p>
        </TaskEntry>
      </ul>
    );
    mount(t, [{ path: '/', element: entry({}) }], '/');
    const item = await screen.findByTestId('tasks.row');
    expect(item).toHaveAttribute('data-task', TASK);
    // the title once, as the link to the task; beside it the summary; everything else closed
    expect(screen.getByTestId('tasks.row.open')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(screen.getAllByTestId('tasks.row.title')).toHaveLength(1);
    expect(screen.getByTestId('tasks.row.title')).toHaveAttribute('data-status', 'missing');
    expect(screen.getByTestId('tasks.row.title').textContent).toBe('Loading title …');
    expect(screen.getByTestId('entry.summary')).toBeVisible();
    expect(screen.getByTestId('tasks.row.detail.toggle')).toHaveTextContent('Details');
    expect(screen.getByTestId('tasks.row.detail.toggle')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('entry.child')).toBeNull();
    expect(screen.queryByTestId('tasks.row.wg')).toBeNull();
    fireEvent.click(screen.getByTestId('tasks.row.detail.toggle'));
    // the other columns of a task row, without a second title, the ticket status and the status mark
    expect(screen.getByTestId('entry.child')).toBeVisible();
    expect(screen.getAllByTestId('tasks.row.title')).toHaveLength(1);
    expect(screen.getByTestId('tasks.row.wg').textContent).toBe('Default');
    expect(screen.getByTestId('tasks.row.owner').textContent).toBe('Member');
    expect(screen.queryByTestId('tasks.row.status')).toBeNull();
    expect(screen.queryByTestId('tasks.row.state')).toBeNull();
    // "No PR" in the entry's detail: the mark and what it means as plain text, no control and no tooltip
    expect(screen.getByTestId('tasks.row.no_pr').textContent).toBe('No PR');
    expect(screen.getByTestId('tasks.row.no_pr')).not.toHaveAttribute('title');
    expect(screen.queryByTestId('tasks.row.no_pr.toggle')).toBeNull();
    expect(screen.getByTestId('tasks.row.no_pr.text').textContent).toBe(
      `Changes a repository without a pull request (marked since ${exact(MARKED)})`,
    );
    // outside a link the time is a control: relative, the exact local time beside it on request, no tooltip
    const activity = screen.getByTestId('tasks.row.activity');
    expect(activity.parentElement).not.toHaveAttribute('title');
    expect(activity.querySelector('time')).toHaveAttribute('datetime', ACTIVITY);
    expect(screen.getByTestId('tasks.row.activity.toggle').textContent).toBe('5 min ago');
    expect(screen.getByTestId('tasks.row.activity.exact')).toBeEmptyDOMElement();
    fireEvent.click(screen.getByTestId('tasks.row.activity.toggle'));
    expect(screen.getByTestId('tasks.row.activity.exact').textContent).toBe(exact(ACTIVITY));
    cleanup();
    // the situation view's entry: its own test ids and words
    mount(
      t,
      [{ path: '/', element: entry({ testId: 'attention.item', openId: 'attention.open', detail: 'More' }) }],
      '/',
    );
    expect(await screen.findByTestId('attention.item')).toHaveAttribute('data-task', TASK);
    expect(screen.getByTestId('attention.open')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(screen.queryByTestId('attention.item.open')).toBeNull();
    expect(screen.getByTestId('attention.item.detail.toggle')).toHaveTextContent('More');
  });
});
