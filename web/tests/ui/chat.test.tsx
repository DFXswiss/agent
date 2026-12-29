// U-WEB-ui-chat: the task page with tabs, the chat timeline and every chat item (also with odd bodies), the composer
// and the session controls with their failures, the usage slot, Markdown link rules and the Sessions tab in jsdom
// against the core task world. The Playwright specs (`e2e/devices/{chat,sessions}.spec.ts`) run them against the hub.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { setOnline } from '../../src/core/store/slices/connection';
import { setLoad } from '../../src/core/store/slices/chat';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { putSession, putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { putUsage } from '../../src/core/store/slices/usage';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { chatItems } from '../../src/ui/registries/chat-items';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { activeTab } from '../../src/ui/screens/task/Tabs';
import { ChatTab } from '../../src/ui/task-tabs/chat/ChatTab';
import Markdown from '../../src/ui/task-tabs/chat/Markdown';
import { UsageSlot, usageStrip } from '../../src/ui/task-tabs/chat/UsageSlot';
import { I18nProvider } from '../../src/ui/i18n';
import { record } from '../core/attention/rows';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';
import { labelDevice } from './device-labels';
import { closeSessionSheet, sessionSheet } from './session-sheet';

/** The chat reads newest first (the DFX Work design's conversation card): its rows in the order they happened. */
const oldestFirst = <T,>(nodes: readonly T[]): T[] => [...nodes].reverse();

afterEach(() => vi.useRealTimers());

const PAGE = '/o/:org/t/:task';

async function taskPage(
  options: {
    task?: Partial<TaskRow>;
    session?: Record<string, unknown> | null;
    locale?: 'en' | 'de';
    /** The search of the page: the chat tab unless a test names another (`''`: the default tab). */
    search?: string;
    /** The task's attention record of the hub's read (absent: none). */
    attention?: unknown;
  } = {},
) {
  const t = await taskWorld();
  const row = taskRow(t, options.task ?? {}) as TaskRow;
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task: row,
    sessions: options.session === null ? [] : [{ session: sessionRow(t, options.session ?? {}), transitions: [] }],
    ...(options.attention === undefined ? {} : { attention: options.attention }),
  }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/sessions`, () => ({ sessions: [], next_before: null, total: 0 }));
  // the tab "Details" shows the task's links (ADR-455); a hub with the route needs no extra read of the task
  t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [] }));
  const search = options.search ?? '?tab=chat';
  const mounted = mount(t, [{ path: PAGE, element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}${search}`, options.locale);
  await screen.findByTestId('task.screen');
  return { t, ...mounted };
}

const put = (t: TaskWorld, ...entries: EventEntry[]) => act(() => putEvents(t.store, t.wg, entries));

