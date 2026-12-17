// U-WEB-session-graph (06-web.md, the route `/o/:org/s/:session`; the DFX Work design): the card "Sessions" of the
// session page shows the sessions above the page's own, from the rows the store holds, each a plain link named as the
// task tab "Sessions" names it (with the handle where the task has a number); "Show all" leads to the one place of the
// whole tree, the task tab "Sessions".
import { cleanup, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { flatten, sessionTree } from '../../src/core/sessions/tree';
import { putSession, putTasks, type SessionRow, type TaskRow } from '../../src/core/store/slices/tasks';
import { SessionGraph, sessionPath } from '../../src/ui/screens/session/SessionGraph';
import { sessionRow, taskRow, taskWorld } from '../core/tasks/world';
import { mount } from './ticketing-kit';

const TASK = '0190f000-0000-7000-8000-000000000001';
const MAIN = '0190f000-0000-7000-8000-0000000000a1';
const CHILD = '0190f000-0000-7000-8000-0000000000a2';
const GRANDCHILD = '0190f000-0000-7000-8000-0000000000a3';
const ORPHAN = '0190f000-0000-7000-8000-0000000000a9';

afterEach(cleanup);

async function world() {
  const t = await taskWorld();
  const rows = [
    sessionRow(t, { session_id: MAIN, state: 'idle' }),
    sessionRow(t, {
      session_id: CHILD,
      parent_session_id: MAIN,
      depth: 1,
      agent_path: '1',
      state: 'working',
      created_at: '2026-11-21T12:01:00.000Z',
    }),
    sessionRow(t, {
      session_id: GRANDCHILD,
      parent_session_id: CHILD,
      depth: 2,
      agent_path: '1.1',
      state: 'failed',
      created_at: '2026-11-21T12:02:00.000Z',
    }),
    // a session whose parent the store does not hold: no place in the task's tree
    sessionRow(t, { session_id: ORPHAN, parent_session_id: 'gone', depth: 1, created_at: '2026-11-21T12:03:00.000Z' }),
  ];
  for (const row of rows) putSession(t.store, row as unknown as SessionRow, [], Date.now());
  return t;
}

const entryOf = (t: Awaited<ReturnType<typeof world>>, id: string) => t.store.getState().tasks.sessions[id]!;

describe('the card "Sessions" of the session page', () => {
  it('finds the path from the main session down to a session, and none for a session outside the tree', async () => {
    const t = await world();
    const nodes = flatten(sessionTree(t.store.getState().tasks.sessions, TASK));
    expect(sessionPath(nodes, GRANDCHILD).map((node) => node.entry.row.session_id)).toEqual([MAIN, CHILD, GRANDCHILD]);
    expect(sessionPath(nodes, MAIN).map((node) => node.entry.row.session_id)).toEqual([MAIN]);
    expect(sessionPath(nodes, ORPHAN)).toEqual([]);
  });

  it('shows the sessions above the page session as plain links, the page session not again', async () => {
    const t = await world();
    mount(t, <SessionGraph entry={entryOf(t, GRANDCHILD)} />);
    const card = screen.getByTestId('session.graph');
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('Sessions');
    const path = within(card).getByRole('navigation', { name: 'Path to this session' });
    const steps = within(path).getAllByTestId('session.graph.step');
    // the names of the task tab "Sessions"
    expect(steps.map((step) => step.textContent)).toEqual(['Main session', 'Subagent 1']);
    expect(steps[0]).toHaveAttribute('href', `/o/${t.org}/s/${MAIN}`);
    expect(steps[1]).toHaveAttribute('href', `/o/${t.org}/s/${CHILD}`);
    // plain links: the states of the sessions are the rows of the task tab "Sessions", their one place
    expect(within(path).queryAllByTestId('session.state')).toEqual([]);
    // the page's own session is named once, by the page's heading
    expect(within(path).queryByText('Subagent 1.1')).toBeNull();
    expect(within(path).queryByText('Failed')).toBeNull();
    // the whole tree has its one place on the task's tab "Sessions"; no count of the client's own
    expect(within(card).getByTestId('session.graph.all')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=sessions`);
    expect(within(card).getByTestId('session.graph.all')).toHaveTextContent('Show all');
    expect(within(card).getByTestId('session.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(within(card).queryByRole('list', { name: /Sessions of this task/ })).toBeNull();
  });

  it('shows no path for the main session, in German, with the names of the task tab', async () => {
    const t = await world();
    mount(t, <SessionGraph entry={entryOf(t, MAIN)} />, 'de');
    expect(screen.queryByTestId('session.graph.path')).toBeNull();
    expect(screen.getByTestId('session.graph.all')).toHaveTextContent('Alle zeigen');
    cleanup();
    mount(t, <SessionGraph entry={entryOf(t, CHILD)} />, 'de');
    expect(screen.getByTestId('session.graph.step')).toHaveTextContent(/^Haupt-Session$/);
  });

  it('names the sessions with their handles where the task has a number, as the task tab does', async () => {
    const t = await world();
    putTasks(t.store, [taskRow(t, { task_id: TASK, number: 42 }) as unknown as TaskRow]);
    mount(t, <SessionGraph entry={entryOf(t, GRANDCHILD)} />);
    expect(screen.getAllByTestId('session.graph.step').map((step) => step.textContent)).toEqual([
      'Main session #42',
      'Subagent #42.1',
    ]);
  });

  it('keeps the card with its links for a session outside the tree', async () => {
    const t = await world();
    mount(t, <SessionGraph entry={entryOf(t, ORPHAN)} />);
    expect(screen.queryByTestId('session.graph.path')).toBeNull();
    expect(screen.getByTestId('session.back')).toBeInTheDocument();
  });
});
