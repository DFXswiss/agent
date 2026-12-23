// U-WEB-task-dates (ADR-906 sections 5 and 10; WM-22): the start and the due date of a task on the task page - the two
// dates the hub holds in words, the hub's overdue state, the form of a writer that says an order the hub would refuse
// before it sends, one write of what changed (an emptied field clears its date), the pending mark, the hub's refusal in
// words, and the focus on "Change dates" after every outcome.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putReaders } from '../../../src/core/store/slices/readers';
import { selectDirectory } from '../../../src/core/tasks/directory';
import type { WorkRow } from '../../../src/core/work/naming';
import { datesProblem, DAY_MAX, DAY_MIN, fieldDay } from '../../../src/core/work/days';
import { DatesSection } from '../../../src/ui/screens/task/work/DatesField';
import { TOPIC } from '../../core/work/fixtures';
import { mountWork, workWorld } from '../work/world';
import { held, named, stored, TASK } from './kit';

afterEach(cleanup);

async function world(fields: Record<string, unknown> = {}) {
  const t = await workWorld();
  named(t);
  const row = stored(t, { topic_id: TOPIC, ...fields }) as WorkRow;
  return { t, row, directory: selectDirectory(t.org)(t.store.getState()) };
}

const change = () => screen.getByTestId('task.dates.change');
const start = () => screen.getByTestId('task.dates.start.input');
const due = () => screen.getByTestId('task.dates.due.input');
const save = () => screen.getByTestId('task.dates.save');
const frame = () => act(() => new Promise<void>((done) => requestAnimationFrame(() => done())));

describe('the form of a date field', () => {
  it('takes a day of 1900 to 2999 that exists, an empty field as none', () => {
    expect([DAY_MIN, DAY_MAX]).toEqual(['1900-01-01', '2999-12-31']);
    expect(fieldDay('')).toBeNull();
    expect(fieldDay('2026-12-23')).toBe('2026-12-23');
    expect(fieldDay('2026-02-30')).toBeUndefined();
    expect(fieldDay('3000-01-01')).toBeUndefined();
    expect(datesProblem('', '')).toBeNull();
    expect(datesProblem('2026-12-01', '')).toBeNull();
    expect(datesProblem('2026-12-01', '2026-12-01')).toBeNull();
    expect(datesProblem('2026-12-02', '2026-12-01')).toBe('order');
    expect(datesProblem('2026-12', '2026-12-01')).toBe('invalid');
    expect(datesProblem('', 'x')).toBe('invalid');
  });
});

