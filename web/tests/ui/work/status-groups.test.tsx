// U-WEB-work-status-groups (ADR-906 section 10; WM-06): the task list grouped by status is the first place that uses
// the shared drag and drop - a row moves to another status by keyboard or "Move to …", waits at its drop place with
// the pending mark while the fields route answers (no count changes meanwhile), stands at the hub's place afterwards,
// and back at its old one with the refusal in words; while the switch is off the groups are as before.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { keepMove } from '../../../src/core/store/slices/work';
import { I18nProvider } from '../../../src/ui/i18n';
import { OverviewScreen } from '../../../src/ui/screens/tasks/OverviewScreen';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { taskRow } from '../../core/tasks/world';
import { workWorld, type WorkWorld } from './world';

const A = '0190f000-0000-7000-8000-00000000000a';
const B = '0190f000-0000-7000-8000-00000000000b';

function serve(t: WorkWorld) {
  const rows = [
    taskRow(t, { task_id: A, status: 'todo', main_session_id: null, state: 'idle', number: 1 }),
    taskRow(t, { task_id: B, status: 'inProgress', main_session_id: null, state: 'idle', number: 2 }),
  ];
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
    tasks: rows,
    next_before: null,
    readers: rows.map((row) => ({ task_id: row.task_id })),
  }));
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => ({
    by_status: { todo: 1, inProgress: 1, completed: 0 },
    by_urgency: { low: 0, normal: 2, high: 0, urgent: 0 },
    by_overview: { working: 0, waiting: 0, no_agent: 2 },
    by_situation: { answer: 0, person: 0, merge: 0, decision: 0, stuck: 0, paused: 0, result: 0, todo: 2, working: 0 },
    total: 2,
  }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
  return rows;
}

