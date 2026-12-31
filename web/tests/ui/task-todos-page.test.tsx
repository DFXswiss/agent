// The full to-do list of a task in jsdom (docs/platform/pull-request-records.md, "The to-do list of a task"; route
// `/o/:org/t/:task/todos`, `ui/screens/task/todos/TodosScreen.tsx`, `ui/records/useTodoPages.ts`) against a scripted
// hub in the form of the contracts of DFXswiss/agent#2291: the shared sub-page shell with its title, way back, search
// and orders; the pages read with the hub's `next_after` ("Load more"); a failed first read said instead of the list
// and a failed further page above it, each with "Read again"; and a page read and a write that end in either order -
// the read that a write ended during is read again, so neither the hub's count nor a to-do the write added is lost.
// The address goes through the app's real route registry as well (`screens/task/routes.tsx`, `TODOS_ROUTE`): with
// `task_todos` off it is the not-found page and reads nothing, with it on it resolves to the list.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { featureCheck } from '../../src/core/work/features';
import { I18nProvider } from '../../src/ui/i18n';
import { appRoutes, PROVIDER_FUTURE, ROUTER_FUTURE } from '../../src/ui/router';
import { TodosScreen } from '../../src/ui/screens/task/todos/TodosScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { putTodoText, todoRow, todosAnswer, writtenAnswer } from '../core/records/fixtures';
import { taskWorld } from '../core/tasks/world';
import { setSwitch } from '../core/work/fixtures';
import { appStandIn } from './app-stand-in';
import { held, named, stored, TASK } from './task-page/kit';
import { type WorkWorld, workWorld } from './work/world';
import { readOn } from './reach';

const TODOS = `GET /v1/tasks/${TASK}/todos`;
const id = (n: number) => `0190f000-0000-7000-8000-0000000002${String(n).padStart(2, '0')}`;
/** A to-do of the page's task, open unless named. */
const todo = (n: number, overrides: Record<string, unknown> = {}) => todoRow(id(n), n, { task_id: TASK, ...overrides });