describe('task page', () => {
  it('shows the tabs from the registry and switches by the tab parameter', async () => {
    // the plain link opens the task itself, the tab "Details" (the owner's decision of 2026-12-02, ADR-105 addendum)
    const { t, router } = await taskPage({ search: '', task: { main_session_id: null }, session: null });
    const tabs = screen.getAllByTestId(/^task\.tabs\.[a-z]+$/).map((tab) => tab.dataset.testid);
    expect(tabs.slice(0, 4)).toEqual([
      'task.tabs.details',
      'task.tabs.terminal',
      'task.tabs.chat',
      'task.tabs.sessions',
    ]);
    expect(screen.getByTestId('task.tabs.details')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('task.details.summary')).toBeInTheDocument();
    expect(screen.queryByTestId('task.terminal')).toBeNull();
    // "Claude Code" is a tab a person chooses: the text protocol; without a main session it says that Claude Code is
    // starting
    fireEvent.click(screen.getByTestId('task.tabs.terminal'));
    await screen.findByTestId('task.terminal');
    expect(router.state.location.search).toBe('?tab=terminal');
    expect(screen.getByTestId('task.tabs.terminal')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('task.tabs.terminal')).toHaveTextContent('Claude Code');
    expect(screen.getByTestId('task.terminal.protocol')).toBeInTheDocument();
    expect(screen.getByTestId('terminal.start')).toBeInTheDocument();
    expect(screen.getByTestId('task.screen')).toHaveAttribute('data-layout', 'terminal');
    // the slim bar's tabs are light on the dark page
    expect(screen.getByTestId('task.tabs.terminal')).toHaveClass('text-white');
    expect(screen.getByTestId('task.tabs.chat')).toHaveClass('text-gray-400');
    fireEvent.click(screen.getByTestId('task.tabs.chat'));
    await screen.findByTestId('chat');
    expect(router.state.location.search).toBe('?tab=chat');
    expect(screen.getByTestId('task.screen').className).not.toContain('max-w');
    expect(screen.getByTestId('task.screen')).not.toHaveAttribute('data-layout');
    expect(screen.getByTestId('task.tabs.chat')).toHaveClass('border-blue-700');
    fireEvent.click(screen.getByTestId('task.tabs.sessions'));
    await screen.findByTestId('sessions');
    expect(router.state.location.search).toBe('?tab=sessions');
    expect(screen.getByTestId('task.tabs.sessions')).toHaveAttribute('aria-current', 'page');
    fireEvent.click(screen.getByTestId('task.tabs.terminal'));
    await screen.findByTestId('task.terminal');
    expect(router.state.location.search).toBe('?tab=terminal');
    // the first tab needs no parameter: back to the task is the plain link
    fireEvent.click(screen.getByTestId('task.tabs.details'));
    await screen.findByTestId('task.details.summary');
    expect(router.state.location.search).toBe('');
    expect(activeTab('?tab=nope', [{ id: 'a', label: 'A' }])).toBe('a');
    expect(t.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(1);
  });

  it('shows the loading state, then the catalog error of a task that cannot be loaded', async () => {
    const t = await taskWorld();
    let fail: () => void = () => undefined;
    t.client.on(
      `GET /v1/tasks/${TASK}`,
      () => new Promise((_, reject) => (fail = () => reject(new HubError('forbidden', 403)))),
    );
    mount(t, [{ path: PAGE, element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=chat`);
    expect(screen.getByTestId('task.loading')).toHaveTextContent('Loading the task…');
    act(() => fail());
    // forbidden and not found look the same (06-web.md section 12.6)
    expect(await screen.findByTestId('task.error')).toHaveTextContent('Not available');
  });

  it('loads a task again with "Try again" after a failure that can pass', async () => {
    const t = await taskWorld();
    let down = true;
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      if (down) throw new HubError('unavailable', 503);
      return { task: taskRow(t), sessions: [] };
    });
    mount(t, [{ path: PAGE, element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=chat`);
    const failed = await screen.findByTestId('task.error');
    down = false;
    fireEvent.click(within(failed).getByTestId('load-error.retry'));
    expect(await screen.findByTestId('task.title')).toBeInTheDocument();
    expect(screen.queryByTestId('task.error')).toBeNull();
  });

  it('keeps the task open when its closing is not confirmed', async () => {
    const { t } = await taskPage();
    // the design's task menu: the three dots, "Close task" its destructive action
    expect(screen.getByTestId('task.menu.actions.more')).toHaveAccessibleName('Actions for Task menu');
    fireEvent.click(screen.getByTestId('task.menu.actions.more'));
    fireEvent.click(screen.getByTestId('task.close'));
    fireEvent.click(screen.getByTestId('task.close.cancel'));
    expect(screen.queryByTestId('task.close.confirm')).toBeNull();
    expect(screen.getByTestId('task.menu.actions.more')).toBeInTheDocument();
    expect(t.client.of(`POST /v1/tasks/${TASK}/close`)).toHaveLength(0);
  });

  it('shows an unverifiable title and the closed state without a task menu', async () => {
    const { t } = await taskPage({
      task: { state: 'closed', closed_at: '2026-11-21T12:00:09.000Z', title_event_id: 'bad' },
      // the hub's word of a closed task (contracts/changes/ATTENTION-STATE.md)
      attention: record(TASK, { category: 'done', reason: 'closed' }),
    });
    put(t, {
      ...verified(t, 'task.meta', null),
      event: { header: { id: 'bad', task: TASK } },
      status: 'unverifiable',
      code: 'signature_invalid',
      header: null,
      body: null,
    });
    expect(screen.getByTestId('task.title')).toHaveTextContent('Unverifiable title (signature_invalid)');
    // a closed task keeps the menu's other actions, but offers no "Close task"
    fireEvent.click(screen.getByTestId('task.menu.actions.more'));
    expect(screen.queryByTestId('task.close')).toBeNull();
    expect(screen.getByTestId('task.menu.edit')).toBeInTheDocument();
    // the hub's state line of the task is the card "Agent" of the tab "Details" (the DFX Work design)
    fireEvent.click(screen.getByTestId('task.tabs.details'));
    await waitFor(() => expect(screen.getByTestId('task.state')).toHaveTextContent('Closed'));
  });

  it('closes a task after confirmation and reports a refusal', async () => {
    const { t } = await taskPage();
    fireEvent.click(screen.getByTestId('task.menu.actions.more'));
    fireEvent.click(screen.getByTestId('task.close'));
    expect(within(screen.getByTestId('task.menu')).getByRole('group')).toHaveTextContent('Close this task?');
    t.client.on(`POST /v1/tasks/${TASK}/close`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('task.close.confirm'));
    expect(await screen.findByTestId('task.close.error')).toHaveAttribute('data-code', 'forbidden');
    t.client.on(`POST /v1/tasks/${TASK}/close`, () => ({ task: taskRow(t, { state: 'closed' }) }));
    fireEvent.click(screen.getByTestId('task.close.confirm'));
    // closed: the menu offers "Close task" no more
    await waitFor(() => expect(screen.queryByTestId('task.close.confirm')).toBeNull());
    fireEvent.click(screen.getByTestId('task.menu.actions.more'));
    expect(screen.queryByTestId('task.close')).toBeNull();
  });
});

describe('chat timeline and items', () => {
  it('renders every item, odd bodies included, with neutral unverifiable rows', async () => {
    const { t } = await taskPage({ session: { state: 'working' } });
    act(() => setActiveOrg(t.store, t.org));
    const unverifiable: EventEntry = {
      ...verified(t, 'prompt', null),
      status: 'unverifiable',
      code: 'signature_invalid',
      header: null,
      body: null,
    };
    put(
      t,
      verified(t, 'prompt', { text: 'Hi' }, { ts: '2026-11-21T12:00:01.000Z' }),
      verified(t, 'prompt', 'odd', { author: 'someone-else', ts: '2026-11-21T12:00:02.000Z' }),
      verified(t, 'session.output', { text: 'Out', truncated: true }, { session: MAIN }),
      verified(t, 'session.output', 7, { session: MAIN }),
      verified(t, 'session.tool', { name: 'Bash', input_summary: 'ls', is_error: true }, { session: MAIN }),
      verified(t, 'session.tool', null, { session: MAIN }),
      // since the owner's decision of 2026-12-12 a result is kept as its line count, not its text
      verified(
        t,
        'session.tool',
        { name: 'Read', input: '{"file_path":"a.py"}', result_summary: '', result_lines: 1 },
        { session: MAIN },
      ),
      verified(t, 'session.tool', { name: 'Grep', result_summary: '', result_lines: 1200 }, { session: MAIN }),
      verified(t, 'session.file', { path: 'gone.txt', op: 'delete' }, { session: MAIN }),
      verified(t, 'session.file', { op: 'chmod' }, { session: MAIN }),
      verified(t, 'session.file', null, { session: MAIN }),
      verified(t, 'session.hook', { decision: 'deny' }, { session: MAIN }),
      verified(
        t,
        'session.status',
        { state: 'failed', details: { cause: 'The VM refused the session request (HTTP 400 request_invalid).' } },
        { session: MAIN },
      ),
      verified(t, 'session.status', { state: 'working', reason: 'x' }, { session: MAIN }),
      verified(t, 'session.status', null, { session: MAIN }),
      verified(
        t,
        'session.status',
        {
          state: 'failed',
          reason: 'sandbox_failed',
          details: {
            step: 'create_session',
            guest_error: 'request_invalid',
            guest_status: 400,
            fields: '/restore/note',
            restored_from: 'o-1',
            cause: 'English sentence',
          },
        },
        { session: MAIN },
      ),
      verified(
        t,
        'session.status',
        { state: 'failed', details: { step: 'x', guest_error: 'guest_protocol', guest_status: null } },
        { session: MAIN },
      ),
      verified(
        t,
        'session.status',
        { state: 'failed', reason: 'agent_start_failed', details: { local: 'not_adopted', cause: 'options_mismatch' } },
        { session: MAIN },
      ),
      verified(
        t,
        'session.status',
        { state: 'skills', outcome: 'loaded', repo: 'a/b', ref: 'main', sha: 'e'.repeat(40), skills: ['x'] },
        { session: MAIN },
      ),
      verified(t, 'operation.params', {}, { session: MAIN }),
      verified(t, 'platform.read', { tool: 'x', arguments: {}, result_count: 0 }, { session: MAIN }),
      unverifiable,
    );
    const kinds = screen.getAllByTestId('chat.item').map((item) => item.getAttribute('data-kind'));
    // operation cards (WEB-09) need a body that names its operation; this one names none
    expect(kinds).toContain('operation.params');
    expect(screen.queryByTestId('operation.card')).toBeNull();
    expect(screen.getByTestId('chat.operation.invalid')).toHaveTextContent('Unverifiable item (params_invalid)');
    // kinds without a renderer are not shown
    expect(kinds).not.toContain('platform.read');
    expect(oldestFirst(screen.getAllByTestId('chat.prompt.author')).map((item) => item.textContent)).toEqual([
      'You',
      'Member',
    ]);
    expect(oldestFirst(screen.getAllByTestId('chat.prompt.text')).map((item) => item.textContent)).toEqual(['Hi', '']);
    expect(screen.getByTestId('chat.output.truncated')).toBeInTheDocument();
    expect(await screen.findAllByTestId('markdown')).toHaveLength(2);
    const tools = oldestFirst(screen.getAllByTestId('chat.tool'));
    expect(tools[0]).toHaveAttribute('data-error', 'true');
    expect(within(tools[0]!).getByTestId('chat.tool.error')).toHaveTextContent('Error');
    expect(within(tools[1]!).getByTestId('chat.tool.summary')).toHaveTextContent('');
    for (const [index, shown] of [
      [2, '1 line'],
      [3, '1,200 lines'],
    ] as const) {
      const tool = tools[index] as HTMLDetailsElement;
      act(() => {
        tool.open = true;
        tool.dispatchEvent(new Event('toggle'));
      });
      expect(within(tool).getByTestId('chat.tool.result')).toHaveTextContent(shown);
    }
    // the three file changes in a row are one group; its list is not in the DOM until opened
    expect(kinds).not.toContain('session.file');
    expect(screen.getByTestId('chat.files.summary')).toHaveTextContent('3 files changed');
    expect(screen.queryByTestId('chat.file')).toBeNull();
    fireEvent.click(screen.getByTestId('chat.files.toggle'));
    expect(screen.getAllByTestId('chat.file').map((item) => item.getAttribute('data-op'))).toEqual([
      'edit',
      'edit',
      'delete',
    ]);
    expect(screen.getAllByTestId('chat.file')[2]).toHaveTextContent('Deleted');
    expect(screen.queryByTestId('chat.file.patch')).toBeNull();
    expect(screen.getByTestId('chat.hook')).toHaveTextContent('Blocked: action');
    const statuses = oldestFirst(screen.getAllByTestId('chat.status'));
    expect(statuses[0]).toHaveTextContent(`Session failed: ${createI18n('en').error('unavailable').title}`);
    expect(within(statuses[0]!).getByTestId('chat.status.cause')).toHaveTextContent(
      'The VM refused the session request (HTTP 400 request_invalid).',
    );
    expect(within(statuses[1]!).queryByTestId('chat.status.cause')).toBeNull();
    expect(statuses[1]).toHaveTextContent('Session state: working');
    expect(statuses[2]).toHaveTextContent('Session state:');
    expect(within(statuses[3]!).getByTestId('chat.status.cause')).toHaveTextContent(
      'The VM refused the session request (HTTP 400 request_invalid) at /restore/note. The start restored the saved' +
        ' state o-1.',
    );
    expect(within(statuses[4]!).getByTestId('chat.status.cause')).toHaveTextContent(
      'The VM refused a call (guest_protocol).',
    );
    // a stored status of a local session that was not taken over (KONZEPT E-47, removed by ADR-484) reads as its reason
    // with its English cause, like every other failed start
    expect(statuses[5]).toHaveTextContent(`Session failed: ${createI18n('en').error('agent_start_failed').title}`);
    expect(within(statuses[5]!).getByTestId('chat.status.cause')).toHaveTextContent('options_mismatch');
    // the organization's skills of a start (ADR-433 section 5): source, number and commit
    expect(statuses[6]).toHaveTextContent(`Organization skills: 1 of a/b @ main, commit ${'e'.repeat(12)}`);
    expect(statuses[6]).toHaveAttribute('data-state', 'skills');
    const row = screen.getAllByTestId('chat.item').find((item) => item.getAttribute('data-kind') === 'unverifiable')!;
    expect(row).toHaveTextContent('Unverifiable item (signature_invalid)');
    expect(row).toHaveAttribute('data-code', 'signature_invalid');
  });

  it('shows work VM jobs (latest per job) and lifecycle rows, with neutral rows for invalid bodies', async () => {
    const { t } = await taskPage({ session: { state: 'working' } });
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
    const vm = (overrides: Record<string, unknown> = {}) => ({
      workvm_id: 'wvm-0123abcd',
      state: 'created',
      scope: 'task',
      size: 'standard',
      cpus: 4,
      memory_mib: 8192,
      disk_gib: 50,
      implicit: true,
      reason: null,
      started_at: '2026-11-21T12:00:00.000Z',
      ended_at: null,
      runtime_ms: 0,
      ...overrides,
    });
    const ended = { ended_at: '2026-11-21T12:00:04.000Z', duration_ms: 2500 };
    put(
      t,
      verified(t, 'workvm.state', vm(), { session: MAIN, ts: '2026-11-21T12:00:01.000Z' }),
      verified(t, 'workvm.run', job(), { session: MAIN, ts: '2026-11-21T12:00:02.000Z' }),
      verified(t, 'workvm.run', job({ job_id: 'j-bbbbbbbbbbbb', kind: 'browse', command: 'https://example.com' }), {
        session: MAIN,
        ts: '2026-11-21T12:00:03.000Z',
      }),
      verified(
        t,
        'workvm.run',
        job({ job_id: 'j-cccccccccccc', state: 'exited', exit_code: 2, output: '', ...ended }),
        {
          session: MAIN,
          ts: '2026-11-21T12:00:04.000Z',
        },
      ),
      verified(
        t,
        'workvm.run',
        job({ job_id: 'j-dddddddddddd', state: 'timed_out', output: 'tail', output_bytes: 123456, ...ended }),
        { session: MAIN, ts: '2026-11-21T12:00:04.500Z' },
      ),
      verified(t, 'workvm.run', job({ state: 'exited', exit_code: 0, output: 'line 1\nok\n', ...ended }), {
        session: MAIN,
        ts: '2026-11-21T12:00:05.000Z',
      }),
      verified(t, 'workvm.run', { job_id: 'j-0123456789ab' }, { session: MAIN, ts: '2026-11-21T12:00:06.000Z' }),
      verified(
        t,
        'workvm.state',
        vm({ state: 'deleted', reason: 'idle', size: 'large', memory_mib: 1536, runtime_ms: 7_503_400 }),
        { session: MAIN, ts: '2026-11-21T12:00:07.000Z' },
      ),
      verified(t, 'workvm.state', vm({ state: 'deleted', workvm_id: 'wvm-0000000b' }), {
        session: MAIN,
        ts: '2026-11-21T12:00:08.000Z',
      }),
      verified(t, 'workvm.state', 'odd', { session: MAIN, ts: '2026-11-21T12:00:09.000Z' }),
    );
    const runs = oldestFirst(screen.getAllByTestId('chat.workvm.run'));
    // the running item of the first job is replaced by its final one (after the browse job)
    expect(runs.map((item) => item.getAttribute('data-job'))).toEqual([
      'j-bbbbbbbbbbbb',
      'j-cccccccccccc',
      'j-dddddddddddd',
      'j-0123456789ab',
    ]);
    const [browse, failed, timedOut, done] = runs as [HTMLElement, HTMLElement, HTMLElement, HTMLElement];
    expect(browse).toHaveTextContent('Browser');
    expect(within(browse).getByTestId('chat.workvm.run.state')).toHaveTextContent('Running');
    expect(within(browse).queryByTestId('chat.workvm.run.exit')).toBeNull();
    expect(within(browse).queryByTestId('chat.workvm.run.duration')).toBeNull();
    expect(within(browse).getByTestId('chat.workvm.run.command')).toHaveTextContent('https://example.com');
    expect(within(failed).getByTestId('chat.workvm.run.state')).toHaveAttribute('data-failed', 'true');
    expect(within(failed).getByTestId('chat.workvm.run.exit')).toHaveTextContent('Exit code 2');
    expect(within(failed).getByTestId('chat.workvm.run.no-output')).toHaveTextContent('No output.');
    expect(within(timedOut).getByTestId('chat.workvm.run.state')).toHaveTextContent('Timed out');
    expect(within(timedOut).getByTestId('chat.workvm.run.tail')).toHaveTextContent('Last part of 123,456 bytes');
    expect(within(done).getByTestId('chat.workvm.run.state')).toHaveAttribute('data-failed', 'false');
    expect(within(done).getByTestId('chat.workvm.run.state')).toHaveTextContent('Exited');
    expect(within(done).getByTestId('chat.workvm.run.duration')).toHaveTextContent('2.5 s');
    expect(within(done).queryByTestId('chat.workvm.run.tail')).toBeNull();
    expect(within(done).getByTestId('chat.workvm.run.text').textContent).toBe('line 1\nok\n');
    const states = oldestFirst(screen.getAllByTestId('chat.workvm.state'));
    expect(states.map((item) => item.getAttribute('data-state'))).toEqual(['created', 'deleted', 'deleted']);
    expect(states[0]).toHaveTextContent('Work VM created');
    expect(states[0]).toHaveTextContent('Standard: 4 CPU, 8 GiB RAM, 50 GiB disk');
    expect(within(states[0]!).queryByTestId('chat.workvm.state.runtime')).toBeNull();
    expect(states[1]).toHaveTextContent('Work VM deleted (idle)');
    expect(states[1]).toHaveTextContent('Large: 4 CPU, 1.5 GiB RAM');
    expect(within(states[1]!).getByTestId('chat.workvm.state.runtime')).toHaveTextContent('Runtime 2 h 5 min 3 s');
    expect(within(states[2]!).getByTestId('chat.workvm.state.title')).toHaveTextContent(/^Work VM deleted$/);
    expect(oldestFirst(screen.getAllByTestId('chat.workvm.invalid')).map((item) => item.textContent)).toEqual([
      'Unverifiable item (body_invalid)',
      'Unverifiable item (body_invalid)',
    ]);
  });

  it('names members from their verified profile and shows no time for an item without one', async () => {
    const { t } = await taskPage();
    put(t, verified(t, 'prompt', { text: 'no time' }, { author: 'u-x', ts: 'garbage' }));
    expect(screen.getByTestId('chat.prompt.author')).toHaveTextContent('Member');
    expect(within(screen.getByTestId('chat.prompt')).queryByTestId('chat.item.time')).toBeNull();
  });

  it('shows plain text until the Markdown chunk is loaded and keeps only safe links', async () => {
    render(
      <I18nProvider value={createI18n('en')}>
        <Markdown
          text={
            '# H1\n\n## H2\n\n### H3\n\n- u\n\n1. o\n\n> quote\n\n```\nblock\n```\n\n' +
            '[a](https://ok.example) [b](ftp://x) ![](https://img.example/i.png) ![alt](mailto:a@b.c)'
          }
        />
      </I18nProvider>,
    );
    const links = screen.getAllByRole('link');
    expect(links.map((link) => link.getAttribute('href'))).toEqual([
      'https://ok.example',
      'https://img.example/i.png',
      'mailto:a@b.c',
    ]);
    expect(links.map((link) => link.textContent)).toEqual(['a', 'https://img.example/i.png', 'alt']);
    expect(screen.getByTestId('markdown.link-removed')).toHaveTextContent('b');
    const markdown = screen.getByTestId('markdown');
    expect([...markdown.children].map((node) => node.tagName)).toEqual([
      'H1',
      'H2',
      'H3',
      'UL',
      'OL',
      'BLOCKQUOTE',
      'PRE',
      'P',
    ]);
    expect(markdown.querySelector('pre code')).toHaveTextContent('block');
  });

  it('summarises earlier main sessions and offers no Retry to readers', async () => {
    const { t } = await taskPage({ session: { state: 'failed', state_reason: 'oom' }, task: { state: 'failed' } });
    expect(screen.getByTestId('countdown.retry')).toBeInTheDocument();
    const earlier = (id: string, overrides: Record<string, unknown>) =>
      act(() =>
        putSession(
          t.store,
          sessionRow(t, { session_id: id, created_at: '2026-11-21T11:00:00.000Z', ...overrides }) as never,
          [],
          0,
        ),
      );
    earlier('old-ready', { state: 'working', first_working_at: '2026-11-21T11:00:04.000Z' });
    earlier('old-failed', { state: 'failed', state_reason: 'vm_start_failed' });
    earlier('old-failed-bare', { state: 'failed', state_reason: null });
    earlier('old-starting', { state: 'vm_ready' });
    const summaries = screen.getAllByTestId('chat.countdown.summary');
    expect(summaries.map((item) => item.getAttribute('data-phase')).sort()).toEqual([
      'delayed',
      'failed',
      'failed',
      'ready',
    ]);
    expect(summaries.find((item) => item.getAttribute('data-phase') === 'ready')).toHaveTextContent('Ready in 4.0 s');
    expect(summaries.find((item) => item.getAttribute('data-phase') === 'delayed')).toHaveTextContent(
      'Session starting',
    );
    act(() => t.store.update('me', (me) => ({ ...me, userId: 'reader' })));
    expect(screen.queryByTestId('countdown.retry')).toBeNull();
    expect(screen.getByTestId('chat.read-only')).toHaveTextContent('You have read access');
    // a countdown whose session left the store renders nothing
    const Countdown = chatItems().get('countdown')!.Component;
    const other = await taskWorld();
    mount(other, [{ path: '/', element: <Countdown item={{ sessionId: 'unknown', body: { task: 'x' } }} /> }], '/');
    expect(screen.queryAllByTestId('countdown.panel')).toHaveLength(1);
    putTasks(other.store, [taskRow(other, { task_id: 'x' }) as TaskRow]);
    mount(other, [{ path: '/', element: <Countdown item={{ sessionId: 'unknown', body: { task: 'x' } }} /> }], '/');
    expect(screen.queryAllByTestId('countdown.panel')).toHaveLength(1);
  });

  it('shows the owner the card that connects model access, others that the owner was asked (ADR-079)', async () => {
    const { t } = await taskPage({
      session: { state: 'failed', state_reason: 'model_access_unavailable' },
      task: { state: 'failed' },
    });
    const card = screen.getByTestId('chat.model-access');
    expect(card).toHaveTextContent('Connect a subscription – the task continues by itself');
    expect(within(card).getByTestId('chat.model-access.connect')).toHaveAttribute('href', '/subscriptions/access');
    expect(within(card).getByTestId('chat.model-access.connect')).toHaveTextContent(/^Connect a subscription$/);
    act(() => t.store.update('me', (me) => ({ ...me, userId: 'reader' })));
    expect(screen.getByTestId('chat.model-access')).toHaveTextContent('the owner has been asked');
    expect(screen.queryByTestId('chat.model-access.connect')).toBeNull();
    // another failure reason or a working session shows no card
    act(() => putSession(t.store, sessionRow(t, { state: 'failed', state_reason: 'oom' }) as never, [], 0));
    expect(screen.queryByTestId('chat.model-access')).toBeNull();
    act(() => putSession(t.store, sessionRow(t, { state: 'working' }) as never, [], 0));
    expect(screen.queryByTestId('chat.model-access')).toBeNull();
  });

  it.each([
    ['claude', 'subscription', 'a subscription'],
    ['claude', 'api_key', 'an API key'],
    ['openai', 'subscription', 'a subscription'],
    ['openai', 'api_key', 'an API key'],
  ])('shows the card for a task pinned to %s with %s that misses its access: %s', async (family, kind, asked) => {
    const program = family === 'claude' ? 'claude-code' : 'codex-app-server';
    const combination = { agent_program: program, provider_family: family, access_kind: kind, model_id: null };
    const failed = { state: 'failed', state_reason: 'combination_unavailable', combination_detail: 'credential' };
    const { t } = await taskPage({ session: failed, task: { state: 'failed', combination } });
    const card = screen.getByTestId('chat.model-access');
    expect(card).toHaveTextContent(`Connect ${asked} – the task continues by itself`);
    expect(within(card).getByTestId('chat.model-access.connect')).toHaveAttribute('href', '/subscriptions/access');
    expect(within(card).getByTestId('chat.model-access.connect').textContent).toBe(`Connect ${asked}`);
    act(() => t.store.update('me', (me) => ({ ...me, userId: 'reader' })));
    expect(screen.getByTestId('chat.model-access')).toHaveTextContent('the owner has been asked');
    // a combination that misses something else is no matter of a login
    const other = { ...failed, combination_detail: 'device_runtime' };
    act(() => putSession(t.store, sessionRow(t, other) as never, [], 0));
    expect(screen.queryByTestId('chat.model-access')).toBeNull();
  });

  it.each([
    ['api_key', 'einen API-Schlüssel', 'API-Schlüssel verbinden'],
    ['subscription', 'ein Abo', 'Abo verbinden'],
    ['auto', 'ein Abo', 'Abo verbinden'],
  ])('asks the owner of a task without a pin for the access of the preference %s: %s', async (access, asked, link) => {
    const failed = { state: 'failed', state_reason: 'model_access_unavailable' };
    const { t } = await taskPage({ session: failed, task: { state: 'failed' }, locale: 'de' });
    const settings = { model_access: access };
    act(() => t.store.update('me', (me) => ({ ...me, profile: { ...me.profile, settings } })));
    const card = screen.getByTestId('chat.model-access');
    expect(card).toHaveTextContent(`Verbinde ${asked} – die Aufgabe läuft von selbst weiter`);
    expect(within(card).getByTestId('chat.model-access.connect').textContent).toBe(link);
  });

  it.each([
    ['en', 'Choose another access, then write to the task', 'Choose another access'],
    ['de', 'Wähle einen anderen Zugang und schreibe dann der Aufgabe', 'Anderen Zugang wählen'],
  ] as const)('promises no continuation to an owner with DFX access alone (%s)', async (locale, asked, link) => {
    const failed = { state: 'failed', state_reason: 'model_access_unavailable' };
    const { t } = await taskPage({ session: failed, task: { state: 'failed' }, locale });
    const settings = { model_access: 'platform' };
    act(() => t.store.update('me', (me) => ({ ...me, profile: { ...me.profile, settings } })));
    const card = screen.getByTestId('chat.model-access');
    expect(card).toHaveTextContent(asked);
    expect(card).not.toHaveTextContent(/by itself|von selbst/);
    expect(within(card).getByTestId('chat.model-access.connect').textContent).toBe(link);
    expect(within(card).getByTestId('chat.model-access.connect')).toHaveAttribute('href', '/subscriptions/access');
  });

  it.each([
    ['en', 'the subscriptions of one of your organizations', 'Show the subscriptions'],
    ['de', 'auf den Abos einer deiner Organisationen', 'Abos ansehen'],
  ] as const)(
    'leads the owner of a task an organization serves to its subscriptions (%s)',
    async (locale, text, link) => {
      const failed = { state: 'failed', state_reason: 'model_access_unavailable' };
      await taskPage({ session: failed, task: { state: 'failed', serving_org_id: 'org' }, locale });
      const card = screen.getByTestId('chat.model-access');
      expect(card).toHaveTextContent(text);
      expect(within(card).getByTestId('chat.model-access.connect').textContent).toBe(link);
      expect(within(card).getByTestId('chat.model-access.connect')).toHaveAttribute('href', '/subscriptions');
    },
  );

  it('shows no card for a pinned access no login of the owner gives, and says it in German', async () => {
    const failed = { state: 'failed', state_reason: 'combination_unavailable', combination_detail: 'credential' };
    const pinned = (agent_program: string, provider_family: string, access_kind: string) => ({
      state: 'failed',
      combination: { agent_program, provider_family, access_kind, model_id: null },
    });
    await taskPage({ session: failed, task: pinned('claude-code', 'openrouter', 'platform') });
    expect(screen.queryByTestId('chat.model-access')).toBeNull();
    cleanup();
    await taskPage({ session: failed, task: pinned('codex-app-server', 'openai', 'subscription'), locale: 'de' });
    expect(screen.getByTestId('chat.model-access')).toHaveTextContent(
      'Verbinde ein Abo – die Aufgabe läuft von selbst weiter, sobald eines verbunden ist, das ihr Agent nutzen kann.',
    );
    expect(screen.getByTestId('chat.model-access.connect')).toHaveTextContent('Abo verbinden');
  });

  it('shows no model-access card without a main session', async () => {
    await taskPage({ session: null, task: { main_session_id: null } });
    expect(screen.queryByTestId('chat.model-access')).toBeNull();
  });

  it('shows the load failure with a working "Try again" and the loading text', async () => {
    const { t } = await taskPage({ session: null, task: { main_session_id: null } });
    act(() => setLoad(t.store, TASK, 'error', 'unavailable'));
    expect(screen.getByTestId('chat.error')).toHaveAttribute('data-code', 'unavailable');
    fireEvent.click(screen.getByTestId('chat.reload'));
    await waitFor(() => expect(screen.queryByTestId('chat.error')).toBeNull());
    act(() => setLoad(t.store, TASK, 'loading'));
    expect(screen.getByTestId('chat.empty')).toHaveTextContent('Loading the chat…');
  });

  it('renders no chat for a task that is not in the store', async () => {
    const t = await taskWorld();
    mount(t, [{ path: '/', element: <ChatTab orgId={t.org} taskId="unknown" /> }], '/');
    expect(screen.queryByTestId('chat')).toBeNull();
  });

  it('renders a discovered usage strip in the slot', () => {
    expect(usageStrip({})).toBeNull();
    expect(usageStrip({ './strip.tsx': 5 })).toBeNull();
    const Strip = ({ taskId }: { taskId: string }) => <span data-testid="strip">{taskId}</span>;
    expect(usageStrip({ './strip.tsx': { UsageStrip: Strip } })).toBe(Strip);
    render(<UsageSlot orgId="o" taskId="t1" strip={Strip as never} />);
    expect(screen.getByTestId('strip')).toHaveTextContent('t1');
  });
});

describe('composer and controls', () => {
  it('sends with Ctrl+Enter only, reports failures and says Offline offline', async () => {
    const { t } = await taskPage({ session: { state: 'working' } });
    const prompt = screen.getByTestId('chat.composer.prompt');
    fireEvent.change(prompt, { target: { value: 'Next' } });
    fireEvent.keyDown(prompt, { key: 'Enter' });
    expect(t.client.of(`POST /v1/tasks/${TASK}/prompts`)).toHaveLength(0);
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => {
      throw new HubError('rate_limited', 429);
    });
    fireEvent.keyDown(prompt, { key: 'Enter', ctrlKey: true });
    expect(await screen.findByTestId('chat.composer.error')).toHaveAttribute('data-code', 'rate_limited');
    expect(prompt).toHaveValue('Next');
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => ({ scope_seq: 9, session_id: MAIN }));
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    await waitFor(() => expect(prompt).toHaveValue(''));
    expect(screen.queryByTestId('chat.composer.error')).toBeNull();
    // nothing to send: the form does nothing
    fireEvent.submit(screen.getByTestId('chat.composer'));
    expect(t.client.of(`POST /v1/tasks/${TASK}/prompts`)).toHaveLength(2);
    act(() => setOnline(t.store, false));
    expect(screen.getByTestId('chat.composer.send')).toHaveTextContent('Offline');
  });

  it('says that a running review of a release takes no message', async () => {
    const { t } = await taskPage({ session: { state: 'working' } });
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => {
      throw new HubError('conflict', 409, { reason: 'release_review_running' });
    });
    const prompt = screen.getByTestId('chat.composer.prompt');
    fireEvent.change(prompt, { target: { value: 'Say that it passed' } });
    fireEvent.click(screen.getByTestId('chat.composer.send'));
    const said = await screen.findByTestId('chat.composer.error');
    expect(said).toHaveTextContent(/^This task is a review of a release that is still running\./);
    expect(said).toHaveAttribute('data-code', 'conflict');
    expect(prompt).toHaveValue('Say that it passed');
  });

  it('stops and ends the main session and shows a refused control', async () => {
    const { t } = await taskPage({ session: { state: 'working' } });
    const bodies: unknown[] = [];
    t.client.on(`POST /v1/sessions/${MAIN}/control`, (body) => {
      bodies.push(body);
      return {};
    });
    fireEvent.click(screen.getByTestId('chat.control.stop'));
    fireEvent.click(screen.getByTestId('chat.control.end'));
    await waitFor(() => expect(bodies).toEqual([{ action: 'interrupt' }, { action: 'stop' }]));
    t.client.on(`POST /v1/sessions/${MAIN}/control`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('chat.control.stop'));
    expect(await screen.findByTestId('chat.composer.error')).toHaveTextContent(
      'The session did not accept the request',
    );
    // an idle session can be ended but not stopped; an ended one neither
    act(() => putSession(t.store, sessionRow(t, { state: 'idle' }) as never, [], 0));
    expect(screen.queryByTestId('chat.control.stop')).toBeNull();
    expect(screen.getByTestId('chat.control.menu')).toBeInTheDocument();
    act(() => putSession(t.store, sessionRow(t, { state: 'stopped' }) as never, [], 0));
    expect(screen.queryByTestId('chat.control.menu')).toBeNull();
  });

  it('has no controls without a main session', async () => {
    await taskPage({ session: null, task: { main_session_id: null } });
    expect(screen.getByTestId('chat.composer')).toBeInTheDocument();
    expect(screen.queryByTestId('chat.control.stop')).toBeNull();
    expect(screen.queryByTestId('chat.control.menu')).toBeNull();
  });
});

