// The task tab "People" (the DFX Work design) and its list page: who created the task, its person and who started its
// sessions, one row per person with their roles, as the hub answers them with its number - ten beside other content.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { putSession, putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { loadTaskPeople } from '../../src/core/tasks/task-people';
import { PeopleScreen } from '../../src/ui/screens/task/PeopleScreen';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { tab } from '../../src/ui/task-tabs/participants';
import { PeopleTab } from '../../src/ui/task-tabs/participants/PeopleTab';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { mount, TASK, verified } from './chat-world';
import { readOn, toEnd } from './reach';

const BOB = '0190f000-0000-7000-8000-0000000000b0';
const OTHER_TASK = '0190f000-0000-7000-8000-000000000002';
const OTHER_SESSION = '0190f000-0000-7000-8000-0000000000a2';
const starters = (count: number, from = 0) =>
  Array.from({ length: count }, (_, index) => ({ user_id: `u${from + index}`, roles: ['starter'] }));

async function world(people: (query: URLSearchParams, t: TaskWorld) => unknown): Promise<TaskWorld> {
  const t = await taskWorld();
  const task = taskRow(t, { assignee_id: BOB }) as TaskRow;
  putTasks(t.store, [task]);
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/people`, (_body, target) => people(new URLSearchParams(target.split('?')[1]), t));
  return t;
}

const openTab = (t: TaskWorld) =>
  mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=people`);
const asked = (t: TaskWorld) => t.client.calls.filter((call) => call.target.includes('/people'));

describe('the tab People', () => {
  it('is registered after "Costs"', () => {
    expect(tab).toMatchObject({ id: 'people', order: 36, labelKey: 'task.tab.people' });
  });

  it('lists the people of the task with their roles, without a count of sessions', async () => {
    const t = await world((_query, { me }) => ({
      people: [
        { user_id: me.id, roles: ['starter', 'owner'] },
        { user_id: BOB, roles: ['person', 'starter', 'later'] },
      ],
      next_before: null,
      total: 2,
    }));
    openTab(t);
    const rows = await screen.findAllByTestId('task.people.row');
    expect(rows.map((row) => row.dataset.user)).toEqual([t.me.id, BOB]);
    expect(within(rows[0]!).getByTestId('task.people.name')).toHaveTextContent('You');
    expect(within(rows[1]!).getByTestId('task.people.role')).toHaveTextContent(/^Person, Started sessions$/);
    expect(asked(t)[0]!.target).toContain('limit=10');
    expect(screen.queryByTestId('task.people.show-all')).toBeNull();
  });

  it('shows ten and leads to every one with the number of the hub', async () => {
    const t = await world(() => ({ people: starters(10), next_before: 'b', total: 42 }));
    openTab(t);
    expect(await screen.findAllByTestId('task.people.row')).toHaveLength(10);
    const link = screen.getByTestId('task.people.show-all');
    expect(link).toHaveTextContent('Show all 42');
    expect(link).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/people`);
  });

  it('keeps the number of the newest read when an older answer arrives last', async () => {
    const waiting: ((answer: unknown) => void)[] = [];
    const t = await world(() => new Promise((resolve) => waiting.push(resolve)));
    openTab(t);
    await waitFor(() => expect(waiting).toHaveLength(1));
    // the task gets another person: the people are read again
    const changed = taskRow(t, { assignee_id: t.me.id, updated_at: '2027-01-01T00:00:00.000Z' }) as TaskRow;
    act(() => putTasks(t.store, [changed]));
    await waitFor(() => expect(waiting).toHaveLength(2));
    waiting[1]!({ people: starters(10), next_before: 'b', total: 12 });
    expect(await screen.findByTestId('task.people.show-all')).toHaveTextContent('Show all 12');
    await act(async () => {
      waiting[0]!({ people: starters(10), next_before: 'b', total: 42 });
      await new Promise((resolve) => setTimeout(resolve));
    });
    expect(screen.getByTestId('task.people.show-all')).toHaveTextContent('Show all 12');
  });

  it('says "more than" the number the hub counts to', async () => {
    const t = await world(() => ({ people: starters(10), next_before: 'b', total: 10_001 }));
    openTab(t);
    expect(await screen.findByTestId('task.people.show-all')).toHaveTextContent(/^Show all, more than 10,000$/);
  });

  it('says when nobody takes part yet, and why it knows nobody', async () => {
    const t = await world(() => ({ people: [], next_before: null, total: 0 }));
    openTab(t);
    expect(await screen.findByTestId('task.people.empty')).toHaveTextContent('No person takes part yet.');
  });

  it('says a failed read and reads again on request', async () => {
    let fail = true;
    const t = await world(() => {
      if (fail) throw new HubError('forbidden', 403);
      return { people: starters(2), next_before: null, total: 2 };
    });
    openTab(t);
    expect(await screen.findByTestId('task.people.failed')).toHaveTextContent('No access');
    fail = false;
    fireEvent.click(screen.getByTestId('task.people.failed.retry'));
    expect(await screen.findAllByTestId('task.people.row')).toHaveLength(2);
    expect(screen.queryByTestId('task.people.failed')).toBeNull();
  });

  it('reads again when a session of the task comes, and keeps the people shown when that read fails', async () => {
    let fail = false;
    const t = await world(() => {
      if (fail) throw new HubError('unavailable', 503);
      return { people: starters(2), next_before: null, total: 2 };
    });
    openTab(t);
    expect(await screen.findAllByTestId('task.people.row')).toHaveLength(2);
    const before = asked(t).length;
    // a session of another task changes nothing here
    const other = sessionRow(t, { session_id: OTHER_SESSION, task_id: OTHER_TASK });
    await act(async () => putSession(t.store, other as never, [], 0));
    expect(asked(t)).toHaveLength(before);
    fail = true;
    await act(async () => putSession(t.store, sessionRow(t) as never, [], 0));
    expect(await screen.findByTestId('task.people.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(asked(t).length).toBeGreaterThan(before);
    expect(screen.getAllByTestId('task.people.row')).toHaveLength(2);
  });

  it('reads the people also while the row of the task is not there, and again once it names a person', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/people`, () => ({ people: starters(1), next_before: null, total: 1 }));
    mount(t, [{ path: '/', element: <PeopleTab orgId={t.org} taskId={TASK} /> }], '/');
    expect(await screen.findAllByTestId('task.people.row')).toHaveLength(1);
    expect(asked(t)).toHaveLength(1);
    act(() => putTasks(t.store, [taskRow(t, { assignee_id: BOB }) as TaskRow]));
    await waitFor(() => expect(asked(t)).toHaveLength(2));
  });
});

