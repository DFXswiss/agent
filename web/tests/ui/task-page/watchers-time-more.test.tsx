// U-WEB-task-watchers-time, the rest (ADR-906 sections 9 and 10; WM-17): the watch button through a `task` frame of
// anybody's change; adding a watcher among the people of the workgroup (not the writer); the estimates in their form;
// a log with "set" for the remaining estimate, a corrected log in place, a retry with changed values as a new log; the
// notes that cannot be opened or read in words; the sums with the children; the ways to the full lists.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { frames, putReaders } from '../../../src/core/store/slices/readers';
import { selectDirectory } from '../../../src/core/tasks/directory';
import type { WorkLog } from '../../../src/core/work/worklogs';
import type { WorkRow } from '../../../src/core/work/naming';
import { TimeSection } from '../../../src/ui/screens/task/work/TimeField';
import { WatchersSection } from '../../../src/ui/screens/task/work/WatchersField';
import { putSealed, sealed, setSwitch, TOPIC } from '../../core/work/fixtures';
import { taskWorld } from '../../core/tasks/world';
import { appStandIn } from '../app-stand-in';
import { mountWork, type WorkWorld, workWorld as workWorldOf } from '../work/world';
import { chooseLogAction, held, logMenu, named, stored, TASK } from './kit';
import { explained } from '../explained';

/** People a test adds to those who read the workgroup (a large organization). */
const more = vi.hoisted(() => ({ people: [] as string[] }));

vi.mock('../../../src/core/work/watchers', async (original) => {
  const real = await original<typeof import('../../../src/core/work/watchers')>();
  return {
    ...real,
    nameable: (...args: Parameters<typeof real.nameable>) => [...real.nameable(...args), ...more.people],
  };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  more.people = [];
});

const id = (n: number) => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`;
const time = { original: 28800, remaining: 21600, spent: 3600 };

/** The world of a member (Bob) beside the organization's admin (Ada), work management on. */
async function world(fields: Record<string, unknown> = {}) {
  const base = await taskWorld({ member: true });
  setSwitch(base.store, true);
  const t: WorkWorld = { ...base, app: appStandIn({ store: base.store, tasks: base.context }) };
  named(t);
  const row = stored(t, { topic_id: TOPIC, ...fields }) as WorkRow;
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  return { t, row };
}

const log = (t: WorkWorld, n: number, over: Partial<WorkLog> = {}): WorkLog => ({
  worklog_id: id(n),
  user_id: t.me.id,
  started_at: '2026-12-14T08:00:00.000Z',
  seconds: 3600,
  created_at: '2026-12-14T10:00:00.000Z',
  created_by: t.me.id,
  voided_at: null,
  voided_by: null,
  replaces_id: null,
  ...over,
});

describe('the watch button through a change of anybody', () => {
  it('keeps its place, its state and the focus, marked pending, while a task frame made the reader stale', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: true }]);
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    const toggle = await screen.findByTestId('task.watchers.toggle');
    toggle.focus();
    // another person changed the task: the hub's frame makes the reader stale
    act(() => frames.task!(t.store, { task_id: TASK }));
    expect(screen.getByTestId('task.watchers.toggle')).toBe(toggle);
    expect(document.activeElement).toBe(toggle);
    expect(toggle).toHaveAccessibleName('Stop watching');
    expect(toggle).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByTestId('task.watchers.pending')).toBeInTheDocument();
    // a click while it waits changes nothing
    fireEvent.click(toggle);
    expect(t.client.of(`DELETE /v1/tasks/${TASK}/watch`)).toHaveLength(0);
    act(() => putReaders(t.store, [{ task_id: TASK, watching: false }]));
    expect(toggle).toHaveAccessibleName('Watch');
    expect(screen.queryByTestId('task.watchers.pending')).toBeNull();
  });
});

describe('a watcher added after a failed read', () => {
  it('keeps saying the failed read while the list read again fails, and shows the hub list once it is read', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    let fail = true;
    const admin = [...t.store.getState().orgs.byId[t.org]!.log!.state.principals.keys()].find((key) => key !== t.me.id);
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return {
        watchers: [{ user_id: admin, since: '2026-12-11T10:00:00.000Z', source: 'manual' }],
        next_before: null,
        total: 7,
      };
    });
    t.client.on(`POST /v1/tasks/${TASK}/watchers`, (body) => ({
      task_id: TASK,
      user_id: (body as { user_id: string }).user_id,
      watching: true,
    }));
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    await screen.findByTestId('task.watchers.failed');
    fireEvent.click(screen.getByTestId('task.watchers.add.open'));
    fireEvent.click((await screen.findAllByTestId('task.watchers.add.person.choice'))[0]!);
    fireEvent.click(screen.getByTestId('task.watchers.add.submit'));
    // the addition is the hub's; the list is read again and fails again: the failure and "Read again" stay, no count
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/watchers`)).toHaveLength(2));
    await waitFor(() => expect(screen.queryByTestId('task.watchers.add.person')).toBeNull());
    expect(screen.getByTestId('task.watchers.failed')).toBeInTheDocument();
    expect(screen.getByTestId('task.watchers.retry')).toBeInTheDocument();
    expect(screen.queryByTestId('task.watchers.count')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('task.watchers.retry'));
    await waitFor(() => expect(screen.getByTestId('task.watchers.count')).toHaveTextContent('Watchers: 7'));
    expect(screen.queryByTestId('task.watchers.failed')).toBeNull();
  });
});