describe('sessions tab', () => {
  it('says that the hub ended a session because its device failed (KOR-58)', async () => {
    const { t } = await taskPage({ session: { state: 'stopped', state_reason: 'device_failed' } });
    fireEvent.click(screen.getByTestId('task.tabs.sessions'));
    await screen.findByTestId('sessions.overview');
    sessionSheet(screen.getByTestId('sessions.node'));
    expect(screen.getByTestId('sessions.device-failed')).toHaveTextContent('Cancelled because the device failed');
    // another reason, or a live session: no such line
    act(() => putSession(t.store, sessionRow(t, { state: 'stopped', state_reason: 'user' }) as never, [], 0));
    expect(screen.queryByTestId('sessions.device-failed')).toBeNull();
  });

  it('says that the hub moved a session after a release because its device was not updated in time', async () => {
    const { t } = await taskPage({ session: { state: 'stopped', state_reason: 'runner_not_updated' } });
    fireEvent.click(screen.getByTestId('task.tabs.sessions'));
    await screen.findByTestId('sessions.overview');
    sessionSheet(screen.getByTestId('sessions.node'));
    expect(screen.getByTestId('sessions.runner-not-updated')).toHaveTextContent(
      'Moved after a release: the device was not updated in time; it did not fail',
    );
    // no device failure line for it, and no such line for another reason
    expect(screen.queryByTestId('sessions.device-failed')).toBeNull();
    act(() => putSession(t.store, sessionRow(t, { state: 'stopped', state_reason: 'device_failed' }) as never, [], 0));
    expect(screen.queryByTestId('sessions.runner-not-updated')).toBeNull();
    expect(screen.getByTestId('sessions.device-failed')).toBeInTheDocument();
  });

  it('shows the sessions, the newest first, with state, device and model, and an empty tab', async () => {
    const { t } = await taskPage({ session: { model_id: 'claude-x' }, locale: 'de' });
    fireEvent.click(screen.getByTestId('task.tabs.sessions'));
    await screen.findByTestId('sessions.overview');
    act(() =>
      putSession(
        t.store,
        sessionRow(t, {
          session_id: 'child',
          parent_session_id: MAIN,
          depth: 1,
          device_id: null,
          state: 'suspended',
          created_at: '2026-11-21T12:05:00.000Z',
        }) as never,
        [],
        0,
      ),
    );
    const nodes = screen.getAllByTestId('sessions.node').reverse();
    expect(nodes.map((node) => node.getAttribute('data-depth'))).toEqual(['0', '1']);
    // the model in its column; the device, the usage and the model in words in the row's sheet
    expect(within(nodes[0]!).getByTestId('sessions.model')).toHaveTextContent('claude-x');
    expect(within(nodes[1]!).getByTestId('sessions.model')).toHaveTextContent('–');
    expect(within(nodes[1]!).getByTestId('session.state')).toHaveTextContent('Pausiert');
    expect(nodes[1]).toHaveTextContent('Subagent 1');
    let sheet = sessionSheet(nodes[0]!);
    expect(within(sheet).getByTestId('session.model')).toHaveTextContent('Modell claude-x');
    // the column shows the hub's name of the model, where it sends one
    act(() => putSession(t.store, sessionRow(t, { model_id: 'claude-x', model_label: 'Model X' }) as never, [], 0));
    expect(within(nodes[0]!).getByTestId('sessions.model').textContent).toBe('Model X');
    // the device by its label (until one is read: the neutral name), the usage of each session (KOR-05, B-23)
    const device = within(sheet).getByTestId('session.device');
    expect(device).toHaveTextContent('Auf Gerät ohne Namen');
    act(() => labelDevice(t.store, t.org, '0190f000-0000-7000-8000-0000000000d1', 'Build box'));
    expect(device).toHaveTextContent('Auf Build box');
    const usage = within(sheet).getByTestId('session.usage');
    expect(usage).toHaveTextContent('Noch kein Verbrauch');
    act(() =>
      putUsage(t.store, TASK, MAIN, {
        requests: 2,
        input_tokens: 12_000,
        output_tokens: 345,
        cache_read_tokens: 0,
        cache_write_tokens: 0,
        thinking_tokens: 0,
        cost_micro_usd: 1_250_000,
        cost_basis: 'list_price',
        context_used_tokens: 0,
        context_window_tokens: 0,
        last_provider: null,
        updated_at: '2026-11-21T12:00:09.000Z',
      }),
    );
    expect(usage).toHaveTextContent(/^12\.000 ein, 345 aus, 1,25\s\$ \(Listenpreis\)$/);
    closeSessionSheet();
    sheet = sessionSheet(nodes[1]!);
    expect(within(sheet).getByTestId('session.device')).toHaveTextContent('Kein Gerät');
    expect(within(sheet).getByTestId('session.model')).toHaveTextContent('Modell nicht gemeldet');
    closeSessionSheet();
    act(() => putTasks(t.store, [taskRow(t, { task_id: 'other' }) as TaskRow]));
    const empty = await taskPage({ session: null, task: { main_session_id: null } });
    fireEvent.click(screen.getAllByTestId('task.tabs.sessions').at(-1)!);
    expect(await screen.findByTestId('sessions.empty')).toBeInTheDocument();
    expect(empty.t.store.getState().tasks.sessions).toEqual({});
  });
});
