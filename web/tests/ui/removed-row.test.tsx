// U-WEB-ui-chat (removed events, the owner's decision of 2026-12-15): the placeholder of an event the hub's cleanup
// removed is a neutral row of the chat where the event stood – „Entry removed (cleanup 2026-12)“ – in the chat and in
// the tab "Claude Code" alike, never content.
import { act, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { setRemoved } from '../../src/core/store/slices/removed';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { ChatTab } from '../../src/ui/task-tabs/chat/ChatTab';
import { taskRow, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';

describe('a removed event', () => {
  it('shows as a neutral row where it stood', async () => {
    const t = await taskWorld();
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
    const removedSeq = 902;
    act(() =>
      setRemoved(t.store, TASK, [
        {
          scopeSeq: removedSeq,
          kind: 'workvm.run',
          ts: '2026-11-21T12:00:02.000Z',
          session: MAIN,
          reason: 'cleanup-2026-12',
        },
      ]),
    );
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