describe('the dates of a task', () => {
  it("names both dates in words, none where the task holds none, and the hub's overdue state", async () => {
    const { t, row, directory } = await world({ start_date: '2026-12-01', due_date: '2026-12-20' });
    putReaders(t.store, [{ task_id: TASK, overdue: true }]);
    const view = mountWork(t, <DatesSection row={row} writer={false} directory={directory} />);
    expect(screen.getByTestId('task.dates')).toHaveTextContent('Dates');
    expect(screen.getByTestId('task.dates.start')).toHaveTextContent('Start: Dec 1, 2026');
    expect(screen.getByTestId('task.dates.due')).toHaveTextContent('Due: Dec 20, 2026');
    expect(screen.getByTestId('task.dates.overdue')).toHaveTextContent('Overdue');
    // a reader without a writer's right sees no change
    expect(screen.queryByTestId('task.dates.change')).toBeNull();
    view.unmount();
    putReaders(t.store, [{ task_id: TASK, overdue: false }]);
    mountWork(
      t,
      <DatesSection row={{ ...row, start_date: null, due_date: null } as WorkRow} writer directory={directory} />,
      {
        locale: 'de',
      },
    );
    expect(screen.getByTestId('task.dates.start')).toHaveTextContent('Beginn: keines');
    expect(screen.getByTestId('task.dates.due')).toHaveTextContent('Fällig: keines');
    expect(screen.queryByTestId('task.dates.overdue')).toBeNull();
    expect(screen.getByTestId('task.dates.change')).toHaveTextContent('Daten ändern');
  });

  it('writes what changed, waits with the pending mark and keeps the focus on "Change dates"', async () => {
    const { t, row, directory } = await world({ start_date: '2026-12-01', due_date: '2026-12-20' });
    const answer = held<unknown>();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => answer.promise);
    mountWork(t, <DatesSection row={row} writer directory={directory} />);
    fireEvent.click(change());
    expect(screen.getByTestId('task.dates.form')).toHaveAccessibleName('The dates of #9 Fix the login');
    expect(start()).toHaveFocus();
    expect(start()).toHaveValue('2026-12-01');
    expect(start()).toHaveAttribute('min', DAY_MIN);
    expect(due()).toHaveAttribute('max', DAY_MAX);
    fireEvent.change(due(), { target: { value: '2027-01-10' } });
    fireEvent.click(save());
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ due_date: '2027-01-10' });
    await frame();
    expect(change()).toHaveFocus();
    expect(change()).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByTestId('task.dates.pending')).toBeInTheDocument();
    expect(screen.getByTestId('task.dates.live')).toHaveTextContent(
      'Saving the dates of #9 Fix the login (start Dec 1, 2026, due Jan 10, 2027), waiting for confirmation.',
    );
    // a click while the write waits opens nothing
    fireEvent.click(change());
    expect(screen.queryByTestId('task.dates.form')).toBeNull();
    await act(async () => answer.resolve({ task: { ...row, due_date: '2027-01-10' } }));
    await waitFor(() => expect(screen.queryByTestId('task.dates.pending')).toBeNull());
    expect(screen.getByTestId('task.dates.live')).toHaveTextContent(
      'Saved the dates of #9 Fix the login: start Dec 1, 2026, due Jan 10, 2027.',
    );
    expect(change()).toHaveFocus();
  });

  it('clears a date whose field was emptied, and sends nothing when nothing changed', async () => {
    const { t, row, directory } = await world({ start_date: '2026-12-01', due_date: '2026-12-20' });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, (body) => ({ task: { ...row, ...(body as object) } }));
    mountWork(t, <DatesSection row={row} writer directory={directory} />);
    fireEvent.click(change());
    fireEvent.click(save());
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(0);
    await frame();
    expect(change()).toHaveFocus();
    fireEvent.click(change());
    fireEvent.change(start(), { target: { value: '' } });
    fireEvent.click(save());
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ start_date: null });
    await waitFor(() =>
      expect(screen.getByTestId('task.dates.live')).toHaveTextContent(
        'Saved the dates of #9 Fix the login: start none, due Dec 20, 2026.',
      ),
    );
    await frame();
    fireEvent.click(change());
    fireEvent.change(due(), { target: { value: '' } });
    fireEvent.click(save());
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[1]!.body).toEqual({ due_date: null });
    await waitFor(() =>
      expect(screen.getByTestId('task.dates.live')).toHaveTextContent(
        'Saved the dates of #9 Fix the login: start Dec 1, 2026, due none.',
      ),
    );
  });

  it('says an order the hub would refuse before it sends, and a field that holds no day', async () => {
    const { t, row, directory } = await world();
    mountWork(t, <DatesSection row={row} writer directory={directory} />);
    fireEvent.click(change());
    expect(start()).toHaveValue('');
    fireEvent.change(start(), { target: { value: '2027-02-01' } });
    fireEvent.change(due(), { target: { value: '2027-01-01' } });
    const problem = screen.getByTestId('task.dates.problem');
    expect(problem).toHaveTextContent('The start date must not be after the due date.');
    expect(start()).toHaveAttribute('aria-describedby', problem.id);
    expect(due()).toHaveAttribute('aria-describedby', problem.id);
    expect(save()).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(save());
    expect(screen.getByTestId('task.dates.form')).toBeInTheDocument();
    // a day the browser's field takes but the hub does not (the years 1900 to 2999)
    fireEvent.change(due(), { target: { value: '3000-01-01' } });
    expect(screen.getByTestId('task.dates.problem')).toHaveTextContent(
      'Enter a date from 1900 to 2999, or leave the field empty.',
    );
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(0);
  });

  it('closes with "Cancel" and with Escape without a write, the focus back on "Change dates"', async () => {
    const { t, row, directory } = await world();
    mountWork(t, <DatesSection row={row} writer directory={directory} />);
    fireEvent.click(change());
    fireEvent.click(screen.getByTestId('task.dates.cancel'));
    expect(screen.queryByTestId('task.dates.form')).toBeNull();
    await frame();
    expect(change()).toHaveFocus();
    fireEvent.click(change());
    fireEvent.keyDown(start(), { key: 'a' });
    expect(screen.getByTestId('task.dates.form')).toBeInTheDocument();
    fireEvent.keyDown(start(), { key: 'Escape' });
    expect(screen.queryByTestId('task.dates.form')).toBeNull();
    await frame();
    expect(change()).toHaveFocus();
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(0);
  });

  it("says the hub's refusal in words, in the dates' own words for the order, and dismisses it", async () => {
    const { t, row, directory } = await world({ due_date: '2026-12-20' });
    let refusal: HubError = new HubError('request_invalid', 400, { pointers: ['/start_date'] });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw refusal;
    });
    mountWork(t, <DatesSection row={row} writer directory={directory} />);
    fireEvent.click(change());
    fireEvent.change(start(), { target: { value: '2026-12-10' } });
    fireEvent.click(save());
    const box = await screen.findByTestId('task.dates.refused');
    expect(box).toHaveTextContent(
      'The dates of #9 Fix the login were not saved: the start date must not be after the due date.',
    );
    expect(change()).toHaveFocus();
    dismissIn(box);
    expect(screen.queryByTestId('task.dates.refused')).toBeNull();
    expect(change()).toHaveFocus();
    refusal = new HubError('forbidden', 403);
    fireEvent.click(change());
    fireEvent.change(start(), { target: { value: '2026-12-11' } });
    fireEvent.click(save());
    expect(await screen.findByTestId('task.dates.refused')).toHaveTextContent(
      '#9 Fix the login was not changed: you may not change it.',
    );
  });
});

/** Dismisses the refusal in `box`. */
function dismissIn(box: HTMLElement) {
  fireEvent.click(box.querySelector('button')!);
}
