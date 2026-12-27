// The dialog "Labels" of a task (ADR-455 section 3, `screens/task/TaskLabels.tsx`): the search of a long choice, a
// label the organization's list does not name, no label left to add, Escape, and a refused save that is still said on
// the card once the dialog is closed.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { TaskLabels } from '../../src/ui/screens/task/TaskLabels';
import { taskRow } from '../core/tasks/world';
import { fieldSet, label, mount, TASK, ticketWorld } from './ticketing-kit';

const id = (n: number) => `0190f000-0000-7000-8000-0000000003${String(n).padStart(2, '0')}`;
/** A label the task carries and the organization's list does not hold. */
const UNKNOWN = '0190f000-0000-7000-8000-0000000000e8';

/** The card of a task with the labels `own`, in an organization with the labels "Team 1" to "Team `count`"; the dialog
 *  is open. */
async function dialog(count: number, own: readonly string[]) {
  const { t } = await ticketWorld();
  for (let n = 1; n <= count; n += 1) label(t, 100 + n, id(n), { name: `Team ${n}` });
  fieldSet(t, 30, TASK, {}, own);
  const row = taskRow(t, { state: 'idle', main_session_id: null, number: 7 }) as TaskRow;
  act(() => putTasks(t.store, [row]));
  mount(t, <TaskLabels row={row} writer />);
  fireEvent.click(await screen.findByTestId('task.labels.edit'));
  return t;
}

const shown = (kind: 'current' | 'offered') =>
  screen.queryAllByTestId(`task.labels.${kind}`).map((row) => row.getAttribute('data-label'));
const add = (n: number) => {
  const row = screen.getAllByTestId('task.labels.offered').find((item) => item.getAttribute('data-label') === id(n))!;
  fireEvent.click(within(row).getByTestId('task.labels.add'));
};

describe('the dialog "Labels"', () => {
  it('searches a long choice by name, an unknown label by its words, and says when no label is left to add', async () => {
    const own = Array.from({ length: 19 }, (_, index) => id(index + 1));
    await dialog(21, [UNKNOWN, ...own]);
    // ten of the task's twenty labels and the search; the unknown one is named in words, never by its ID
    expect(shown('current')).toHaveLength(10);
    expect(screen.getByTestId('task.labels.picker.current.more')).toHaveTextContent('10 of 20');
    const unknown = screen.getAllByTestId('task.labels.current')[0]!;
    expect(unknown).toHaveAttribute('data-label', UNKNOWN);
    expect(unknown).toHaveTextContent(/^LabelRemove$/);
    expect(shown('offered')).toEqual([id(20), id(21)]);
    add(20);
    const search = screen.getByTestId('task.labels.picker.current.search');
    fireEvent.change(search, { target: { value: 'team 13' } });
    expect(shown('current')).toEqual([id(13)]);
    fireEvent.change(search, { target: { value: 'label' } });
    expect(shown('current')).toEqual([UNKNOWN]);
    expect(screen.queryByTestId('task.labels.picker.none')).toBeNull();
    add(21);
    expect(screen.getByTestId('task.labels.picker.none')).toHaveTextContent('No other label to add.');
    expect(shown('offered')).toEqual([]);
  });

  it('says that the organization has no label yet, which is not the same as none left to add', async () => {
    await dialog(0, []);
    expect(screen.getByTestId('task.labels.picker.empty')).toBeInTheDocument();
    expect(screen.getByTestId('task.labels.picker.none')).toHaveTextContent('The organization has no labels yet.');
  });

  it('closes with Escape and changes nothing', async () => {
    const t = await dialog(2, [id(1)]);
    add(2);
    fireEvent.keyDown(screen.getByTestId('task.labels.dialog'), { key: 'Escape' });
    expect(screen.queryByTestId('task.labels.dialog')).toBeNull();
    expect(screen.getAllByTestId('task.labels.chips.chip').map((chip) => chip.textContent)).toEqual(['Team 1']);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // opened again it starts from the task's labels, not from the choice left
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    expect(shown('current')).toEqual([id(1)]);
  });

  it('says a refused save on the card after the dialog is closed, until the dialog opens again', async () => {
    const t = await dialog(2, [id(1)]);
    t.client.on('POST /v1/events', () => {
      throw new HubError('forbidden', 403);
    });
    add(2);
    fireEvent.click(screen.getByTestId('task.labels.save'));
    const refused = within(screen.getByTestId('task.labels.dialog'));
    expect(await refused.findByTestId('task.labels.error')).toHaveAttribute('data-code', 'forbidden');
    await waitFor(() => expect(screen.getByTestId('task.labels.cancel')).toBeEnabled());
    fireEvent.click(screen.getByTestId('task.labels.cancel'));
    expect(screen.queryByTestId('task.labels.dialog')).toBeNull();
    expect(screen.getByTestId('task.labels.error')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.getAllByTestId('task.labels.chips.chip').map((chip) => chip.textContent)).toEqual(['Team 1']);
    fireEvent.click(screen.getByTestId('task.labels.edit'));
    expect(screen.queryByTestId('task.labels.error')).toBeNull();
  });
});
