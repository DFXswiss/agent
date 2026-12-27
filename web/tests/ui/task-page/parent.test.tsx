// U-WEB-task-parent (ADR-906 section 2; WM-08): the parent of a task and its picker - only tasks one level above in
// the task's workgroup that the hub answers, found by key (through the hub's resolution), number (the hub's query) or a
// word of the title (over the bounded pages read), the hub's refusal in words, the focus on "Change the parent" after
// every outcome.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { PARENT_PAGES } from '../../../src/core/work/parents';
import type { WorkRow } from '../../../src/core/work/naming';
import { ParentField } from '../../../src/ui/screens/task/work/ParentField';
import { TOPIC } from '../../core/work/fixtures';
import { taskRow } from '../../core/tasks/world';
import { mountWork, workWorld, type WorkWorld } from '../work/world';
import { heard, held, named, stored, TASK, titled } from './kit';

afterEach(cleanup);

const E1 = '0190f000-0000-7000-8000-00000000e0e1';
const E2 = '0190f000-0000-7000-8000-00000000e0e2';
const S1 = '0190f000-0000-7000-8000-00000000e0f1';

function task(t: WorkWorld, id: string, fields: Record<string, unknown>, title: string): TaskRow {
  const row = taskRow(t, { task_id: id, ...fields }) as TaskRow;
  putTasks(t.store, [row]);
  titled(t, id, title);
  return row;
}

async function world(fields: Record<string, unknown> = {}) {
  const t = await workWorld();
  named(t);
  const row = stored(t, { issue_type: 'story', topic_id: TOPIC, ...fields }) as WorkRow;
  const epic1 = task(t, E1, { issue_type: 'epic', number: 21, key: { topic_id: TOPIC, number: 21 } }, 'Payments');
  const epic2 = task(t, E2, { issue_type: 'epic', number: 22 }, 'Onboarding');
  t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({ types: [] }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
    const query = JSON.parse(new URL(target, 'https://x').searchParams.get('query')!) as {
      where: { and: { field?: string; value?: unknown }[] };
    };
    const number = query.where.and.find((clause) => clause.field === 'number')?.value;
    if (number === 21) return { tasks: [epic1], next_before: null };
    if (number !== undefined) return { tasks: [], next_before: null };
    return { tasks: [epic1, epic2], next_before: null };
  });
  return { t, row, epic1, epic2 };
}

const change = () => screen.getByTestId('task.parent.change');
const candidates = () => screen.queryAllByTestId('task.parent.candidate');
const search = () => screen.getByTestId('task.parent.search');

async function openPicker() {
  fireEvent.click(change());
  await waitFor(() => expect(candidates().length).toBeGreaterThan(0));
}