describe('the list page of the people', () => {
  it('reads on while it is scrolled', async () => {
    const t = await world((query) =>
      query.has('before')
        ? { people: starters(1, 100), next_before: null, total: 101 }
        : { people: starters(100), next_before: 'b', total: 101 },
    );
    mount(t, [{ path: '/o/:org/t/:task/people', element: <PeopleScreen /> }], `/o/${t.org}/t/${TASK}/people`);
    await screen.findAllByTestId('task.people.row');
    // the end is watched once the page is settled
    await waitFor(() => toEnd('task.people.page.rows'));
    await waitFor(() => readOn('task.people.page.rows'));
    await waitFor(() => expect(asked(t).at(-1)!.target).toContain('before=b'));
    expect(asked(t)[0]!.target).toContain('limit=100');
  });

  it('orders the people by name on demand', async () => {
    const t = await world((_query, { me }) => ({
      people: [
        { user_id: me.id, roles: ['starter', 'owner'] },
        { user_id: BOB, roles: ['person'] },
      ],
      next_before: null,
      total: 2,
    }));
    const header = { id: 'bob', kind: 'member.profile', ref: BOB, author: BOB, ts: '2026-11-21T12:00:00.000Z' };
    const profile = { ...verified(t, 'member.profile', { display_name: 'Bob' }), scopeId: t.org, header };
    putEvents(t.store, t.org, [profile]);
    mount(t, [{ path: '/o/:org/t/:task/people', element: <PeopleScreen /> }], `/o/${t.org}/t/${TASK}/people?sort=name`);
    await waitFor(() =>
      expect(screen.getAllByTestId('task.people.name').map((name) => name.textContent)).toEqual(['Bob', 'You']),
    );
  });

  it('keeps the people beside a failed read and reads again what failed', async () => {
    let fail = false;
    const t = await world((query) => {
      if (fail) throw new HubError('unavailable', 503);
      return query.has('before')
        ? { people: starters(1, 100), next_before: null, total: 101 }
        : { people: starters(100), next_before: 'b', total: 101 };
    });
    const queries = () => asked(t).map((call) => call.target.split('?')[1]);
    const again = async () => {
      expect(await screen.findByTestId('task.people.page.more-failed')).toHaveAttribute('data-code', 'unavailable');
      expect(screen.getAllByTestId('task.people.row').length).toBeGreaterThan(0);
      fail = false;
      const asks = queries().length;
      fireEvent.click(screen.getByTestId('task.people.page.more-failed.retry'));
      await waitFor(() => expect(screen.queryByTestId('task.people.page.more-failed')).toBeNull());
      return queries().slice(asks);
    };
    mount(t, [{ path: '/o/:org/t/:task/people', element: <PeopleScreen /> }], `/o/${t.org}/t/${TASK}/people`);
    await screen.findAllByTestId('task.people.row');
    // the task gets another person: the people are read again from the start
    fail = true;
    const changed = taskRow(t, { assignee_id: t.me.id, updated_at: '2027-01-01T00:00:00.000Z' }) as TaskRow;
    act(() => putTasks(t.store, [changed]));
    const first = await again();
    expect(first).toHaveLength(1);
    expect(first[0]).not.toContain('before=');
    // a further page
    await waitFor(() => toEnd('task.people.page.rows'));
    fail = true;
    await waitFor(() => readOn('task.people.page.rows'));
    const further = await again();
    expect(further).toHaveLength(1);
    expect(further[0]).toContain('before=b');
  });

  it('reads the title of its task once when a link opened the page directly', async () => {
    const t = await world(() => ({ people: starters(1), next_before: null, total: 1 }));
    const titleReads = () => t.client.calls.filter((call) => call.target.includes('kinds=task.meta'));
    mount(t, [{ path: '/o/:org/t/:task/people', element: <PeopleScreen /> }], `/o/${t.org}/t/${TASK}/people`);
    const title = await screen.findByTestId('task.people.page.title');
    expect(title).toHaveTextContent('Loading title …');
    await waitFor(() => expect(titleReads()).toHaveLength(1));
    // the title of this task alone, never a page of every title of the workgroup
    expect(titleReads()[0]!.target).toContain(`task=${TASK}`);
    act(() => putEvents(t.store, t.wg, [verified(t, 'task.meta', { title: 'The first task' })]));
    await waitFor(() => expect(title).toHaveTextContent('The first task'));
    expect(titleReads()).toHaveLength(1);
  });

  it('refuses an answer of another shape', async () => {
    for (const answer of [{ people: [{ user_id: 1 }] }, { people: 'x' }, null]) {
      const t = await world(() => answer);
      await expect(loadTaskPeople(t.context, TASK, 10)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });
});