function mountPage(t: WorkWorld) {
  const router = createMemoryRouter([{ path: '/o/:org/t/:task/todos', element: <TodosScreen /> }], {
    initialEntries: [`/o/${t.org}/t/${TASK}/todos`],
  });
  return render(
    <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

async function world() {
  const t = await workWorld();
  named(t);
  stored(t);
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  for (let n = 1; n <= 20; n += 1) putTodoText(t, id(n), `Text ${n}`, TASK);
  return t;
}

/** A workgroup the member of `readerWorld` reads and does not write. */
const READ_ONLY = '0190f000-0000-7000-8000-00000000000b';

/** A plain member who reads, and does not write, the workgroup of the page's task. */
async function readerWorld(): Promise<WorkWorld> {
  const base = await taskWorld({ member: true });
  await base.world.batch(base.ada, [
    { type: 'wg_create', wg: READ_ONLY, epoch: 1 },
    { type: 'grant', subject: base.me.id, wg: READ_ONLY, access: 'read' },
  ]);
  setLog(base.store, base.org, base.world.log!);
  addKeys(base.store, base.org, base.world.held.get(base.me.id)!);
  setSwitch(base.store, true);
  const t: WorkWorld = { ...base, app: appStandIn({ store: base.store, tasks: base.context }) };
  named(t);
  stored(t, { wg_id: READ_ONLY });
  t.client.on(`GET /v1/scopes/${READ_ONLY}/events`, () => ({ events: [], next_before: null, head: 0 }));
  return t;
}

const rows = () => screen.queryAllByTestId('todos.row');
const loadMore = () => readOn('task.todos.page.rows');
const pageTargets = (t: WorkWorld) => t.client.of(TODOS).map((call) => call.target.split('?')[1] ?? '');

/** Drops the to-do `n` through its row menu and the confirmation. */
function drop(n: number) {
  const row = rows().find((item) => item.getAttribute('data-todo') === id(n))!;
  fireEvent.click(within(row).getByTestId('todos.actions.more'));
  fireEvent.click(within(row).getByTestId('todos.drop'));
  fireEvent.click(screen.getByTestId('todos.drop.dialog.confirm'));
}

const taskScreen = import.meta.glob('../../src/ui/screens/task/routes.tsx', { eager: true });
const notFound = import.meta.glob('../../src/ui/screens/notfound/routes.tsx', { eager: true });

/** Switches `task_todos` on or off in the hub configuration the browser holds, beside its other switches. */
function switchTodos(t: WorkWorld, on: boolean) {
  t.store.update('config', (config) => {
    const features: unknown = config.config?.features;
    return {
      ...config,
      config: { ...config.config, features: { ...(features as object), task_todos: on } } as never,
    };
  });
}

/** Mounts the address of the full list through the app's real route registry, as the hub's switches serve it. */
function mountRegistry(t: WorkWorld) {
  const routes = appRoutes({ ...taskScreen, ...notFound }, {}, featureCheck(t.store.getState().config.config));
  const router = createMemoryRouter(routes, { initialEntries: [`/o/${t.org}/t/${TASK}/todos`], future: ROUTER_FUTURE });
  render(
    <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} future={PROVIDER_FUTURE} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

describe('the route of the full list in the route registry', () => {
  it('is the not-found page while task_todos is off, and reads no to-do', async () => {
    const t = await world();
    t.client.on(TODOS, () => todosAnswer([todo(1)], 1));
    switchTodos(t, false);
    const router = mountRegistry(t);
    expect(await screen.findByTestId('notfound.title')).toHaveTextContent('Page not found');
    expect(router.state.matches.at(-1)?.route.path).toBe('*');
    expect(screen.queryByTestId('task.todos.page')).toBeNull();
    expect(t.client.of(TODOS)).toHaveLength(0);
    router.dispose();
  });

  it('resolves to the full list while task_todos is on, and reads it', async () => {
    const t = await world();
    t.client.on(TODOS, () => todosAnswer([todo(1), todo(2)], 2));
    switchTodos(t, true);
    const router = mountRegistry(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(router.state.matches.at(-1)?.route.path).toBe('/o/:org/t/:task/todos');
    expect(screen.getByTestId('task.todos.page.title')).toHaveTextContent('To-dos of #9 Fix the login');
    expect(t.client.of(TODOS)).toHaveLength(1);
    router.dispose();
  });
});

describe('the full to-do list of a task', () => {
  it('shows the task, every row of the pages read and the hub count, and loads the next page with after', async () => {
    const t = await world();
    const first = Array.from({ length: 12 }, (_, n) => todo(n + 1));
    t.client.on(TODOS, (_body, target) =>
      target.includes('after=12') ? todosAnswer([todo(13)], 13) : todosAnswer(first, 13, 12),
    );
    mountPage(t);
    await waitFor(() =>
      expect(screen.getByTestId('task.todos.page.title')).toHaveTextContent('To-dos of #9 Fix the login'),
    );
    await waitFor(() => expect(rows()).toHaveLength(12));
    expect(screen.getByTestId('task.todos.page.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(screen.getByTestId('todos.summary')).toHaveTextContent('13 open to-dos');
    // while the hub has a further page the page states no number of the loaded rows
    expect(screen.queryByTestId('task.todos.page.count')).toBeNull();
    expect(within(rows()[0]!).getByTestId('todos.text')).toHaveTextContent('Text 1');
    loadMore();
    await waitFor(() => expect(rows()).toHaveLength(13));
    expect(screen.getByTestId('task.todos.page.count')).toHaveTextContent('13');
    expect(pageTargets(t)).toEqual(['', 'after=12']);
  });

  it('searches the opened texts and orders the open ones first', async () => {
    const t = await world();
    const done = { repo: 'DFXswiss/agent', number: 7, head_sha: 'a'.repeat(40), session_id: null, by: t.me.id };
    t.client.on(TODOS, () =>
      todosAnswer([todo(1, { state: 'done', done }), todo(2), todo(3, { state: 'dropped', dropped_by: t.me.id })], 1),
    );
    mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(3));
    fireEvent.change(screen.getByTestId('task.todos.page.sort'), { target: { value: 'open' } });
    await waitFor(() =>
      expect(rows().map((row) => row.getAttribute('data-state'))).toEqual(['open', 'done', 'dropped']),
    );
    fireEvent.change(screen.getByTestId('task.todos.page.sort'), { target: { value: 'changed' } });
    await waitFor(() => expect(rows()).toHaveLength(3));
    const search = document.querySelector<HTMLInputElement>('input[type="search"]')!;
    fireEvent.change(search, { target: { value: 'Text 3' } });
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(rows()[0]).toHaveAttribute('data-todo', id(3));
  });

  it('keeps to-dos of one state in the order of their positions when the open ones come first', async () => {
    const t = await world();
    const dropped = { state: 'dropped', dropped_by: t.me.id };
    t.client.on(TODOS, () => todosAnswer([todo(1, dropped), todo(2), todo(3, dropped), todo(4)], 2));
    mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(4));
    fireEvent.change(screen.getByTestId('task.todos.page.sort'), { target: { value: 'open' } });
    await waitFor(() =>
      expect(rows().map((row) => row.getAttribute('data-todo'))).toEqual([id(2), id(4), id(1), id(3)]),
    );
  });

  it('reads the further pages by itself when the open ones come first', async () => {
    const t = await world();
    const dropped = { state: 'dropped', dropped_by: t.me.id };
    t.client.on(TODOS, (_body, target) =>
      target.includes('after=2') ? todosAnswer([todo(3)], 2) : todosAnswer([todo(1, dropped), todo(2)], 2, 2),
    );
    mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(pageTargets(t)).toEqual(['']);
    fireEvent.change(screen.getByTestId('task.todos.page.sort'), { target: { value: 'open' } });
    await waitFor(() => expect(rows().map((row) => row.getAttribute('data-todo'))).toEqual([id(2), id(3), id(1)]));
    expect(pageTargets(t)).toEqual(['', 'after=2']);
  });

  it('says a failed first read instead of the list, and reads again on request', async () => {
    const t = await world();
    let fail = true;
    t.client.on(TODOS, () => {
      if (fail) throw new HubError('unavailable', 503);
      return todosAnswer([], 0);
    });
    mountPage(t);
    const failed = await screen.findByTestId('task.todos.page.failed');
    expect(failed).toHaveTextContent('The to-dos could not be read');
    expect(screen.queryByTestId('task.todos.page.empty')).toBeNull();
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.todos.page.failed.retry'));
    await waitFor(() =>
      expect(screen.getByTestId('task.todos.page.empty')).toHaveTextContent('The task has no to-dos.'),
    );
  });

  it('says a failed further page above the list, keeps what was read, and reads it again', async () => {
    const t = await world();
    let fail = true;
    t.client.on(TODOS, (_body, target) => {
      if (!target.includes('after=')) return todosAnswer([todo(1), todo(2)], 3, 2);
      if (fail) throw new HubError('unavailable', 503);
      return todosAnswer([todo(3)], 3);
    });
    mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    loadMore();
    const more = await screen.findByTestId('task.todos.page.more-failed');
    expect(more).toHaveAttribute('data-code', 'unavailable');
    expect(rows()).toHaveLength(2);
    fail = false;
    fireEvent.click(within(more).getByTestId('task.todos.page.more-failed.retry'));
    await waitFor(() => expect(rows()).toHaveLength(3));
    expect(screen.queryByTestId('task.todos.page.more-failed')).toBeNull();
    expect(pageTargets(t)).toEqual(['', 'after=2', 'after=2']);
  });

  it('offers the add form to a writer and no control to a reader of the workgroup', async () => {
    const t = await world();
    t.client.on(TODOS, () => todosAnswer([todo(1)], 1));
    mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(screen.getByTestId('todos.add')).toBeVisible();
    expect(within(rows()[0]!).getByTestId('todos.actions.more')).toBeVisible();
    cleanup();
    const reader = await readerWorld();
    reader.client.on(TODOS, () => todosAnswer([todo(1)], 1));
    mountPage(reader);
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(screen.queryByTestId('todos.add')).toBeNull();
    expect(screen.getByTestId('todos.no_write')).toBeVisible();
    expect(within(rows()[0]!).queryByTestId('todos.actions.more')).toBeNull();
  });
});

describe('a page read and a write that end in either order', () => {
  it('reads a page again that a write ended during, so the count of the write is not overwritten', async () => {
    const t = await world();
    const slow = held<unknown>();
    let further = 0;
    t.client.on(TODOS, (_body, target) => {
      if (!target.includes('after=')) return todosAnswer([todo(1)], 5, 1);
      further += 1;
      // the first read of the page was served before the drop; the second after it
      return further === 1 ? slow.promise : todosAnswer([todo(2), todo(3)], 4);
    });
    t.client.on(`POST /v1/tasks/${TASK}/todos/${id(1)}/drop`, () =>
      writtenAnswer(todo(1, { state: 'dropped', dropped_by: t.me.id }), 4),
    );
    mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(1));
    loadMore();
    await waitFor(() => expect(further).toBe(1));
    drop(1);
    await waitFor(() => expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '4'));
    // the older answer ends after the write: it is read again, never applied with its count of 5
    await act(async () => slow.resolve(todosAnswer([todo(2)], 5)));
    await waitFor(() => expect(rows()).toHaveLength(3));
    expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '4');
    expect(rows()[0]).toHaveAttribute('data-state', 'dropped');
    expect(pageTargets(t)).toEqual(['', 'after=1', 'after=1']);
  });

  it('applies a page read that ends before the write, and the write after it', async () => {
    const t = await world();
    const slowWrite = held<unknown>();
    t.client.on(TODOS, (_body, target) =>
      target.includes('after=') ? todosAnswer([todo(2)], 5) : todosAnswer([todo(1)], 5, 1),
    );
    t.client.on(`POST /v1/tasks/${TASK}/todos/${id(1)}/drop`, () => slowWrite.promise);
    mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(1));
    drop(1);
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${id(1)}/drop`)).toHaveLength(1));
    // the menu gave the focus to the last row, which brings the next page
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '5');
    await act(async () => slowWrite.resolve(writtenAnswer(todo(1, { state: 'dropped', dropped_by: t.me.id }), 4)));
    await waitFor(() => expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '4'));
    expect(rows()[0]).toHaveAttribute('data-state', 'dropped');
    // the read ended before the write: read once
    expect(pageTargets(t)).toEqual(['', 'after=1']);
  });

  it('keeps a to-do added while the last page is read: the read is read again and holds it', async () => {
    const t = await world();
    const slow = held<unknown>();
    let further = 0;
    let added: string | null = null;
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.wg, scope_seq: 900 }] }));
    t.client.on(`POST /v1/tasks/${TASK}/todos`, (body) => {
      added = (body as { todo_id: string }).todo_id;
      return writtenAnswer(todoRow(added, 3, { task_id: TASK, created_by: t.me.id }), 3);
    });
    t.client.on(TODOS, (_body, target) => {
      if (!target.includes('after=')) return todosAnswer([todo(1)], 2, 1);
      further += 1;
      return further === 1
        ? slow.promise
        : todosAnswer([todo(2), todoRow(added!, 3, { task_id: TASK, created_by: t.me.id })], 3);
    });
    mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(1));
    loadMore();
    await waitFor(() => expect(further).toBe(1));
    fireEvent.change(screen.getByTestId('todos.add.text'), { target: { value: 'Measure the call' } });
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    // a further page is left: the new to-do comes with that page, not at the end of what is loaded
    await waitFor(() => expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '3'));
    expect(rows()).toHaveLength(1);
    // the older answer of the last page holds no new to-do: applied, the list would end without it
    await act(async () => slow.resolve(todosAnswer([todo(2)], 2)));
    await waitFor(() => expect(rows()).toHaveLength(3));
    expect(rows()[2]).toHaveAttribute('data-todo', added!);
    expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '3');
  });

  it('never doubles a to-do the page brought before its add answered', async () => {
    const t = await world();
    const slowAdd = held<unknown>();
    let added: string | null = null;
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.wg, scope_seq: 900 }] }));
    t.client.on(`POST /v1/tasks/${TASK}/todos`, (body) => {
      added = (body as { todo_id: string }).todo_id;
      return slowAdd.promise;
    });
    t.client.on(TODOS, (_body, target) =>
      target.includes('after=')
        ? todosAnswer([todoRow(added!, 2, { task_id: TASK, created_by: t.me.id })], 2)
        : todosAnswer([todo(1)], 1, 1),
    );
    mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(1));
    fireEvent.change(screen.getByTestId('todos.add.text'), { target: { value: 'Measure the call' } });
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    await waitFor(() => expect(added).not.toBeNull());
    loadMore();
    await waitFor(() => expect(rows()).toHaveLength(2));
    await act(async () =>
      slowAdd.resolve(writtenAnswer(todoRow(added!, 2, { task_id: TASK, created_by: t.me.id }), 2)),
    );
    await waitFor(() => expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '2'));
    expect(rows()).toHaveLength(2);
    expect(within(rows()[1]!).getByTestId('todos.text')).toHaveTextContent('Measure the call');
  });
});

describe('answers that come after the page was left', () => {
  it('changes nothing with a first page that answers or fails after the page was left', async () => {
    const t = await world();
    const answered = held<unknown>();
    const refused = held<unknown>();
    let reads = 0;
    t.client.on(TODOS, () => {
      reads += 1;
      return reads === 1 ? answered.promise : refused.promise;
    });
    const first = mountPage(t);
    expect(await screen.findByTestId('task.todos.page.empty')).toHaveAttribute('data-state', 'loading');
    first.unmount();
    await act(async () => answered.resolve(todosAnswer([todo(1)], 1)));
    const second = mountPage(t);
    await waitFor(() => expect(reads).toBe(2));
    second.unmount();
    await act(async () => refused.reject(new HubError('unavailable', 503)));
    expect(screen.queryByTestId('task.todos.page.failed')).toBeNull();
    expect(screen.queryByTestId('todos.row')).toBeNull();
  });

  it('stops reading a further page again once the page was left, also after a write ended during the read', async () => {
    const t = await world();
    const slow = held<unknown>();
    t.client.on(TODOS, (_body, target) => (target.includes('after=') ? slow.promise : todosAnswer([todo(1)], 3, 1)));
    t.client.on(`POST /v1/tasks/${TASK}/todos/${id(1)}/drop`, () =>
      writtenAnswer(todo(1, { state: 'dropped', dropped_by: t.me.id }), 2),
    );
    const page = mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(1));
    loadMore();
    await waitFor(() => expect(pageTargets(t)).toEqual(['', 'after=1']));
    drop(1);
    await waitFor(() => expect(screen.getByTestId('todos.summary')).toHaveAttribute('data-open', '2'));
    page.unmount();
    // the write ended during the read, but the page is gone: the answer is neither applied nor read again
    await act(async () => slow.resolve(todosAnswer([todo(2)], 3)));
    expect(pageTargets(t)).toEqual(['', 'after=1']);
  });

  it('says no failure of a further page that fails after the page was left', async () => {
    const t = await world();
    const slow = held<unknown>();
    t.client.on(TODOS, (_body, target) => (target.includes('after=') ? slow.promise : todosAnswer([todo(1)], 2, 1)));
    const page = mountPage(t);
    await waitFor(() => expect(rows()).toHaveLength(1));
    loadMore();
    await waitFor(() => expect(pageTargets(t)).toEqual(['', 'after=1']));
    page.unmount();
    await act(async () => slow.reject(new HubError('unavailable', 503)));
    expect(screen.queryByTestId('task.todos.page.more-failed')).toBeNull();
    expect(pageTargets(t)).toEqual(['', 'after=1']);
  });
});
