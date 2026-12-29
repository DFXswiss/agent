// U-WEB-work-status-groups (ADR-906 section 10; WM-06): the task list grouped by status is the first place that uses
// the shared drag and drop - a row moves to another status by keyboard or "Move to …", waits at its drop place with
// the pending mark while the fields route answers (no count changes meanwhile), stands at the hub's place afterwards,
// and back at its old one with the refusal in words; while the switch is off the groups are as before.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { keepMove } from '../../../src/core/store/slices/work';
import { I18nProvider } from '../../../src/ui/i18n';
import { OverviewScreen } from '../../../src/ui/screens/tasks/OverviewScreen';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { showAboveBottomNav } from '../../../src/ui/work/DragDrop';
import { taskRow } from '../../core/tasks/world';
import { setSwitch } from '../../core/work/fixtures';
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
    by_situation: {
      answer: 0,
      person: 0,
      merge: 0,
      decision: 0,
      stuck: 0,
      paused: 0,
      pull: 0,
      result: 0,
      todo: 2,
      working: 0,
    },
    total: 2,
  }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
  return rows;
}

/** Mounts the organization's list, grouped by status (or by `by`, '' for no grouping, as the list opens). */
async function mount(t: WorkWorld, by = 'status') {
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
  const select = await screen.findByTestId('tasks.group.by');
  if (by !== '') fireEvent.change(select, { target: { value: by } });
}

const section = (status: string) =>
  document.querySelector<HTMLElement>(`[data-testid="tasks.group.section"][data-group="${status}"]`)!;
const rowIn = (status: string, task: string) =>
  section(status)?.querySelector(`[data-testid="tasks.row"][data-task="${task}"]`) ?? null;

/**
 * A refusal kept while the person was away: row A moved to "Completed" by the menu, the list left, the hub refuses.
 * Answers the list's place (the store's key of its kept move).
 */
