// U-WEB-task-sessions-page (06-web.md section 5.3; calm pages C4): the full list of the sessions of a task - read page
// by page behind the hub's cursor, the session the reader came from marked, the sheet of a row, a failed further page
// said above the list and read again, a failed first read instead of the list.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { SessionsScreen } from '../../../src/ui/screens/task/SessionsScreen';
import { sessionRow, taskRow } from '../../core/tasks/world';
import { readOn, toEnd } from '../reach';
import { sessionSheet } from '../session-sheet';
import { meta, mountPath, TASK, ticketWorld } from '../ticketing-kit';

afterEach(() => vi.restoreAllMocks());

const SESSIONS = `GET /v1/tasks/${TASK}/sessions`;
const at = (n: number) => new Date(Date.UTC(2026, 10, 20) + n * 1000).toISOString();

async function world() {
  const { t } = await ticketWorld();
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow]);
  meta(t, 10, TASK, { title: 'Own task' });
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return t;
}

type World = Awaited<ReturnType<typeof world>>;

const listed = (t: World, n: number, children = 0) => ({
  session: sessionRow(t, {
    session_id: `s-${n}`,
    task_id: TASK,
    parent_session_id: n === 0 ? null : 's-0',
    depth: n === 0 ? 0 : 1,
    agent_path: n === 0 ? null : String(n),
    created_at: at(n),
  }),
  usage: null,
  children,
});
const show = (t: World, search = '') =>
  mountPath(t, '/o/:org/t/:task/sessions', <SessionsScreen />, `/o/${t.org}/t/${TASK}/sessions${search}`);
const nodes = () => screen.getAllByTestId('sessions.node');

describe('the full list of the sessions of a task', () => {
  it('reads the pages behind the cursor and says a failed further page with Read again', async () => {
    const t = await world();
    let fail = true;
    t.client.on(SESSIONS, (_body, target) => {
      if (!target.includes('before='))
        return { sessions: Array.from({ length: 100 }, (_, n) => listed(t, 100 - n)), next_before: 'c1', total: 101 };
      if (fail) throw new HubError('unavailable', 503);
      return { sessions: [listed(t, 0, 100)], next_before: null, total: 101 };
    });
    show(t);
    await waitFor(() => expect(nodes()[0]).toHaveAttribute('data-handle', '#7.100'));
    expect(screen.getByTestId('task.sessions.page.title')).toHaveTextContent('Sessions of Own task');
    // the end is watched once the page is settled
    await waitFor(() => toEnd('task.sessions.page.rows'));
    await waitFor(() => readOn('task.sessions.page.rows'));
    const failed = await screen.findByTestId('task.sessions.page.more-failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.sessions.page.more-failed.retry'));
    await waitFor(() => expect(screen.getByTestId('task.sessions.page.rows')).toHaveAttribute('data-total', '101'));
    expect(t.client.of(SESSIONS).map((call) => call.target.split('?')[1])).toEqual([
      'limit=100',
      'limit=100&before=c1',
      'limit=100&before=c1',
    ]);
  });

  it('keeps the rows beside a failed read after a reconnect and reads the list again from its start', async () => {
    const t = await world();
    let fail = false;
    t.client.on(SESSIONS, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { sessions: [listed(t, 2), listed(t, 1)], next_before: 'c1', total: 12 };
    });
    show(t);
    await waitFor(() => expect(nodes()).toHaveLength(2));
    fail = true;
    // every (re)connect of the live channel counts the round up
    act(() => t.store.update('operations', (operations) => ({ ...operations, round: operations.round + 1 })));
    const failed = await screen.findByTestId('task.sessions.page.more-failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(nodes()).toHaveLength(2);
    fail = false;
    const asked = t.client.of(SESSIONS).length;
    fireEvent.click(within(failed).getByTestId('task.sessions.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.sessions.page.more-failed')).toBeNull());
    expect(t.client.of(SESSIONS)[asked]!.target.split('?')[1]).toBe('limit=100');
  });

  it('marks the session the reader came from and opens the sheet of a row', async () => {
    const t = await world();
    t.client.on(SESSIONS, () => ({ sessions: [listed(t, 1), listed(t, 0, 1)], next_before: null, total: 2 }));
    show(t, '?session=s-1');
    await waitFor(() => expect(nodes()).toHaveLength(2));
    const links = screen.getAllByTestId('sessions.link');
    expect(links.map((link) => link.getAttribute('aria-current'))).toEqual(['page', null]);
    const sheet = sessionSheet(nodes()[1]!);
    expect(within(sheet).getByTestId('sessions.started-count')).toHaveAttribute('data-count', '1');
  });

  it('shows only what one session started and leads back to it', async () => {
    const t = await world();
    t.client.on(SESSIONS, () => ({ sessions: [listed(t, 1)], next_before: null, total: 1 }));
    show(t, '?parent=s-0');
    await waitFor(() => expect(nodes()).toHaveLength(1));
    expect(t.client.of(SESSIONS)[0]!.target).toBe(`/v1/tasks/${TASK}/sessions?limit=100&parent=s-0`);
    expect(screen.getByTestId('task.sessions.page.title')).toHaveTextContent(
      'Sessions one session of Own task started',
    );
    expect(screen.getByTestId('task.sessions.page.back')).toHaveAttribute('href', `/o/${t.org}/s/s-0?tab=children`);
  });

  it('orders by the start both ways and reads every page for the other way', async () => {
    const t = await world();
    t.client.on(SESSIONS, (_body, target) =>
      target.includes('before=')
        ? { sessions: [listed(t, 0, 2)], next_before: null, total: 3 }
        : { sessions: [listed(t, 2), listed(t, 1)], next_before: 'c1', total: 3 },
    );
    show(t, '?sort=oldest');
    await waitFor(() =>
      expect(screen.getAllByTestId('sessions.link').map((link) => link.getAttribute('href')!.split('/s/')[1])).toEqual([
        's-0',
        's-1',
        's-2',
      ]),
    );
    expect(t.client.of(SESSIONS)).toHaveLength(2);
  });

  it('says a failed first read instead of the list, then that there is none', async () => {
    const t = await world();
    let fail = true;
    t.client.on(SESSIONS, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { sessions: [], next_before: null, total: 0 };
    });
    show(t);
    const failed = await screen.findByTestId('task.sessions.page.failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.sessions.page.failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.sessions.page.failed')).toBeNull());
    expect(screen.getByTestId('task.sessions.page.empty')).toBeVisible();
  });
});
