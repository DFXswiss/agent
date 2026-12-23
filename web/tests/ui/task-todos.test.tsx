// The to-do list of a task in jsdom (docs/platform/pull-request-records.md, "The to-do list of a task";
// `ui/records/TaskTodos.tsx`, `TodoList.tsx`) against a scripted hub in the concept's "Shapes" (DFXswiss/agent#2291,
// which builds the routes, has no contract yet; the pages are named like the records' of #2293, `before` and `next`):
// nothing is rendered or read while the hub has `task_todos` off; on, the list with its texts taken from the
// workgroup's events, its states in words, at most ten rows on the page and the rest on request, "Load more" with the
// hub's `next`, and the actions of a person by the rights of the concept's table - add, done with a pull request and
// its head, drop behind a confirmation -, none for a reader.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { pullPath } from '../../src/core/records/api';
import { TASK_TODO } from '../../src/core/records/sealed';
import { TaskTodos } from '../../src/ui/records/TaskTodos';
import {
  AT,
  eventsRoute,
  HEAD,
  NO_EVENTS,
  NUMBER,
  pullAnswer,
  putTodoText,
  REPO,
  reviewTodo,
  TASK,
  TODO1,
  TODO2,
  todoRow,
} from '../core/records/fixtures';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const TODOS = `GET /v1/tasks/${TASK}/todos`;

function feature(t: TaskWorld, on: boolean) {
  act(() =>
    t.store.update('config', (config) => ({
      ...config,
      config: { ...config.config, features: { task_todos: on } } as never,
    })),
  );
}

function show(t: TaskWorld, writer = true, locale: 'en' | 'de' = 'en') {
  t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
  mount(
    t,
    [{ path: '/o/:org/t/:task', element: <TaskTodos org={t.org} wg={t.wg} task={TASK} writer={writer} /> }],
    `/o/${t.org}/t/${TASK}`,
    locale,
  );
}

/** The to-dos as the hub answers them, their texts as the event reader holds them. */
function serve(t: TaskWorld, todos: unknown[], extra: Record<string, unknown> = {}) {
  for (const todo of todos as { id: string }[]) putTodoText(t, todo.id, `Text ${todo.id.slice(-2)}`);
  t.client.on(TODOS, () => ({ todos, next: null, ...extra }));
}

describe('the switch task_todos', () => {
  it('renders and reads nothing while it is off', async () => {
    const t = await taskWorld();
    serve(t, [todoRow(TODO1, 1)]);
    feature(t, false);
    show(t);
    expect(screen.queryByTestId('task.details.todos')).toBeNull();
    expect(t.client.of(TODOS)).toHaveLength(0);
  });

  it('shows the card while it is on', async () => {
    const t = await taskWorld();
    serve(t, []);
    feature(t, true);
    show(t);
    expect(await screen.findByTestId('todos.summary')).toHaveTextContent('The task has no to-dos.');
    expect(screen.getByTestId('task.details.todos')).toBeVisible();
  });
});

