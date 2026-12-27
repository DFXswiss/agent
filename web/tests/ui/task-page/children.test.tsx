// U-WEB-task-children (ADR-906 sections 2, 3 and 10; WM-08): the children of a task by rank with their progress from
// the per-reader object, the first ten on the page and the rest on the sub-page, moves by anchor pending until the hub
// answers with the focus on the moved child's control, and the full list with its search, order and further pages.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { putReaders } from '../../../src/core/store/slices/readers';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import type { WorkRow } from '../../../src/core/work/naming';
import { FOLLOW_POLL_MS } from '../../../src/core/work/follow';
import { EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import { I18nProvider } from '../../../src/ui/i18n';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { ChildrenScreen } from '../../../src/ui/screens/task/work/ChildrenScreen';
import { TaskChildren } from '../../../src/ui/screens/task/work/TaskChildren';
import { TOPIC } from '../../core/work/fixtures';
import { taskRow } from '../../core/tasks/world';
import { mountWork, workWorld, type WorkWorld } from '../work/world';
import { heard, held, named, stored, TASK, titled } from './kit';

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
  // no sub-task follows the task: the line of the follow shows nothing
  t.client.on(`GET /v1/tasks/${TASK}/follow`, () => ({ task_id: TASK, follow: null }));
  return { t, row, rows };
}

const items = () => screen.getAllByTestId('task.children.item');

