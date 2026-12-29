// U-WEB-ui-claude-look: the tab "Claude Code" draws the conversation the way Claude Code 2.1.330 draws it (ADR-105
// addendum of 2026-12-02). Every kind of item is rendered in the task page and its text – the terminal lines with their
// markers, indents, colours and bold, `claude-text.ts` – is compared with the reference written from the real program
// (`claude-code-look.txt`), so the look cannot drift again: the header, a prompt, an answer, a run of tool calls folded,
// opened and in the detailed transcript, a hook denial, a file change with its diff, a new file, the end of a turn, an
// interrupted call, Claude Code's own subagent call, a subagent's answer, a failed session and the cause of a failed
// start, a guest error, the meta lines of the detailed transcript, a queued instruction (also one the hub marks as not
// delivered), the spinner, the input and the status line below it; and the platform's own items in the forms the
// ADR-105 addendum records for them – an operation and its end, a work VM job and state, a test run, the browser, the
// dedicated Mac, a run of file changes, a local session's text message, a session state, the waiting card, the model
// access notice and the start of a session.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { formatTime } from '../../src/core/encoding/time';
import { logTime } from '../../src/core/calm/time';
import { createI18n, formatClock, localTimeZone } from '../../src/core/i18n';
import { putEvents } from '../../src/core/store/slices/events';
import type { EventEntry } from '../../src/core/store/slices/events';
import { putOperations } from '../../src/core/store/slices/operations';
import { state as browserState } from '../core/browser/world';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';
import { claudeText, sections } from './claude-text';
import reference from './claude-code-look.txt?raw';

const REFERENCE = sections(reference);
const CHILD = '0190f000-0000-7000-8000-0000000000c1';
const WORK = `/srv/sessions/${MAIN}/work`;
const at = (time: string) => `2026-11-21T${time}.000Z`;

const tool = (name: string, input: unknown, result: string, failed = false) => ({
  tool_use_id: `tu-${name}-${result.length}`,
  name,
  input_summary: '',
  input: JSON.stringify(input),
  result_summary: result,
  is_error: failed,
  duration_ms: 12,
});

