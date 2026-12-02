// U-WEB-ui-claude-look: the tab "Claude Code" draws the conversation the way Claude Code 2.1.330 draws it (ADR-105
// addendum of 2026-12-02). Every kind of item is rendered in the task page and its text – the terminal lines with their
// markers, indents, colours and bold, `claude-text.ts` – is compared with the reference written from the real program
// (`claude-code-look.txt`), so the look cannot drift again: the header, a prompt, an answer, a run of tool calls folded,
// opened and in the detailed transcript, a hook denial, a file change with its diff, a new file, the end of a turn, an
// interrupted call, a subagent, a failed session, a guest error, the meta lines of the detailed transcript, a queued
// instruction, the spinner, the input and the status line below it.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createI18n, formatEventTime, localTimeZone } from '../../src/core/i18n';
import { putEvents } from '../../src/core/store/slices/events';
import type { EventEntry } from '../../src/core/store/slices/events';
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
    main(
      'session.file',
      {
        path: 'app.py',
        op: 'edit',
        patch: '--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n',
      },
      '12:00:12',
    ),
    main('session.output', { text: 'Now the notes.' }, '12:00:13'),
    main(
      'session.file',
      {
        path: 'notes.md',
        op: 'write',
        patch: '--- /dev/null\n+++ b/notes.md\n@@ -0,0 +1,3 @@\n+# Notes\n+\n+add() now adds.\n',
      },
      '12:00:14',
    ),
    main('session.output', { text: 'Done.' }, '12:00:20'),
    verified(t, 'prompt', { text: 'Wait a while.' }, { ts: at('12:01:00') }),
    main('session.tool', tool('Bash', { command: 'sleep 40' }, 'interrupted', true), '12:01:05'),
    verified(t, 'session.output', { text: 'Counted 2 lines.' }, { session: CHILD, ts: at('12:01:06') }),
    main('session.status', { state: 'failed', reason: 'oom' }, '12:01:07'),
    main('session.error', { code: 'auth_failed' }, '12:01:08'),
  ];
}

/** The task page on the tab "Claude Code" with the reference conversation. */
async function lookPage(state: 'idle' | 'working' = 'idle') {
  const t = await taskWorld();
  const main = sessionRow(t, {
    state,
    model_id: 'claude-opus-5-5',
    model_access: 'subscription',
    agent_version: '2.1.330',
    first_working_at: at('12:00:00'),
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
      },
    ],
    withdrawals: [],
  }));
  mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}`);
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

/** The text of `element` with the reader's times written as the reference's placeholders. */
function shown(element: HTMLElement, events: readonly EventEntry[]): string {
  let text = claudeText(element);
  for (const event of events) {
    const time = formatEventTime(Date.parse(String(event.header!.ts)), {
      locale: 'en',
      timeZone: localTimeZone(),
      now: Date.now(),
    });
    text = text.split(time).join('{time}');
  }
  const done = new Intl.DateTimeFormat('en', { hour: 'numeric', minute: '2-digit' }).format(Date.parse(at('12:00:20')));
  return text.split(done).join('{done}');
}

const expected = (name: string): string => {
  const text = REFERENCE.get(name);
  if (text === undefined) throw new Error(`no section ${name} in claude-code-look.txt`);
  return text;
};

describe('the tab "Claude Code" draws the conversation as Claude Code 2.1.330 does (reference fixture)', () => {
  it('draws the header, prompts, answers, tool calls, file changes, turns, subagents and failures', async () => {
    const { events } = await lookPage();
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
  });

  it('switches to the detailed transcript with Ctrl+O: times, authors and models, every call and hook', async () => {
    const { events } = await lookPage();
    fireEvent.keyDown(window, { key: 'o', ctrlKey: true });
    await waitFor(() => expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'true'));
    expect(shown(items('prompt')[0]!, events)).toBe(expected('detailed prompt'));
    expect(shown(items('session.output')[0]!, events)).toBe(expected('detailed answer'));
    expect(shown(items('tool-group')[0]!, events)).toBe(expected('tools detailed'));
    expect(shown(screen.getByTestId('claude.status'), events)).toBe(expected('status detailed'));
    // back with a click on the status line or Ctrl+O again
    fireEvent.click(screen.getByTestId('claude.status.detailed'));
    expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'false');
    fireEvent.keyDown(window, { key: 'O', ctrlKey: true });
    expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'true');
    // other chords leave it alone
    for (const chord of [{ key: 'o' }, { key: 'o', ctrlKey: true, shiftKey: true }, { key: 'p', ctrlKey: true }])
      fireEvent.keyDown(window, chord);
    expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'true');
  });

  it('shows the spinner and "esc to interrupt" while the session works, and no turn line for the running turn', async () => {
    const { events } = await lookPage('working');
    const spinner = await screen.findByTestId('claude.spinner');
    expect(shown(spinner, events).replace(/\((?:\d+[hms] ?)+\)/, '({elapsed})')).toBe(expected('spinner'));
    expect(shown(screen.getByTestId('claude.status'), events)).toBe(expected('status working'));
    // the first turn is over (a later prompt came), the last one still runs
    expect(items('turn')).toHaveLength(1);
  });

  it('draws a failed session as Claude Code draws a failure', async () => {
    const { events } = await lookPage();
    const failed = items('session.status').find((item) => item.querySelector('[data-state="failed"]') !== null)!;
    expect(shown(failed, events)).toBe(
      expected('failed').replace('SESSION_FAILED', createI18n('en').error('oom').title),
    );
  });
});