describe('the children on the task page', () => {
  it('lists the children by rank with the shared parts and the hub progress', async () => {
    const { t, row } = await world(3);
    mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    expect(screen.getByTestId('task.children.loading')).toHaveTextContent('Loading the children …');
    // the space of the three rows the hub counted is kept while they are read (the page below does not jump)
    expect(screen.getAllByTestId('task.children.skeleton.row')).toHaveLength(3);
    // each row wraps as a child's row does: a reader's row has no arrows, so its parts are narrower than a writer's
    expect(screen.getAllByTestId('task.children.skeleton.row')[0]).toHaveClass('flex-wrap');
    expect(screen.getAllByTestId('task.children.skeleton.parts')[0]).toHaveClass('w-36');
    expect(screen.getByTestId('task.children.loading')).toHaveClass('sr-only');
    await waitFor(() => expect(items()).toHaveLength(3));
    expect(screen.queryByTestId('task.children.skeleton')).toBeNull();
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
    expect(await screen.findByTestId('task.children.empty')).toHaveTextContent(
      'No children yet: open a task one level below',
    );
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
    // a retry that fails again keeps the button and its focus
    const retry = screen.getByTestId('task.children.retry');
    retry.focus();
    fireEvent.click(retry);
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(2));
    await act(async () => undefined);
    expect(screen.getByTestId('task.children.retry')).toHaveFocus();
    // read: the button goes, and its focus goes to the section, never the body
    fail = false;
    fireEvent.click(screen.getByTestId('task.children.retry'));
    await waitFor(() => expect(items()).toHaveLength(2));
    expect(screen.getByTestId('task.children')).toHaveFocus();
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
    // a writer's rows have the arrows: their space while read is wider
    expect(screen.getAllByTestId('task.children.skeleton.parts')[0]).toHaveClass('w-64');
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

  it('keeps a move pending until the list read again shows the hub order, and says it moved only then', async () => {
    const { t, row, rows } = await world(2);
    t.client.on('POST /v1/tasks/rank', () => ({ tasks: [rows[1]] }));
    mountWork(t, <TaskChildren row={row} writer directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(items()).toHaveLength(2));
    // the hub accepted the move; its new order is read again and held
    const reread = held<unknown>();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => reread.promise);
    fireEvent.click(within(items()[1]!).getByTestId('task.children.up'));
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(2));
    await act(async () => undefined);
    expect(within(items()[1]!).getByTestId('task.children.pending')).toBeInTheDocument();
    expect(screen.getByTestId('task.children.live')).not.toHaveTextContent('moved.');
    await act(async () => reread.resolve({ tasks: [rows[1], rows[0]], next_before: null }));
    await waitFor(() => expect(screen.getByTestId('task.children.live')).toHaveTextContent('SEC-101 Child 2 moved.'));
    expect(items()[0]).toHaveAttribute('data-task', child(2));
    expect(screen.queryByTestId('task.children.pending')).toBeNull();
  });

  it('says a refused move and gives the focus back to the arrow it came from on dismissal', async () => {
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
    // the person moved on to the note's "Dismiss"
    const dismiss = within(refused).getByTestId('task.children.refused.dismiss');
    dismiss.focus();
    fireEvent.click(dismiss);
    expect(screen.queryByTestId('task.children.refused')).toBeNull();
    const arrow = within(items()[0]!).getByTestId('task.children.down');
    expect(arrow).toHaveAttribute('data-task', child(1));
    expect(arrow).toHaveFocus();
  });

  it('says each move, also the same child moved the same way twice: pending, then moved, each time', async () => {
    const { t, row, rows } = await world(3);
    t.client.on('POST /v1/tasks/rank', () => ({ tasks: [rows[0]] }));
    mountWork(t, <TaskChildren row={row} writer directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(items()).toHaveLength(3));
    const said = heard(screen.getByTestId('task.children.live'));
    for (let round = 0; round < 2; round += 1) {
      fireEvent.click(within(items()[0]!).getByTestId('task.children.down'));
      await waitFor(() => expect(t.client.of('POST /v1/tasks/rank')).toHaveLength(round + 1));
      await waitFor(() => expect(screen.queryByTestId('task.children.pending')).toBeNull());
    }
    await waitFor(() => expect(said.texts).toHaveLength(4));
    said.stop();
    expect(said.texts).toEqual([
      'SEC-100 Child 1 is being moved, waiting for confirmation.',
      'SEC-100 Child 1 moved.',
      'SEC-100 Child 1 is being moved, waiting for confirmation.',
      'SEC-100 Child 1 moved.',
    ]);
  });

  it('says a failed move as a failure with its reason, not as the hub refusing the place', async () => {
    const { t, row } = await world(2);
    t.client.on('POST /v1/tasks/rank', () => {
      throw new HubError('unavailable', 503);
    });
    mountWork(t, <TaskChildren row={row} writer directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(items()).toHaveLength(2));
    fireEvent.click(screen.getAllByTestId('task.children.down')[0]!);
    const note = await screen.findByTestId('task.children.refused');
    expect(note).toHaveTextContent('SEC-100 Child 1 could not be moved:');
    expect(note).not.toHaveTextContent('was not moved. Look at the children again');
    expect(note).toHaveAttribute('data-reason', 'unavailable');
  });

  it('gives the focus to the first child on dismissal when the moved child is no longer listed', async () => {
    const { t, row, rows } = await world(2);
    t.client.on('POST /v1/tasks/rank', () => {
      // meanwhile the child left the task: the list read again names only the other one
      t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [rows[1]], next_before: null }));
      throw new HubError('conflict', 409, { reason: 'rank' });
    });
    mountWork(t, <TaskChildren row={row} writer directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(items()).toHaveLength(2));
    fireEvent.click(screen.getAllByTestId('task.children.down')[0]!);
    const refused = await screen.findByTestId('task.children.refused');
    await waitFor(() => expect(items()).toHaveLength(1));
    fireEvent.click(within(refused).getByTestId('task.children.refused.dismiss'));
    expect(within(items()[0]!).getByTestId('task.children.link')).toHaveFocus();
  });

  it('gives the focus to the section on dismissal when no child is listed any more, never to the body', async () => {
    const { t, row } = await world(2);
    t.client.on('POST /v1/tasks/rank', () => {
      // meanwhile both children left the task: the list read again names none
      t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
      throw new HubError('conflict', 409, { reason: 'rank' });
    });
    mountWork(t, <TaskChildren row={row} writer directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(items()).toHaveLength(2));
    fireEvent.click(screen.getAllByTestId('task.children.down')[0]!);
    const refused = await screen.findByTestId('task.children.refused');
    expect(await screen.findByTestId('task.children.empty')).toBeInTheDocument();
    fireEvent.click(within(refused).getByTestId('task.children.refused.dismiss'));
    expect(screen.getByTestId('task.children')).toHaveFocus();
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

  it('reads a further page that failed again with "Load more", and offers the order by status only once all are read', async () => {
    const { t, rows } = await world(205);
    const answer = t.client.routes.get(`GET /v1/workgroups/${t.wg}/tasks`)!;
    let failures = 0;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (body, target) => {
      if (new URL(target, 'https://x').searchParams.has('before') && failures === 0) {
        failures += 1;
        throw new HubError('unavailable', 503);
      }
      return answer(body, target);
    });
    mountPage(t);
    await waitFor(() => expect(screen.getAllByTestId('task.children.item').length).toBeGreaterThan(0));
    // the first page only: no order of the whole list by status yet
    const options = () =>
      [...screen.getByTestId('task.children.page.sort').querySelectorAll('option')].map((o) => o.value);
    expect(options()).toEqual(['rank']);
    for (let step = 0; step < 20 && screen.queryByTestId(/load-more$/) === null; step += 1) {
      fireEvent.click(screen.getByTestId(/\.older$/));
    }
    fireEvent.click(screen.getByTestId(/load-more$/));
    // the further page failed: said above the list, the rows read stay, "Load more" is offered again (not "Loading")
    expect(await screen.findByTestId('task.children.page.failed')).toHaveTextContent('could not be read');
    expect(screen.getByTestId('task.children.page.failed')).toHaveAttribute('role', 'alert');
    const more = await screen.findByTestId(/load-more$/);
    expect(more).not.toBeDisabled();
    expect(more).toHaveTextContent('Load more');
    fireEvent.click(more);
    await waitFor(() => expect(screen.queryByTestId('task.children.page.failed')).toBeNull());
    const reads = t.client.of(`GET /v1/workgroups/${t.wg}/tasks`);
    expect(reads).toHaveLength(3);
    // the same page again: the cursor of the failed read
    expect(new URL(reads[2]!.target, 'https://x').searchParams.get('before')).toBe(rows[199]!.task_id);
    await waitFor(() => expect(options()).toEqual(['rank', 'status']));
    expect(screen.queryByTestId(/load-more$/)).toBeNull();
  });

  it('shows each child on one line: the row of the task page in a flex row', async () => {
    const { t } = await world(2);
    mountPage(t);
    await waitFor(() => expect(screen.getAllByTestId('task.children.page.row')).toHaveLength(2));
    for (const line of screen.getAllByTestId('task.children.page.row')) {
      expect(line).toHaveClass('flex', 'min-w-0', 'flex-wrap', 'items-center');
      expect(within(line).getByTestId('task.children.link').parentElement).toBe(line);
      expect(within(line).getByTestId('task.children.type').closest('[data-testid="task.children.page.row"]')).toBe(
        line,
      );
    }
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

  it('says a failed first read with "Try again", never that there are no children', async () => {
    const { t } = await world(2);
    const answer = t.client.routes.get(`GET /v1/workgroups/${t.wg}/tasks`)!;
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (body, target) => {
      if (fail) throw new HubError('unavailable', 503);
      return answer(body, target);
    });
    mountPage(t);
    expect(await screen.findByTestId('task.children.page.failed')).toHaveTextContent('could not be read');
    expect(screen.queryByTestId('task.children.page.empty')).toBeNull();
    expect(screen.queryByText(/No children yet/)).toBeNull();
    expect(screen.queryByTestId('task.children.page.count')).toBeNull();
    fail = false;
    const retry = screen.getByTestId('task.children.page.retry');
    retry.focus();
    fireEvent.click(retry);
    expect(screen.getByTestId('task.children.page.empty')).toHaveAttribute('data-state', 'loading');
    // the button went: its focus waits on the page's search field, never the body
    const field = screen.getByRole('searchbox');
    expect(field).toHaveFocus();
    await waitFor(() => expect(screen.getAllByTestId('task.children.item')).toHaveLength(2));
    expect(screen.queryByTestId('task.children.page.failed')).toBeNull();
    expect(field).toHaveFocus();
    // no empty introduction stands above the list
    expect(screen.queryByTestId('task.children.page.intro')).toBeNull();
  });
});

