// The to-do list of a task in jsdom (docs/platform/pull-request-records.md, "The to-do list of a task";
// `ui/records/TaskTodos.tsx`, `TodoList.tsx`) against a scripted hub in the form of the contracts of DFXswiss/agent#2291
// (`{todos, next_after, open_todos}`, writes `{todo, open_todos}`; `core/records/fixtures.ts`): nothing is rendered or
// read while the hub has `task_todos` off; on, the list with its texts taken from the workgroup's events, its states in
// words, the hub's count of open to-dos, at most ten rows of the first page and "Show all" to the task's full list
// (`task-todos-page.test.tsx`), and the actions of a person by the rights of the concept's table - add (the text stored through
// the event route first), done with a pull request and its head, drop behind a confirmation, reopen of a done or
// dropped one after a confirmation -, none for a reader.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { pullPath } from '../../src/core/records/api';
import { OPERATION_PARAMS, TASK_TODO } from '../../src/core/records/sealed';
import { TaskTodos } from '../../src/ui/records/TaskTodos';
import {
  AT,
  eventsRoute,
  HEAD,
  NO_EVENTS,
  NUMBER,
  pullAnswer,
  putTodoText,
  R1,
  R2,
  REPO,
  reviewTodo,
  TASK,
  TODO1,
  TODO2,
  todoRow,
  todosAnswer,
  writtenAnswer,
} from '../core/records/fixtures';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';
import { held } from './task-page/kit';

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

/** The to-dos as the hub answers them (the count of open ones the open rows unless named), their texts as the event
 *  reader holds them. */
