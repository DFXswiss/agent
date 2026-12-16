// U-WEB-task-children (ADR-906 sections 2, 3 and 10; WM-08): the children of a task by rank with their progress from
// the per-reader object, the first ten on the page and the rest on the sub-page, moves by anchor pending until the hub
// answers with the focus on the moved child's control, and the full list with its search, order and further pages.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { render } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { putReaders } from '../../../src/core/store/slices/readers';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import type { WorkRow } from '../../../src/core/work/naming';
import { EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import { I18nProvider } from '../../../src/ui/i18n';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { ChildrenScreen } from '../../../src/ui/screens/task/work/ChildrenScreen';
import { TaskChildren } from '../../../src/ui/screens/task/work/TaskChildren';
import { TOPIC } from '../../core/work/fixtures';
import { taskRow } from '../../core/tasks/world';
import { mountWork, workWorld, type WorkWorld } from '../work/world';
import { held, named, stored, TASK, titled } from './kit';

afterEach(cleanup);

const child = (n: number) => `0190f000-0000-7000-8000-0000000c${String(n).padStart(4, '0')}`;

function children(t: WorkWorld, count: number): TaskRow[] {
  const rows = Array.from(
    { length: count },
    (_, i) =>
      taskRow(t, {
        task_id: child(i + 1),
        number: 100 + i,
        parent_id: TASK,
        issue_type: 'subtask',
        status: i === 0 ? 'completed' : 'todo',
        assignee_id: i === 0 ? t.me.id : null,
        key: { topic_id: TOPIC, number: 100 + i },
      }) as TaskRow,
  );
  putTasks(t.store, rows);
  // the last child of three or more has no title read yet
  rows.forEach((row, i) => (i < 2 || i < count - 1 ? titled(t, row.task_id, `Child ${i + 1}`) : undefined));
  return rows;
}

function counts(t: WorkWorld, total: number, completed = 1) {
  putReaders(t.store, [{ task_id: TASK, children: { total, todo: total - completed, inProgress: 0, completed } }]);
}

async function world(total = 3, fields: Record<string, unknown> = {}) {
  const t = await workWorld();
  named(t);
  const row = stored(t, { issue_type: 'story', ...fields }) as WorkRow;
  const rows = children(t, total);
  counts(t, total);
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
    const params = new URL(target, 'https://x').searchParams;
    const limit = Number(params.get('limit'));
    const before = params.get('before');
    const from = before === null ? 0 : rows.findIndex((item) => item.task_id === before) + 1;
    const page = rows.slice(from, from + limit);
    const next = from + limit < rows.length ? page.at(-1)!.task_id : null;
    return { tasks: page, next_before: next };
  });
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return { t, row, rows };
}

const items = () => screen.getAllByTestId('task.children.item');

