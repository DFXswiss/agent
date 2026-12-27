// The task tab "People" (the DFX Work design): who created the task, its person and who started its sessions, one row
// per person with their roles - from the task row and its sessions only, without a count of its own (rule E-58).
import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { putSession, putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { tab } from '../../src/ui/task-tabs/participants';
import { participants } from '../../src/ui/task-tabs/participants/PeopleTab';
import { sessionRow, taskRow, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';

const BOB = '0190f000-0000-7000-8000-0000000000b0';
const CHILD = '0190f000-0000-7000-8000-0000000000c1';
const OTHER = '0190f000-0000-7000-8000-0000000000c2';

describe('participants', () => {
  it('joins the roles of one person and orders the owner, the person, then the starters by ID', () => {
    const rows = participants('a', 'b', ['d', 'c', 'b', 'd', null, undefined, 'c', 'd']);
    expect(rows.map((row) => [row.user, [...row.roles].sort()])).toEqual([
      ['a', ['owner']],
      ['b', ['person', 'starter']],
      ['c', ['starter']],
      ['d', ['starter']],
    ]);
    // a person is listed, never counted: no number of sessions per person
    expect(rows.every((row) => Object.keys(row).sort().join() === 'roles,user')).toBe(true);
    expect(participants(null, null, [])).toEqual([]);
    expect(participants(null, null, ['z', 'y']).map((row) => row.user)).toEqual(['y', 'z']);
    // whatever order the sessions come in
    expect(participants(null, null, ['v', 'w', 'u', 'x']).map((row) => row.user)).toEqual(['u', 'v', 'w', 'x']);
  });
});

describe('the tab People', () => {
  it('is registered after "Costs"', () => {
    expect(tab).toMatchObject({ id: 'people', order: 36, labelKey: 'task.tab.people' });
  });

  it('lists the people of the task with their roles, without a count of sessions', async () => {
    const t = await taskWorld();
    const task = taskRow(t, { assignee_id: BOB }) as TaskRow;
    putTasks(t.store, [task]);
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    putSession(t.store, sessionRow(t, { triggered_by: t.me.id }) as never, [], 0);
    putSession(
      t.store,
      sessionRow(t, { session_id: CHILD, parent_session_id: MAIN, depth: 1, triggered_by: BOB }) as never,
      [],
      0,
    );
    putSession(t.store, sessionRow(t, { session_id: OTHER, task_id: 'another', triggered_by: BOB }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=people`);
    const rows = await screen.findAllByTestId('task.people.row');
    const of = (user: string) => rows.find((row) => row.dataset.user === user)!;
    expect(within(of(BOB)).getByTestId('task.people.role')).toHaveTextContent('Person, Started sessions');
    expect(screen.queryByTestId('task.people.sessions')).toBeNull();
    expect(screen.queryByRole('columnheader', { name: 'Sessions' })).toBeNull();
    expect(within(of(t.me.id)).getByTestId('task.people.name')).toHaveTextContent('You');
    // no number of people beside the title: the hub lists at most 100 sessions of a task, the page counts none
    expect(screen.queryByTestId('task.people.card.count')).toBeNull();
  });

  it('says when nobody takes part yet', async () => {
    const t = await taskWorld();
    const task = taskRow(t, { assignee_id: null }) as TaskRow;
    putTasks(t.store, [task]);
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=people`);
    expect(await screen.findByTestId('task.people.empty')).toHaveTextContent('No person takes part yet.');
  });
});