async function mount(t: WorkWorld) {
  const router = createMemoryRouter([{ path: '/o/:org/tasks/all', element: <OverviewScreen /> }], {
    initialEntries: [`/o/${t.org}/tasks/all?filters=1`],
  });
  render(
    <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  fireEvent.change(await screen.findByTestId('tasks.group.by'), { target: { value: 'status' } });
}

const section = (status: string) =>
  document.querySelector<HTMLElement>(`[data-testid="tasks.group.section"][data-group="${status}"]`)!;
const rowIn = (status: string, task: string) =>
  section(status)?.querySelector(`[data-testid="tasks.row"][data-task="${task}"]`) ?? null;

describe('the status groups of the task list', () => {
  it('move a row by keyboard and wait for the hub, which refuses with a condition', async () => {
    const t = await workWorld();
    serve(t);
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise((_, reject) => (answer = reject)));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    const handle = within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.handle');
    fireEvent.keyDown(handle, { key: ' ' });
    // lifted: every status is a target, also one no row has
    expect(section('completed')).not.toBeNull();
    expect(within(section('completed')).getByText('Drop here: Completed')).toBeInTheDocument();
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'Enter' });
    // pending at the drop place, the counts of the hub's state unchanged
    await waitFor(() => expect(rowIn('completed', A)).not.toBeNull());
    expect(within(section('completed')).getByTestId('tasks.move.pending')).toBeInTheDocument();
    expect(within(section('todo')).getByTestId('tasks.group.header')).toHaveTextContent('(1)');
    expect(within(section('completed')).getByTestId('tasks.group.header')).toHaveTextContent('(0)');
    expect(t.client.of(`PUT /v1/tasks/${A}/fields`)[0]!.body).toEqual({ status: 'completed' });
    await act(async () =>
      answer(new HubError('conflict', 409, { reason: 'condition', conditions: ['assignee_required'] })),
    );
    await waitFor(() => expect(screen.getByTestId('tasks.move.refused')).toHaveAttribute('data-reason', 'condition'));
    expect(rowIn('todo', A)).not.toBeNull();
    expect(screen.getByTestId('tasks.move.refused')).toHaveTextContent('it first needs a person');
  });

  it('name a row waiting in a collapsed group below its header', async () => {
    const t = await workWorld();
    serve(t);
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise(() => undefined));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    fireEvent.click(within(section('inProgress')).getByTestId('tasks.group.header'));
    await waitFor(() => expect(rowIn('inProgress', B)).toBeNull());
    expect(within(section('inProgress')).queryByTestId('tasks.group.pending')).toBeNull();
    fireEvent.click(within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.menu'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Begun' }));
    const waiting = await within(section('inProgress')).findByTestId('tasks.group.pending');
    expect(waiting).toHaveTextContent(/^Waiting for confirmation#1 /);
    expect(within(waiting).getByTestId('tasks.group.pending.mark')).toBeInTheDocument();
    // the other groups say nothing of it
    expect(within(section('todo')).queryByTestId('tasks.group.pending')).toBeNull();
  });

  it('show a refusal that arrived while the list was not shown when it is shown again', async () => {
    const t = await workWorld();
    serve(t);
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise((_, reject) => (answer = reject)));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    fireEvent.click(within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.menu'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Completed' }));
    await waitFor(() => expect(rowIn('completed', A)).not.toBeNull());
    // the person leaves the list; the hub refuses meanwhile
    cleanup();
    await act(async () =>
      answer(new HubError('conflict', 409, { reason: 'condition', conditions: ['assignee_required'] })),
    );
    await mount(t);
    await waitFor(() => expect(screen.getByTestId('tasks.move.refused')).toHaveAttribute('data-reason', 'condition'));
    expect(rowIn('todo', A)).not.toBeNull();
    expect(screen.getByTestId('tasks.move.refused')).toHaveTextContent('it first needs a person');
  });

  it('name a kept refusal of a task the list does not hold by the store row, else as a title not read yet', async () => {
    const t = await workWorld();
    serve(t);
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise(() => undefined));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    // the list's name for its kept move: the one a move of it writes
    fireEvent.click(within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.menu'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Begun' }));
    await waitFor(() => expect(Object.keys(t.store.getState().work.moves)).toHaveLength(1));
    const place = Object.keys(t.store.getState().work.moves)[0]!;
    cleanup();
    const C = '0190f000-0000-7000-8000-00000000000c';
    putTasks(t.store, [taskRow(t, { task_id: C, status: 'todo', number: 3 }) as TaskRow]);
    for (const [task, words] of [
      [C, /^#3 /],
      ['0190f000-0000-7000-8000-00000000000d', /^Loading/],
    ] as const) {
      act(() =>
        keepMove(t.store, place, {
          phase: 'refused',
          item: task,
          from: 'todo',
          to: 'completed',
          reason: 'forbidden',
          conditions: [],
        }),
      );
      await mount(t);
      await waitFor(() => expect(screen.getByTestId('tasks.move.live')).toHaveTextContent(words));
      expect(screen.getByTestId('tasks.move.live')).toHaveTextContent('was not moved');
      cleanup();
    }
  });

  it('move a row by "Move to …" to the place the hub answers', async () => {
    const t = await workWorld();
    const [first] = serve(t);
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => ({
      task: { ...first, status: 'inProgress', last_activity_at: '2026-11-21T12:00:01.000Z' },
    }));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    fireEvent.click(within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.menu'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Begun' }));
    await waitFor(() => expect(rowIn('inProgress', A)).not.toBeNull());
    expect(screen.queryByTestId('tasks.move.pending')).toBeNull();
    expect(screen.getByTestId('tasks.move.live')).toHaveTextContent(/^#1 .* is now in Begun\.$/);
  });

  it('keep the keyboard focus on the moved row after a keyboard drop, a refusal and a menu move', async () => {
    const t = await workWorld();
    const [first] = serve(t);
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise((_, reject) => (answer = reject)));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    const control = (status: string, id: string) => within(rowIn(status, A) as HTMLElement).getByTestId(id);
    const handle = control('todo', 'tasks.move.handle');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'Enter' });
    // pending in "Begun": the row is mounted anew there and its handle has the focus (not the page's body)
    await waitFor(() => expect(rowIn('inProgress', A)).not.toBeNull());
    expect(document.activeElement).toBe(control('inProgress', 'tasks.move.handle'));
    expect(control('inProgress', 'tasks.move.handle')).toHaveAttribute('aria-disabled', 'true');
    // refused: back in "To do", the handle there has the focus
    await act(async () => answer(new HubError('conflict', 409, { reason: 'transition' })));
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    expect(document.activeElement).toBe(control('todo', 'tasks.move.handle'));
    fireEvent.click(screen.getByTestId('tasks.move.refused.dismiss'));
    expect(document.activeElement).toBe(control('todo', 'tasks.move.handle'));
    // "Move to …": accepted, the row in "Begun" and its "Move to …" has the focus
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => ({
      task: { ...first, status: 'inProgress', last_activity_at: '2026-11-21T12:00:01.000Z' },
    }));
    control('todo', 'tasks.move.menu').focus();
    fireEvent.click(control('todo', 'tasks.move.menu'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Begun' }));
    await waitFor(() => expect(screen.getByTestId('tasks.move.live')).toHaveTextContent(/is now in Begun\.$/));
    expect(document.activeElement).toBe(control('inProgress', 'tasks.move.menu'));
  });

  it('show no handle and no menu while the switch is off', async () => {
    const t = await workWorld(false);
    serve(t);
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    expect(screen.queryByTestId('tasks.move.handle')).toBeNull();
    expect(screen.queryByTestId('tasks.move.menu')).toBeNull();
    expect(section('todo').className).toBe('flex min-w-0 flex-col gap-1');
  });
});