describe('the list', () => {
  it('shows each to-do with its opened text, origin and state in words', async () => {
    const t = await taskWorld();
    const done = { repo: REPO, number: NUMBER, head_sha: HEAD, session_id: null, by: t.me.id };
    serve(t, [todoRow(TODO1, 1), reviewTodo(TODO2, 2, { state: 'done', done })]);
    feature(t, true);
    show(t);
    const rows = await screen.findAllByTestId('todos.row');
    expect(rows.map((row) => row.getAttribute('data-state'))).toEqual(['open', 'done']);
    expect(within(rows[0]!).getByTestId('todos.text')).toHaveTextContent('Text b1');
    expect(within(rows[0]!).getByTestId('todos.state')).toHaveTextContent('Open');
    expect(within(rows[1]!).getByTestId('todos.state')).toHaveTextContent('Done');
    expect(within(rows[1]!).getByTestId('todos.origin')).toHaveTextContent('From a review');
    expect(within(rows[1]!).getByTestId('todos.origin.pull')).toHaveAttribute('href', `/github/${REPO}/pull/${NUMBER}`);
    // the task view marks nothing as left by a pull request
    expect(rows.every((row) => row.getAttribute('data-left') === 'false')).toBe(true);
    expect(screen.getByTestId('todos.summary')).toHaveTextContent('1 open to-do');
  });

  it('says that a text cannot be opened instead of showing an ID', async () => {
    const t = await taskWorld();
    t.client.on(TODOS, () => ({ todos: [todoRow(TODO1, 1)], next: null }));
    feature(t, true);
    show(t);
    expect(await screen.findByTestId('todos.sealed')).toHaveTextContent('This to-do cannot be opened here.');
    // the text was looked for among the task's to-do texts of the workgroup
    const read = t.client.of(eventsRoute(t.wg))[0]!.target;
    expect(read).toContain(`kinds=${TASK_TODO}`);
    expect(read).toContain(`task=${TASK}`);
  });

  it('shows ten rows and the rest on request, and loads the next page with before', async () => {
    const t = await taskWorld();
    const id = (n: number) => `0190f000-0000-7000-8000-0000000001${String(n).padStart(2, '0')}`;
    const first = Array.from({ length: 12 }, (_, n) => todoRow(id(n), n + 1));
    t.client.on(TODOS, (_body, target) =>
      target.includes('before=12') ? { todos: [todoRow(id(50), 51)], next: null } : { todos: first, next: 12 },
    );
    feature(t, true);
    show(t);
    await waitFor(() => expect(screen.getAllByTestId('todos.row')).toHaveLength(10));
    fireEvent.click(screen.getByTestId('todos.all.toggle'));
    expect(screen.getAllByTestId('todos.row')).toHaveLength(12);
    fireEvent.click(screen.getByTestId('todos.more'));
    await waitFor(() => expect(screen.getAllByTestId('todos.row')).toHaveLength(13));
    expect(screen.queryByTestId('todos.more')).toBeNull();
    expect(t.client.of(TODOS).map((call) => call.target)).toEqual([
      `/v1/tasks/${TASK}/todos`,
      `/v1/tasks/${TASK}/todos?before=12`,
    ]);
  });

  it('says a failed read with "Read again"', async () => {
    const t = await taskWorld();
    t.client.on(TODOS, () => {
      throw new HubError('unavailable', 503);
    });
    feature(t, true);
    show(t);
    expect(await screen.findByTestId('todos.failed')).toHaveAttribute('data-code', 'unavailable');
    serve(t, []);
    fireEvent.click(screen.getByTestId('todos.retry'));
    expect(await screen.findByTestId('todos.summary')).toBeVisible();
  });
});

