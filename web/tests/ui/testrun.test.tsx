// U-WEB-ui-testrun (ADR-080): the chat item `test.run` in every state, the log viewer behind "Open log" (pages,
// jump to end, truncated note, download, failures, close), "Open full log" of a `workvm.run` with a log, the operation
// card of `test.run` ("Tests: 3 failed – open log") and the stopped / implicitly starting VM of the session's work VM
// panel (its runs and test runs are the chat items of the session only, ADR-642).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CHUNK_BYTES } from '../../src/core/crypto/runlog';
import { createI18n } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { type OperationRow, putOperations } from '../../src/core/store/slices/operations';
import { chatItem as testItem } from '../../src/ui/chat-items/test.run';
import { chatItem as runItem } from '../../src/ui/chat-items/workvm.run';
import { chatItem as stateItem } from '../../src/ui/chat-items/workvm.state';
import { CardBody, OperationCard, useOperationView } from '../../src/ui/chat-items/operation/Card';
import { I18nProvider } from '../../src/ui/i18n';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { saveBlob } from '../../src/ui/logs/LogView';
import { Timeline } from '../../src/ui/task-tabs/chat/Timeline';
import { ascii, buildLog, logPath, logWorld, OBJECT, REF, type LogWorld } from '../core/logs/world';
import { jobBody, jobSummary } from '../core/monitoring/fixtures';
import { MAIN, mount, TASK, verified } from './chat-world';
import { appStandIn } from './app-stand-in';

// the uPlot chart of the memory timeline is covered in the browser; here its title and labels stand for it
vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { title: string; labels: readonly string[] }) => (
    <p data-testid="uplot">{`${props.title}: ${props.labels.join(', ')}`}</p>
  ),
}));

afterEach(() => vi.useRealTimers());

const START = Date.parse('2026-11-21T12:00:00.000Z');
const LOG = { object_id: OBJECT, bytes: 100, stored_bytes: 100, truncated: false };

const testRun = (overrides: Record<string, unknown> = {}) => ({
  run_id: REF,
  operation_id: '0190f000-0000-7000-8000-00000000c009',
  kind: 'unit',
  command: 'npm test',
  cwd: '/workspace',
  size: 'standard',
  state: 'failed',
  exit_code: 1,
  started_at: '2026-11-21T12:00:00.000Z',
  ended_at: '2026-11-21T12:01:00.000Z',
  duration_ms: 60_000,
  ready_ms: 4_000,
  summary: { passed: 12, failed: 3, skipped: null, errors: null },
  log: null,
  tail: 'FAIL a.test.ts\n',
  reason: null,
  ...overrides,
});

const job = (overrides: Record<string, unknown> = {}) => ({
  workvm_id: 'wvm-0123abcd',
  job_id: 'j-0123456789ab',
  kind: 'exec',
  command: 'make',
  state: 'exited',
  exit_code: 0,
  started_at: '2026-11-21T12:00:01.000Z',
  ended_at: '2026-11-21T12:00:02.000Z',
  duration_ms: 1000,
  output: 'tail',
  output_bytes: 99_999,
  ...overrides,
});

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