describe('the sub-tasks that follow a moved task (inventory V39)', () => {
  const follow = (fields: Record<string, unknown>) => ({
    task_id: TASK,
    follow: {
      state: 'running',
      topic_id: TOPIC,
      requested_at: '2026-12-22T12:00:00.000Z',
      finished_at: null,
      attempts: 0,
      reason: null,
      subtasks: 1200,
      pending: 1100,
      ...fields,
    },
  });

  afterEach(() => vi.useRealTimers());

  it('says calmly how many are still to go, reads again while they follow and says nothing once done', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { t, row } = await world(2);
    const answers = [follow({}), follow({ pending: 3 }), follow({ state: 'done', pending: 0 })];
    t.client.on(`GET /v1/tasks/${TASK}/follow`, () => answers.shift()!);
    mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    const line = await screen.findByTestId('task.children.follow');
    expect(line).toHaveAttribute('data-state', 'running');
    expect(line).toHaveAttribute('role', 'status');
    expect(line).toHaveTextContent("The sub-tasks are being moved to this task's topic: 1,100 of 1,200 still to go.");
    await act(() => vi.advanceTimersByTimeAsync(FOLLOW_POLL_MS));
    await waitFor(() => expect(screen.getByTestId('task.children.follow')).toHaveTextContent('3 of 1,200'));
    await act(() => vi.advanceTimersByTimeAsync(FOLLOW_POLL_MS));
    await waitFor(() => expect(screen.queryByTestId('task.children.follow')).toBeNull());
    expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(3);
    // ended: no further read
    await act(() => vi.advanceTimersByTimeAsync(FOLLOW_POLL_MS * 3));
    expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(3);
  });

  it('shows nothing while only the frames of the sub-tasks follow (a move under another epic)', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { t, row } = await world(1);
    const answers = [follow({ pending: 0 }), follow({ state: 'done', pending: 0 })];
    t.client.on(`GET /v1/tasks/${TASK}/follow`, () => answers.shift()!);
    mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(1));
    expect(screen.queryByTestId('task.children.follow')).toBeNull();
    // still running: read again until it ended
    await act(() => vi.advanceTimersByTimeAsync(FOLLOW_POLL_MS));
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(2));
    expect(screen.queryByTestId('task.children.follow')).toBeNull();
  });

  it('says how many stayed behind and why, in both languages', async () => {
    for (const [reason, words] of [
      ['keys_exhausted', 'the topic has no key numbers left for them.'],
      ['attempts_exhausted', 'the hub could not write them.'],
    ] as const) {
      const { t, row } = await world(1);
      t.client.on(`GET /v1/tasks/${TASK}/follow`, () => follow({ state: 'failed', reason, pending: 2 }));
      const view = mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
      const line = await screen.findByTestId('task.children.follow');
      expect(line).toHaveAttribute('data-state', 'failed');
      expect(line).toHaveTextContent(
        `2 sub-tasks could not be moved to this task's topic: ${words} Moving the task again tries once more.`,
      );
      view.unmount();
    }
    // a failed follow whose sub-tasks were each written to the task's topic since has nobody left behind: no line
    for (const reason of ['keys_exhausted', 'attempts_exhausted'] as const) {
      const { t, row } = await world(1);
      t.client.on(`GET /v1/tasks/${TASK}/follow`, () => follow({ state: 'failed', reason, pending: 0 }));
      const view = mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
      await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(1));
      expect(screen.queryByTestId('task.children.follow')).toBeNull();
      view.unmount();
    }
    // a follow said done while sub-tasks are without the task's topic: they are never hidden, in both languages
    for (const [locale, words] of [
      ['en', "2 of 5 sub-tasks do not have this task's topic. Moving the task again moves them."],
      [
        'de',
        '2 von 5 Unter-Tasks haben nicht das Thema dieses Tasks. Wird der Task noch einmal verschoben, folgen sie ihm.',
      ],
    ] as const) {
      const { t, row } = await world(1);
      t.client.on(`GET /v1/tasks/${TASK}/follow`, () => follow({ state: 'done', subtasks: 5, pending: 2 }));
      const view = mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />, { locale });
      const line = await screen.findByTestId('task.children.follow');
      expect(line).toHaveAttribute('data-state', 'left');
      expect(line).toHaveTextContent(words);
      view.unmount();
    }
    const { t, row } = await world(1);
    t.client.on(`GET /v1/tasks/${TASK}/follow`, () => follow({ subtasks: 5, pending: 3 }));
    mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />, { locale: 'de' });
    expect(await screen.findByTestId('task.children.follow')).toHaveTextContent(
      'Die Unter-Tasks werden ins Thema dieses Tasks verschoben: noch 3 von 5.',
    );
  });

  it('reads again after a move of the task, and shows nothing for a failed or malformed read', async () => {
    const { t, row } = await world(1);
    let answer: () => unknown = () => {
      throw new HubError('unavailable', 503);
    };
    t.client.on(`GET /v1/tasks/${TASK}/follow`, () => answer());
    const view = mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(1));
    expect(screen.queryByTestId('task.children.follow')).toBeNull();
    // the task moved to another topic: read again; a failed follow without its reason is no answer of the hub
    answer = () => follow({ state: 'failed', reason: null });
    const moved = '0190f000-0000-7000-8000-00000000aaaa';
    view.update(<TaskChildren row={{ ...row, topic_id: moved }} writer={false} directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(2));
    expect(screen.queryByTestId('task.children.follow')).toBeNull();
    answer = () => follow({});
    view.update(<TaskChildren row={{ ...row, topic_id: null }} writer={false} directory={EMPTY_DIRECTORY} />);
    expect(await screen.findByTestId('task.children.follow')).toHaveAttribute('data-state', 'running');
    // a page that went: an answer, or a failure, that comes after it changes nothing
    for (const settle of ['resolve', 'reject'] as const) {
      const late = held<unknown>();
      answer = () => late.promise;
      const calls = t.client.of(`GET /v1/tasks/${TASK}/follow`).length;
      const shown = mountWork(t, <TaskChildren row={row} writer={false} directory={EMPTY_DIRECTORY} />);
      await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(calls + 1));
      shown.unmount();
      if (settle === 'resolve') late.resolve(follow({ pending: 1 }));
      else late.reject(new HubError('unavailable', 503));
      await act(() => late.promise.catch(() => undefined));
    }
    view.unmount();
  });

  const failed = (fields: Record<string, unknown> = {}) =>
    follow({ state: 'failed', reason: 'attempts_exhausted', finished_at: '2026-12-22T12:00:16.000Z', ...fields });
  const RETRY = `POST /v1/tasks/${TASK}/follow/retry`;
  const NAME = "Try again to move the sub-tasks to this task's topic";

  it('gives a writer "Try again" on a failed follow, waits while it is sent and follows the hub\'s answer', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { t, row } = await world(1);
    const reads = [failed({ pending: 2 }), follow({ pending: 1 }), follow({ state: 'done', pending: 0 })];
    t.client.on(`GET /v1/tasks/${TASK}/follow`, () => reads.shift()!);
    const sent = held<unknown>();
    t.client.on(RETRY, () => sent.promise);
    mountWork(t, <TaskChildren row={row} writer={true} directory={EMPTY_DIRECTORY} />);
    const button = await screen.findByRole('button', { name: NAME });
    expect(button).toHaveTextContent('Try again');
    expect(button).toHaveAttribute('data-testid', 'task.children.follow-retry');
    expect(screen.getByTestId('task.children.follow')).toHaveAttribute('data-state', 'failed');
    fireEvent.click(button);
    // waiting for the hub: a second click sends nothing
    expect(button).toHaveAttribute('aria-disabled', 'true');
    expect(button).toHaveAttribute('aria-busy', 'true');
    fireEvent.click(button);
    expect(t.client.of(RETRY)).toHaveLength(1);
    sent.resolve(follow({ pending: 2 }));
    await waitFor(() => expect(screen.getByTestId('task.children.follow')).toHaveAttribute('data-state', 'running'));
    expect(screen.queryByTestId('task.children.follow-retry')).toBeNull();
    // the focus went from the button that left to the line that replaced it
    expect(document.activeElement).toBe(screen.getByTestId('task.children.follow'));
    // read again while it runs, until it ended
    await waitFor(() => expect(screen.getByTestId('task.children.follow')).toHaveTextContent('1 of 1,200'));
    await act(() => vi.advanceTimersByTimeAsync(FOLLOW_POLL_MS));
    await waitFor(() => expect(screen.queryByTestId('task.children.follow')).toBeNull());
    expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(3);
    expect(t.client.of(RETRY)).toHaveLength(1);
  });

  it('keeps the focus off the body when the line it went to leaves with the follow done (06-web.md)', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { t, row } = await world(1);
    const reads = [failed({ pending: 2 }), follow({ pending: 2 }), follow({ state: 'done', pending: 0 })];
    t.client.on(`GET /v1/tasks/${TASK}/follow`, () => reads.shift()!);
    t.client.on(RETRY, () => follow({ pending: 2 }));
    mountWork(t, <TaskChildren row={row} writer={true} directory={EMPTY_DIRECTORY} />);
    const button = await screen.findByRole('button', { name: NAME });
    button.focus();
    fireEvent.click(button);
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('task.children.follow')));
    await act(() => vi.advanceTimersByTimeAsync(FOLLOW_POLL_MS));
    await waitFor(() => expect(screen.queryByTestId('task.children.follow')).toBeNull());
    // the line left with the focus: the children's section, which stays, takes it - never the body
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('task.children')));
    expect(document.activeElement).not.toBe(document.body);
  });

  it('keeps the focus off the body when the retry ends the follow at once', async () => {
    const { t, row } = await world(1);
    t.client.on(`GET /v1/tasks/${TASK}/follow`, () => failed({ pending: 2 }));
    t.client.on(RETRY, () => follow({ state: 'done', pending: 0 }));
    mountWork(t, <TaskChildren row={row} writer={true} directory={EMPTY_DIRECTORY} />);
    const button = await screen.findByRole('button', { name: NAME });
    button.focus();
    fireEvent.click(button);
    await waitFor(() => expect(screen.queryByTestId('task.children.follow')).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('task.children')));
  });

  it('never takes a focus the person moved elsewhere meanwhile', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { t, row } = await world(1);
    const reads = [failed({ pending: 2 }), follow({ pending: 2 }), follow({ state: 'done', pending: 0 })];
    t.client.on(`GET /v1/tasks/${TASK}/follow`, () => reads.shift()!);
    const sent = held<unknown>();
    t.client.on(RETRY, () => sent.promise);
    mountWork(t, <TaskChildren row={row} writer={true} directory={EMPTY_DIRECTORY} />);
    const button = await screen.findByRole('button', { name: NAME });
    button.focus();
    fireEvent.click(button);
    // while the retry is sent the person goes on to a child
    const link = (await screen.findAllByTestId('task.children.link'))[0]!;
    link.focus();
    sent.resolve(follow({ pending: 2 }));
    await waitFor(() => expect(screen.getByTestId('task.children.follow')).toHaveAttribute('data-state', 'running'));
    expect(document.activeElement).toBe(link);
    // the line leaves without the focus: it stays with the child
    await act(() => vi.advanceTimersByTimeAsync(FOLLOW_POLL_MS));
    await waitFor(() => expect(screen.queryByTestId('task.children.follow')).toBeNull());
    await act(() => vi.advanceTimersByTimeAsync(10));
    expect(document.activeElement).toBe(link);
  });

  it('offers no "Try again" to a reader, nor while the follow runs, is done or left nobody behind', async () => {
    for (const [writer, answer] of [
      [false, failed({ pending: 2 })],
      [true, follow({})],
      [true, follow({ state: 'done', subtasks: 5, pending: 2 })],
      [true, failed({ pending: 0 })],
    ] as const) {
      const { t, row } = await world(1);
      t.client.on(`GET /v1/tasks/${TASK}/follow`, () => answer);
      const view = mountWork(t, <TaskChildren row={row} writer={writer} directory={EMPTY_DIRECTORY} />);
      await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(1));
      expect(screen.queryByRole('button', { name: NAME })).toBeNull();
      view.unmount();
    }
  });

  it('says a refusal beside the line and reads the follow again, in both languages', async () => {
    for (const [locale, refusal, words] of [
      [
        'en',
        new HubError('conflict', 409, { reason: 'follow_not_failed' }),
        'The follow did not fail any more: the hub is moving the sub-tasks already, or nothing is left to move.',
      ],
      [
        'de',
        new HubError('conflict', 409, { reason: 'follow_not_failed' }),
        'Das Verschieben ist nicht mehr fehlgeschlagen: Der Hub verschiebt die Unter-Tasks schon, oder es ist nichts mehr zu verschieben.',
      ],
      ['en', new HubError('forbidden', 403), 'The sub-tasks could not be moved again: '],
      [
        'de',
        new HubError('conflict', 409, { reason: 'hierarchy' }),
        'Die Unter-Tasks konnten nicht erneut verschoben werden: ',
      ],
    ] as const) {
      const { t, row } = await world(1);
      t.client.on(`GET /v1/tasks/${TASK}/follow`, () => failed({ pending: 2 }));
      t.client.on(RETRY, () => {
        throw refusal;
      });
      const view = mountWork(t, <TaskChildren row={row} writer={true} directory={EMPTY_DIRECTORY} />, { locale });
      const button = await screen.findByTestId('task.children.follow-retry');
      expect(button).toHaveTextContent(locale === 'de' ? 'Erneut versuchen' : 'Try again');
      fireEvent.click(button);
      const said = await screen.findByTestId('task.children.follow-retry-refused');
      expect(said).toHaveAttribute('role', 'alert');
      expect(said.textContent).toContain(words);
      // the follow is read again (here: still failed), and the button is there to try once more
      await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(2));
      expect(screen.getByTestId('task.children.follow-retry')).not.toHaveAttribute('aria-disabled');
      view.unmount();
    }
  });

  it('keeps a refusal in sight when the follow read again shows no line', async () => {
    const { t, row } = await world(1);
    const reads = [failed({ pending: 2 }), follow({ state: 'done', pending: 0 })];
    t.client.on(`GET /v1/tasks/${TASK}/follow`, () => reads.shift()!);
    t.client.on(RETRY, () => {
      throw new HubError('conflict', 409, { reason: 'follow_not_failed' });
    });
    mountWork(t, <TaskChildren row={row} writer={true} directory={EMPTY_DIRECTORY} />);
    fireEvent.click(await screen.findByTestId('task.children.follow-retry'));
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(2));
    await waitFor(() => expect(screen.queryByTestId('task.children.follow')).toBeNull());
    expect(screen.getByTestId('task.children.follow-retry-refused')).toBeInTheDocument();
  });

  it('a retry answered after the page went changes nothing', async () => {
    for (const settle of ['resolve', 'reject'] as const) {
      const { t, row } = await world(1);
      t.client.on(`GET /v1/tasks/${TASK}/follow`, () => failed({ pending: 2 }));
      const late = held<unknown>();
      t.client.on(RETRY, () => late.promise);
      const view = mountWork(t, <TaskChildren row={row} writer={true} directory={EMPTY_DIRECTORY} />);
      fireEvent.click(await screen.findByTestId('task.children.follow-retry'));
      await waitFor(() => expect(t.client.of(RETRY)).toHaveLength(1));
      view.unmount();
      if (settle === 'resolve') late.resolve(follow({ pending: 2 }));
      else late.reject(new HubError('unavailable', 503));
      await act(() => late.promise.catch(() => undefined));
      expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(1);
    }
  });

  it('ends a follow with nothing left at once: no line, no further read', async () => {
    const { t, row } = await world(1);
    t.client.on(`GET /v1/tasks/${TASK}/follow`, () => failed({ pending: 2 }));
    t.client.on(RETRY, () => follow({ state: 'done', pending: 0 }));
    mountWork(t, <TaskChildren row={row} writer={true} directory={EMPTY_DIRECTORY} />);
    fireEvent.click(await screen.findByTestId('task.children.follow-retry'));
    await waitFor(() => expect(screen.queryByTestId('task.children.follow')).toBeNull());
    expect(t.client.of(`GET /v1/tasks/${TASK}/follow`)).toHaveLength(1);
    expect(screen.queryByTestId('task.children.follow-retry-refused')).toBeNull();
  });
});