describe('adding a watcher', () => {
  it('offers the people who read the workgroup but the writer, adds one through the hub and reads the list again', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    let added = false;
    const admin = [...t.store.getState().orgs.byId[t.org]!.log!.state.principals.keys()].find((key) => key !== t.me.id);
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () =>
      added
        ? {
            watchers: [{ user_id: admin, since: '2026-12-11T10:00:00.000Z', source: 'manual' }],
            next_before: null,
            total: 7,
          }
        : { watchers: [], next_before: null, total: 0 },
    );
    const answer = held<unknown>();
    t.client.on(`POST /v1/tasks/${TASK}/watchers`, async (body) => {
      await answer.promise;
      added = true;
      return { task_id: TASK, user_id: (body as { user_id: string }).user_id, watching: true };
    });
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    // the landing view lists nobody to choose: the picker opens on request (calm pages C3/C6)
    const opener = await screen.findByTestId('task.watchers.add.open');
    expect(opener).toHaveTextContent('Add a watcher');
    expect(opener).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('task.watchers.add.person')).toBeNull();
    expect(screen.queryByTestId('task.watchers.add.person.choice')).toBeNull();
    expect(screen.queryByTestId('task.watchers.add.submit')).toBeNull();
    fireEvent.click(opener);
    // the shared searchable picker of a person: one radio choice per person, the writer left out
    const picker = await screen.findByTestId('task.watchers.add.person');
    const choices = within(picker).getAllByTestId('task.watchers.add.person.choice');
    // the picker's first control takes the focus
    await waitFor(() => expect(choices[0]).toHaveFocus());
    expect(choices).toHaveLength(1);
    expect(picker).toHaveTextContent(admin!);
    // one person: no search, nothing hidden
    expect(within(picker).queryByTestId('task.watchers.add.person.search')).toBeNull();
    expect(within(picker).queryByTestId('task.watchers.add.person.more')).toBeNull();
    const submit = screen.getByTestId('task.watchers.add.submit');
    expect(submit).toBeDisabled();
    fireEvent.click(choices[0]!);
    fireEvent.click(submit);
    expect(screen.getByTestId('task.watchers.add.pending')).toBeInTheDocument();
    // a second click while it waits sends nothing more
    fireEvent.click(submit);
    await act(async () => answer.resolve(null));
    await waitFor(() => expect(screen.getByTestId('task.watchers.count')).toHaveTextContent('Watchers: 7'));
    expect(t.client.of(`POST /v1/tasks/${TASK}/watchers`).map((call) => call.body)).toEqual([{ user_id: admin }]);
    expect(screen.getByTestId('task.watchers.add.live')).toHaveTextContent(/now watches #9 Fix the login\./);
    // the picker closes, its opener stays and takes the focus (never the body)
    expect(screen.queryByTestId('task.watchers.add.person')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('task.watchers.add.open')).toHaveFocus());
    expect(document.activeElement).not.toBe(document.body);
    // opened again, nobody is chosen
    fireEvent.click(screen.getByTestId('task.watchers.add.open'));
    expect(await screen.findByTestId('task.watchers.add.person.choice')).not.toBeChecked();
    // more watchers than shown: the way to the full list
    expect(screen.getByTestId('task.watchers.all')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/watchers`);
    expect(screen.getByTestId('task.watchers.all')).toHaveTextContent('Show all 7 watchers');
  });

  it('says a refusal in words and gives the focus back to the person picker on dismissal', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    const admin = [...t.store.getState().orgs.byId[t.org]!.log!.state.principals.keys()].find((key) => key !== t.me.id);
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    t.client.on(`POST /v1/tasks/${TASK}/watchers`, () => {
      throw new HubError('quota_exceeded', 413);
    });
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(await screen.findByTestId('task.watchers.add.open'));
    const choice = await screen.findByTestId('task.watchers.add.person.choice');
    fireEvent.click(choice);
    fireEvent.click(screen.getByTestId('task.watchers.add.submit'));
    const refused = await screen.findByTestId('task.watchers.add.refused');
    // a refusal keeps the picker open
    expect(screen.getByTestId('task.watchers.add.panel')).toBeInTheDocument();
    expect(refused).toHaveAttribute('data-reason', 'quota');
    expect(refused).toHaveTextContent(/was not added\./);
    expect(t.client.of(`POST /v1/tasks/${TASK}/watchers`).map((call) => call.body)).toEqual([{ user_id: admin }]);
    fireEvent.click(within(refused).getByTestId('task.watchers.add.refused.dismiss'));
    // the chosen person stays chosen and takes the focus
    expect(choice).toBeChecked();
    expect(choice).toHaveFocus();
    expect(screen.queryByTestId('task.watchers.add.refused')).toBeNull();
  });

  it('offers a large workgroup searched and bounded, and keeps the focus in the picker when a search hid the choice', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    more.people = Array.from({ length: 30 }, (_, n) => id(800 + n));
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    t.client.on(`POST /v1/tasks/${TASK}/watchers`, () => {
      throw new HubError('forbidden', 403);
    });
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    // 31 people who read the workgroup, and none of them listed until the picker is opened
    fireEvent.click(await screen.findByTestId('task.watchers.add.open'));
    const picker = await screen.findByTestId('task.watchers.add.person');
    // at most ten shown, a search, and the note of how many match; the search takes the focus
    expect(within(picker).getAllByTestId('task.watchers.add.person.choice')).toHaveLength(10);
    expect(within(picker).getByTestId('task.watchers.add.person.more')).toHaveTextContent('Showing 10 of 31');
    const search = within(picker).getByTestId('task.watchers.add.person.search');
    await waitFor(() => expect(search).toHaveFocus());
    fireEvent.click(within(picker).getAllByTestId('task.watchers.add.person.choice')[0]!);
    // a search that matches nobody hides the chosen person; "Add" still adds the choice
    fireEvent.change(search, { target: { value: 'nobody of that name' } });
    expect(within(picker).queryAllByTestId('task.watchers.add.person.choice')).toHaveLength(0);
    fireEvent.click(screen.getByTestId('task.watchers.add.submit'));
    await screen.findByTestId('task.watchers.add.refused');
    expect(t.client.of(`POST /v1/tasks/${TASK}/watchers`)).toHaveLength(1);
    // refused, the picker stays and keeps the focus: its search, as no choice is shown
    await waitFor(() => expect(search).toHaveFocus());
  });

  it('drops a chosen person who is no longer offered, disables Add and says so calmly', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    const leaving = id(901);
    more.people = [leaving];
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(await screen.findByTestId('task.watchers.add.open'));
    const choices = await screen.findAllByTestId('task.watchers.add.person.choice');
    fireEvent.click(choices.find((choice) => (choice.closest('label')?.textContent ?? '').includes(leaving))!);
    expect(screen.getByTestId('task.watchers.add.submit')).not.toBeDisabled();
    // the person no longer reads the workgroup: the next render offers them no more
    more.people = [];
    act(() => putReaders(t.store, [{ task_id: TASK, watching: true }]));
    await waitFor(() => expect(screen.getByTestId('task.watchers.add.gone')).toBeInTheDocument());
    expect(screen.getByTestId('task.watchers.add.gone')).toHaveTextContent(/can no longer be added/);
    expect(screen.getByTestId('task.watchers.add.submit')).toBeDisabled();
    fireEvent.click(screen.getByTestId('task.watchers.add.submit'));
    expect(t.client.of(`POST /v1/tasks/${TASK}/watchers`)).toHaveLength(0);
    // choosing another person clears the notice
    fireEvent.click(screen.getAllByTestId('task.watchers.add.person.choice')[0]!);
    expect(screen.queryByTestId('task.watchers.add.gone')).toBeNull();
    expect(screen.getByTestId('task.watchers.add.submit')).not.toBeDisabled();
  });

  it('gives the focus to the picker when the chosen person who held it is no longer offered, never the body', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    const leaving = id(901);
    more.people = [leaving];
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(await screen.findByTestId('task.watchers.add.open'));
    const choices = await screen.findAllByTestId('task.watchers.add.person.choice');
    const choice = choices.find((item) => (item.closest('label')?.textContent ?? '').includes(leaving))!;
    fireEvent.click(choice);
    act(() => choice.focus());
    expect(choice).toHaveFocus();
    // the person no longer reads the workgroup: their choice, which held the focus, goes
    more.people = [];
    act(() => putReaders(t.store, [{ task_id: TASK, watching: true }]));
    await waitFor(() => expect(screen.getByTestId('task.watchers.add.gone')).toBeInTheDocument());
    expect(choice).not.toBeInTheDocument();
    // the picker's first control holds the focus
    await waitFor(() => expect(screen.getAllByTestId('task.watchers.add.person.choice')[0]).toHaveFocus());
    expect(document.activeElement).not.toBe(document.body);
  });

  it('leaves the focus where it is when the chosen person leaves while the focus is outside the picker', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    const leaving = id(901);
    more.people = [leaving];
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(await screen.findByTestId('task.watchers.add.open'));
    const choices = await screen.findAllByTestId('task.watchers.add.person.choice');
    const choice = choices.find((item) => (item.closest('label')?.textContent ?? '').includes(leaving))!;
    const other = choices.find((item) => item !== choice)!;
    fireEvent.click(choice);
    // the focus moves within the picker, then leaves it for the watch button
    act(() => other.focus());
    act(() => choice.focus());
    const toggle = screen.getByTestId('task.watchers.toggle');
    act(() => toggle.focus());
    more.people = [];
    act(() => putReaders(t.store, [{ task_id: TASK, watching: false }]));
    await waitFor(() => expect(screen.getByTestId('task.watchers.add.gone')).toBeInTheDocument());
    // the picker takes no focus it did not have
    expect(toggle).toHaveFocus();
  });

  it('closes the picker by Cancel and by Escape with the focus back on its opener, and adds nobody', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    more.people = Array.from({ length: 30 }, (_, n) => id(800 + n));
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    const opener = await screen.findByTestId('task.watchers.add.open');
    fireEvent.click(opener);
    fireEvent.click((await screen.findAllByTestId('task.watchers.add.person.choice'))[0]!);
    fireEvent.click(screen.getByTestId('task.watchers.add.cancel'));
    expect(screen.queryByTestId('task.watchers.add.panel')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('task.watchers.add.open')).toHaveFocus());
    // opened again: nothing is chosen; Escape closes it
    fireEvent.click(screen.getByTestId('task.watchers.add.open'));
    const search = await screen.findByTestId('task.watchers.add.person.search');
    expect(
      screen.getAllByTestId('task.watchers.add.person.choice').every((item) => !(item as HTMLInputElement).checked),
    ).toBe(true);
    fireEvent.keyDown(search, { key: 'ArrowDown' });
    expect(screen.getByTestId('task.watchers.add.panel')).toBeInTheDocument();
    fireEvent.keyDown(search, { key: 'Escape' });
    expect(screen.queryByTestId('task.watchers.add.panel')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('task.watchers.add.open')).toHaveFocus());
    expect(t.client.of(`POST /v1/tasks/${TASK}/watchers`)).toHaveLength(0);
  });

  it('keeps the picker open while an addition waits: Escape and Cancel do nothing then', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    const answer = held<unknown>();
    t.client.on(`POST /v1/tasks/${TASK}/watchers`, async (body) => {
      await answer.promise;
      return { task_id: TASK, user_id: (body as { user_id: string }).user_id, watching: true };
    });
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(await screen.findByTestId('task.watchers.add.open'));
    fireEvent.click(await screen.findByTestId('task.watchers.add.person.choice'));
    fireEvent.click(screen.getByTestId('task.watchers.add.submit'));
    fireEvent.keyDown(screen.getByTestId('task.watchers.add.person.choice'), { key: 'Escape' });
    expect(screen.getByTestId('task.watchers.add.panel')).toBeInTheDocument();
    expect(screen.getByTestId('task.watchers.add.cancel')).toBeDisabled();
    await act(async () => answer.resolve(null));
    await waitFor(() => expect(screen.getByTestId('task.watchers.add.open')).toHaveFocus());
  });

  it('shows no picker to a reader who writes nothing, and none when nobody else reads the workgroup', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    mountWork(t, <WatchersSection row={row} writer={false} directory={selectDirectory(t.org)(t.store.getState())} />);
    await screen.findByTestId('task.watchers.count');
    expect(screen.queryByTestId('task.watchers.add')).toBeNull();
  });
});

describe('the edges of the forms and the logs', () => {
  it('clears a refusal of the estimates when the form closes, in either order, and never leaves the focus on the body', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('forbidden', 403);
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    const refuse = async () => {
      fireEvent.click(await screen.findByTestId('task.time.estimate.open'));
      expect(explained('task.time.estimate.info')).toContain('A day has 8 hours');
      fireEvent.change(screen.getByTestId('task.time.estimate.original'), { target: { value: '2h' } });
      fireEvent.click(screen.getByTestId('task.time.estimate.save'));
      return screen.findByTestId('task.time.estimate.refused');
    };
    // save -> refused -> Cancel: the refusal goes with the form, the opener takes the focus
    await refuse();
    fireEvent.click(screen.getByTestId('task.time.estimate.cancel'));
    expect(screen.queryByTestId('task.time.estimate.refused')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('task.time.estimate.open')).toHaveFocus());
    // save -> refused -> Escape: the same
    await refuse();
    fireEvent.keyDown(screen.getByTestId('task.time.estimate.form'), { key: 'Escape' });
    expect(screen.queryByTestId('task.time.estimate.refused')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('task.time.estimate.open')).toHaveFocus());
    // refused -> Dismiss -> Cancel: the form's first field, then the opener; never the body
    const refused = await refuse();
    fireEvent.click(within(refused).getByTestId('task.time.estimate.refused.dismiss'));
    expect(screen.getByTestId('task.time.estimate.original')).toHaveFocus();
    fireEvent.click(screen.getByTestId('task.time.estimate.cancel'));
    await waitFor(() => expect(screen.getByTestId('task.time.estimate.open')).toHaveFocus());
    expect(document.activeElement).not.toBe(document.body);
  });

  it('opens the estimates empty where the hub holds none, and sends a change only once while it waits', async () => {
    const { t, row } = await world({ time: { original: null, remaining: null, spent: 0 } });
    putReaders(t.store, [{ task_id: TASK, time_total: { original: null, remaining: null, spent: 0 } }]);
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    const answer = held<unknown>();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, async () => {
      await answer.promise;
      return { task: row };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    // a reader without children: no sums
    expect(screen.queryByTestId('task.time.total')).toBeNull();
    expect(screen.getByTestId('task.time.original')).toHaveTextContent('none');
    fireEvent.click(screen.getByTestId('task.time.estimate.open'));
    expect(screen.getByTestId('task.time.estimate.original')).toHaveValue('');
    fireEvent.change(screen.getByTestId('task.time.estimate.original'), { target: { value: '1h' } });
    fireEvent.click(screen.getByTestId('task.time.estimate.save'));
    fireEvent.click(screen.getByTestId('task.time.estimate.save'));
    // Escape while the hub has not answered keeps the form
    fireEvent.keyDown(screen.getByTestId('task.time.estimate.form'), { key: 'Escape' });
    expect(screen.getByTestId('task.time.estimate.form')).toBeInTheDocument();
    await act(async () => answer.resolve(null));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(1);
  });

  it('checks the log in words, takes another start, keeps the form with a refusal, and sends once while it waits', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    const answer = held<unknown>();
    let refuse = true;
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, async (body) => {
      if (refuse) throw new HubError('forbidden', 403);
      await answer.promise;
      return { worklog: { ...log(t, 1), worklog_id: (body as { worklog_id: string }).worklog_id }, time };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(await screen.findByTestId('task.time.log.open'));
    const duration = screen.getByTestId('task.time.log.form.duration');
    expect(explained('task.time.log.form.info')).toContain('A day has 8 hours');
    fireEvent.change(duration, { target: { value: 'an hour' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    expect(screen.getByTestId('task.time.log.form.problem')).toHaveTextContent('between 1m and 168h');
    fireEvent.change(duration, { target: { value: '1h' } });
    fireEvent.change(screen.getByTestId('task.time.log.form.started'), { target: { value: '2026-12-10T09:30' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    const refused = await screen.findByTestId('task.time.log.form.refused');
    expect(refused).toHaveAttribute('data-reason', 'forbidden');
    fireEvent.click(within(refused).getByTestId('task.time.log.form.refused.dismiss'));
    expect(duration).toHaveFocus();
    refuse = false;
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    // Escape while the hub has not answered keeps the form
    fireEvent.keyDown(screen.getByTestId('task.time.log.form'), { key: 'Escape' });
    expect(screen.getByTestId('task.time.log.form')).toBeInTheDocument();
    await act(async () => answer.resolve(null));
    await waitFor(() => expect(screen.getByTestId('task.time.log.open')).toHaveFocus());
    const sent = t.client.of(`POST /v1/tasks/${TASK}/worklogs`).map((call) => call.body as { started_at: string });
    expect(sent).toHaveLength(2);
    expect(Date.parse(sent[1]!.started_at)).toBe(new Date('2026-12-10T09:30').getTime());
  });

  it('asks before a void, says a refusal in words in the dialog, keeps the log live, and voids once', async () => {
    const { t, row } = await world({ time });
    putSealed(t.store, t.wg, [sealed(t.wg, 1, 'task.worklog', id(1), { note: 'Paired with Bob' })]);
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [log(t, 1)], next_before: null, time }));
    const answer = held<unknown>();
    let refuse = true;
    t.client.on(`POST /v1/tasks/${TASK}/worklogs/${id(1)}/void`, async () => {
      if (refuse) throw new HubError('conflict', 409, { reason: 'voided' });
      await answer.promise;
      return { worklog: log(t, 1, { voided_at: '2026-12-14T11:00:00.000Z', voided_by: t.me.id }), time };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    expect(await screen.findByTestId('task.time.log.note')).toHaveTextContent('Paired with Bob');
    const item = screen.getByTestId('task.time.log.item');
    // "Void" stands in the row's menu, last, in the destructive group, never beside "Correct"
    fireEvent.click(logMenu(item));
    const destructive = within(item).getByTestId('task.time.log.menu.destructive');
    expect(within(destructive).getByTestId('task.time.log.void')).toHaveAttribute('data-destructive', 'true');
    expect(within(destructive).queryByTestId('task.time.log.correct')).toBeNull();
    fireEvent.click(within(item).getByTestId('task.time.log.void'));
    // nothing is sent before the confirmation; Cancel sends nothing and gives the focus back to the menu button
    const dialog = screen.getByTestId('task.time.void');
    expect(within(dialog).getByTestId('task.time.void.question')).toHaveTextContent(
      /Void the log of 1h by .* This cannot be undone\./,
    );
    fireEvent.click(within(dialog).getByTestId('task.time.void.cancel'));
    expect(t.client.of(`POST /v1/tasks/${TASK}/worklogs/${id(1)}/void`)).toHaveLength(0);
    await waitFor(() => expect(logMenu(item)).toHaveFocus());
    chooseLogAction(item, 'void');
    fireEvent.click(screen.getByTestId('task.time.void.confirm'));
    const error = await screen.findByTestId('task.time.void.error');
    expect(error).toHaveTextContent('#9 Fix the login: this log was voided or corrected meanwhile');
    expect(error).toHaveAttribute('role', 'alert');
    // said once: by the dialog's alert, not again by the row's live region
    expect(screen.getByTestId('task.time.log.item.live')).not.toHaveTextContent('voided or corrected meanwhile');
    expect(item).toHaveAttribute('data-state', 'live');
    refuse = false;
    fireEvent.click(screen.getByTestId('task.time.void.confirm'));
    // the confirm button waits for the hub: a second click sends nothing
    fireEvent.click(screen.getByTestId('task.time.void.confirm'));
    await act(async () => answer.resolve(null));
    await waitFor(() => expect(screen.getByTestId('task.time.log.item')).toHaveAttribute('data-state', 'voided'));
    expect(screen.queryByTestId('task.time.void')).toBeNull();
    // the row stays without its menu and takes the focus
    expect(within(screen.getByTestId('task.time.log.item')).queryByTestId('task.time.log.menu.more')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('task.time.log.item')).toHaveFocus());
    expect(t.client.of(`POST /v1/tasks/${TASK}/worklogs/${id(1)}/void`)).toHaveLength(2);
  });

  it('reads the first page of the logs again after a failure, the focus in the section', async () => {
    const { t, row } = await world({ time });
    let fail = true;
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { worklogs: [], next_before: null, time };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    const retry = await screen.findByTestId('task.time.logs.retry');
    fail = false;
    fireEvent.click(retry);
    expect(screen.getByTestId('task.time')).toHaveFocus();
    expect(await screen.findByTestId('task.time.logs.empty')).toBeInTheDocument();
    expect(screen.getByTestId('task.time')).toHaveFocus();
  });

  it('keeps the focus in the time section after Read again for a reader who writes nothing', async () => {
    const { t, row } = await world({ time });
    let fail = true;
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { worklogs: [], next_before: null, time };
    });
    mountWork(t, <TimeSection row={row} writer={false} directory={selectDirectory(t.org)(t.store.getState())} />);
    const retry = await screen.findByTestId('task.time.logs.retry');
    // the retry is the section's only control
    expect(within(screen.getByTestId('task.time')).getAllByRole('button')).toEqual([retry]);
    retry.focus();
    fail = false;
    fireEvent.click(retry);
    await screen.findByTestId('task.time.logs.empty');
    expect(document.activeElement).not.toBe(document.body);
    expect(screen.getByTestId('task.time')).toHaveFocus();
  });

  it('keeps the focus in the watchers section after Read again where no Watch button is shown', async () => {
    const { t, row } = await world();
    // the reader is not read: no Watch button, the retry is the section's only control
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      throw new HubError('unavailable', 503);
    });
    let fail = true;
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { watchers: [], next_before: null, total: 0 };
    });
    mountWork(t, <WatchersSection row={row} writer={false} directory={selectDirectory(t.org)(t.store.getState())} />);
    const retry = await screen.findByTestId('task.watchers.retry');
    expect(screen.queryByTestId('task.watchers.toggle')).toBeNull();
    retry.focus();
    fail = false;
    fireEvent.click(retry);
    await screen.findByTestId('task.watchers.count');
    expect(document.activeElement).not.toBe(document.body);
    expect(screen.getByTestId('task.watchers')).toHaveFocus();
  });

  it('offers no person to add where nobody else reads the workgroup', async () => {
    const t = await workWorldOf();
    putReaders(t.store, [{ task_id: TASK, watching: true }]);
    const row = stored(t) as WorkRow;
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    mountWork(t, <WatchersSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    await screen.findByTestId('task.watchers.count');
    expect(screen.queryByTestId('task.watchers.add')).toBeNull();
  });
});

describe('the estimates', () => {
  it('open in place, refuse a duration out of form in words, send only what changed, and give the focus back', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    const answer = held<unknown>();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, async () => {
      await answer.promise;
      return { task: { ...row, time: { ...time, original: 57600 } } };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    const opener = screen.getByTestId('task.time.estimate.open');
    fireEvent.click(opener);
    const original = screen.getByTestId('task.time.estimate.original');
    await waitFor(() => expect(original).toHaveFocus());
    expect(original).toHaveValue('1d');
    expect(screen.getByTestId('task.time.estimate.remaining')).toHaveValue('6h');
    // unchanged: nothing is sent, the form closes and the opener takes the focus
    fireEvent.click(screen.getByTestId('task.time.estimate.save'));
    await waitFor(() => expect(screen.getByTestId('task.time.estimate.open')).toHaveFocus());
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(0);
    fireEvent.click(screen.getByTestId('task.time.estimate.open'));
    fireEvent.change(screen.getByTestId('task.time.estimate.original'), { target: { value: 'two days' } });
    fireEvent.click(screen.getByTestId('task.time.estimate.save'));
    expect(screen.getByTestId('task.time.estimate.problem')).toHaveTextContent('Write each estimate as a duration');
    fireEvent.change(screen.getByTestId('task.time.estimate.original'), { target: { value: '2d' } });
    fireEvent.change(screen.getByTestId('task.time.estimate.remaining'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('task.time.estimate.save'));
    expect(screen.getByTestId('task.time.estimate.pending')).toBeInTheDocument();
    await act(async () => answer.resolve(null));
    await waitFor(() => expect(screen.getByTestId('task.time.estimate.open')).toHaveFocus());
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({
      estimate_seconds: 57600,
      remaining_seconds: null,
    });
    expect(screen.getByTestId('task.time.estimate.live')).toHaveTextContent(
      'The estimates of #9 Fix the login are saved.',
    );
  });

  it('says a refusal in words with the form kept, and closes by Escape and Cancel with the focus on the opener', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('request_invalid', 400);
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(screen.getByTestId('task.time.estimate.open'));
    fireEvent.change(screen.getByTestId('task.time.estimate.original'), { target: { value: '3d' } });
    fireEvent.click(screen.getByTestId('task.time.estimate.save'));
    const refused = await screen.findByTestId('task.time.estimate.refused');
    expect(refused).toHaveAttribute('data-reason', 'invalid');
    await waitFor(() => expect(screen.getByTestId('task.time.estimate.original')).toHaveFocus());
    fireEvent.click(within(refused).getByTestId('task.time.estimate.refused.dismiss'));
    expect(screen.getByTestId('task.time.estimate.original')).toHaveFocus();
    fireEvent.keyDown(screen.getByTestId('task.time.estimate.form'), { key: 'Escape' });
    await waitFor(() => expect(screen.getByTestId('task.time.estimate.open')).toHaveFocus());
    fireEvent.click(screen.getByTestId('task.time.estimate.open'));
    fireEvent.click(screen.getByTestId('task.time.estimate.cancel'));
    await waitFor(() => expect(screen.getByTestId('task.time.estimate.open')).toHaveFocus());
  });
});

describe('logs, corrections and notes', () => {
  it('sends set for the remaining estimate, a retry with changed values as a new log, and puts the log first', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [log(t, 1)], next_before: null, time }));
    let fail = true;
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
      if (fail) throw new HubError('unavailable', 503);
      const sent = body as { worklog_id: string; seconds: number };
      return { worklog: { ...log(t, 2), worklog_id: sent.worklog_id, seconds: sent.seconds }, time };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    await screen.findAllByTestId('task.time.log.item');
    fireEvent.click(screen.getByTestId('task.time.log.open'));
    fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: '2h' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.adjust.set'));
    fireEvent.change(screen.getByTestId('task.time.log.form.remaining'), { target: { value: 'soon' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    expect(screen.getByTestId('task.time.log.form.problem')).toHaveTextContent('new remaining estimate');
    fireEvent.change(screen.getByTestId('task.time.log.form.remaining'), { target: { value: '1h' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await screen.findByTestId('task.time.log.form.refused');
    // the same values again: the same log; changed values: a log of its own
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/worklogs`)).toHaveLength(2));
    fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: '3h' } });
    fail = false;
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await waitFor(() => expect(screen.getByTestId('task.time.log.open')).toHaveFocus());
    const sent = t.client.of(`POST /v1/tasks/${TASK}/worklogs`).map((call) => call.body as Record<string, unknown>);
    expect(sent.map((body) => [body.seconds, body.adjust, body.remaining_seconds])).toEqual([
      [7200, 'set', 3600],
      [7200, 'set', 3600],
      [10800, 'set', 3600],
    ]);
    expect(sent[1]!.worklog_id).toBe(sent[0]!.worklog_id);
    expect(sent[2]!.worklog_id).not.toBe(sent[0]!.worklog_id);
    const items = screen.getAllByTestId('task.time.log.item');
    expect(items.map((item) => item.dataset.worklog)).toEqual([sent[2]!.worklog_id, id(1)]);
    // no list was read again
    expect(t.client.of(`GET /v1/tasks/${TASK}/worklogs`)).toHaveLength(1);
  });

  it('corrects a log in place: the correction first, the old log replaced and focused, never removed', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({
      worklogs: [1, 2, 3, 4, 5].map((n) => log(t, n)),
      next_before: null,
      time,
    }));
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
      const sent = body as { worklog_id: string; seconds: number; replaces_id: string };
      return {
        worklog: { ...log(t, 9), worklog_id: sent.worklog_id, seconds: sent.seconds, replaces_id: sent.replaces_id },
        time,
      };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    await waitFor(() => expect(screen.getAllByTestId('task.time.log.item')).toHaveLength(5));
    const third = document.querySelector<HTMLElement>(`[data-worklog="${id(3)}"]`)!;
    chooseLogAction(third, 'correct');
    fireEvent.change(screen.getByTestId('task.time.correct.form.duration'), { target: { value: '45m' } });
    fireEvent.click(screen.getByTestId('task.time.correct.form.save'));
    await waitFor(() =>
      expect(document.querySelector(`[data-worklog="${id(3)}"]`)).toHaveAttribute('data-state', 'replaced'),
    );
    expect(document.activeElement).toBe(document.querySelector(`[data-worklog="${id(3)}"]`));
    const items = screen.getAllByTestId('task.time.log.item');
    expect(items).toHaveLength(5);
    expect(within(items[0]!).getByTestId('task.time.log.replaces')).toHaveTextContent('Corrects a log of 1h');
    expect(screen.getByTestId('task.time.logs.all')).toBeInTheDocument();
  });

  it('gives the focus to the correction where the newest five no longer show the corrected log', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({
      worklogs: [1, 2, 3, 4, 5].map((n) => log(t, n)),
      next_before: null,
      time,
    }));
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
      const sent = body as { worklog_id: string; replaces_id: string };
      return { worklog: { ...log(t, 9), worklog_id: sent.worklog_id, replaces_id: sent.replaces_id }, time };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    await waitFor(() => expect(screen.getAllByTestId('task.time.log.item')).toHaveLength(5));
    const fifth = document.querySelector<HTMLElement>(`[data-worklog="${id(5)}"]`)!;
    chooseLogAction(fifth, 'correct');
    // Escape and the form's Cancel give the focus back to the row's menu button
    fireEvent.click(screen.getByTestId('task.time.correct.form.cancel'));
    await waitFor(() => expect(logMenu(fifth)).toHaveFocus());
    chooseLogAction(fifth, 'correct');
    fireEvent.click(screen.getByTestId('task.time.correct.form.save'));
    await waitFor(() => expect(document.querySelector(`[data-worklog="${id(5)}"]`)).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(screen.getAllByTestId('task.time.log.item')[0]));
  });

  it('says a note that cannot be opened, one whose read failed, and one that could not be stored', async () => {
    const { t, row } = await world({ time });
    putSealed(t.store, t.wg, [
      {
        ...sealed(t.wg, 1, 'task.worklog', id(1), null, 'locked'),
        header: { id: 'e1', kind: 'task.worklog', ref: id(1) },
      },
    ]);
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({
      worklogs: [log(t, 1), log(t, 2)],
      next_before: null,
      time,
    }));
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => ({
      worklog: { ...log(t, 3), worklog_id: (body as { worklog_id: string }).worklog_id },
      time,
    }));
    t.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    const notes = await screen.findAllByTestId('task.time.log.note');
    expect(notes[0]).toHaveTextContent('The note cannot be opened in this browser.');
    await waitFor(() =>
      expect(screen.getAllByTestId('task.time.log.note')[1]).toHaveTextContent('The note could not be read.'),
    );
    fireEvent.click(screen.getByTestId('task.time.log.open'));
    fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: '1h' } });
    fireEvent.change(screen.getByTestId('task.time.log.form.note'), { target: { value: 'kept apart' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    // the log stands, its note not: the typed note stays in the form, focused, to be saved again or left
    const kept = await screen.findByTestId('task.time.log.form.note-kept');
    expect(within(kept).getByTestId('task.time.log.form.note-kept.note')).toHaveValue('kept apart');
    await waitFor(() => expect(within(kept).getByTestId('task.time.log.form.note-kept.note')).toHaveFocus());
    fireEvent.click(within(kept).getByTestId('task.time.log.form.note-kept.retry'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(2));
    await waitFor(() => expect(within(kept).getByTestId('task.time.log.form.note-kept.note')).toHaveFocus());
    fireEvent.click(within(kept).getByTestId('task.time.log.form.note-kept.close'));
    await waitFor(() =>
      expect(screen.getByTestId('task.time.log.live')).toHaveTextContent(
        '1h logged on #9 Fix the login. The log stands; whether its note was saved could not be confirmed.',
      ),
    );
    // only the answer may have been lost: never the claim that the note was not saved
    expect(screen.getByTestId('task.time.log.live')).not.toHaveTextContent('could not be saved');
    expect(screen.getByTestId('task.time.log.open')).toHaveFocus();
    // the log was sent once
    expect(t.client.of(`POST /v1/tasks/${TASK}/worklogs`)).toHaveLength(1);
  });

  it('gives the focus to the row when a note is read again, also once it was read, never the body', async () => {
    const { t, row } = await world({ time });
    let fail = true;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { events: [], next_before: null, head: 0 };
    });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [log(t, 1)], next_before: null, time }));
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    const retry = await screen.findByTestId('task.time.log.note.retry');
    const item = document.querySelector<HTMLElement>(`[data-worklog="${id(1)}"]`)!;
    retry.focus();
    fail = false;
    fireEvent.click(retry);
    // the button goes while the note is read: the row holds the focus
    expect(screen.queryByTestId('task.time.log.note.retry')).toBeNull();
    expect(document.activeElement).toBe(item);
    // and still once the note was read
    await waitFor(() => expect(screen.queryByTestId('task.time.log.note')).toBeNull());
    expect(document.activeElement).toBe(item);
  });

  it('saves a note again that could not be stored, and closes the form without one left empty', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => ({
      worklog: { ...log(t, 3), worklog_id: (body as { worklog_id: string }).worklog_id },
      time,
    }));
    let failNote = true;
    const stored = held<unknown>();
    t.client.on('POST /v1/events', async () => {
      if (failNote) throw new HubError('unavailable', 503);
      await stored.promise;
      return { results: [{ id: 'x', scope_id: t.wg, scope_seq: 7 }] };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(await screen.findByTestId('task.time.log.open'));
    fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: '1h' } });
    fireEvent.change(screen.getByTestId('task.time.log.form.note'), { target: { value: 'kept apart' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await screen.findByTestId('task.time.log.form.note-kept');
    failNote = false;
    fireEvent.click(screen.getByTestId('task.time.log.form.note-kept.retry'));
    // a second click while the note is on its way seals nothing more
    expect(screen.getByTestId('task.time.log.form.note-kept.pending')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('task.time.log.form.note-kept.retry'));
    await act(async () => stored.resolve(null));
    await waitFor(() =>
      expect(screen.getByTestId('task.time.log.live')).toHaveTextContent('1h logged on #9 Fix the login.'),
    );
    expect(screen.queryByTestId('task.time.log.form.note-kept')).toBeNull();
    expect(screen.getAllByTestId('task.time.log.item')).toHaveLength(1);
    // a note emptied in the kept form closes it without a note
    failNote = true;
    fireEvent.click(screen.getByTestId('task.time.log.open'));
    fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: '2h' } });
    fireEvent.change(screen.getByTestId('task.time.log.form.note'), { target: { value: 'second' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    const kept = await screen.findByTestId('task.time.log.form.note-kept');
    fireEvent.change(within(kept).getByTestId('task.time.log.form.note-kept.note'), { target: { value: ' ' } });
    fireEvent.click(within(kept).getByTestId('task.time.log.form.note-kept.retry'));
    // nothing more is sealed: the first try of "second" failed, the emptied note is no note
    await waitFor(() => expect(screen.queryByTestId('task.time.log.form.note-kept')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(3);
  });

  it('records a log once when only its note changed after a lost answer, and seals the note', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    // the hub stores the log but its answer is lost; a repetition of the same start, length and replaced log is
    // answered with the stored log (`_same` of `worklogs/store.py`)
    const stored = new Map<string, WorkLog>();
    let lose = true;
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
      const sent = body as { worklog_id: string; seconds: number };
      const known = stored.get(sent.worklog_id) ?? { ...log(t, 3), worklog_id: sent.worklog_id, seconds: sent.seconds };
      stored.set(sent.worklog_id, known);
      if (lose) {
        lose = false;
        throw new HubError('unavailable', 503);
      }
      return { worklog: known, time };
    });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 7 }] }));
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(await screen.findByTestId('task.time.log.open'));
    fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: '1h' } });
    fireEvent.change(screen.getByTestId('task.time.log.form.note'), { target: { value: 'first' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await screen.findByTestId('task.time.log.form.refused');
    // the person edits the note only, and also the change of the remaining estimate, and saves again
    fireEvent.change(screen.getByTestId('task.time.log.form.note'), { target: { value: 'edited' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.adjust.leave'));
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await waitFor(() => expect(screen.getByTestId('task.time.log.open')).toHaveFocus());
    const sent = t.client.of(`POST /v1/tasks/${TASK}/worklogs`).map((call) => call.body as { worklog_id: string });
    expect(sent).toHaveLength(2);
    expect(sent[1]!.worklog_id).toBe(sent[0]!.worklog_id);
    // one log, and the edited note sealed for it
    expect(stored.size).toBe(1);
    expect(screen.getAllByTestId('task.time.log.item')).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  /** A log of 1h whose first send fails (503) and whose second send the hub answers with `remaining`. */
  async function resend(
    first: { adjust: 'set' | 'auto'; remaining?: string },
    second: 'set' | 'auto' | 'leave',
    remaining: number,
  ) {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    let lose = true;
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
      const sent = body as { worklog_id: string };
      if (lose) {
        lose = false;
        throw new HubError('unavailable', 503);
      }
      return { worklog: { ...log(t, 3), worklog_id: sent.worklog_id }, time: { ...time, remaining } };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(await screen.findByTestId('task.time.log.open'));
    fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: '1h' } });
    fireEvent.click(screen.getByTestId(`task.time.log.form.adjust.${first.adjust}`));
    if (first.remaining !== undefined) {
      fireEvent.change(screen.getByTestId('task.time.log.form.remaining'), { target: { value: first.remaining } });
    }
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await screen.findByTestId('task.time.log.form.refused');
    fireEvent.click(screen.getByTestId(`task.time.log.form.adjust.${second}`));
    if (second === 'set') {
      fireEvent.change(screen.getByTestId('task.time.log.form.remaining'), { target: { value: '1h' } });
    }
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await waitFor(() => expect(screen.queryByTestId('task.time.log.form')).toBeNull());
    // the same log both times
    const sent = t.client
      .of(`POST /v1/tasks/${TASK}/worklogs`)
      .map((call) => (call.body as { worklog_id: string }).worklog_id);
    expect(new Set(sent).size).toBe(1);
    return screen.getByTestId('task.time.log.live');
  }

  it('keeps one ID per start, length and replaced log for the form: A (lost), B (failed), A again sends the first ID', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    let calls = 0;
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
      calls += 1;
      if (calls < 3) throw new HubError('unavailable', 503);
      return { worklog: { ...log(t, 3), worklog_id: (body as { worklog_id: string }).worklog_id }, time };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    fireEvent.click(await screen.findByTestId('task.time.log.open'));
    const send = async (duration: string) => {
      fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: duration } });
      fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    };
    await send('1h');
    await screen.findByTestId('task.time.log.form.refused');
    await send('2h');
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/worklogs`)).toHaveLength(2));
    await screen.findByTestId('task.time.log.form.refused');
    await send('1h');
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/worklogs`)).toHaveLength(3));
    const sent = t.client
      .of(`POST /v1/tasks/${TASK}/worklogs`)
      .map((call) => call.body as { worklog_id: string; seconds: number });
    expect(sent.map((body) => body.seconds)).toEqual([3600, 7200, 3600]);
    // the first and the third are the same log: the hub takes it once
    expect(sent[2]!.worklog_id).toBe(sent[0]!.worklog_id);
    expect(sent[1]!.worklog_id).not.toBe(sent[0]!.worklog_id);
  });

  it('says the log was stored before only when the hub did not take a "set" of the resend: a real repetition', async () => {
    // the first send is stored with "set 3h", its answer lost; the resend with "set 1h" gets the stored log and 3h
    const live = await resend({ adjust: 'set', remaining: '3h' }, 'set', 10800);
    expect(live).toHaveTextContent(
      'The log of 1h on #9 Fix the login was already stored by an earlier send, so the remaining estimate set now was not taken: it is 3h.',
    );
    expect(live).not.toHaveTextContent('logged on');
  });

  it.each(['auto', 'leave'] as const)(
    'says what holds after a real repetition met by a resend with "%s": logged, the remaining estimate now, no claim',
    async (second) => {
      // the first send is stored with "set 3h"; the answer to "auto" or "leave" cannot tell a repetition
      const live = await resend({ adjust: 'set', remaining: '3h' }, second, 10800);
      expect(live).toHaveTextContent('1h logged on #9 Fix the login. The remaining estimate is now 3h.');
      expect(live).not.toHaveTextContent('earlier send');
    },
  );

  it('never claims an earlier send when the first send was not stored (the probe of review 1)', async () => {
    // remaining 6h; the first "auto" send fails and stores nothing; the remaining estimate became 4h meanwhile; the
    // resend is stored fresh and the hub answers 3h
    const live = await resend({ adjust: 'auto' }, 'auto', 10800);
    expect(live).toHaveTextContent('1h logged on #9 Fix the login. The remaining estimate is now 3h.');
    expect(live).not.toHaveTextContent('earlier send');
    cleanup();
    // a "set" of a resend stored fresh is taken: logged, with the estimate it set
    const set = await resend({ adjust: 'set', remaining: '3h' }, 'set', 3600);
    expect(set).toHaveTextContent('1h logged on #9 Fix the login. The remaining estimate is now 1h.');
    expect(set).not.toHaveTextContent('earlier send');
  });

  it('says "logged" when the resend was the send the hub took, and reads no page of notes again', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [log(t, 1)], next_before: null, time }));
    // more notes than the newest page: a new log's note is read by its ID, the page itself never again
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: 900, head: 1200 }));
    // the first send never reached the hub; the resend with "auto" is stored: 6h - 1h
    let lose = true;
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
      if (lose) {
        lose = false;
        throw new HubError('unavailable', 503);
      }
      return {
        worklog: { ...log(t, 4), worklog_id: (body as { worklog_id: string }).worklog_id },
        time: { ...time, remaining: 18000 },
      };
    });
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    await waitFor(() => expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(2));
    fireEvent.click(await screen.findByTestId('task.time.log.open'));
    fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: '1h' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.adjust.set'));
    fireEvent.change(screen.getByTestId('task.time.log.form.remaining'), { target: { value: '3h' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await screen.findByTestId('task.time.log.form.refused');
    fireEvent.click(screen.getByTestId('task.time.log.form.adjust.auto'));
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await waitFor(() =>
      expect(screen.getByTestId('task.time.log.live')).toHaveTextContent('1h logged on #9 Fix the login'),
    );
    expect(screen.getByTestId('task.time.log.live')).not.toHaveTextContent('already stored');
    // the new log's note is read by its ID; the newest page of notes is not read again
    await waitFor(() => expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(3));
    const reads = t.client
      .of(`GET /v1/scopes/${t.wg}/events`)
      .map((call) => new URLSearchParams(call.target.split('?')[1]).get('ref'));
    expect(reads).toEqual([null, id(1), expect.stringMatching(/^[0-9a-f-]{36}$/)]);
  });

  it('fills a correction opened before the note arrived with the note, unless the person typed there', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({
      worklogs: [log(t, 1), log(t, 2)],
      next_before: null,
      time,
    }));
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    await waitFor(() => expect(screen.getAllByTestId('task.time.log.item')).toHaveLength(2));
    const [first, second] = screen.getAllByTestId('task.time.log.item');
    chooseLogAction(first!, 'correct');
    chooseLogAction(second!, 'correct');
    const [untouched, typed] = screen.getAllByTestId('task.time.correct.form.note');
    expect(untouched).toHaveValue('');
    fireEvent.change(typed!, { target: { value: 'my own words' } });
    // the notes arrive after the forms opened
    act(() =>
      putSealed(t.store, t.wg, [
        sealed(t.wg, 1, 'task.worklog', id(1), { note: 'Paired with Bob' }),
        sealed(t.wg, 2, 'task.worklog', id(2), { note: 'Second note' }),
      ]),
    );
    await waitFor(() => expect(untouched).toHaveValue('Paired with Bob'));
    expect(typed).toHaveValue('my own words');
  });

  it('starts a correction from the log and its opened note', async () => {
    const { t, row } = await world({ time });
    putSealed(t.store, t.wg, [sealed(t.wg, 1, 'task.worklog', id(1), { note: 'Paired with Bob' })]);
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [log(t, 1)], next_before: null, time }));
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    await waitFor(() => expect(screen.getByTestId('task.time.log.note')).toHaveTextContent('Paired with Bob'));
    chooseLogAction(screen.getByTestId('task.time.log.item'), 'correct');
    expect(screen.getByTestId('task.time.correct.form.note')).toHaveValue('Paired with Bob');
    expect(screen.getByTestId('task.time.correct.form.duration')).toHaveValue('1h');
  });

  it('names the sums with the children from the per-reader object, and reads nothing without the time', async () => {
    const { t, row } = await world({ time });
    putReaders(t.store, [
      {
        task_id: TASK,
        children: { total: 2, todo: 1, inProgress: 0, completed: 1 },
        time_total: { original: 57600, remaining: null, spent: 7200 },
      },
    ]);
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: 'c1', time }));
    mountWork(t, <TimeSection row={row} writer={false} directory={selectDirectory(t.org)(t.store.getState())} />);
    expect(screen.getByTestId('task.time.total')).toHaveTextContent(
      'With its children: 2h logged, none remaining of 2d',
    );
    expect(await screen.findByTestId('task.time.logs.empty')).toHaveTextContent('No time is logged on this task.');
    expect(screen.queryByTestId('task.time.log.open')).toBeNull();
  });
});