/** The conversation of the reference run, as the platform journals it. */
function conversation(t: TaskWorld): EventEntry[] {
  const main = (kind: string, body: unknown, time: string) => verified(t, kind, body, { session: MAIN, ts: at(time) });
  return [
    verified(t, 'prompt', { text: 'Fix add in app.py' }, { ts: at('12:00:01') }),
    main('session.output', { text: "I'll read the app first." }, '12:00:02'),
    main(
      'session.tool',
      tool('Read', { file_path: `${WORK}/app.py` }, '     1\tdef add(a, b):\n     2\t    return a - b\n'),
      '12:00:03',
    ),
    main(
      'session.tool',
      tool(
        'Bash',
        { command: 'cat /nonexistent-file', description: 'Show a missing file' },
        'Exit code 1\ncat: /nonexistent-file: No such file or directory',
        true,
      ),
      '12:00:04',
    ),
    main('session.tool', tool('mcp__platform__add', { a: 2, b: 3 }, 'sum=5'), '12:00:05'),
    main(
      'session.tool',
      tool('mcp__platform__fail', { reason: 'not allowed' }, 'refused: not allowed', true),
      '12:00:06',
    ),
    main(
      'session.hook',
      { event: 'PreToolUse', tool: 'Grep', decision: 'deny', reason: 'blocked by the platform rule' },
      '12:00:07',
    ),
    main(
      'session.tool',
      tool('Grep', { pattern: 'secret', path: WORK }, 'PreToolUse:Grep hook error: blocked by the platform rule', true),
      '12:00:08',
    ),
    main('session.tool', tool('Glob', { pattern: '**/*.py' }, 'app.py'), '12:00:09'),
    main(
      'session.tool',
      tool('Bash', { command: 'seq 1 30' }, Array.from({ length: 30 }, (_, i) => String(i + 1)).join('\n')),
      '12:00:10',
    ),
    main(
      'session.hook',
      { event: 'summary', decision: 'allow', counts: { PreToolUse: 3, PostToolUse: 1 }, tools: { Read: 2, Bash: 1 } },
      '12:00:11',
    ),
    // the PostToolUse hook journals a successful edit as a tool call with the raw response, the scanner as a file
    // change (`agent_guest/hooks.py` `_written`): Claude Code draws it once
    main(
      'session.tool',
      tool(
        'Edit',
        { file_path: `${WORK}/app.py`, old_string: 'a - b', new_string: 'a + b' },
        '{"filePath":"/srv/app.py","oldString":"a - b","newString":"a + b"}',
      ),
      '12:00:12',
    ),
    main('session.file', { path: 'app.py', op: 'edit', sha256: 'a'.repeat(64), size: 34 }, '12:00:12'),
    main('session.output', { text: 'Now the notes.' }, '12:00:13'),
    main(
      'session.tool',
      tool('Write', { file_path: `${WORK}/notes.md`, content: '# Notes\n\nadd() now adds.\n' }, '{"type":"create"}'),
      '12:00:14',
    ),
    main('session.file', { path: 'notes.md', op: 'write', sha256: 'b'.repeat(64), size: 24 }, '12:00:14'),
    main('session.output', { text: 'Done.' }, '12:00:20'),
    verified(t, 'prompt', { text: 'Wait a while.' }, { ts: at('12:01:00') }),
    // Claude Code's own subagent call: drawn on its own, not folded into a run
    main(
      'session.tool',
      tool('Agent', { description: 'Count lines', prompt: 'Count the lines of app.py' }, 'Counted 2 lines in app.py.'),
      '12:01:02',
    ),
    main('session.tool', tool('Bash', { command: 'sleep 40' }, 'interrupted', true), '12:01:05'),
    verified(t, 'session.output', { text: 'Counted 2 lines.' }, { session: CHILD, ts: at('12:01:06') }),
    main('session.status', { state: 'failed', reason: 'oom' }, '12:01:07'),
    main('session.error', { code: 'auth_failed' }, '12:01:08'),
  ];
}

/** The task page on the tab "Claude Code" with the reference conversation; `undelivered` marks the queued prompt,
 * `fields` change the main session's row. */
