// U-WEB-ui-chat (removed events, the owner's decision of 2026-12-15): the placeholder of an event the hub's cleanup
// removed is a neutral row of the chat where the event stood – „Entry removed (cleanup 2026-12)“ – in the chat and in
// the tab "Claude Code" alike, never content. In the tab "Claude Code" it passes through the tab's own order (tool runs
// folded, the line at the end of a turn) and is drawn as a dim line.
import { act, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { ChatTab } from '../../src/ui/task-tabs/chat/ChatTab';
import { CLAUDE } from '../../src/ui/task-tabs/terminal/theme';
import { sessionRow, taskRow, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';

const tool = (name: string, path: string) => ({
  tool_use_id: `tu-${name}-${path}`,
  name,
  input_summary: path,
  input: JSON.stringify({ file_path: path }),
  result_summary: '',
  is_error: false,
  duration_ms: 12,
});

describe('a removed event', () => {
  it('shows as a neutral row where it stood', async () => {
    const t = await taskWorld();
    const removedSeq = 902;
    // the placeholder comes from the hub's route, read when the chat opens (`openChat`)
    t.client.on(`GET /v1/scopes/${t.wg}/removed-events`, () => ({
      removed: [
        {
          scope_seq: removedSeq,
          kind: 'workvm.run',
          ts: '2026-11-21T12:00:02.000Z',
          task: TASK,
          session: MAIN,
          author: t.me.id,
          received_at: '2026-11-21T12:00:02.000Z',
          removed_at: '2026-12-16T08:00:00.000Z',
          reason: 'cleanup-2026-12',
        },
      ],
      next_before: null,
    }));
    act(() => putTasks(t.store, [taskRow(t, {}) as TaskRow]));
    mount(t, [{ path: '/t', element: <ChatTab taskId={TASK} orgId={t.org} /> }], '/t');
    const entries: EventEntry[] = [1, 3].map((seq) =>
      verified(
        t,
        'session.output',
        { text: `t${seq}` },
        { session: MAIN, ts: `2026-11-21T12:00:0${seq}.000Z`, seq: 900 + seq },
      ),
    );
    act(() => putEvents(t.store, t.wg, entries));
    await waitFor(() =>
      expect(screen.getAllByTestId('chat.item').map((row) => row.getAttribute('data-kind'))).toEqual([
        'session.output',
        'event.removed',
        'session.output',
      ]),
    );
    const row = screen.getAllByTestId('chat.item')[1]!;
    expect(row).toHaveAttribute('data-seq', String(removedSeq));
    expect(row.textContent).toMatch(/Entry removed \(cleanup 2026-12\)|Eintrag entfernt \(Aufräumen 2026-12\)/);
    expect(row.textContent).not.toContain('workvm.run');
  });
});

describe('a removed event in the tab "Claude Code"', () => {
  it('is a dim line in its place, between tool runs that stay folded, before the end of the turn', async () => {
    const t = await taskWorld();
    const at = (second: number) => `2026-11-21T12:00:0${second}.000Z`;
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: taskRow(t, { state: 'idle' }),
      sessions: [{ session: sessionRow(t, { state: 'idle', first_working_at: at(0) }), transitions: [] }],
    }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, next_after: null, head: 0 }));
    // the placeholder reaches the tab the way it does in the app: through the hub's route, read when the tab opens
    t.client.on(`GET /v1/scopes/${t.wg}/removed-events`, () => ({
      removed: [
        {
          scope_seq: 954,
          kind: 'workvm.run',
          ts: at(4),
          task: TASK,
          session: MAIN,
          author: t.me.id,
          received_at: at(4),
          removed_at: '2026-12-16T08:00:00.000Z',
          reason: 'cleanup-2026-12',
        },
      ],
      next_before: null,
    }));
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=terminal`, 'en');
    await screen.findByTestId('task.screen');
    const main = (seq: number, kind: string, body: unknown) =>
      verified(t, kind, body, { session: MAIN, ts: at(seq - 950), seq });
    act(() =>
      putEvents(t.store, t.wg, [
        verified(t, 'prompt', { text: 'Run the checks' }, { ts: at(1), seq: 951 }),
        main(952, 'session.tool', tool('Read', 'a.py')),
        main(953, 'session.tool', tool('Glob', 'b.py')),
        main(955, 'session.tool', tool('Grep', 'c.py')),
        main(956, 'session.tool', tool('Read', 'd.py')),
        main(957, 'session.output', { text: 'All checks pass.' }),
      ]),
    );
    const rows = () =>
      within(screen.getByTestId('task.terminal.protocol'))
        .getAllByTestId('chat.item')
        .map((row) => [row.dataset.kind, row.dataset.seq]);
    await waitFor(() => expect(rows().map(([kind]) => kind)).toContain('event.removed'));
    const kinds = rows().map(([kind]) => kind);
    // the two tool calls before the gap and the two after it stay two folded runs; the gap stands between them, and the
    // finished turn still ends with its line after the answer
    expect(kinds.filter((kind) => kind !== 'countdown')).toEqual([
      'prompt',
      'tool-group',
      'event.removed',
      'tool-group',
      'session.output',
      'turn',
    ]);
    const row = within(screen.getByTestId('task.terminal.protocol'))
      .getAllByTestId('chat.item')
      .find((item) => item.dataset.kind === 'event.removed')!;
    expect(row).toHaveAttribute('data-seq', '954');
    expect(row).toHaveTextContent('Entry removed (cleanup 2026-12)');
    expect(row.textContent).not.toContain('workvm.run');
    // the dim line of Claude Code (its secondary colour), not a framed chat row
    expect(row.firstElementChild).toHaveStyle({ color: CLAUDE.inactive });
  });
});