describe('the parent of a task', () => {
  it('says an epic has none', async () => {
    const { t, row } = await world({ issue_type: 'epic' });
    mountWork(t, <ParentField row={row} writer />);
    expect(screen.getByTestId('task.parent')).toHaveTextContent('An epic has no parent.');
    expect(screen.queryByTestId('task.parent.change')).toBeNull();
  });

  it('names the parent by its key and title as a link, reads a parent the store does not hold', async () => {
    const { t, row } = await world({ parent_id: E1 });
    const view = mountWork(t, <ParentField row={row} writer={false} />);
    const link = screen.getByTestId('task.parent.link');
    expect(link).toHaveTextContent('SEC-21 Payments');
    expect(link).toHaveAttribute('href', `/o/${t.org}/t/${E1}`);
    expect(screen.queryByTestId('task.parent.change')).toBeNull();
    view.unmount();
    const unknown = '0190f000-0000-7000-8000-00000000e0e9';
    t.client.on(`GET /v1/tasks/${unknown}`, () => ({ task: taskRow(t, { task_id: unknown }), sessions: [] }));
    mountWork(t, <ParentField row={{ ...row, parent_id: unknown }} writer={false} />);
    expect(screen.getByTestId('task.parent.unread')).toHaveTextContent('Loading title …');
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${unknown}`)).toHaveLength(1));
    expect(await screen.findByTestId('task.parent.link')).toBeInTheDocument();
  });

  it('says no parent', async () => {
    const { t, row } = await world();
    mountWork(t, <ParentField row={row} writer={false} />);
    expect(screen.getByTestId('task.parent.none')).toHaveTextContent('No parent');
  });
});

describe('the parent picker', () => {
  it('offers the tasks one level above from the hub, filters them by a word of the title and chooses one', async () => {
    const { t, row } = await world();
    const answer = held<unknown>();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => answer.promise);
    mountWork(t, <ParentField row={row} writer />);
    expect(change()).toHaveAttribute('aria-expanded', 'false');
    await openPicker();
    expect(change()).toHaveAttribute('aria-expanded', 'true');
    expect(search()).toHaveFocus();
    // the hub was asked for the epics of the workgroup but the task itself
    const asked = new URL(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)[0]!.target, 'https://x');
    expect(JSON.parse(asked.searchParams.get('query')!).where.and[1]).toEqual({
      field: 'type',
      op: 'in',
      values: ['epic'],
    });
    expect(candidates().map((item) => item.textContent)).toEqual(['SEC-21 Payments', '#22 Onboarding']);
    expect(screen.getByTestId('task.parent.candidates')).toHaveAccessibleName(
      'Tasks that can be the parent of #9 Fix the login',
    );
    expect(screen.getByTestId('task.parent.scan')).toHaveTextContent('Every task one level above was searched.');
    fireEvent.change(search(), { target: { value: 'onboard' } });
    expect(candidates().map((item) => item.textContent)).toEqual(['#22 Onboarding']);
    fireEvent.change(search(), { target: { value: 'nothing like it' } });
    expect(candidates()).toHaveLength(0);
    expect(screen.getByTestId('task.parent.status')).toHaveTextContent('No task one level above matches.');
    fireEvent.change(search(), { target: { value: '' } });
    fireEvent.click(candidates()[1]!);
    expect(screen.queryByTestId('task.parent.picker')).toBeNull();
    expect(change()).toHaveFocus();
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ parent_id: E2 });
    expect(screen.getByTestId('task.parent.pending')).toBeInTheDocument();
    expect(change()).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(change());
    expect(screen.queryByTestId('task.parent.picker')).toBeNull();
    await act(async () => answer.resolve({ task: { ...row, parent_id: E2 } }));
    await waitFor(() =>
      expect(screen.getByTestId('task.parent.live')).toHaveTextContent(
        '#22 Onboarding is now the parent of #9 Fix the login.',
      ),
    );
    expect(change()).toHaveFocus();
  });

  it('puts the task titled exactly so first, although more titles before it hold the words', async () => {
    const { t, row } = await world();
    const rows = Array.from({ length: 11 }, (_, n) =>
      task(
        t,
        `0190f000-0000-7000-8000-00000000d1${String(n).padStart(2, '0')}`,
        { issue_type: 'epic', number: 40 + n },
        n === 10 ? 'Release 1' : `Release 1${n}`,
      ),
    );
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: rows, next_before: null }));
    mountWork(t, <ParentField row={row} writer />);
    await openPicker();
    fireEvent.change(search(), { target: { value: 'release 1' } });
    expect(candidates()).toHaveLength(8);
    expect(candidates()[0]).toHaveTextContent('#50 Release 1');
  });

  it('finds the parent by number through the hub', async () => {
    const { t, row } = await world();
    mountWork(t, <ParentField row={row} writer />);
    await openPicker();
    fireEvent.change(search(), { target: { value: '#21' } });
    expect(screen.getByTestId('task.parent.status')).toHaveTextContent('Searching …');
    await waitFor(() => expect(candidates().map((item) => item.textContent)).toEqual(['SEC-21 Payments']));
    fireEvent.change(search(), { target: { value: '5' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.parent.status')).toHaveTextContent('No task one level above matches.'),
    );
    // a failed read of a number: the failure in words with "Search again", never "no task matches"
    const answer = t.client.routes.get(`GET /v1/workgroups/${t.wg}/tasks`)!;
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (body, target) => {
      if (fail) throw new HubError('unavailable', 503);
      return answer(body, target);
    });
    fireEvent.change(search(), { target: { value: '21' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.parent.status')).toHaveTextContent('The tasks could not be read'),
    );
    expect(screen.getByTestId('task.parent.status')).not.toHaveTextContent('No task one level above matches.');
    expect(candidates()).toHaveLength(0);
    fail = false;
    const retry = screen.getByTestId('task.parent.number.retry');
    retry.focus();
    fireEvent.click(retry);
    // the button goes while the number is read again: the focus waits on the search field, never the body
    expect(search()).toHaveFocus();
    expect(screen.getByTestId('task.parent.status')).toHaveTextContent('Searching …');
    await waitFor(() => expect(candidates().map((item) => item.textContent)).toEqual(['SEC-21 Payments']));
    expect(screen.queryByTestId('task.parent.number.retry')).toBeNull();
    expect(search()).toHaveFocus();
  });

  it('says a failed read of the pages as a failure, not as "no task matches"', async () => {
    const { t, row } = await world();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    mountWork(t, <ParentField row={row} writer />);
    fireEvent.click(change());
    await waitFor(() => expect(screen.getByTestId('task.parent.scan')).toHaveTextContent('could not be read'));
    expect(screen.getByTestId('task.parent.status')).toHaveTextContent(/^$/);
    expect(screen.getByTestId('task.parent.further')).toBeInTheDocument();
  });

  it('reads the pages of a query of its own when the query changes, never with the cursor of the earlier one', async () => {
    const { t, row, epic1 } = await world({ issue_type: 'custom', type_id: 'own-sub' });
    // the own types arrive while the first page of the query without them is read
    const types = held<unknown>();
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => types.promise);
    const first = held<unknown>();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      const asked = new URL(target, 'https://x').searchParams;
      if (!asked.get('query')!.includes('own_type')) return first.promise;
      return { tasks: [{ ...epic1, task_id: 'own-std-task', issue_type: 'story' }], next_before: null };
    });
    mountWork(t, <ParentField row={row} writer />);
    fireEvent.click(change());
    // the query without the own types answers first, with a cursor of its own
    await act(async () => first.resolve({ tasks: [{ ...epic1, task_id: 'stale' }], next_before: 'stale-cursor' }));
    await waitFor(() => expect(screen.getByTestId('task.parent.scan')).toHaveTextContent('1 tasks one level above'));
    await act(async () =>
      types.resolve({
        types: [
          { type_id: 'own-sub', level: 'subtask', icon: 'chore', color: null, archived_at: null },
          { type_id: 'own-std', level: 'standard', icon: 'spike', color: null, archived_at: null },
        ],
      }),
    );
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(2));
    // the new query starts at its first page: one task read, all of it, nothing of the earlier query's page
    await waitFor(() => expect(screen.getByTestId('task.parent.scan')).toHaveTextContent('Every task one level above'));
    expect(candidates().map((item) => item.getAttribute('data-task'))).toEqual(['own-std-task']);
    for (const call of t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)) {
      expect(new URL(call.target, 'https://x').searchParams.get('before')).toBeNull();
    }
  });

  it('says a failed first page of a changed query, with none of the tasks of the earlier query', async () => {
    const { t, row, epic1 } = await world({ issue_type: 'custom', type_id: 'own-sub' });
    const types = held<unknown>();
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => types.promise);
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      if (new URL(target, 'https://x').searchParams.get('query')!.includes('own_type')) {
        throw new HubError('unavailable', 503);
      }
      return { tasks: [{ ...epic1, task_id: 'earlier' }], next_before: null };
    });
    mountWork(t, <ParentField row={row} writer />);
    fireEvent.click(change());
    await waitFor(() => expect(candidates()).toHaveLength(1));
    await act(async () =>
      types.resolve({
        types: [
          { type_id: 'own-sub', level: 'subtask', icon: 'chore', color: null, archived_at: null },
          { type_id: 'own-std', level: 'standard', icon: 'spike', color: null, archived_at: null },
        ],
      }),
    );
    await waitFor(() => expect(screen.getByTestId('task.parent.scan')).toHaveTextContent('could not be read'));
    expect(candidates()).toHaveLength(0);
  });

  it('says a parent whose read failed, with a retry', async () => {
    const { t, row } = await world();
    const unknown = '0190f000-0000-7000-8000-00000000e0e9';
    let answer: (() => unknown) | null = () => {
      throw new HubError('unavailable', 503);
    };
    const again = held<unknown>();
    t.client.on(`GET /v1/tasks/${unknown}`, () => (answer === null ? again.promise : answer()));
    mountWork(t, <ParentField row={{ ...row, parent_id: unknown }} writer={false} />);
    expect(await screen.findByTestId('task.parent.failed')).toHaveTextContent('The parent could not be read');
    expect(screen.queryByTestId('task.parent.unread')).toBeNull();
    // a retry that fails again keeps the button and its focus
    const retry = screen.getByTestId('task.parent.retry');
    retry.focus();
    fireEvent.click(retry);
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${unknown}`)).toHaveLength(2));
    await waitFor(() => expect(retry).not.toHaveAttribute('aria-disabled'));
    expect(retry).toHaveFocus();
    // while the parent is read again the button stays, focusable and ignoring activation, never the body
    answer = null;
    fireEvent.click(retry);
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${unknown}`)).toHaveLength(3));
    expect(retry).toHaveAttribute('aria-disabled', 'true');
    expect(retry).toHaveFocus();
    fireEvent.click(retry);
    expect(t.client.of(`GET /v1/tasks/${unknown}`)).toHaveLength(3);
    // the parent arrived: the focus goes to its link
    await act(async () => again.resolve({ task: taskRow(t, { task_id: unknown }), sessions: [] }));
    const link = await screen.findByTestId('task.parent.link');
    await waitFor(() => expect(link).toHaveFocus());
  });

  it('drops a failed read of the parent that arrives after the field went', async () => {
    const { t, row } = await world();
    const unknown = '0190f000-0000-7000-8000-00000000e0e7';
    const answer = held<unknown>();
    t.client.on(`GET /v1/tasks/${unknown}`, () => answer.promise);
    const view = mountWork(t, <ParentField row={{ ...row, parent_id: unknown }} writer={false} />);
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${unknown}`)).toHaveLength(1));
    view.unmount();
    await act(async () => answer.reject(new HubError('unavailable', 503)));
    expect(screen.queryByTestId('task.parent.failed')).toBeNull();
  });

  it('leaves the focus where it is when a parent arrives without a retry', async () => {
    const { t, row } = await world();
    const unknown = '0190f000-0000-7000-8000-00000000e0e8';
    t.client.on(`GET /v1/tasks/${unknown}`, () => ({ task: taskRow(t, { task_id: unknown }), sessions: [] }));
    mountWork(t, <ParentField row={{ ...row, parent_id: unknown }} writer={false} />);
    await screen.findByTestId('task.parent.link');
    expect(document.activeElement).toBe(document.body);
  });

  it('finds the parent by its key through the hub, and says a key of no task, of another level or a former one', async () => {
    const { t, row } = await world();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/21`, () => ({ task_id: E1, current: true }));
    t.client.on(`GET /v1/tasks/${E1}`, () => ({ task: t.store.getState().tasks.tasks[E1], sessions: [] }));
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/9`, () => ({ task_id: TASK, current: false }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
    mountWork(t, <ParentField row={row} writer />);
    await openPicker();
    fireEvent.change(search(), { target: { value: 'sec-21' } });
    expect(screen.getByTestId('task.parent.status')).toHaveTextContent('Searching …');
    await waitFor(() => expect(candidates().map((item) => item.textContent)).toEqual(['SEC-21 Payments']));
    fireEvent.change(search(), { target: { value: 'SEC-404' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.parent.status')).toHaveTextContent('SEC-404 names no task you can read.'),
    );
    const asked = t.client.calls.length;
    fireEvent.change(search(), { target: { value: 'NOPE-1' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.parent.status')).toHaveTextContent('NOPE-1 names no task you can read.'),
    );
    // a prefix of no topic the reader opened asks the hub nothing
    expect(t.client.calls.slice(asked).filter((call) => call.target.includes('/keys/'))).toEqual([]);
    // a key of a task of another level (a story, while a story looks for an epic)
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/31`, () => ({ task_id: S1, current: true }));
    task(t, S1, { issue_type: 'story', number: 31 }, 'Checkout');
    t.client.on(`GET /v1/tasks/${S1}`, () => ({ task: t.store.getState().tasks.tasks[S1], sessions: [] }));
    fireEvent.change(search(), { target: { value: 'SEC-31' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.parent.status')).toHaveTextContent(
        'SEC-31 is not one level above this task in its workgroup.',
      ),
    );
    // the task itself, by a former key: no candidate, and it says why
    fireEvent.change(search(), { target: { value: 'OPS-9' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.parent.status')).toHaveTextContent(
        'OPS-9 is not one level above this task in its workgroup.',
      ),
    );
    expect(candidates()).toHaveLength(0);
  });

  it('says a former key of a task that can be the parent', async () => {
    const { t, row } = await world();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/21`, () => ({ task_id: E1, current: false }));
    t.client.on(`GET /v1/tasks/${E1}`, () => ({ task: t.store.getState().tasks.tasks[E1], sessions: [] }));
    mountWork(t, <ParentField row={row} writer />);
    await openPicker();
    fireEvent.change(search(), { target: { value: 'SEC-21' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.parent.status')).toHaveTextContent('SEC-21 is a former key of this task.'),
    );
    expect(candidates()).toHaveLength(1);
    // a key whose task cannot be read after it resolved
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/22`, () => ({ task_id: E2, current: true }));
    t.client.on(`GET /v1/tasks/${E2}`, () => {
      throw new HubError('not_found', 404);
    });
    fireEvent.change(search(), { target: { value: 'SEC-022' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.parent.status')).toHaveTextContent('SEC-22 names no task you can read.'),
    );
    // a key whose task's read failed (not a 404): said as a failure, never as "no task"
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/23`, () => ({ task_id: E2, current: true }));
    t.client.on(`GET /v1/tasks/${E2}`, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.change(search(), { target: { value: 'SEC-23' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.parent.status')).toHaveTextContent('SEC-23 could not be opened. Try again.'),
    );
  });

  it('reads further pages on request, bounded, and says a failed read', async () => {
    const { t, row, epic1 } = await world();
    let page = 0;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      page += 1;
      if (page === 2) throw new HubError('unavailable', 503);
      return { tasks: [{ ...epic1, task_id: `e-${page}` }], next_before: `c${page}` };
    });
    mountWork(t, <ParentField row={row} writer />);
    fireEvent.click(change());
    await waitFor(() => expect(screen.getByTestId('task.parent.scan')).toHaveTextContent('1 tasks one level above'));
    const further = () => screen.getByTestId('task.parent.further');
    further().focus();
    fireEvent.click(further());
    // while the page is read the button stays, focusable and ignoring activation (never disabled, never the body)
    expect(further()).toHaveAttribute('aria-disabled', 'true');
    expect(further()).not.toBeDisabled();
    expect(further()).toHaveFocus();
    fireEvent.click(further());
    await waitFor(() => expect(screen.getByTestId('task.parent.scan')).toHaveTextContent('could not be read'));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(2);
    expect(further()).toHaveFocus();
    fireEvent.click(further());
    await waitFor(() => expect(screen.getByTestId('task.parent.scan')).toHaveTextContent('2 tasks one level above'));
    expect(further()).toHaveFocus();
    // the cursor of the page before
    expect(
      new URL(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).at(-1)!.target, 'https://x').searchParams.get('before'),
    ).toBe('c1');
    for (let more = 2; more < PARENT_PAGES; more += 1) {
      fireEvent.click(screen.getByTestId('task.parent.further'));
      await waitFor(() =>
        expect(screen.getByTestId('task.parent.scan')).toHaveTextContent(`${more + 1} tasks one level above`),
      );
    }
    // the bound: no further page, and the focus the button had is on the search field
    expect(screen.queryByTestId('task.parent.further')).toBeNull();
    expect(search()).toHaveFocus();
  });

  it('gives the focus of "Search further" to the search field once the last page is read', async () => {
    const { t, row, epic1 } = await world();
    let page = 0;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      page += 1;
      return { tasks: [{ ...epic1, task_id: `e-${page}` }], next_before: page === 1 ? 'c1' : null };
    });
    mountWork(t, <ParentField row={row} writer />);
    fireEvent.click(change());
    await waitFor(() => expect(screen.getByTestId('task.parent.scan')).toHaveTextContent('1 tasks one level above'));
    screen.getByTestId('task.parent.further').focus();
    fireEvent.click(screen.getByTestId('task.parent.further'));
    await waitFor(() => expect(screen.getByTestId('task.parent.scan')).toHaveTextContent('Every task one level above'));
    expect(screen.queryByTestId('task.parent.further')).toBeNull();
    expect(search()).toHaveFocus();
  });

  it('removes the parent of a standard task, never of a sub-task, and closes on Escape and Cancel', async () => {
    const { t, row } = await world({ parent_id: E1 });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('conflict', 409, { reason: 'hierarchy' });
    });
    const view = mountWork(t, <ParentField row={row} writer />);
    await openPicker();
    fireEvent.keyDown(screen.getByTestId('task.parent.picker'), { key: 'a' });
    fireEvent.keyDown(screen.getByTestId('task.parent.picker'), { key: 'Escape' });
    expect(screen.queryByTestId('task.parent.picker')).toBeNull();
    expect(change()).toHaveFocus();
    await openPicker();
    fireEvent.click(screen.getByTestId('task.parent.cancel'));
    expect(change()).toHaveFocus();
    await openPicker();
    fireEvent.click(screen.getByTestId('task.parent.remove'));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ parent_id: null });
    const refused = await screen.findByTestId('task.parent.refused');
    expect(refused).toHaveTextContent(
      'The parent of #9 Fix the login was not removed: a sub-task always has a parent.',
    );
    fireEvent.click(within(refused).getByTestId('task.parent.refused.dismiss'));
    expect(change()).toHaveFocus();
    view.unmount();
    // a sub-task: its parents are standard tasks, and it never loses its parent
    const sub = { ...row, issue_type: 'subtask', parent_id: S1 } as WorkRow;
    task(t, S1, { issue_type: 'story', number: 31 }, 'Checkout');
    mountWork(t, <ParentField row={sub} writer />);
    await openPicker();
    expect(screen.queryByTestId('task.parent.remove')).toBeNull();
    const asked = new URL(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).at(-1)!.target, 'https://x');
    expect(JSON.parse(asked.searchParams.get('query')!).where.and[1].values).toEqual(['story', 'task', 'bug']);
  });

  it('says each event of a parent change, also the same refusal twice in a row', async () => {
    const { t, row } = await world();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('conflict', 409, { reason: 'hierarchy' });
    });
    mountWork(t, <ParentField row={row} writer />);
    const said = heard(screen.getByTestId('task.parent.live'));
    for (let round = 0; round < 2; round += 1) {
      await openPicker();
      fireEvent.click(candidates()[0]!);
      fireEvent.click(
        within(await screen.findByTestId('task.parent.refused')).getByTestId('task.parent.refused.dismiss'),
      );
    }
    await waitFor(() => expect(said.texts).toHaveLength(4));
    said.stop();
    expect(said.texts[0]).toBe('SEC-21 Payments becomes the parent of #9 Fix the login, waiting for confirmation.');
    expect(said.texts[2]).toBe(said.texts[0]);
    expect(said.texts[3]).toBe(said.texts[1]);
  });

  it('says where a search stands once the typing rested, never "Searching" with every key', async () => {
    const { t, row } = await world();
    mountWork(t, <ParentField row={row} writer />);
    await openPicker();
    const region = screen.getByTestId('task.parent.announce');
    const said = heard(region);
    for (const text of ['n', 'no', 'not', 'noth', 'nothing']) fireEvent.change(search(), { target: { value: text } });
    // the visible line follows every key
    expect(screen.getByTestId('task.parent.status')).toHaveTextContent('No task one level above matches.');
    // the live region waits until the typing rested
    expect(region).toHaveTextContent(/^$/);
    await waitFor(() => expect(region).toHaveTextContent('No task one level above matches.'));
    said.stop();
    expect(said.texts).toEqual(['No task one level above matches.']);
    expect(region).toHaveAttribute('aria-live', 'polite');
  });

  it('says the hub refusal of a parent in words', async () => {
    const { t, row } = await world();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('conflict', 409, { reason: 'hierarchy' });
    });
    mountWork(t, <ParentField row={row} writer />);
    await openPicker();
    fireEvent.click(candidates()[0]!);
    expect(await screen.findByTestId('task.parent.refused')).toHaveTextContent(
      'The parent of #9 Fix the login was not changed: SEC-21 Payments is not one level above it in the same workgroup.',
    );
    expect(change()).toHaveFocus();
  });

  it('reads the own types of the organization for the levels and names the task by its handle without a key', async () => {
    const { t, row } = await world({ issue_type: 'custom', type_id: 'own-sub' });
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({
      types: [
        { type_id: 'own-sub', level: 'subtask', icon: 'chore', color: null, archived_at: null },
        { type_id: 'own-std', level: 'standard', icon: 'spike', color: null, archived_at: null },
      ],
    }));
    mountWork(t, <ParentField row={row} writer />);
    fireEvent.click(change());
    await waitFor(() => {
      const last = t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).at(-1);
      expect(last && JSON.parse(new URL(last.target, 'https://x').searchParams.get('query')!).where.and[1]).toEqual({
        or: [
          { field: 'type', op: 'in', values: ['story', 'task', 'bug'] },
          {
            and: [
              { field: 'type', op: '=', value: 'custom' },
              { field: 'own_type', op: 'in', values: ['own-std'] },
            ],
          },
        ],
      });
    });
    expect(change()).toHaveAccessibleName('Change the parent – #9 Fix the login');
  });
});