function renderAlone(item: typeof testItem, body: unknown) {
  const { Component } = item;
  const app = appStandIn({ store: createStore() });
  return render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <Component item={{ key: 'k', kind: item.kind, at: START, seq: 1, sessionId: MAIN, author: null, body }} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

describe('chat item test.run', () => {
  it('shows the size the run got and why (ADR-390), and nothing without it', () => {
    const resources = {
      declared: { cpus: 8, memory_mib: 16384, disk_gib: null, sources: ['pyproject.toml:1'] },
      size: 'large',
      reason: 'declared',
      message: 'Resource declaration pyproject.toml:1: cpus=8 memory=16GiB - large 8 CPU / 16 GiB.',
    };
    const { unmount } = renderAlone(testItem, testRun({ resources }));
    expect(screen.getByTestId('chat.workvm.resources').textContent).toBe(
      'Declared in pyproject.toml:1 (8 CPU, 16 GiB RAM) – Large',
    );
    unmount();
    renderAlone(testItem, testRun());
    expect(screen.queryByTestId('chat.workvm.resources')).toBeNull();
  });

  it.each([
    ['running', null, 'Running', 'false'],
    ['passed', 0, 'Passed', 'false'],
    ['failed', 1, 'Failed', 'true'],
    ['error', null, 'Error', 'true'],
    ['timed_out', null, 'Timed out', 'true'],
    ['cancelled', null, 'Cancelled', 'true'],
  ])('shows state %s', (state, exitCode, label, failed) => {
    renderAlone(testItem, testRun({ state, exit_code: exitCode }));
    const item = screen.getByTestId('chat.test.run');
    expect(item).toHaveAttribute('data-state', state);
    expect(item).toHaveAttribute('data-run', REF);
    const badge = screen.getByTestId('chat.test.run.state');
    expect(badge).toHaveTextContent(label);
    expect(badge).toHaveAttribute('data-failed', failed);
    if (exitCode === null) expect(screen.queryByTestId('chat.test.run.exit')).toBeNull();
    else expect(screen.getByTestId('chat.test.run.exit')).toHaveTextContent(`Exit code ${exitCode}`);
    if (state === 'running') expect(screen.queryByTestId('chat.test.run.duration')).toBeNull();
    else expect(screen.getByTestId('chat.test.run.duration')).toHaveTextContent('60.0 s');
  });

  it('shows kind, command, ready time, summary, tail and no log button without a log', () => {
    renderAlone(testItem, testRun());
    expect(screen.getByText('Unit tests')).toBeInTheDocument();
    expect(screen.getByTestId('chat.test.run.command')).toHaveTextContent('npm test');
    expect(screen.getByTestId('chat.test.run.ready')).toHaveTextContent('VM ready after 4.0 s');
    expect(screen.getByTestId('chat.test.run.summary')).toHaveTextContent('Tests: 3 failed, 12 passed');
    expect(screen.getByTestId('chat.test.run.text').textContent).toBe('FAIL a.test.ts\n');
    expect(screen.queryByTestId('chat.test.run.reason')).toBeNull();
    expect(screen.queryByTestId('log.open')).toBeNull();
  });

  it('shows the reason, no summary, no ready time and no output', () => {
    renderAlone(
      testItem,
      testRun({ state: 'error', exit_code: null, reason: 'transfer_failed', summary: null, ready_ms: 0, tail: '' }),
    );
    expect(screen.getByTestId('chat.test.run.reason')).toHaveTextContent('Reason: the workspace could not be copied');
    expect(screen.queryByTestId('chat.test.run.summary')).toBeNull();
    expect(screen.queryByTestId('chat.test.run.ready')).toBeNull();
    expect(screen.getByTestId('chat.test.run.no-tail')).toHaveTextContent('No output.');
  });

  it('says the output is not stored for a run the hub keeps without its tail (2026-12-12)', () => {
    // nor its command when its first word was no plain word (the hub keeps only a program name)
    const { tail: _, ...stored } = testRun({ command: '' });
    renderAlone(testItem, stored);
    expect(screen.getByTestId('chat.test.run.command')).toHaveTextContent('command not stored');
    expect(screen.getByTestId('chat.test.run.not-stored')).toHaveTextContent(
      'Output not stored: the platform keeps no file contents, and the session got the output.',
    );
    expect(screen.queryByTestId('chat.test.run.tail')).toBeNull();
    expect(screen.queryByTestId('chat.test.run.no-tail')).toBeNull();
  });

  it('says nothing about the output of a run that still runs', () => {
    const { tail: _, ...running } = testRun({
      state: 'running',
      exit_code: null,
      ended_at: null,
      summary: null,
      log: null,
    });
    renderAlone(testItem, running);
    expect(screen.queryByTestId('chat.test.run.not-stored')).toBeNull();
    expect(screen.queryByTestId('chat.test.run.no-tail')).toBeNull();
    expect(screen.queryByTestId('chat.test.run.tail')).toBeNull();
  });

  it('shows a neutral row for a body that does not follow the contract', () => {
    renderAlone(testItem, { ...testRun(), extra: 1 });
    expect(screen.getByTestId('chat.workvm.invalid')).toBeInTheDocument();
    expect(screen.queryByTestId('chat.test.run')).toBeNull();
  });
});

/** Mounts the chat item of a stored verified event (the log button finds the event's workgroup and task). */
function mountItem(w: LogWorld, item: typeof testItem, kind: string, body: unknown, stored = true, locale?: 'de') {
  const entry = verified(w.t, kind, body, { session: MAIN, seq: 7 });
  if (stored) putEvents(w.t.store, w.t.wg, [entry]);
  const { Component } = item;
  mount(
    w.t,
    [
      {
        path: '/s',
        element: <Component item={{ key: 'k', kind, at: START, seq: 7, sessionId: MAIN, author: null, body }} />,
      },
    ],
    '/s',
    locale,
  );
}

describe("a subagent's runs in the chat timeline", () => {
  it('keeps the label but no indentation where the row can show a chart (ADR-3757)', async () => {
    const w = await logWorld();
    const node = { entry: {} as never, depth: 1, path: [1], children: [] };
    const item = (key: string, kind: string, seq: number, body: unknown) => ({
      key,
      kind,
      source: 'event' as const,
      at: START,
      seq,
      sessionId: MAIN,
      author: null,
      body,
      code: null,
      subagent: node,
    });
    const items = [
      item('a', 'test.run', 1, testRun()),
      item('b', 'workvm.run', 2, job()),
      item('c', 'workvm.state', 3, vm()),
    ];
    mount(
      w.t,
      [{ path: '/s', element: <Timeline items={items} empty="none" listId="session.chat" pages={`/t/${TASK}`} /> }],
      '/s',
    );
    const rows = await screen.findAllByTestId('chat.item');
    const row = (kind: string) => rows.find((candidate) => candidate.dataset.kind === kind)!;
    // the rows whose memory timeline is a chart: the chat column's full width, no margin, padding or border inset
    for (const kind of ['test.run', 'workvm.run']) {
      expect(row(kind).className, kind).not.toMatch(/(^|\s)(sm:)?(ml|pl|border-l)-/);
      expect(within(row(kind)).getByTestId('chat.item.subagent')).toBeInTheDocument();
    }
    // a subagent's row without a chart stays indented
    expect(row('workvm.state')).toHaveClass('ml-4', 'border-l-2', 'pl-4', 'sm:ml-8');
  });
});

let saved: Blob[] = [];

function stubDownload() {
  saved = [];
  URL.createObjectURL = vi.fn((blob: Blob) => {
    saved.push(blob);
    return 'blob:log';
  });
  URL.revokeObjectURL = vi.fn();
  return vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
}

describe('log viewer', () => {
  it('pages through the log, jumps to the end and back, downloads it and closes', async () => {
    const w = await logWorld();
    const output = ascii(2 * CHUNK_BYTES + 5, 'x');
    const built = await buildLog(w, output, { bytes: 3 * 1024 * 1024 });
    mountItem(w, testItem, 'test.run', testRun({ log: built.source.log }));
    const open = screen.getByTestId('log.open');
    expect(open).toHaveTextContent('Open log');
    expect(open).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(open);
    const viewer = screen.getByTestId('log.viewer');
    expect(screen.getByTestId('log.loading')).toHaveTextContent('Loading log…');
    await waitFor(() => expect(screen.getByTestId('log.text').textContent).toHaveLength(CHUNK_BYTES));
    expect(viewer).toHaveAttribute('data-status', 'ready');
    expect(screen.getByTestId('log.truncated')).toHaveTextContent(
      'Truncated: only the last 0.5 MiB of 3 MiB are kept.',
    );
    expect(screen.getByTestId('log.part')).toHaveTextContent('Part 1 of 3');
    expect(screen.getByTestId('log.first')).toBeDisabled();
    expect(screen.getByTestId('log.previous')).toBeDisabled();
    fireEvent.click(screen.getByTestId('log.next'));
    await waitFor(() => expect(screen.getByTestId('log.part')).toHaveTextContent('Part 2 of 3'));
    fireEvent.click(screen.getByTestId('log.last'));
    await waitFor(() => expect(screen.getByTestId('log.text').textContent).toBe('xxxxx'));
    expect(screen.getByTestId('log.next')).toBeDisabled();
    expect(screen.getByTestId('log.last')).toBeDisabled();
    fireEvent.click(screen.getByTestId('log.previous'));
    await waitFor(() => expect(viewer).toHaveAttribute('data-index', '1'));
    fireEvent.click(screen.getByTestId('log.first'));
    await waitFor(() => expect(viewer).toHaveAttribute('data-index', '0'));
    // only one page is ever in the DOM
    expect(screen.getByTestId('log.text').textContent!.length).toBeLessThanOrEqual(CHUNK_BYTES);
    const click = stubDownload();
    fireEvent.click(screen.getByTestId('log.download'));
    expect(screen.getByTestId('log.download')).toHaveTextContent('Downloading…');
    await waitFor(() => expect(click).toHaveBeenCalled());
    expect(saved[0]!.size).toBe(output.length);
    expect(screen.getByTestId('log.download')).toHaveTextContent('Download');
    fireEvent.click(screen.getByTestId('log.close'));
    expect(screen.queryByTestId('log.viewer')).toBeNull();
    fireEvent.click(open);
    expect(open).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(open);
    expect(screen.queryByTestId('log.viewer')).toBeNull();
  });

  it('shows why the log, a page or the download failed', async () => {
    const w = await logWorld();
    const built = await buildLog(w, ascii(CHUNK_BYTES + 10));
    w.t.client.on(logPath('/chunks/1'), () => {
      throw new HubError('unavailable', 503);
    });
    mountItem(w, testItem, 'test.run', testRun({ log: built.source.log }), true, 'de');
    fireEvent.click(screen.getByTestId('log.open'));
    await waitFor(() => expect(screen.getByTestId('log.text').textContent).toHaveLength(CHUNK_BYTES));
    expect(screen.queryByTestId('log.truncated')).toBeNull();
    fireEvent.click(screen.getByTestId('log.next'));
    const failed = await screen.findByTestId('log.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('log.text')).toHaveTextContent('Log wird geladen…');
    const click = stubDownload();
    fireEvent.click(screen.getByTestId('log.download'));
    expect(await screen.findByTestId('log.download-failed')).toHaveTextContent('Herunterladen fehlgeschlagen');
    expect(click).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('log.close'));
    w.t.client.on(logPath(), () => {
      throw new HubError('not_found', 404);
    });
    fireEvent.click(screen.getByTestId('log.open'));
    expect(await screen.findByTestId('log.failed')).toHaveAttribute('data-code', 'not_found');
    expect(screen.getByTestId('log.viewer')).toHaveAttribute('data-status', 'failed');
    expect(screen.queryByTestId('log.text')).toBeNull();
  });

  it('offers no log while the store does not hold the event', async () => {
    const w = await logWorld();
    mountItem(w, testItem, 'test.run', testRun({ log: LOG }), false);
    expect(screen.getByTestId('chat.test.run')).toBeInTheDocument();
    expect(screen.queryByTestId('log.open')).toBeNull();
  });

  it('says that the hub keeps no full log of a run since the ADR-080 addendum, without a viewer', async () => {
    const w = await logWorld();
    mountItem(w, testItem, 'test.run', testRun({ log: { bytes: 3 * 1024 * 1024, kept: 'nowhere' } }));
    const note = screen.getByTestId('log.not-kept');
    expect(note).toHaveAttribute('data-kept', 'nowhere');
    expect(note).toHaveTextContent(
      'Full log not kept by the hub (3 MiB of output): the complete output ended with its VM.',
    );
    expect(screen.queryByTestId('log.open')).toBeNull();
    expect(screen.queryByTestId('log.viewer')).toBeNull();
  });

  it('says it in German too, also while the store does not hold the event', async () => {
    const w = await logWorld();
    mountItem(w, testItem, 'test.run', testRun({ log: { bytes: 512, kept: 'nowhere' } }), false, 'de');
    expect(screen.getByTestId('log.not-kept')).toHaveTextContent(
      'Volles Log nicht im Hub gespeichert (0,5 KiB Ausgabe)',
    );
  });

  it('saves a blob through a link', () => {
    const click = stubDownload();
    vi.useFakeTimers();
    saveBlob('x.log', new Blob(['a']));
    expect(click).toHaveBeenCalledTimes(1);
    expect(document.querySelector('a[download]')).toBeNull();
    vi.runAllTimers();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:log');
  });
});

describe('workvm items with logs', () => {
  it('offers the full log of a job whose output was longer than the event keeps', async () => {
    const w = await logWorld();
    const built = await buildLog(w, ascii(100), { manifest: { ref: 'j-0123456789ab' } });
    mountItem(w, runItem, 'workvm.run', job({ log: built.source.log }));
    fireEvent.click(screen.getByTestId('log.open'));
    expect(screen.getByTestId('log.open')).toHaveTextContent('Open full log');
    await waitFor(() => expect(screen.getByTestId('log.viewer')).toHaveAttribute('data-status', 'ready'));
  });

  it('says where the full output of a long job stays: in its work VM, not at the hub', () => {
    renderAlone(runItem, job({ log: { bytes: 70_000, kept: 'machine' } }));
    const note = screen.getByTestId('log.not-kept');
    expect(note).toHaveAttribute('data-kept', 'machine');
    expect(note).toHaveTextContent('Full log not kept by the hub (68.4 KiB of output): it stays in the work VM');
    expect(screen.queryByTestId('log.open')).toBeNull();
  });

  it('offers no log for a job without one', () => {
    renderAlone(runItem, job({ log: null }));
    expect(screen.getByTestId('chat.workvm.run')).toBeInTheDocument();
    expect(screen.queryByTestId('log.open')).toBeNull();
  });

  it.each([
    [vm({ state: 'starting', implicit: true }), 'Work VM starting', false],
    [vm({ state: 'stopped', reason: 'session_paused', runtime_ms: 60_000 }), 'Work VM stopped (session paused)', true],
    [vm({ state: 'stopped', runtime_ms: 60_000 }), 'Work VM stopped', true],
    // ADR-059 addendum 4: an unused VM gave its slot back and starts again on the next use
    [
      vm({ state: 'stopped', reason: 'idle', runtime_ms: 60_000 }),
      'Work VM stopped, unused – starts again when needed',
      true,
    ],
    [
      vm({ state: 'deleted', reason: 'credit_exhausted', runtime_ms: 60_000 }),
      'Work VM deleted (credit used up)',
      true,
    ],
  ])('shows a work VM state %#', (body, title, runtime) => {
    renderAlone(stateItem, body);
    expect(screen.getByTestId('chat.workvm.state.title').textContent).toBe(title);
    if (runtime) expect(screen.getByTestId('chat.workvm.state.runtime')).toHaveTextContent('Runtime 1 min');
    else expect(screen.queryByTestId('chat.workvm.state.runtime')).toBeNull();
  });
});

const operation = (t: LogWorld['t'], overrides: Partial<OperationRow> = {}): OperationRow => ({
  operation_id: '0190f000-0000-7000-8000-00000000c009',
  org_id: t.org,
  wg_id: t.wg,
  task_id: TASK,
  session_id: MAIN,
  device_id: t.me.id,
  actor_id: t.me.id,
  type: 'test.run',
  state: 'succeeded',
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

describe('test run cancelled by a device failure (KOR-58)', () => {
  it('shows a running run as cancelled once the hub ended its operation with device_failed', async () => {
    const w = await logWorld();
    mountItem(w, testItem, 'test.run', testRun({ state: 'running', exit_code: null, ended_at: null, summary: null }));
    const item = screen.getByTestId('chat.test.run');
    expect(item).toHaveAttribute('data-state', 'running');
    expect(screen.queryByTestId('chat.test.run.reason')).toBeNull();
    act(() => putOperations(w.t.store, [operation(w.t, { state: 'executing' })]));
    expect(item).toHaveAttribute('data-state', 'running');
    // the hub cannot write the encrypted run event: the operation state wins (ADR-087 section 5)
    act(() => putOperations(w.t.store, [operation(w.t, { state: 'failed', error_code: 'device_failed' })]));
    expect(item).toHaveAttribute('data-state', 'cancelled');
    expect(screen.getByTestId('chat.test.run.state')).toHaveTextContent('Cancelled');
    expect(screen.getByTestId('chat.test.run.state')).toHaveAttribute('data-failed', 'true');
    expect(screen.getByTestId('chat.test.run.reason')).toHaveTextContent('Reason: the device failed');
    expect(screen.queryByTestId('chat.test.run.duration')).toBeNull();
  });

  it('says so in German', async () => {
    const w = await logWorld();
    putOperations(w.t.store, [operation(w.t, { state: 'failed', error_code: 'device_failed' })]);
    mountItem(w, testItem, 'test.run', testRun({ state: 'running', exit_code: null, ended_at: null }), true, 'de');
    expect(screen.getByTestId('chat.test.run.state')).toHaveTextContent('Abgebrochen');
    expect(screen.getByTestId('chat.test.run.reason')).toHaveTextContent('Grund: Gerät ausgefallen');
  });
});

describe('operation card of a test run', () => {
  it('shows on the Operations tab the summary with the log, the state without a summary, and no log without one; the conversation leaves the run to its own card', async () => {
    const w = await logWorld();
    const built = await buildLog(w, ascii(100));
    const { t } = w;
    const ids = ['0190f000-0000-7000-8000-00000000c009', '0190f000-0000-7000-8000-00000000c00a'];
    const result = (id: string, value: Record<string, unknown>) =>
      verified(t, 'operation.result', { operation_id: id, status: 'succeeded', result: value });
    const params = (id: string) =>
      verified(t, 'operation.params', {
        operation_id: id,
        type: 'test.run',
        params: { kind: 'unit', command: 'npm test' },
      });
    const {
      operation_id: _o,
      kind: _k,
      command: _c,
      cwd: _w,
      size: _s,
      started_at: _a,
      ended_at: _e,
      ...first
    } = testRun({ log: built.source.log });
    const second = { ...first, run_id: 'tr-00000000000b', state: 'passed', exit_code: 0, summary: null, log: null };
    const events = [params(ids[0]!), result(ids[0]!, first), params(ids[1]!), result(ids[1]!, second)].map((entry) => ({
      ...entry,
      header: { ...entry.header!, ref: (entry.body as { operation_id: string }).operation_id },
    }));
    putEvents(t.store, t.wg, events);
    putOperations(t.store, [operation(w.t), operation(w.t, { operation_id: ids[1]! })]);
    t.client.on(`GET /v1/tasks/${TASK}/operations`, () => ({ operations: [], next_before: null }));
    // the body as the tab "Operations" draws it (with the run's line)
    function Tab({ id }: { readonly id: string }) {
      const view = useOperationView(t.wg, TASK, id);
      return <CardBody view={view} org={t.org} wg={t.wg} task={TASK} />;
    }
    mount(
      t,
      [
        {
          path: '/s',
          element: (
            <>
              <Tab id={ids[0]!} />
              <Tab id={ids[1]!} />
              <OperationCard org={t.org} wg={t.wg} task={TASK} operation={ids[0]!} />
            </>
          ),
        },
      ],
      '/s',
    );
    const [red, green, chat] = screen.getAllByTestId('operation.card');
    // in the conversation the run's own card shows its summary and log (ADR-642 section 3), not its operation card
    expect(within(chat!).getByTestId('operation.subject')).toHaveTextContent('unit: npm test');
    expect(within(chat!).queryByTestId('operation.test-run')).toBeNull();
    expect(within(red!).getByTestId('operation.type')).toHaveTextContent('Run tests');
    expect(within(red!).getByTestId('operation.subject')).toHaveTextContent('unit: npm test');
    const line = within(red!).getByTestId('operation.test-run');
    expect(line).toHaveAttribute('data-failed', 'true');
    expect(within(line).getByTestId('operation.test-run.summary')).toHaveTextContent('Tests: 3 failed, 12 passed');
    fireEvent.click(within(line).getByTestId('log.open'));
    await waitFor(() => expect(screen.getByTestId('log.viewer')).toHaveAttribute('data-status', 'ready'));
    const passed = within(green!).getByTestId('operation.test-run');
    expect(passed).toHaveAttribute('data-failed', 'false');
    expect(passed).toHaveTextContent('Passed');
    expect(within(passed).queryByTestId('log.open')).toBeNull();
  });
});

describe('memory timeline of a test run', () => {
  const timeline = (extra: Record<string, unknown> = {}) => jobBody({ job_id: REF, run_id: REF, ...extra });

  it('is offered for an ended run only and read when it is opened', async () => {
    const w = await logWorld();
    w.t.client.on('GET /v1/monitoring/job', () => timeline());
    mountItem(w, testItem, 'test.run', testRun());
    // the button is a lazy chunk (06-web.md section 12.2)
    const open = await screen.findByTestId('job.memory.open');
    cleanup();
    // with the chunk loaded: a running run offers none
    mountItem(w, testItem, 'test.run', testRun({ state: 'running', exit_code: null }));
    expect(screen.queryByTestId('job.memory.open')).toBeNull();
    cleanup();
    mountItem(w, testItem, 'test.run', testRun());
    expect(screen.getByTestId('job.memory.open')).toHaveTextContent('Memory timeline');
    expect(open).not.toBeInTheDocument();
    await openTimeline(w);
  });

  async function openTimeline(w: LogWorld) {
    const open = screen.getByTestId('job.memory.open');
    expect(open).toHaveTextContent('Memory timeline');
    expect(open).toHaveAttribute('aria-expanded', 'false');
    expect(w.t.client.of('GET /v1/monitoring/job')).toHaveLength(0);
    fireEvent.click(open);
    expect(open).toHaveAttribute('aria-expanded', 'true');
    expect(open).toHaveAttribute('aria-controls', screen.getByTestId('job.memory').id);
    expect(screen.getByTestId('job.memory')).toHaveTextContent('Loading chart…');
    await waitFor(() => expect(screen.getByTestId('job.memory')).toHaveAttribute('data-status', 'ready'));
    // outside a cell of a table the panel spans its card and keeps no least width of a cell (ADR-3670)
    expect(screen.getByTestId('job.memory').className).not.toContain('min-w-[');
    // no column narrows it: its column stretches its items, the button keeps its width in a row of its own (ADR-3757)
    const column = screen.getByTestId('job.memory').parentElement!;
    expect(column).toHaveClass('flex', 'flex-col', 'w-full');
    expect(column.className).not.toMatch(/\b(items|self)-(start|center|end|baseline)\b/);
    expect(open.parentElement).toHaveClass('flex');
    expect(open.parentElement).not.toHaveClass('flex-col');
    expect(w.t.client.of('GET /v1/monitoring/job')[0]!.target).toBe(`/v1/monitoring/job?id=${REF}`);
    // the peak in the consumption tab's words (`consumption.memory.short`)
    expect(screen.getByTestId('job.memory.peak')).toHaveTextContent('peak 3.0 GiB');
    expect(screen.queryByTestId('job.memory.oom')).toBeNull();
    const memoryChart = document.querySelector<HTMLElement>('[data-chart="job-memory"]')!;
    expect(await within(memoryChart).findByTestId('uplot')).toHaveTextContent(
      'Memory of the run: Run, Available in the VM',
    );
    // the VM's memory pressure: its highest value and the chart of PSI some and full
    expect(screen.getByTestId('job.pressure.peak')).toHaveTextContent('Highest pressure 5 %');
    const pressure = document.querySelector<HTMLElement>('[data-chart="job-pressure"]')!;
    expect(await within(pressure).findByTestId('uplot')).toHaveTextContent(
      'Memory pressure in the VM: Some stalled, Fully stalled',
    );
    // its table names the time of each point like the memory chart's, newest first
    const times = (chart: HTMLElement) =>
      within(chart)
        .getAllByRole('rowheader')
        .map((cell) => cell.textContent);
    fireEvent.click(within(pressure).getByTestId('monitoring.chart.table-toggle'));
    const pressureRows = within(pressure).getAllByTestId('monitoring.chart.table.row');
    expect(pressureRows).toHaveLength(3);
    expect(pressureRows[0]).toHaveTextContent('5 %1 %');
    expect(times(pressure).every((text) => text !== null && text !== '')).toBe(true);
    // the CPU between the points: none around the missed point (a gap, never 0), so no chart and no peak
    expect(screen.getByTestId('job.cpu.peak')).toHaveTextContent('peak –');
    const cpu = document.querySelector<HTMLElement>('[data-chart="job-cpu"]')!;
    expect(within(cpu).getByTestId('monitoring.chart.empty')).toBeInTheDocument();
    // the missed point is a gap, never 0
    const memory = document.querySelector<HTMLElement>('[data-chart="job-memory"]')!;
    fireEvent.click(within(memory).getByTestId('monitoring.chart.table-toggle'));
    const rows = within(memory).getAllByTestId('monitoring.chart.table.row');
    expect(rows).toHaveLength(3);
    expect(times(memory)).toEqual(times(pressure));
    expect(rows[0]).toHaveTextContent('3.0 GiB4.0 GiB');
    expect(
      within(rows[1]!)
        .getAllByRole('cell')
        .map((cell) => cell.textContent),
    ).toEqual(['–', '–']);
    // closed and opened again: not read again
    fireEvent.click(open);
    expect(screen.queryByTestId('job.memory')).toBeNull();
    fireEvent.click(open);
    expect(screen.getByTestId('job.memory')).toHaveAttribute('data-status', 'ready');
    expect(w.t.client.of('GET /v1/monitoring/job')).toHaveLength(1);
  }

  it("marks a run killed by the OOM killer and shows the hub's peak", async () => {
    const w = await logWorld();
    // no cgroup peak: the hub's summary takes the largest measured bytes (E-58)
    w.t.client.on('GET /v1/monitoring/job', () =>
      timeline({ oom_killed: true, oom_kills: 1, peak_bytes: null, summary: jobSummary({ oom_killed: true }) }),
    );
    mountItem(w, testItem, 'test.run', testRun(), true, 'de');
    fireEvent.click(await screen.findByTestId('job.memory.open'));
    // #385's words for the same kernel event (`vm-memory.alarm.oom`)
    expect(await screen.findByTestId('job.memory.oom')).toHaveTextContent('Prozess wegen Speichermangel beendet');
    expect(screen.getByTestId('job.memory.peak')).toHaveTextContent('Spitze 3,0 GiB');
  });

  it('shows a peak without measured points as none', async () => {
    const w = await logWorld();
    // the VM could not tell about the OOM killer either: no marker
    w.t.client.on('GET /v1/monitoring/job', () =>
      timeline({
        peak_bytes: null,
        oom_kills: null,
        oom_killed: null,
        samples: [],
        cores: [],
        summary: jobSummary({
          points: 0,
          missing: 0,
          max_job_bytes: null,
          min_available_bytes: null,
          max_psi_some_avg10: null,
          peak_bytes: null,
          oom_killed: null,
        }),
      }),
    );
    mountItem(w, testItem, 'test.run', testRun());
    fireEvent.click(await screen.findByTestId('job.memory.open'));
    expect(await screen.findByTestId('job.memory.peak')).toHaveTextContent('peak –');
    expect(screen.queryByTestId('job.memory.oom')).toBeNull();
    expect(screen.getAllByTestId('monitoring.chart.empty')).toHaveLength(3);
    expect(screen.getByTestId('job.pressure.peak')).toHaveTextContent('Highest pressure –');
  });

  it('shows the cores the run used between neighbouring points, a gap next to a missed point', async () => {
    const w = await logWorld();
    const GIB = 1024 ** 3;
    w.t.client.on('GET /v1/monitoring/job', () =>
      timeline({
        samples: [
          [0, GIB, null, null, null, 0],
          [5000, GIB, null, null, null, 7_500_000],
          [10_000, null, null, null, null, null],
          [15_000, GIB, null, null, null, 20_000_000],
          [20_000, GIB, null, null, null, 25_000_000],
        ],
        cores: [null, 1.5, null, null, 1],
        summary: jobSummary({ points: 5, max_job_cores: 1.5 }),
      }),
    );
    mountItem(w, testItem, 'test.run', testRun());
    fireEvent.click(await screen.findByTestId('job.memory.open'));
    expect(await screen.findByTestId('job.cpu.peak')).toHaveTextContent('peak 1.50 cores');
    const cpu = document.querySelector<HTMLElement>('[data-chart="job-cpu"]')!;
    expect(await within(cpu).findByTestId('uplot')).toHaveTextContent('CPU of the run: Cores used');
    fireEvent.click(within(cpu).getByTestId('monitoring.chart.table-toggle'));
    // newest first: 1.00 cores, then the gap on both sides of the missed point, then 1.50 cores and the first point
    const cells = within(cpu)
      .getAllByTestId('monitoring.chart.table.row')
      .map((row) => within(row).getAllByRole('cell')[0]!.textContent);
    expect(cells).toEqual(['1.00 cores', '–', '–', '1.50 cores', '–']);
  });

  it('says when there is no timeline and when it could not be read', async () => {
    const w = await logWorld();
    w.t.client.on('GET /v1/monitoring/job', () => {
      throw new HubError('not_found', 404);
    });
    mountItem(w, testItem, 'test.run', testRun({ state: 'passed', exit_code: 0 }));
    fireEvent.click(await screen.findByTestId('job.memory.open'));
    expect(await screen.findByTestId('job.memory.none')).toHaveTextContent('No memory timeline for this run (yet');
    // the timeline reaches the hub a few seconds after the end: "look again" and reopening read it again
    let answers = 0;
    w.t.client.on('GET /v1/monitoring/job', () => {
      answers += 1;
      if (answers === 1) throw new HubError('not_found', 404);
      return timeline();
    });
    fireEvent.click(screen.getByTestId('job.memory.retry'));
    await waitFor(() => expect(screen.getByTestId('job.memory')).toHaveAttribute('data-status', 'missing'));
    expect(answers).toBe(1);
    fireEvent.click(await screen.findByTestId('job.memory.open'));
    fireEvent.click(await screen.findByTestId('job.memory.open'));
    await waitFor(() => expect(screen.getByTestId('job.memory')).toHaveAttribute('data-status', 'ready'));
    expect(answers).toBe(2);
    cleanup();
    w.t.client.on('GET /v1/monitoring/job', () => {
      throw new HubError('unavailable', 503);
    });
    mountItem(w, testItem, 'test.run', testRun({ run_id: 'tr-00000000000f' }));
    fireEvent.click(await screen.findByTestId('job.memory.open'));
    const failed = await screen.findByTestId('job.memory.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    // the monitoring charts' text with the timeline's title and the code
    expect(failed).toHaveTextContent('Memory of the run: the series could not be loaded (unavailable).');
  });
});