async function lookPage(
  state: 'idle' | 'working' = 'idle',
  undelivered: string | null = null,
  fields: Record<string, unknown> = {},
) {
  const t = await taskWorld();
  const main = sessionRow(t, {
    state,
    model_id: 'claude-opus-5-5',
    model_access: 'subscription',
    agent_version: '2.1.330',
    first_working_at: at('12:00:00'),
    ...fields,
  });
  const child = sessionRow(t, { session_id: CHILD, parent_session_id: MAIN, depth: 1, state: 'stopped' });
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task: taskRow(t, { state: state === 'idle' ? 'idle' : 'working' }),
    sessions: [
      { session: main, transitions: [] },
      { session: child, transitions: [] },
    ],
  }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, next_after: null, head: 0 }));
  const events = conversation(t);
  const queued = verified(t, 'prompt', { text: 'Third instruction' }, { ts: at('12:01:10') });
  t.client.on(`GET /v1/tasks/${TASK}/queue`, () => ({
    prompts: [
      {
        event_id: queued.header!.id,
        author_id: t.me.id,
        via_agent: false,
        scope_seq: queued.scopeSeq,
        received_at: at('12:01:10'),
        session_id: MAIN,
        device_id: null,
        state: 'waiting',
        ...(undelivered !== null && { undelivered: { since: at('12:06:10'), reason: undelivered } }),
      },
    ],
    withdrawals: [],
  }));
  mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=terminal`);
  await screen.findByTestId('task.terminal');
  act(() => putEvents(t.store, t.wg, [...events, queued]));
  await screen.findByTestId('chat.queue');
  return { t, events };
}

/** The rendered items of a kind, in order. */
const items = (kind: string): HTMLElement[] =>
  within(screen.getByTestId('task.terminal.protocol'))
    .getAllByTestId('chat.item')
    .filter((item) => item.dataset.kind === kind);

/** The text of `element` with the reader's times (the log time, never milliseconds) written as the reference's
 *  placeholders. */
function shown(element: HTMLElement, events: readonly EventEntry[]): string {
  let text = claudeText(element);
  for (const event of events) {
    const time = logTime(Date.parse(String(event.header!.ts)), {
      locale: 'en',
      timeZone: localTimeZone(),
      now: Date.now(),
    });
    text = text.split(time).join('{time}');
  }
  const done = formatClock(Date.parse(at('12:00:20')), { locale: 'en', timeZone: localTimeZone(), now: Date.now() });
  return text.split(done).join('{done}');
}

const expected = (name: string): string => {
  const text = REFERENCE.get(name);
  if (text === undefined) throw new Error(`no section ${name} in claude-code-look.txt`);
  return text;
};

describe('the tab "Claude Code" draws the conversation as Claude Code 2.1.330 does (reference fixture)', () => {
  it('draws the header, prompts, answers, tool calls, file changes, turns, subagents and failures', async () => {
    const { t, events } = await lookPage();
    expect(shown(items('countdown')[0]!, events)).toBe(expected('header'));
    expect(shown(items('prompt')[0]!, events)).toBe(expected('prompt'));
    expect(shown(items('session.output')[0]!, events)).toBe(expected('answer'));
    const group = items('tool-group')[0]!;
    expect(shown(group, events)).toBe(expected('tools'));
    expect(shown(items('session.file')[0]!, events)).toBe(expected('update'));
    expect(shown(items('session.file')[1]!, events)).toBe(expected('write'));
    expect(shown(items('turn')[0]!, events)).toBe(expected('turn'));
    expect(shown(items('tool-group')[1]!, events)).toBe(expected('interrupted'));
    const subagent = items('session.output').find((item) => item.dataset.subagent === '1')!;
    expect(shown(subagent, events)).toBe(expected('subagent'));
    expect(shown(items('session.error')[0]!, events)).toBe(expected('guest error'));
    // the waiting prompt is drawn as Claude Code's queued message below the conversation, not in it
    expect(items('prompt').map((item) => item.textContent)).not.toContain('Third instruction');
    const queued = within(screen.getByTestId('chat.queue')).getByTestId('chat.queue.item');
    expect(shown(queued, events)).toBe(expected('queued'));
    // one blank line between the items, as Claude Code leaves it
    expect(screen.getByTestId('chat.timeline')).toHaveClass('gap-5');
    // the folded run opens on a click, as the detailed transcript would show it
    fireEvent.click(within(group).getByTestId('claude.tools.summary'));
    expect(shown(group, events)).toBe(expected('tools opened'));
    // the input and the line below it
    expect(shown(screen.getByTestId('terminal.input'), events)).toBe(expected('input'));
    expect(shown(screen.getByTestId('claude.status'), events)).toBe(expected('status'));
    // a successful edit is drawn once, as its file change: the hook's tool call of it is not drawn as well; the one
    // tool call on its own is Claude Code's subagent call
    expect(items('session.tool')).toHaveLength(1);
    expect(shown(items('session.tool')[0]!, events)).toBe(expected('agent'));
    // a reader has no input; the line below the conversation keeps the way to the detailed transcript
    act(() => t.store.update('me', (me) => ({ ...me, userId: 'reader' })));
    expect(shown(screen.getByTestId('claude.status'), events)).toBe(expected('status reader'));
  });

  it.each([
    [{ family: 'claude', model_id: 'claude-opus-5-5' }, 'Opus 5.5 (Claude subscriptions and API keys)'],
    [{ family: 'claude', model_id: null }, 'default model (Claude subscriptions and API keys)'],
    [{ family: 'openrouter', model_id: 'vendor/model-1' }, 'vendor/model-1 (DFX access over OpenRouter)'],
    [{ family: 'openai', model_id: 'model-2' }, 'model-2 (ChatGPT subscriptions and OpenAI API keys)'],
    [{ family: 'google', model_id: 'model-3' }, 'model-3 (Google subscriptions and API keys)'],
    // the name the hub sends with the model of either provider, also of one the session no longer runs on
    [{ family: 'claude', model_id: 'model-4', model_label: 'Model 4' }, 'Model 4 (Claude subscriptions and API keys)'],
    [
      { family: 'openai', model_id: 'model-5', model_label: 'Model 5' },
      'Model 5 (ChatGPT subscriptions and OpenAI API keys)',
    ],
  ])('names the model a session is bound to with its provider family (ADR-791)', async (binding, model) => {
    const { events } = await lookPage('idle', null, { binding });
    fireEvent.keyDown(window, { key: 'o', ctrlKey: true });
    await waitFor(() => expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'true'));
    expect(shown(items('session.output')[0]!, events)).toBe(
      expected('detailed answer').replace('{time} Opus 5.5', `{time} ${model}`),
    );
  });

  it('switches to the detailed transcript with Ctrl+O: times, authors and models, every call and hook', async () => {
    const { events } = await lookPage();
    fireEvent.keyDown(window, { key: 'o', ctrlKey: true });
    await waitFor(() => expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'true'));
    expect(shown(items('prompt')[0]!, events)).toBe(expected('detailed prompt'));
    expect(shown(items('session.output')[0]!, events)).toBe(expected('detailed answer'));
    expect(shown(items('tool-group')[0]!, events)).toBe(expected('tools detailed'));
    expect(shown(screen.getByTestId('claude.status'), events)).toBe(expected('status detailed'));
    // back with a click on the status line or Ctrl+O again; "ctrl+o to expand" opens it on a click as well
    fireEvent.click(screen.getByTestId('claude.status.detailed'));
    expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'false');
    fireEvent.click(screen.getByTestId('claude.status.expand'));
    expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'true');
    fireEvent.keyDown(window, { key: 'o', ctrlKey: true });
    expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'false');
    fireEvent.keyDown(window, { key: 'O', ctrlKey: true });
    expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'true');
    // other chords leave it alone
    for (const chord of [{ key: 'o' }, { key: 'o', ctrlKey: true, shiftKey: true }, { key: 'p', ctrlKey: true }])
      fireEvent.keyDown(window, chord);
    // a keydown without a key (an autofill) is ignored, not an error
    act(() => {
      window.dispatchEvent(new Event('keydown'));
    });
    expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'true');
  });

  it('shows the spinner and "esc to interrupt" while the session works, and no turn line for the running turn', async () => {
    const { events } = await lookPage('working');
    const spinner = await screen.findByTestId('claude.spinner');
    expect(shown(spinner, events).replace(/\((?:\d+[hms] ?)+\)/, '({elapsed})')).toBe(expected('spinner'));
    // as in Claude Code, the queued message stands below the spinner and above the input with its status line
    const queue = screen.getByTestId('chat.queue');
    const status = screen.getByTestId('claude.status');
    expect(spinner.compareDocumentPosition(queue) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(queue.compareDocumentPosition(status) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(shown(screen.getByTestId('claude.status'), events)).toBe(expected('status working'));
    // the first turn is over (a later prompt came), the last one still runs
    expect(items('turn')).toHaveLength(1);
    // the lines above the input scroll on their own and never take more than 40 % of the height
    const above = screen.getByTestId('claude.above-input');
    expect(above).toHaveClass('max-h-[40vh]', 'overflow-y-auto');
    // a labelled region a keyboard reaches, so it scrolls also without a control in it, and a touch target
    expect(above).toHaveClass('min-h-11');
    expect(above).toHaveAttribute('tabindex', '0');
    expect(screen.getByRole('region', { name: 'State of the session and queued messages' })).toBe(above);
  });

  it('draws a failed session as Claude Code draws a failure', async () => {
    const { events } = await lookPage();
    const failed = items('session.status').find((item) => item.querySelector('[data-state="failed"]') !== null)!;
    expect(shown(failed, events)).toBe(
      expected('failed').replace('SESSION_FAILED', createI18n('en').error('oom').title),
    );
  });

  it('draws the cause of a failed start below the failure and the mark of a queued message not delivered', async () => {
    const { t, events } = await lookPage('idle', 'device_offline');
    const start = verified(
      t,
      'session.status',
      {
        state: 'failed',
        reason: 'sandbox_failed',
        details: { guest_error: 'quota_exceeded', guest_status: 409, step: 'create_session' },
      },
      { session: MAIN, ts: at('12:01:09') },
    );
    act(() => putEvents(t.store, t.wg, [start]));
    const failed = items('session.status').filter((item) => item.querySelector('[data-state="failed"]') !== null);
    expect(failed).toHaveLength(2);
    expect(shown(failed[1]!, [...events, start])).toBe(
      expected('failed start').replace('SESSION_FAILED', createI18n('en').error('sandbox_failed').title),
    );
    const queued = within(screen.getByTestId('chat.queue')).getByTestId('chat.queue.item');
    expect(shown(queued, events)).toBe(expected('queued undelivered'));
  });
});

/** A page with the platform's own items, in the forms the ADR-105 addendum records. */
async function platformPage(session: Record<string, unknown> = {}) {
  const t = await taskWorld();
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task: taskRow(t, { state: 'idle' }),
    sessions: [{ session: sessionRow(t, { state: 'idle', ...session }), transitions: [] }],
  }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, next_after: null, head: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/operations`, () => ({ operations: [], next_before: null }));
  t.client.on('GET /v1/me/credentials', () => ({ credentials: [] }));
  mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=terminal`);
  await screen.findByTestId('task.terminal');
  return t;
}

const OP = '0190f000-0000-7000-8000-0000000000b1';

function operationEvent(t: TaskWorld, kind: string, body: unknown, seq: number): EventEntry {
  const header = { id: `p${seq}`, kind, ref: OP, author: 'd1', task: TASK, session: MAIN, ts: at('12:00:30') };
  return {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: seq,
    receivedAt: null,
    event: { header },
    status: 'verified',
    code: null,
    header,
    body,
  };
}

describe("the platform's own items in Claude Code's forms (reference fixture)", () => {
  it('draws operations, jobs, states, test runs, the browser, the Mac, file runs and text messages', async () => {
    const t = await platformPage();
    const main = (kind: string, body: unknown, time: string) =>
      verified(t, kind, body, { session: MAIN, ts: at(time) });
    const events = [
      operationEvent(
        t,
        'operation.params',
        { operation_id: OP, type: 'task.set_title', params: { title: 'Better title' } },
        9001,
      ),
      operationEvent(t, 'operation.result', { operation_id: OP, status: 'succeeded', result: {} }, 9002),
      main(
        'workvm.state',
        {
          workvm_id: 'wvm-0123abcd',
          state: 'created',
          scope: 'session',
          size: 'standard',
          cpus: 4,
          memory_mib: 8192,
          disk_gib: 50,
          implicit: false,
          reason: null,
          started_at: at('12:00:31'),
          ended_at: null,
          runtime_ms: 0,
        },
        '12:00:31',
      ),
      main(
        'workvm.run',
        {
          workvm_id: 'wvm-0123abcd',
          job_id: 'j-0123456789ab',
          kind: 'exec',
          command: 'make test',
          state: 'exited',
          exit_code: 0,
          started_at: at('12:00:32'),
          ended_at: at('12:00:34'),
          duration_ms: 2000,
          output: 'ok\n',
          output_bytes: 3,
        },
        '12:00:34',
      ),
      main(
        'test.run',
        {
          run_id: 'tr-0123456789ab',
          operation_id: '0190f000-0000-7000-8000-00000000c009',
          kind: 'unit',
          command: 'npm test',
          cwd: '/workspace',
          size: 'standard',
          state: 'failed',
          exit_code: 1,
          started_at: at('12:00:35'),
          ended_at: at('12:01:35'),
          duration_ms: 60_000,
          ready_ms: 4_000,
          summary: { passed: 12, failed: 3, skipped: null, errors: null },
          log: null,
          tail: 'FAIL a.test.ts\n',
          reason: null,
        },
        '12:01:35',
      ),
      main('browser.state', browserState({ actions: 3, opened_at: null }), '12:01:36'),
      main(
        'mac.state',
        {
          mac_id: 'mac-0123abcd',
          state: 'assigned',
          scope: 'task',
          purpose: 'Build the iOS app',
          box: 'mini-01',
          model: 'Mac mini (M6)',
          chip: 'Apple M6',
          position: null,
          reason: null,
          until: null,
          started_at: at('12:01:37'),
          ended_at: null,
          runtime_ms: 0,
        },
        '12:01:37',
      ),
      main('session.file', { path: 'a.ts', op: 'edit', sha256: 'c'.repeat(64), size: 2 }, '12:01:38'),
      main('session.file', { path: 'b.ts', op: 'edit', sha256: 'd'.repeat(64), size: 2 }, '12:01:39'),
      verified(t, 'session.input', { text: 'Run the tests again.' }, { session: MAIN, ts: at('12:01:40') }),
      main('session.status', { state: 'stopped' }, '12:01:41'),
    ];
    act(() => {
      putOperations(t.store, [
        {
          operation_id: OP,
          org_id: t.org,
          wg_id: t.wg,
          task_id: TASK,
          session_id: MAIN,
          device_id: 'd1',
          actor_id: t.me.id,
          type: 'task.set_title',
          state: 'succeeded',
          error_code: null,
          retryable: false,
          duplicate_of: null,
          attempt: 1,
          params_event_id: null,
          result_event_id: null,
          created_at: at('12:00:30'),
          decided_at: null,
          started_at: null,
          finished_at: null,
        },
      ]);
      putEvents(t.store, t.wg, events);
    });
    await screen.findByTestId('chat.browser.state');
    const check = (element: HTMLElement, name: string) => expect(shown(element, events)).toBe(expected(name));
    check(items('operation.params')[0]!, 'operation');
    check(items('operation.result')[0]!, 'operation end');
    check(items('workvm.state')[0]!, 'work vm state');
    check(items('workvm.run')[0]!, 'work vm job');
    check(items('test.run')[0]!, 'test run');
    check(items('browser.state')[0]!, 'browser');
    check(items('mac.state')[0]!, 'mac');
    check(items('file-group')[0]!, 'file group');
    check(items('session.input')[0]!, 'text message');
    check(items('session.status')[0]!, 'session ended');
  });

  it('draws the waiting card, the model access notice and the start as Claude Code draws a notice and its status', async () => {
    const t = await platformPage();
    act(() =>
      putEvents(t.store, t.wg, [
        verified(t, 'task.meta', { title: 'T' }, { author: t.me.id }),
        verified(
          t,
          'session.status',
          {
            state: 'waiting',
            waiting_for: 'github_connection',
            operation_id: '0193002d-0000-7000-8000-000000000051',
            operation_type: 'github.list_issues',
            repo: 'example-org/example-repo',
            until: formatTime(Date.now() + 14 * 60_000 - 1000),
          },
          { session: MAIN, ts: formatTime(Date.now() - 5000), author: t.devices[0]!.id },
        ),
      ]),
    );
    const card = await screen.findByTestId('waiting.card');
    // the connect controls are the chat's, below the notice's lines
    const lines = claudeText(card).split('\n');
    expect(lines.slice(0, 4).join('\n')).toBe(expected('waiting'));
    cleanup();
    await platformPage({ state: 'failed', state_reason: 'model_access_unavailable' });
    expect(claudeText(await screen.findByTestId('chat.model-access'))).toBe(expected('model access'));
    cleanup();
    await platformPage({ state: 'requested' });
    const start = await screen.findByTestId('terminal.start');
    expect(claudeText(start).replace(/\d[\d,.]* s/g, '{seconds} s')).toBe(expected('start'));
  });
});