function serve(t: TaskWorld, todos: unknown[], open?: number) {
  for (const todo of todos as { id: string }[]) putTodoText(t, todo.id, `Text ${todo.id.slice(-2)}`);
  const count = open ?? (todos as { state: string }[]).filter((todo) => todo.state === 'open').length;
  t.client.on(TODOS, () => todosAnswer(todos, count));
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
    // a review's to-do has no text: its finding links the pull request's page, its origin names it as text
    expect(within(rows[1]!).getByTestId('todos.finding.pull')).toHaveAttribute(
      'href',
      `/github/${REPO}/pull/${NUMBER}`,
    );
    expect(within(rows[1]!).getByTestId('todos.origin.name')).toHaveTextContent(`${REPO}#${NUMBER}`);
    // the task view marks nothing as left by a pull request
    expect(rows.every((row) => row.getAttribute('data-left') === 'false')).toBe(true);
    expect(screen.getByTestId('todos.summary')).toHaveTextContent('1 open to-do');
    expect(within(rows[1]!).getByTestId('todos.done_by')).toHaveTextContent(`Done by ${REPO}#${NUMBER}`);
  });

  it('shows the pull request of a to-do without a named repository by its number, without a link', async () => {
    const t = await taskWorld();
    const done = { repo: null, number: NUMBER, head_sha: HEAD, session_id: null, by: t.me.id };
    serve(t, [reviewTodo(TODO1, 1, { pull: { repo: null, number: 7 }, state: 'done', done })]);
    feature(t, true);
    show(t);
    const row = await screen.findByTestId('todos.row');
    expect(within(row).queryByTestId('todos.origin.pull')).toBeNull();
    expect(within(row).getByTestId('todos.origin.number')).toHaveTextContent('Pull request #7');
    expect(within(row).getByTestId('todos.done_by')).toHaveTextContent(`Done by Pull request #${NUMBER}`);
  });

  it("names a review's to-do by its run, finding and class with the link to its pull request (#2413)", async () => {
    const t = await taskWorld();
    const later = reviewTodo(TODO2, 2, { record_id: R2, finding_position: 5 });
    t.client.on(TODOS, () => ({ ...todosAnswer([reviewTodo(TODO1, 1), later], 2), review_runs: { [R1]: 2 } }));
    feature(t, true);
    show(t);
    const rows = await screen.findAllByTestId('todos.row');
    expect(within(rows[0]!).getByTestId('todos.finding')).toHaveTextContent('Review 2 · finding 2 · Task to-do');
    expect(within(rows[0]!).getByTestId('todos.finding.pull')).toHaveAttribute(
      'href',
      `/github/${REPO}/pull/${NUMBER}`,
    );
    expect(within(rows[0]!).queryByTestId('todos.sealed')).toBeNull();
    // a record without a run in the answer (an older hub): the finding without the run
    expect(within(rows[1]!).getByTestId('todos.finding')).toHaveTextContent('Review finding 5 · Task to-do');
  });

  it("links a review's to-do to its pull request's page exactly once, from its finding (#2413)", async () => {
    const t = await taskWorld();
    t.client.on(TODOS, () => ({ ...todosAnswer([reviewTodo(TODO1, 1)], 1), review_runs: { [R1]: 1 } }));
    feature(t, true);
    show(t);
    const row = await screen.findByTestId('todos.row');
    const href = `/github/${REPO}/pull/${NUMBER}`;
    const links = within(row).getAllByRole('link');
    expect(links.filter((link) => link.getAttribute('href') === href)).toEqual([
      within(row).getByTestId('todos.finding.pull'),
    ]);
    // the origin still names the pull request, without a second link
    expect(within(row).queryByTestId('todos.origin.pull')).toBeNull();
    expect(within(row).getByTestId('todos.origin.name')).toHaveTextContent(`${REPO}#${NUMBER}`);
  });

  it("names a review's to-do in German, and without a link when the hub names no repository", async () => {
    const t = await taskWorld();
    const outside = reviewTodo(TODO1, 1, { pull: { repo: null, number: 7 } });
    t.client.on(TODOS, () => ({ ...todosAnswer([outside], 1), review_runs: { [R1]: 1 } }));
    feature(t, true);
    show(t, true, 'de');
    const row = await screen.findByTestId('todos.row');
    expect(within(row).getByTestId('todos.finding')).toHaveTextContent('Review 1 · Fund 2 · To-do des Tasks');
    expect(within(row).queryByTestId('todos.finding.pull')).toBeNull();
  });

  it("names a review's to-do without record, position or pull request by its class, no run or link", async () => {
    // the hub's constraint task_todo_item_review keeps these together; the web reads such a row without inventing them
    const t = await taskWorld();
    const bare = reviewTodo(TODO1, 1, { finding_position: null, pull: null, record_id: null });
    t.client.on(TODOS, () => ({ ...todosAnswer([bare], 1), review_runs: { [R1]: 2 } }));
    feature(t, true);
    show(t);
    const finding = await screen.findByTestId('todos.finding');
    expect(finding).toHaveTextContent('Review finding · Task to-do');
    expect(finding).toHaveAttribute('data-run', '');
    expect(within(finding).queryByTestId('todos.finding.pull')).toBeNull();
    expect(within(screen.getByTestId('todos.row')).queryByTestId('todos.origin.name')).toBeNull();
  });

  it('shows the count of open to-dos the hub keeps, not a count of the loaded rows', async () => {
    const t = await taskWorld();
    serve(t, [todoRow(TODO1, 1)], 120);
    feature(t, true);
    show(t);
    expect(await screen.findByTestId('todos.summary')).toHaveTextContent('120 open to-dos');
    expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '120');
  });

  it('says that a text cannot be opened instead of showing an ID', async () => {
    const t = await taskWorld();
    t.client.on(TODOS, () => todosAnswer([todoRow(TODO1, 1)], 1));
    feature(t, true);
    show(t);
    expect(await screen.findByTestId('todos.sealed')).toHaveTextContent('This to-do cannot be opened here.');
    // the text was looked for among the task's to-do texts of the workgroup, a person's and a session's
    const read = decodeURIComponent(t.client.of(eventsRoute(t.wg))[0]!.target);
    expect(read).toContain(TASK_TODO);
    expect(read).toContain(OPERATION_PARAMS);
    expect(read).toContain(`task=${TASK}`);
  });

  it('reads and shows ten rows, and "Show all" with the number of the hub to the full list', async () => {
    const t = await taskWorld();
    const id = (n: number) => `0190f000-0000-7000-8000-0000000001${String(n).padStart(2, '0')}`;
    const ten = Array.from({ length: 10 }, (_, n) => todoRow(id(n), n + 1));
    t.client.on(TODOS, () => ({ ...todosAnswer(ten, 12, 10), total: 12 }));
    feature(t, true);
    show(t);
    await waitFor(() => expect(screen.getAllByTestId('todos.row')).toHaveLength(10));
    const all = screen.getByTestId('todos.overview.show-all');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/todos`);
    expect(all).toHaveTextContent('12');
    // nothing loads by itself: the first ten only
    expect(t.client.of(TODOS).map((call) => call.target)).toEqual([`/v1/tasks/${TASK}/todos?limit=10`]);
  });

  it('counts a to-do added after the tenth by its position', async () => {
    const t = await taskWorld();
    const id = (n: number) => `0190f000-0000-7000-8000-0000000001${String(n).padStart(2, '0')}`;
    const ten = Array.from({ length: 10 }, (_, n) => todoRow(id(n), n + 1));
    t.client.on(TODOS, () => ({ ...todosAnswer(ten, 10), total: 10 }));
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.wg, scope_seq: 900 }] }));
    t.client.on(`POST /v1/tasks/${TASK}/todos`, (body) =>
      writtenAnswer(todoRow((body as { todo_id: string }).todo_id, 11, { created_by: t.me.id }), 11),
    );
    feature(t, true);
    show(t);
    fireEvent.change(await screen.findByTestId('todos.add.text'), { target: { value: 'One more' } });
    expect(screen.queryByTestId('todos.overview.show-all')).toBeNull();
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    expect(await screen.findByTestId('todos.overview.show-all')).toHaveTextContent('Show all 11');
    expect(screen.getAllByTestId('todos.row')).toHaveLength(10);
  });

  it('leads to the full list of a hub that names no number, without a number of the loaded rows', async () => {
    const t = await taskWorld();
    const id = (n: number) => `0190f000-0000-7000-8000-0000000001${String(n).padStart(2, '0')}`;
    t.client.on(TODOS, () =>
      todosAnswer(
        Array.from({ length: 3 }, (_, n) => todoRow(id(n), n + 1)),
        40,
        3,
      ),
    );
    feature(t, true);
    show(t);
    await waitFor(() => expect(screen.getAllByTestId('todos.row')).toHaveLength(3));
    const rest = screen.getByTestId('todos.overview.show-all');
    expect(rest).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/todos`);
    expect(rest).toHaveTextContent(/^Show all$/);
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

  it('adds a to-do: its sealed text through the event route first, then the to-do by its ID, at the end of the list', async () => {
    const t = await taskWorld();
    serve(t, []);
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.wg, scope_seq: 900 }] }));
    t.client.on(`POST /v1/tasks/${TASK}/todos`, (body) =>
      writtenAnswer(todoRow((body as { todo_id: string }).todo_id, 1, { created_by: t.me.id }), 1),
    );
    feature(t, true);
    show(t);
    const field = await screen.findByTestId('todos.add.text');
    expect(screen.getByTestId('todos.add.submit')).toBeDisabled();
    fireEvent.change(field, { target: { value: 'Measure the call' } });
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    await waitFor(() => expect(screen.getAllByTestId('todos.row')).toHaveLength(1));
    expect(screen.getByTestId('todos.text')).toHaveTextContent('Measure the call');
    // the count the write answered
    expect(screen.getByTestId('todos.summary')).toHaveTextContent('1 open to-do');
    const writes = t.client.calls.filter((call) => call.method === 'POST').map((call) => call.target);
    expect(writes).toEqual(['/v1/events', `/v1/tasks/${TASK}/todos`]);
    const body = t.client.of(`POST /v1/tasks/${TASK}/todos`)[0]!.body as { todo_id: string };
    expect(Object.keys(body)).toEqual(['todo_id']);
    const stored = t.client.of('POST /v1/events')[0]!.body as { events: { event: { header: object } }[] };
    expect(stored.events[0]!.event.header).toMatchObject({
      kind: TASK_TODO,
      scope_id: t.wg,
      task: TASK,
      ref: body.todo_id,
    });
  });

  it('says the limit of open to-dos and a to-do added already in words', async () => {
    const t = await taskWorld();
    serve(t, []);
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.wg, scope_seq: 900 }] }));
    t.client.on(`POST /v1/tasks/${TASK}/todos`, () => {
      throw new HubError('quota_exceeded', 413, { reason: 'open_todos_limit' });
    });
    feature(t, true);
    show(t);
    fireEvent.change(await screen.findByTestId('todos.add.text'), { target: { value: 'One more' } });
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    expect(await screen.findByTestId('todos.add.error')).toHaveTextContent('The task already has 200 open to-dos.');
    t.client.on(`POST /v1/tasks/${TASK}/todos`, () => {
      throw new HubError('conflict', 409, { reason: 'todo_exists' });
    });
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    await waitFor(() => expect(screen.getByTestId('todos.add.error')).toHaveAttribute('data-code', 'todo_exists'));
    expect(screen.getByTestId('todos.add.error')).toHaveTextContent('This to-do was added already');
    // the hub refuses the text itself while the task is a running review of a release
    t.client.on('POST /v1/events', () => {
      throw new HubError('conflict', 409, { reason: 'release_review_running' });
    });
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    await waitFor(() =>
      expect(screen.getByTestId('todos.add.error')).toHaveTextContent(
        'This task is a review of a release that is still running.',
      ),
    );
  });

  it('says a refusal without a reason of its own by the error of the hub', async () => {
    const t = await taskWorld();
    serve(t, []);
    t.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    feature(t, true);
    show(t);
    fireEvent.change(await screen.findByTestId('todos.add.text'), { target: { value: 'One more' } });
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    const refused = await screen.findByTestId('todos.add.error');
    expect(refused).toHaveAttribute('data-code', 'unavailable');
    expect(refused).toHaveTextContent(createI18n('en').error('unavailable').title);
    // the text stays for the next try
    expect(screen.getByTestId('todos.add.text')).toHaveValue('One more');
  });

  it('sends no empty to-do with the Enter key, and one only once', async () => {
    const t = await taskWorld();
    serve(t, []);
    const answer = held<unknown>();
    t.client.on('POST /v1/events', () => answer.promise);
    feature(t, true);
    show(t);
    const field = await screen.findByTestId('todos.add.text');
    const form = screen.getByTestId('todos.add');
    fireEvent.change(field, { target: { value: '   ' } });
    fireEvent.submit(form);
    expect(screen.getByTestId('todos.add.submit')).toHaveTextContent('Add');
    fireEvent.change(field, { target: { value: 'One more' } });
    fireEvent.submit(form);
    expect(screen.getByTestId('todos.add.submit')).toHaveTextContent('Adding …');
    fireEvent.submit(form);
    await waitFor(() => expect(t.client.of('POST /v1/events')).not.toHaveLength(0));
    await act(async () => answer.reject(new HubError('unavailable', 503)));
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it("proposes a review's own pull request for Done, and none where the hub names no repository", async () => {
    const t = await taskWorld();
    const outside = reviewTodo(TODO2, 2, { pull: { repo: null, number: 7 } });
    t.client.on(TODOS, () => todosAnswer([reviewTodo(TODO1, 1), outside], 2));
    feature(t, true);
    show(t);
    const rows = await screen.findAllByTestId('todos.row');
    for (const [row, value] of [
      [rows[0]!, `${REPO}#${NUMBER}`],
      [rows[1]!, ''],
    ] as const) {
      fireEvent.click(within(row).getByTestId('todos.actions.more'));
      fireEvent.click(screen.getByTestId('todos.done'));
      expect(screen.getByTestId('todos.done.pull')).toHaveValue(value);
      fireEvent.click(screen.getByTestId('todos.done.dialog.cancel'));
      await waitFor(() => expect(screen.queryByTestId('todos.done.dialog')).toBeNull());
    }
  });

  it('marks a to-do done with the pull request named and the head the hub keeps', async () => {
    const t = await taskWorld();
    serve(t, [todoRow(TODO1, 1)]);
    t.client.on(`GET ${pullPath(t.org, { repo: REPO, number: NUMBER })}`, () => pullAnswer());
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`, () =>
      writtenAnswer(
        todoRow(TODO1, 1, {
          state: 'done',
          state_at: AT,
          done: { repo: REPO, number: NUMBER, head_sha: HEAD, session_id: null, by: t.me.id },
        }),
        0,
      ),
    );
    feature(t, true);
    show(t);
    fireEvent.click(await screen.findByTestId('todos.actions.more'));
    fireEvent.click(screen.getByTestId('todos.done'));
    const dialog = screen.getByTestId('todos.done.dialog');
    expect(within(dialog).getByTestId('todos.done.text')).toHaveTextContent('Text b1');
    expect(explained('todos.done.info')).toBe('The hub records the pull request with the head it keeps for it.');
    // no address yet: nothing to confirm
    expect(screen.getByTestId('todos.done.dialog.confirm')).toBeDisabled();
    fireEvent.change(screen.getByTestId('todos.done.pull'), { target: { value: `${REPO}#${NUMBER}` } });
    fireEvent.click(screen.getByTestId('todos.done.dialog.confirm'));
    await waitFor(() => expect(screen.getByTestId('todos.row')).toHaveAttribute('data-state', 'done'));
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`)[0]!.body).toEqual({
      repo: REPO,
      number: NUMBER,
      head_sha: HEAD,
    });
    // a done to-do offers only to open it again, and the count is the one the write answered
    fireEvent.click(screen.getByTestId('todos.actions.more'));
    expect(screen.queryByTestId('todos.done')).toBeNull();
    expect(screen.queryByTestId('todos.drop')).toBeNull();
    expect(screen.getByTestId('todos.reopen')).toBeVisible();
    expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '0');
  });

  it('offers no confirmation for an address that names no pull request and sends nothing', async () => {
    const t = await taskWorld();
    serve(t, [todoRow(TODO1, 1)]);
    feature(t, true);
    show(t);
    fireEvent.click(await screen.findByTestId('todos.actions.more'));
    fireEvent.click(screen.getByTestId('todos.done'));
    fireEvent.change(screen.getByTestId('todos.done.pull'), { target: { value: 'no address' } });
    expect(screen.getByTestId('todos.done.dialog.confirm')).toBeDisabled();
    fireEvent.click(screen.getByTestId('todos.done.dialog.confirm'));
    expect(screen.queryByTestId('todos.done.dialog.error')).toBeNull();
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`)).toHaveLength(0);
  });

  it('opens a done or dropped to-do again after the confirmation and says a refusal in words', async () => {
    const t = await taskWorld();
    serve(t, [todoRow(TODO1, 1, { state: 'dropped', dropped_by: t.me.id }), todoRow(TODO2, 2)]);
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/reopen`, () => {
      throw new HubError('quota_exceeded', 413, { reason: 'open_todos_limit' });
    });
    feature(t, true);
    show(t);
    const rows = await screen.findAllByTestId('todos.row');
    // the open to-do offers done and drop, the dropped one only reopen
    fireEvent.click(within(rows[1]!).getByTestId('todos.actions.more'));
    expect(within(rows[1]!).queryByTestId('todos.reopen')).toBeNull();
    fireEvent.click(within(rows[0]!).getByTestId('todos.actions.more'));
    fireEvent.click(screen.getByTestId('todos.reopen'));
    expect(screen.getByTestId('todos.reopen.question')).toHaveTextContent('Open the to-do "Text b1" again?');
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${TODO1}/reopen`)).toHaveLength(0);
    fireEvent.click(screen.getByTestId('todos.reopen.dialog.confirm'));
    expect(await screen.findByTestId('todos.reopen.dialog.error')).toHaveTextContent(
      'The task already has 200 open to-dos.',
    );
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/reopen`, () =>
      writtenAnswer(todoRow(TODO1, 1, { state_at: AT }), 2),
    );
    fireEvent.click(screen.getByTestId('todos.reopen.dialog.confirm'));
    await waitFor(() =>
      expect(screen.getAllByTestId('todos.row').map((row) => row.getAttribute('data-state'))).toEqual(['open', 'open']),
    );
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${TODO1}/reopen`).at(-1)!.body).toEqual({});
    expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '2');
  });

  it("names a review's to-do in the question of the reopen by its run, finding and class (#2413)", async () => {
    const t = await taskWorld();
    const done = { repo: REPO, number: NUMBER, head_sha: HEAD, session_id: null, by: t.me.id };
    const answer = todosAnswer([reviewTodo(TODO1, 1, { state: 'done', done })], 0);
    t.client.on(TODOS, () => ({ ...answer, review_runs: { [R1]: 2 } }));
    feature(t, true);
    show(t);
    fireEvent.click(await screen.findByTestId('todos.actions.more'));
    fireEvent.click(screen.getByTestId('todos.reopen'));
    expect(screen.getByTestId('todos.reopen.question')).toHaveTextContent(
      'Open the to-do "Review 2 · finding 2 · Task to-do" again?',
    );
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${TODO1}/reopen`)).toHaveLength(0);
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
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/drop`, () =>
      writtenAnswer(todoRow(TODO1, 1, { state: 'dropped', dropped_by: t.me.id }), 0),
    );
    fireEvent.click(screen.getByTestId('todos.drop.dialog.confirm'));
    await waitFor(() => expect(screen.getByTestId('todos.row')).toHaveAttribute('data-state', 'dropped'));
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${TODO1}/drop`).at(-1)!.body).toEqual({});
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
