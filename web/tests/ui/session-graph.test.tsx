// U-WEB-session-graph (06-web.md, the route `/o/:org/s/:session`; the DFX Work design): the card "Sessions" of the
// session page: the path from the main session down to the page's own, from the rows the store holds, each session
// above as a plain link named as the task tab "Sessions" names it (with the handle where the task has a number), then
// the page's session with its state; and "Show all {n}" with the hub's number, which leads to the list page of the
// task's sessions with this session marked.
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { flatten, sessionTree } from '../../src/core/sessions/tree';
import {
  putSession,
  putTasks,
  type SessionEntry,
  type SessionRow,
  type TaskRow,
} from '../../src/core/store/slices/tasks';
import { ChildrenTab } from '../../src/ui/screens/session/children/ChildrenTab';
import { SessionGraph, sessionPath } from '../../src/ui/screens/session/SessionGraph';
import { sessionRow, taskRow, taskWorld } from '../core/tasks/world';
import { mount, OTHER } from './ticketing-kit';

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

  it('shows the path down to the page session and links to the list of all with this one marked', async () => {
    const t = await world();
    t.client.on(`GET /v1/tasks/${TASK}/sessions`, () => ({ sessions: [], next_before: 'c1', total: 14 }));
    mount(t, <SessionGraph entry={entryOf(t, GRANDCHILD)} />);
    const card = screen.getByTestId('session.graph');
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('Sessions');
    // no number of the task's sessions beside the title: the link names the hub's (rule E-58)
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
    const all = within(card).getByTestId('session.graph.show-all');
    await waitFor(() => expect(all).toHaveTextContent('Show all 14'));
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/sessions?session=${GRANDCHILD}`);
    expect(t.client.of(`GET /v1/tasks/${TASK}/sessions`)[0]!.target).toBe(`/v1/tasks/${TASK}/sessions?limit=1`);
  });

  it('keeps the link without a number when the hub does not answer', async () => {
    const t = await world();
    mount(t, <SessionGraph entry={entryOf(t, GRANDCHILD)} />);
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/sessions`)).toHaveLength(1));
    expect(screen.getByTestId('session.graph.show-all').textContent).toBe('Show all');
  });

  it('shows the main session alone as its path, in German, with the names of the task tab', async () => {
    const t = await world();
    mount(t, <SessionGraph entry={entryOf(t, MAIN)} />, 'de');
    expect(screen.queryAllByTestId('session.graph.step')).toEqual([]);
    expect(screen.getByTestId('session.graph.current')).toHaveTextContent('Haupt-Session');
    expect(screen.getByTestId('session.graph.show-all')).toHaveTextContent('Alle anzeigen');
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

describe('the number of the hub when the page moves on to another session', () => {
  /** `Page` with the first session, then with the second one in the same place, as the route shows them. */
  function Moving({ Page, of }: { readonly Page: typeof SessionGraph; readonly of: readonly SessionEntry[] }) {
    const [at, setAt] = useState(0);
    return (
      <>
        <button type="button" onClick={() => setAt(1)} data-testid="move" />
        <Page entry={of[at]!} />
      </>
    );
  }

  it('drops the number of the task before, also when the new one cannot be read', async () => {
    const t = await world();
    const elsewhere = '0190f000-0000-7000-8000-0000000000b1';
    const row = sessionRow(t, { session_id: elsewhere, task_id: OTHER });
    putSession(t.store, row as unknown as SessionRow, [], Date.now());
    t.client.on(`GET /v1/tasks/${TASK}/sessions`, () => ({ sessions: [], next_before: 'c1', total: 14 }));
    mount(t, <Moving Page={SessionGraph} of={[entryOf(t, MAIN), entryOf(t, elsewhere)]} />);
    await waitFor(() => expect(screen.getByTestId('session.graph.show-all')).toHaveTextContent('Show all 14'));
    fireEvent.click(screen.getByTestId('move'));
    expect(screen.getByTestId('session.graph.show-all').textContent).toBe('Show all');
    // the hub does not answer for the other task
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${OTHER}/sessions`)).toHaveLength(1));
    expect(screen.getByTestId('session.graph.show-all').textContent).toBe('Show all');
  });

  it('shows the children of the new session without the number of the one before', async () => {
    const t = await world();
    const child = sessionRow(t, { session_id: CHILD, parent_session_id: MAIN, depth: 1, agent_path: '1' });
    t.client.on(`GET /v1/tasks/${TASK}/sessions`, (_body, target) =>
      target.includes(`parent=${MAIN}`)
        ? { sessions: [{ session: child, usage: null, children: 1 }], next_before: 'c1', total: 14 }
        : new Promise(() => undefined),
    );
    mount(t, <Moving Page={ChildrenTab} of={[entryOf(t, MAIN), entryOf(t, CHILD)]} />);
    await waitFor(() =>
      expect(screen.getByTestId('session.children.overview.show-all')).toHaveTextContent('Show all 14'),
    );
    fireEvent.click(screen.getByTestId('move'));
    expect(screen.getByTestId('session.child')).toHaveAttribute('data-session', GRANDCHILD);
    expect(screen.queryByTestId('session.children.overview.show-all')).toBeNull();
  });
});