async function keptRefusal(t: WorkWorld): Promise<string> {
  serve(t);
  let answer: (value: unknown) => void = () => undefined;
  t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise((_, reject) => (answer = reject)));
  await mount(t);
  await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
  fireEvent.click(within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.menu'));
  fireEvent.click(screen.getByRole('menuitem', { name: 'Completed' }));
  await waitFor(() => expect(rowIn('completed', A)).not.toBeNull());
  cleanup();
  await act(async () => answer(new HubError('conflict', 409, { reason: 'transition' })));
  const places = Object.keys(t.store.getState().work.moves);
  expect(places).toHaveLength(1);
  return places[0]!;
}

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

  it('keep the focus on the header of a collapsed target, which names the waiting row, until the hub accepted', async () => {
    const t = await workWorld();
    const [first] = serve(t);
    let accept: (value: unknown) => void = () => undefined;
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise((resolve) => (accept = resolve)));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    const begun = () => within(section('inProgress')).getByTestId('tasks.group.header');
    fireEvent.click(begun());
    await waitFor(() => expect(rowIn('inProgress', B)).toBeNull());
    // by keyboard into the collapsed "Begun": Space, ArrowDown, Enter
    const handle = within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.handle');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'Enter' });
    // waiting: the row is hidden in the collapsed group; its header has the focus and names the row
    const waiting = await within(section('inProgress')).findByTestId('tasks.group.pending');
    expect(document.activeElement).toBe(begun());
    expect(begun()).toHaveAttribute('aria-describedby', waiting.id);
    expect(waiting).toHaveTextContent(/#1 /);
    // accepted: the focus stays on the header, which no longer names a waiting row
    await act(async () =>
      accept({ task: { ...first, status: 'inProgress', last_activity_at: '2026-11-21T12:00:01.000Z' } }),
    );
    await waitFor(() => expect(screen.getByTestId('tasks.move.live')).toHaveTextContent(/is now in Begun\.$/));
    expect(document.activeElement).toBe(begun());
    expect(begun()).not.toHaveAttribute('aria-describedby');
    // expanded again, the header is no target's control any more: a later move keeps the row's own control
    fireEvent.click(begun());
    await waitFor(() => expect(rowIn('inProgress', A)).not.toBeNull());
  });

  it('give the focus to the header of a collapsed target, not to the row beside the moved one', async () => {
    const C = '0190f000-0000-7000-8000-00000000000c';
    const t = await workWorld();
    // a second row in "To do": the list has a row left to move the focus to
    serve(t).push(taskRow(t, { task_id: C, status: 'todo', main_session_id: null, state: 'idle', number: 3 }));
    let refuse: (value: unknown) => void = () => undefined;
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise((_, reject) => (refuse = reject)));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    const begun = () => within(section('inProgress')).getByTestId('tasks.group.header');
    fireEvent.click(begun());
    await waitFor(() => expect(rowIn('inProgress', B)).toBeNull());
    const handle = () => within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.handle');
    act(() => handle().focus());
    fireEvent.keyDown(handle(), { key: ' ' });
    fireEvent.keyDown(handle(), { key: 'ArrowDown' });
    fireEvent.keyDown(handle(), { key: 'Enter' });
    await within(section('inProgress')).findByTestId('tasks.group.pending');
    expect(rowIn('todo', C)).not.toBeNull();
    expect(document.activeElement).toBe(begun());
    // refused: the row is back beside the other one, and its handle has the focus again
    await act(async () => refuse(new HubError('conflict', 409, { reason: 'transition' })));
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    expect(document.activeElement).toBe(handle());
  });

  it('move the focus of another row that leaves while a move waits in a collapsed group to the row beside it', async () => {
    const C = '0190f000-0000-7000-8000-00000000000c';
    const D = '0190f000-0000-7000-8000-00000000000d';
    const t = await workWorld();
    const more = [C, D].map((task_id, index) =>
      taskRow(t, { task_id, status: 'todo', main_session_id: null, state: 'idle', number: index + 3 }),
    );
    serve(t).push(...more);
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise(() => undefined));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', C)).not.toBeNull());
    fireEvent.click(within(section('inProgress')).getByTestId('tasks.group.header'));
    await waitFor(() => expect(rowIn('inProgress', B)).toBeNull());
    fireEvent.click(within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.menu'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Begun' }));
    await within(section('inProgress')).findByTestId('tasks.group.pending');
    act(() =>
      within(rowIn('todo', C) as HTMLElement)
        .getByTestId('tasks.move.handle')
        .focus(),
    );
    // another person begins C: it goes into the collapsed group as well
    const begunRow = { ...more[0]!, status: 'inProgress', last_activity_at: '2026-11-21T12:00:01.000Z' };
    act(() => putTasks(t.store, [begunRow as TaskRow]));
    await waitFor(() => expect(rowIn('todo', C)).toBeNull());
    expect(rowIn('todo', D)!.contains(document.activeElement)).toBe(true);
  });

  it('give the focus to the collapsed target also when the status changed while the row was lifted', async () => {
    const C = '0190f000-0000-7000-8000-00000000000c';
    const t = await workWorld();
    const rows = serve(t);
    rows.push(taskRow(t, { task_id: C, status: 'completed', main_session_id: null, state: 'idle', number: 3 }));
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise(() => undefined));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    const begun = () => within(section('inProgress')).getByTestId('tasks.group.header');
    fireEvent.click(begun());
    await waitFor(() => expect(rowIn('inProgress', B)).toBeNull());
    const handle = within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.handle');
    act(() => handle.focus());
    fireEvent.keyDown(handle, { key: ' ' });
    // another person completes A meanwhile: it is still lifted, now beside C in "Completed"
    const done = { ...rows[0]!, status: 'completed', last_activity_at: '2026-11-21T12:00:01.000Z' };
    act(() => putTasks(t.store, [done as TaskRow]));
    await waitFor(() => expect(rowIn('completed', A)).not.toBeNull());
    const moved = within(rowIn('completed', A) as HTMLElement).getByTestId('tasks.move.handle');
    expect(document.activeElement).toBe(moved);
    fireEvent.keyDown(moved, { key: 'ArrowDown' });
    fireEvent.keyDown(moved, { key: 'Enter' });
    await within(section('inProgress')).findByTestId('tasks.group.pending');
    expect(rowIn('completed', C)).not.toBeNull();
    expect(document.activeElement).toBe(begun());
  });

  it('keep the focus rule of the list while a kept move of a task it does not hold waits in a collapsed group', async () => {
    const C = '0190f000-0000-7000-8000-00000000000c';
    const D = '0190f000-0000-7000-8000-00000000000d';
    const t = await workWorld();
    const rows = serve(t);
    rows.push(taskRow(t, { task_id: C, status: 'todo', main_session_id: null, state: 'idle', number: 3 }));
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise(() => undefined));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    // the list's name for its kept move: the one a move of it writes
    fireEvent.click(within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.menu'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Begun' }));
    await waitFor(() => expect(Object.keys(t.store.getState().work.moves)).toHaveLength(1));
    const place = Object.keys(t.store.getState().work.moves)[0]!;
    cleanup();
    act(() => keepMove(t.store, place, { phase: 'pending', item: D, from: 'todo', to: 'inProgress' }));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    fireEvent.click(within(section('inProgress')).getByTestId('tasks.group.header'));
    await within(section('inProgress')).findByTestId('tasks.group.pending');
    // the focused row leaves by another person's change: the focus goes to the row beside it, as in every list
    act(() =>
      within(rowIn('todo', A) as HTMLElement)
        .getByTestId('tasks.move.handle')
        .focus(),
    );
    const begunRow = { ...rows[0]!, status: 'inProgress', last_activity_at: '2026-11-21T12:00:01.000Z' };
    act(() => putTasks(t.store, [begunRow as TaskRow]));
    await waitFor(() => expect(rowIn('todo', A)).toBeNull());
    expect(rowIn('todo', C)!.contains(document.activeElement)).toBe(true);
  });

  it('give the focus parked on a collapsed header to the waiting row once the group is expanded', async () => {
    const t = await workWorld();
    serve(t);
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise(() => undefined));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    const begun = () => within(section('inProgress')).getByTestId('tasks.group.header');
    fireEvent.click(begun());
    await waitFor(() => expect(rowIn('inProgress', B)).toBeNull());
    const handle = within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.handle');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'Enter' });
    await within(section('inProgress')).findByTestId('tasks.group.pending');
    expect(document.activeElement).toBe(begun());
    // the person expands the group while the move waits: the row's own handle is mounted a render later, at its
    // waiting place, and takes the focus the header held for the move
    fireEvent.click(begun());
    await waitFor(() => expect(rowIn('inProgress', A)).not.toBeNull());
    expect(document.activeElement).toBe(within(rowIn('inProgress', A) as HTMLElement).getByTestId('tasks.move.handle'));
  });

  it('give the focus back to the control of a refused move into a collapsed group, by keyboard and by the menu', async () => {
    const t = await workWorld();
    serve(t);
    let refuse: (value: unknown) => void = () => undefined;
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise((_, reject) => (refuse = reject)));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    const begun = () => within(section('inProgress')).getByTestId('tasks.group.header');
    fireEvent.click(begun());
    await waitFor(() => expect(rowIn('inProgress', B)).toBeNull());
    const control = (id: string) => within(rowIn('todo', A) as HTMLElement).getByTestId(id);
    // "Move to …" into the collapsed group: the header holds the focus while it waits
    control('tasks.move.menu').focus();
    fireEvent.click(control('tasks.move.menu'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Begun' }));
    await within(section('inProgress')).findByTestId('tasks.group.pending');
    expect(document.activeElement).toBe(begun());
    // refused: the row is back in "To do", and "Move to …" there has the focus again
    await act(async () => refuse(new HubError('conflict', 409, { reason: 'transition' })));
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    expect(document.activeElement).toBe(control('tasks.move.menu'));
    // a focus the person moved on purpose stays where it is
    fireEvent.click(screen.getByTestId('tasks.move.refused.dismiss'));
    const handle = control('tasks.move.handle');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowDown' });
    fireEvent.keyDown(handle, { key: 'Enter' });
    await within(section('inProgress')).findByTestId('tasks.group.pending');
    expect(document.activeElement).toBe(begun());
    const elsewhere = within(section('todo')).getByTestId('tasks.group.header');
    elsewhere.focus();
    await act(async () => refuse(new HubError('conflict', 409, { reason: 'transition' })));
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    expect(document.activeElement).toBe(elsewhere);
  });

  it('name no waiting row below a collapsed header while the rows do not move (the switch went off)', async () => {
    const t = await workWorld();
    serve(t);
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise(() => undefined));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    fireEvent.click(within(section('inProgress')).getByTestId('tasks.group.header'));
    fireEvent.click(within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.menu'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Begun' }));
    await within(section('inProgress')).findByTestId('tasks.group.pending');
    act(() => setSwitch(t.store, false));
    await waitFor(() => expect(screen.queryByTestId('tasks.group.pending')).toBeNull());
    expect(within(section('inProgress')).getByTestId('tasks.group.header')).not.toHaveAttribute('aria-describedby');
  });

  it('show a kept refusal above the list in whatever grouping it opens, say it once shown, and dismiss it', async () => {
    const t = await workWorld();
    serve(t);
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => new Promise((_, reject) => (answer = reject)));
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    fireEvent.click(within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.menu'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Completed' }));
    await waitFor(() => expect(rowIn('completed', A)).not.toBeNull());
    // the person leaves the list; it opens again without the grouping, and the hub refuses while it is shown
    cleanup();
    await mount(t, '');
    await waitFor(() => expect(screen.getAllByTestId('tasks.row').length).toBeGreaterThan(0));
    expect(screen.queryByTestId('tasks.move.refused')).toBeNull();
    await act(async () =>
      answer(new HubError('conflict', 409, { reason: 'condition', conditions: ['assignee_required'] })),
    );
    const refused = await screen.findByTestId('tasks.move.refused');
    // (the rows of this hub carry no title event: the words for a title not read yet)
    expect(refused).toHaveTextContent(/^#1 Loading title … was not moved to Completed: it first needs a person\./);
    expect(screen.getByTestId('tasks.move.live')).toHaveTextContent('it first needs a person');
    // opened again later, grouped by topic: shown above the list, and said only after the list was shown
    cleanup();
    await mount(t, 'topic');
    const live = screen.getByTestId('tasks.move.live');
    await waitFor(() => expect(live).toHaveTextContent('it first needs a person'));
    expect(screen.getByTestId('tasks.move.refused')).toHaveAttribute('data-reason', 'condition');
    // dismissed here: gone from the store, and the status groups show nothing of it either
    fireEvent.click(screen.getByTestId('tasks.move.refused.dismiss'));
    await waitFor(() => expect(screen.queryByTestId('tasks.move.refused')).toBeNull());
    expect(t.store.getState().work.moves).toEqual({});
    fireEvent.change(screen.getByTestId('tasks.group.by'), { target: { value: 'status' } });
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    expect(screen.queryByTestId('tasks.move.refused')).toBeNull();
  });

  it('give the focus of a dismissed kept refusal to the row: its handle grouped by status, its link without grouping', async () => {
    for (const by of ['status', '']) {
      const t = await workWorld();
      await keptRefusal(t);
      await mount(t, by);
      const dismiss = await screen.findByTestId('tasks.move.refused.dismiss');
      dismiss.focus();
      fireEvent.click(dismiss);
      await waitFor(() => expect(screen.queryByTestId('tasks.move.refused')).toBeNull());
      const row = document.querySelector<HTMLElement>(`[data-testid="tasks.row"][data-task="${A}"]`)!;
      const expected =
        by === 'status'
          ? within(rowIn('todo', A) as HTMLElement).getByTestId('tasks.move.handle')
          : // the row's control: on the Tasks page the button that shows the task in the preview (its dialog below
            // 1100 px), where a list of rows has the link
            row.querySelector<HTMLElement>('a[href], [data-testid="tasks.row.select"]')!;
      expect(document.activeElement).toBe(expected);
      cleanup();
    }
  });

  it('give the focus of a dismissed kept refusal of a task the list does not hold to the list, in any grouping', async () => {
    const C = '0190f000-0000-7000-8000-00000000000c';
    for (const by of ['status', '']) {
      const t = await workWorld();
      const place = await keptRefusal(t);
      act(() =>
        keepMove(t.store, place, {
          phase: 'refused',
          item: C,
          from: 'todo',
          to: 'completed',
          reason: 'transition',
          conditions: [],
        }),
      );
      await mount(t, by);
      // shown above the list also grouped by status, where no row of the task stands
      const dismiss = await screen.findByTestId('tasks.move.refused.dismiss');
      expect(screen.getByTestId('tasks.move.refused')).toHaveAttribute('data-item', C);
      dismiss.focus();
      fireEvent.click(dismiss);
      await waitFor(() => expect(screen.queryByTestId('tasks.move.refused')).toBeNull());
      expect(document.activeElement).toBe(screen.getByTestId('tasks.table'));
      expect(screen.getByTestId('tasks.table')).toHaveAttribute('tabindex', '-1');
      cleanup();
    }
  });

  it('bring a refusal into view above the bottom navigation of a phone when it appears', async () => {
    const scrolled: { element: Element; margin: string; options: unknown }[] = [];
    const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
    HTMLElement.prototype.scrollIntoView = function (this: HTMLElement, options?: unknown) {
      scrolled.push({ element: this, margin: this.style.scrollMarginBottom, options });
    };
    const nav = document.createElement('nav');
    nav.setAttribute('data-testid', 'shell.bottom');
    nav.getBoundingClientRect = () => ({ height: 64 }) as DOMRect;
    try {
      // without a bottom navigation (a wide screen): only the gap
      showAboveBottomNav(null);
      expect(scrolled).toHaveLength(0);
      const t = await workWorld();
      await keptRefusal(t);
      await mount(t, '');
      const refused = await screen.findByTestId('tasks.move.refused');
      await waitFor(() => expect(scrolled.some((item) => item.element === refused)).toBe(true));
      expect(scrolled.find((item) => item.element === refused)).toEqual({
        element: refused,
        margin: '8px',
        options: { block: 'nearest' },
      });
      // on a phone: the navigation's height and the gap below the refusal
      document.body.append(nav);
      showAboveBottomNav(refused);
      expect(scrolled.at(-1)).toEqual({ element: refused, margin: '72px', options: { block: 'nearest' } });
    } finally {
      nav.remove();
      if (original === undefined) delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView;
      else Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', original);
    }
  });

  it('keep a kept refusal in view while the page grows above it, until the person scrolls', async () => {
    const scrolled: Element[] = [];
    const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
    HTMLElement.prototype.scrollIntoView = function (this: HTMLElement) {
      scrolled.push(this);
    };
    // jsdom has no layout: the observer of the page's size is driven by hand
    const observers: { callback: ResizeObserverCallback; target: Element | null; on: boolean }[] = [];
    const before = globalThis.ResizeObserver;
    globalThis.ResizeObserver = class {
      private readonly entry: { callback: ResizeObserverCallback; target: Element | null; on: boolean };
      constructor(callback: ResizeObserverCallback) {
        this.entry = { callback, target: null, on: true };
        observers.push(this.entry);
      }
      observe(target: Element) {
        this.entry.target = target;
      }
      unobserve() {}
      disconnect() {
        this.entry.on = false;
      }
    } as unknown as typeof ResizeObserver;
    try {
      const t = await workWorld();
      await keptRefusal(t);
      await mount(t);
      const refused = await screen.findByTestId('tasks.move.refused');
      await waitFor(() => expect(scrolled).toContain(refused));
      const watching = observers.find((item) => item.target === document.body && item.on)!;
      expect(watching).toBeDefined();
      // the status groups render their rows above it: the refusal is brought into view again
      const count = scrolled.filter((element) => element === refused).length;
      act(() => watching.callback([], {} as ResizeObserver));
      expect(scrolled.filter((element) => element === refused)).toHaveLength(count + 1);
      // the person scrolls: from then on a change of the page's size no longer moves their view
      window.dispatchEvent(new Event('wheel'));
      expect(watching.on).toBe(false);
    } finally {
      globalThis.ResizeObserver = before;
      if (original === undefined) delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView;
      else Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', original);
    }
  });

  it("show the title alone as the preview's heading and the key beside the agent, as the prototype", async () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn((query: string) => ({
        matches: query === '(min-width: 1100px)' || query === '(min-width: 861px)',
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
    );
    try {
      const t = await workWorld();
      serve(t);
      await mount(t, '');
      const preview = await screen.findByTestId('tasks.preview');
      // the rows keep their key; the preview's heading is the title alone
      expect(screen.getAllByTestId('tasks.row.key').length).toBeGreaterThan(0);
      expect(
        within(preview).getByRole('heading', { level: 2 }).querySelector('[data-testid="tasks.row.key"]'),
      ).toBeNull();
      // the key stands in the fact "Agent" (the prototype's `model + PROTO.id(task.id)`)
      expect(within(preview).getByTestId('tasks.preview.key')).toHaveTextContent(/^#\d+$/);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('show no handle and no menu while the switch is off', async () => {
    const t = await workWorld(false);
    serve(t);
    await mount(t);
    await waitFor(() => expect(rowIn('todo', A)).not.toBeNull());
    expect(screen.queryByTestId('tasks.move.handle')).toBeNull();
    expect(screen.queryByTestId('tasks.move.menu')).toBeNull();
    expect(section('todo').className).toBe('flex min-w-0 flex-col gap-1');
    // the list container renders exactly as before work management: no focus ring, not focusable
    const list = screen.getByTestId('tasks.table');
    expect(list.className).toBe('flex flex-col gap-2');
    expect(list).not.toHaveAttribute('tabindex');
  });
});