describe('the actions of a person', () => {
  it('offers no control to a reader', async () => {
    const t = await taskWorld();
    serve(t, [todoRow(TODO1, 1)]);
    feature(t, true);
    show(t, false);
    await screen.findAllByTestId('todos.row');
    expect(screen.queryByTestId('todos.add')).toBeNull();
    expect(screen.queryByTestId('todos.actions.more')).toBeNull();
    expect(screen.getByTestId('todos.no_write')).toBeVisible();
  });

  it('adds a to-do with its sealed text at the end of the list', async () => {
    const t = await taskWorld();
    serve(t, []);
    t.client.on(`POST /v1/tasks/${TASK}/todos`, (body) => ({
      todo: todoRow((body as { id: string }).id, 1, { created_by: t.me.id }),
    }));
    feature(t, true);
    show(t);
    const field = await screen.findByTestId('todos.add.text');
    expect(screen.getByTestId('todos.add.submit')).toBeDisabled();
    fireEvent.change(field, { target: { value: 'Measure the call' } });
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    await waitFor(() => expect(screen.getAllByTestId('todos.row')).toHaveLength(1));
    expect(screen.getByTestId('todos.text')).toHaveTextContent('Measure the call');
    const body = t.client.of(`POST /v1/tasks/${TASK}/todos`)[0]!.body as {
      id: string;
      org_id: string;
      event: { header: Record<string, unknown> };
    };
    expect(body.org_id).toBe(t.org);
    expect(body.event.header).toMatchObject({ kind: TASK_TODO, scope_id: t.wg, task: TASK, ref: body.id });
  });

  it('says the limit of open to-dos in words', async () => {
    const t = await taskWorld();
    serve(t, []);
    t.client.on(`POST /v1/tasks/${TASK}/todos`, () => {
      throw new HubError('quota_exceeded', 429, { reason: 'open_todos_limit' });
    });
    feature(t, true);
    show(t);
    fireEvent.change(await screen.findByTestId('todos.add.text'), { target: { value: 'One more' } });
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    expect(await screen.findByTestId('todos.add.error')).toHaveTextContent('The task already has 200 open to-dos.');
  });

  it('marks a to-do done with the pull request named and the head the hub keeps', async () => {
    const t = await taskWorld();
    serve(t, [todoRow(TODO1, 1)]);
    t.client.on(`GET ${pullPath(t.org, { repo: REPO, number: NUMBER })}`, () => pullAnswer());
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`, (body) => ({
      todo: todoRow(TODO1, 1, {
        state: 'done',
        state_at: AT,
        done: { ...(body as object), head_sha: HEAD, session_id: null, by: t.me.id, repo: REPO, number: NUMBER },
      }),
    }));
    feature(t, true);
    show(t);
    fireEvent.click(await screen.findByTestId('todos.actions.more'));
    fireEvent.click(screen.getByTestId('todos.done'));
    const dialog = screen.getByTestId('todos.done.dialog');
    expect(within(dialog).getByTestId('todos.done.text')).toHaveTextContent('Text b1');
    // no address yet: nothing to confirm
    expect(screen.getByTestId('todos.done.dialog.confirm')).toBeDisabled();
    fireEvent.change(screen.getByTestId('todos.done.pull'), { target: { value: `${REPO}#${NUMBER}` } });
    fireEvent.click(screen.getByTestId('todos.done.dialog.confirm'));
    await waitFor(() => expect(screen.getByTestId('todos.row')).toHaveAttribute('data-state', 'done'));
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`)[0]!.body).toEqual({
      org_id: t.org,
      repo: REPO,
      number: NUMBER,
      head_sha: HEAD,
    });
    // a done to-do offers no action
    expect(screen.queryByTestId('todos.actions.more')).toBeNull();
  });

  it('drops a to-do only after the confirmation and says a changed to-do in words', async () => {
    const t = await taskWorld();
    serve(t, [todoRow(TODO1, 1)]);
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/drop`, () => {
      throw new HubError('conflict', 409, { reason: 'todo_state' });
    });
    feature(t, true);
    show(t);
    fireEvent.click(await screen.findByTestId('todos.actions.more'));
    fireEvent.click(screen.getByTestId('todos.drop'));
    expect(screen.getByTestId('todos.drop.question')).toHaveTextContent('Drop the to-do "Text b1"?');
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${TODO1}/drop`)).toHaveLength(0);
    fireEvent.click(screen.getByTestId('todos.drop.dialog.confirm'));
    expect(await screen.findByTestId('todos.drop.dialog.error')).toHaveTextContent(
      'The to-do has changed in the meantime',
    );
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/drop`, () => ({
      todo: todoRow(TODO1, 1, { state: 'dropped', dropped_by: t.me.id }),
    }));
    fireEvent.click(screen.getByTestId('todos.drop.dialog.confirm'));
    await waitFor(() => expect(screen.getByTestId('todos.row')).toHaveAttribute('data-state', 'dropped'));
  });

  it('speaks German', async () => {
    const t = await taskWorld();
    serve(t, [todoRow(TODO1, 1)]);
    feature(t, true);
    show(t, true, 'de');
    expect(await screen.findByTestId('todos.summary')).toHaveTextContent('1 offenes To-do');
    expect(screen.getByTestId('todos.state')).toHaveTextContent('Offen');
  });
});