describe('the children on the task page', () => {
  it('lists the children by rank with the shared parts and the hub progress', async () => {
    const { t, row } = await world(3);
    mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    expect(screen.getByTestId('task.children.loading')).toHaveTextContent('Loading the children …');
    await waitFor(() => expect(items()).toHaveLength(3));
    const section = screen.getByTestId('task.children');
    expect(within(section).getByRole('heading', { name: 'Children' })).toBeInTheDocument();
    expect(screen.getByTestId('task.children.progress-all')).toHaveTextContent('1 of 3 children completed');
    const first = items()[0]!;
    expect(within(first).getByTestId('task.children.link')).toHaveTextContent('SEC-100 Child 1');
    expect(within(first).getByTestId('task.children.link')).toHaveAttribute('href', `/o/${t.org}/t/${child(1)}`);
    expect(within(first).getByRole('img', { name: 'Type: Sub-task' })).toBeInTheDocument();
    expect(within(first).getByTestId('task.children.status')).toHaveTextContent('Completed');
    expect(within(first).getByTestId('task.children.avatar')).toBeInTheDocument();
    // a reader moves nothing
    expect(screen.queryByTestId('task.children.up')).toBeNull();
    const asked = new URL(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)[0]!.target, 'https://x');
    expect(asked.searchParams.get('order')).toBe('rank');
    expect(asked.searchParams.get('limit')).toBe('10');
    expect(within(items()[2]!).getByTestId('task.children.link')).toHaveTextContent('SEC-102 Loading title …');
    // ten at most: no link to the full list
    expect(screen.queryByTestId('task.children.all')).toBeNull();
  });

  it('shows the first ten and links to the full list with the hub count', async () => {
    const { t, row } = await world(12);
    mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(items()).toHaveLength(10));
    const all = screen.getByTestId('task.children.all');
    expect(all).toHaveTextContent('Show all 12 children');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/children`);
  });

  it('says what to do where there are none, and shows nothing for a sub-task', async () => {
    const { t, row } = await world(0);
    const view = mountWork(t, <TaskChildren row={row} writer directory={EMPTY_DIRECTORY} />);
    expect(await screen.findByTestId('task.children.empty')).toHaveTextContent('No children yet.');
    expect(screen.queryByTestId('task.children.progress-all')).toBeNull();
    view.unmount();
    const before = t.client.calls.length;
    mountWork(t, <TaskChildren row={{ ...row, issue_type: 'subtask' }} writer directory={EMPTY_DIRECTORY} />);
    expect(screen.queryByTestId('task.children')).toBeNull();
    expect(t.client.calls.length).toBe(before);
  });

  it('shows no progress for a per-reader object without children (a hub before them)', async () => {
    const { t, row } = await world(1);
    putReaders(t.store, [{ task_id: TASK }]);
    mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(items()).toHaveLength(1));
    expect(screen.queryByTestId('task.children.progress-all')).toBeNull();
    expect(screen.queryByTestId('task.children.all')).toBeNull();
  });

  it('says a failed read and reads again', async () => {
    const { t, row } = await world(2);
    let fail = true;
    const answer = t.client.routes.get(`GET /v1/workgroups/${t.wg}/tasks`)!;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (body, target) => {
      if (fail) throw new HubError('unavailable', 503);
      return answer(body, target);
    });
    mountWork(t, <TaskChildren row={row} writer directory={EMPTY_DIRECTORY} />);
    expect(await screen.findByTestId('task.children.failed')).toHaveTextContent('The children could not be read');
    fail = false;
    fireEvent.click(screen.getByTestId('task.children.retry'));
    await waitFor(() => expect(items()).toHaveLength(2));
  });

  it('reads the list again when the hub count changes, not at its first answer', async () => {
    const { t, row } = await world(2);
    t.store.update('readers', () => ({ byTask: {}, stale: {} }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: row,
      sessions: [],
      reader: { task_id: TASK, children: { total: 2, todo: 1, inProgress: 0, completed: 1 } },
    }));
    mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(screen.getByTestId('task.children.progress-all')).toBeInTheDocument());
    await waitFor(() => expect(items()).toHaveLength(2));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(1);
    act(() => counts(t, 2, 2));
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(2));
  });
});

describe('a move of a child by anchor', () => {
  it('moves a child up and down, pending until the hub answers, the focus on its control at the new place', async () => {
    const { t, row, rows } = await world(3);
    const answer = held<unknown>();
    t.client.on('POST /v1/tasks/rank', () => answer.promise);
    mountWork(t, <TaskChildren row={row} writer directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(items()).toHaveLength(3));
    const ups = screen.getAllByTestId('task.children.up');
    const downs = screen.getAllByTestId('task.children.down');
    // the first child goes no higher, the last no lower
    expect(ups[0]).toHaveAttribute('aria-disabled', 'true');
    expect(downs[2]).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(ups[0]!);
    fireEvent.click(downs[2]!);
    expect(t.client.of('POST /v1/tasks/rank')).toHaveLength(0);
    expect(ups[1]).toHaveAccessibleName('Move SEC-101 Child 2 up');
    ups[1]!.focus();
    fireEvent.click(ups[1]!);
    expect(t.client.of('POST /v1/tasks/rank')[0]!.body).toEqual({ task_ids: [child(2)], before_task_id: child(1) });
    expect(within(items()[1]!).getByTestId('task.children.pending')).toBeInTheDocument();
    // one move at a time
    fireEvent.click(downs[0]!);
    expect(t.client.of('POST /v1/tasks/rank')).toHaveLength(1);
    // the hub's order: the second child first now
    // the focus leaves meanwhile (to the body): the arrow takes it again at the child's new place
    (document.activeElement as HTMLElement).blur();
    const order = [rows[1]!, rows[0]!, rows[2]!];
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: order, next_before: null }));
    await act(async () => answer.resolve({ tasks: [rows[1]] }));
    await waitFor(() => expect(items()[0]).toHaveAttribute('data-task', child(2)));
    await waitFor(() => expect(within(items()[0]!).getByTestId('task.children.up')).toHaveFocus());
    expect(screen.getByTestId('task.children.live')).toHaveTextContent('SEC-101 Child 2 moved.');
    // down: after the next child
    t.client.on('POST /v1/tasks/rank', () => ({ tasks: [rows[1]] }));
    fireEvent.click(within(items()[0]!).getByTestId('task.children.down'));
    expect(t.client.of('POST /v1/tasks/rank').at(-1)!.body).toEqual({ task_ids: [child(2)], after_task_id: child(1) });
  });

  it('says a refused move and gives the focus to the list on dismissal', async () => {
    const { t, row } = await world(2);
    t.client.on('POST /v1/tasks/rank', () => {
      throw new HubError('conflict', 409, { reason: 'rank' });
    });
    mountWork(t, <TaskChildren row={row} writer directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(items()).toHaveLength(2));
    fireEvent.click(screen.getAllByTestId('task.children.down')[0]!);
    const refused = await screen.findByTestId('task.children.refused');
    expect(refused).toHaveTextContent('SEC-100 Child 1 was not moved. Look at the children again and try once more.');
    expect(screen.queryByRole('alert')).toBeNull();
    fireEvent.click(within(refused).getByTestId('task.children.refused.dismiss'));
    expect(screen.queryByTestId('task.children.refused')).toBeNull();
    expect(screen.getAllByTestId('task.children.link')[0]).toHaveFocus();
  });
});

function mountPage(t: WorkWorld, path = `/o/${t.org}/t/${TASK}/children`) {
  const router = createMemoryRouter(
    [
      { path: '/o/:org/t/:task/children', element: <ChildrenScreen /> },
      { path: '*', element: <p>elsewhere</p> },
    ],
    { initialEntries: [path] },
  );
  render(
    <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

describe('the full list of the children', () => {
  it('lists every child the hub answers in pages, with the way back, a search and an order', async () => {
    const { t } = await world(205);
    mountPage(t);
    await waitFor(() =>
      expect(screen.getByTestId('task.children.page.title')).toHaveTextContent('Children of #9 Fix the login'),
    );
    expect(screen.getByTestId('task.children.page.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    await waitFor(() => expect(screen.getAllByTestId('task.children.item').length).toBeGreaterThan(0));
    const first = new URL(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)[0]!.target, 'https://x');
    expect(first.searchParams.get('limit')).toBe('200');
    // more than one page: at the end of the window "Load more" reads the next by the cursor
    for (let step = 0; step < 20 && screen.queryByTestId(/load-more$/) === null; step += 1) {
      fireEvent.click(screen.getByTestId(/\.older$/));
    }
    fireEvent.click(screen.getByTestId(/load-more$/));
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(2));
    const second = new URL(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)[1]!.target, 'https://x');
    expect(second.searchParams.get('before')).toBe(child(200));
  });

  it('searches by key and title and orders by status', async () => {
    const { t } = await world(3);
    const router = mountPage(t);
    await waitFor(() => expect(screen.getAllByTestId('task.children.item')).toHaveLength(3));
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}/children#q=SEC-102`));
    await waitFor(() => expect(screen.getAllByTestId('task.children.item')).toHaveLength(1));
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}/children?sort=status`));
    await waitFor(() => expect(screen.getAllByTestId('task.children.item')).toHaveLength(3));
    expect(screen.getAllByTestId('task.children.item').at(-1)).toHaveAttribute('data-task', child(1));
  });

  it('reads the task first when the store does not hold it, and says a failed read', async () => {
    const { t, row } = await world(0);
    t.store.update('tasks', (state) => ({ ...state, tasks: {} }));
    const answer = held<unknown>();
    t.client.on(`GET /v1/tasks/${TASK}`, () => answer.promise);
    mountPage(t);
    expect(screen.getByTestId('task.children.page.loading')).toBeInTheDocument();
    await act(async () => answer.resolve({ task: row, sessions: [] }));
    await waitFor(() => expect(screen.getByTestId('task.children.page.count')).toHaveAttribute('data-count', '0'));
    cleanup();
    const other = await world(0);
    other.t.store.update('tasks', (state) => ({ ...state, tasks: {} }));
    let fail = true;
    other.t.client.on(`GET /v1/tasks/${TASK}`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { task: other.row, sessions: [] };
    });
    mountPage(other.t);
    expect(await screen.findByTestId('task.children.page.error')).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByTestId('load-error.retry'));
    await waitFor(() => expect(screen.getByTestId('task.children.page.count')).toHaveAttribute('data-count', '0'));
  });

  it('says a failed read of the list', async () => {
    const { t } = await world(2);
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    mountPage(t);
    expect(await screen.findByTestId('task.children.page.failed')).toHaveTextContent('could not be read');
    expect(screen.getByTestId('task.children.page.empty')).toHaveAttribute('data-state', 'error');
  });
});
