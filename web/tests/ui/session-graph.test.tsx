// U-WEB-session-graph (06-web.md, the route `/o/:org/s/:session`; the DFX Work design): the card "Sessions" of the
// session page starts collapsed: the path from the main session down to the page's own, from the rows the store
// holds, each session above as a plain link named as the task tab "Sessions" names it (with the handle where the task
// has a number), then the page's session with its state. "Show all" expands the whole tree - the one implementation of
// the task tab "Sessions" (`TaskSessionTree`), with the page's session marked - and "Hide" collapses it again.
import { cleanup, fireEvent, screen, within } from '@testing-library/react';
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

  it('starts collapsed with the path down to the page session, and expands to the whole tree of the task tab', async () => {
    const t = await world();
    mount(t, <SessionGraph entry={entryOf(t, GRANDCHILD)} />);
    const card = screen.getByTestId('session.graph');
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('Sessions');
    // no number of the task's sessions beside the title: the hub lists at most 100 of them (rule E-58)
    expect(within(card).queryByTestId('session.graph.count')).toBeNull();
    const path = within(card).getByRole('navigation', { name: 'Path to this session' });
    const steps = within(path).getAllByTestId('session.graph.step');
    // the names of the task tab "Sessions", the sessions above as links
    expect(steps.map((step) => step.textContent)).toEqual(['Main session', 'Subagent 1']);
    expect(steps[0]).toHaveAttribute('href', `/o/${t.org}/s/${MAIN}`);
    expect(steps[1]).toHaveAttribute('href', `/o/${t.org}/s/${CHILD}`);
    // the page's session ends the path with its state
    const here = within(path).getByTestId('session.graph.current');
    expect(here).toHaveAttribute('aria-current', 'page');
    expect(here).toHaveTextContent('Subagent 1.1');
    expect(within(here).getByTestId('session.state')).toHaveTextContent('Failed');
    expect(within(card).getByTestId('session.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    // collapsed: no tree
    const toggle = within(card).getByTestId('session.graph.all');
    expect(toggle).toHaveTextContent('Show all');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(card).queryByTestId('sessions.tree')).toBeNull();
    // expanded: the tree of the task tab, the page's session marked; the path gives way to it
    fireEvent.click(toggle);
    expect(toggle).toHaveTextContent('Hide');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    const tree = within(card).getByTestId('sessions.tree');
    const nodes = within(tree).getAllByTestId('sessions.node');
    expect(nodes.map((node) => node.getAttribute('data-session'))).toEqual([MAIN, CHILD, GRANDCHILD]);
    expect(nodes.map((node) => node.getAttribute('data-depth'))).toEqual(['0', '1', '2']);
    const marked = within(tree)
      .getAllByTestId('sessions.link')
      .filter((link) => link.getAttribute('aria-current') === 'page');
    expect(marked).toHaveLength(1);
    expect(marked[0]).toHaveAttribute('href', `/o/${t.org}/s/${GRANDCHILD}`);
    expect(within(card).queryByTestId('session.graph.path')).toBeNull();
    fireEvent.click(toggle);
    expect(within(card).queryByTestId('sessions.tree')).toBeNull();
    expect(within(card).getByTestId('session.graph.path')).toBeInTheDocument();
  });

  it('shows the main session alone as its path, in German, with the names of the task tab', async () => {
    const t = await world();
    mount(t, <SessionGraph entry={entryOf(t, MAIN)} />, 'de');
    expect(screen.queryAllByTestId('session.graph.step')).toEqual([]);
    expect(screen.getByTestId('session.graph.current')).toHaveTextContent('Haupt-Session');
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
