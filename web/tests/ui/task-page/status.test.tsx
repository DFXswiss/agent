// U-WEB-task-status (ADR-906 sections 1 and 10; WM-08): the status button of the task page - the lozenge for a reader,
// the hub's moves for a writer, a move pending until the hub answers, the hub's refusals in words, a resolution asked
// for where the hub requires one, the focus on the button after every outcome, one announcement per event.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { StatusButton } from '../../../src/ui/screens/task/work/StatusButton';
import { putSealed, sealed, STATUS, WORKFLOW } from '../../core/work/fixtures';
import { mountWork, workWorld } from '../work/world';
import { heard, held, named, stored, TASK, withoutOrgKey } from './kit';

afterEach(cleanup);

const DONE = '0190f000-0000-7000-8000-00000000f103';
const TR_REVIEW = '0190f000-0000-7000-8000-00000000f201';

const moves = (over: Record<string, unknown> = {}) => ({
  task_id: TASK,
  workflow_id: WORKFLOW,
  category: 'todo',
  status_id: null,
  transitions: [
    { transition_id: TR_REVIEW, to_status_id: STATUS, category: 'inProgress', blocked_by: [] },
    { transition_id: null, to_status_id: null, category: 'inProgress', blocked_by: [] },
    {
      transition_id: 't-done',
      to_status_id: DONE,
      category: 'completed',
      blocked_by: [{ condition: 'assignee_required', field: 'assignee_id' }],
    },
    {
      transition_id: 't-shipped',
      to_status_id: null,
      category: 'completed',
      blocked_by: [{ condition: 'resolution_required', field: 'resolution_id' }],
    },
  ],
  ...over,
});

/** The world with the names, a task and the hub's moves; the transition "Send to review" has a name of its own. */
async function world(on: boolean | null = true) {
  const t = await workWorld(on);
  named(t);
  putSealed(t.store, t.org, [
    sealed(t.org, 220, 'workflow.profile', WORKFLOW, {
      name: 'Review flow',
      statuses: { [STATUS]: 'In review', [DONE]: 'Done' },
      transitions: { [TR_REVIEW]: 'Send to review' },
    }),
  ]);
  const row = stored(t);
  t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => moves());
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return { t, row };
}

const button = () => screen.getByTestId('task.status.button');
const live = () => screen.getByTestId('task.status.live');
const items = () => screen.getAllByTestId('task.status.button.item');

async function openMenu() {
  fireEvent.click(button());
  await screen.findByRole('menu');
  await waitFor(() => expect(items().length).toBeGreaterThan(0));
}

describe('the status of a reader', () => {
  it('is the lozenge with its spoken label, and nothing is read', async () => {
    const { t } = await world();
    mountWork(t, <StatusButton row={t.store.getState().tasks.tasks[TASK]!} writer={false} beside={<i>working</i>} />);
    expect(screen.getByTestId('task.status.lozenge')).toHaveTextContent('Status: To do');
    expect(screen.queryByTestId('task.status.button')).toBeNull();
    expect(screen.getByText('working')).toBeInTheDocument();
    expect(t.client.of(`GET /v1/tasks/${TASK}/transitions`)).toHaveLength(0);
  });

  it('shows an own status by its name, and by its category to a reader without the organization key', async () => {
    const { t } = await world();
    const row = stored(t, { status: 'inProgress', status_id: STATUS });
    const view = mountWork(t, <StatusButton row={row} writer={false} />);
    expect(screen.getByTestId('task.status.lozenge')).toHaveTextContent('In review');
    view.unmount();
    withoutOrgKey(t);
    mountWork(t, <StatusButton row={row} writer={false} />);
    expect(screen.getByTestId('task.status.lozenge')).toHaveTextContent('Begun');
  });
});

describe('the status button of a writer', () => {
  it('reads the moves only once the person reaches for the button: focus, the pointer or a click', async () => {
    const { t, row } = await world();
    const calls = () => t.client.of(`GET /v1/tasks/${TASK}/transitions`);
    const first = mountWork(t, <StatusButton row={row} writer />);
    // nothing beside the page's own reads
    await act(async () => undefined);
    expect(calls()).toHaveLength(0);
    fireEvent.focus(button());
    await waitFor(() => expect(calls()).toHaveLength(1));
    // once wanted it stays read; a further focus reads nothing again
    fireEvent.focus(button());
    expect(calls()).toHaveLength(1);
    first.unmount();
    const second = mountWork(t, <StatusButton row={row} writer />);
    fireEvent.pointerEnter(button());
    await waitFor(() => expect(calls()).toHaveLength(2));
    second.unmount();
    mountWork(t, <StatusButton row={row} writer />);
    fireEvent.click(button());
    await waitFor(() => expect(items().length).toBeGreaterThan(0));
    expect(calls()).toHaveLength(3);
  });

  it('reads the moves once and offers them by the transition name, else by the target status', async () => {
    const { t, row } = await world();
    mountWork(t, <StatusButton row={row} writer />);
    expect(button()).toHaveAccessibleName('Status: To do – change');
    expect(button()).toHaveAttribute('aria-expanded', 'false');
    await openMenu();
    expect(button()).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('menu')).toHaveAccessibleName('Move #9 Fix the login to');
    expect(items().map((item) => item.textContent)).toEqual([
      'Send to review',
      'Begun',
      'Done – needs a person',
      'Completed',
    ]);
    // the move that still needs a person is shown and cannot be chosen
    expect(items()[2]).toHaveAttribute('aria-disabled', 'true');
    expect(items()[3]).not.toHaveAttribute('aria-disabled');
    // the first move has the focus
    expect(items()[0]).toHaveFocus();
    expect(t.client.of(`GET /v1/tasks/${TASK}/transitions`)).toHaveLength(1);
  });

  it('names a move into a default status by its category, as the lozenge shows a task in it', async () => {
    const { t, row } = await world();
    const workflow = held<unknown>();
    t.client.on(`GET /v1/orgs/${t.org}/workflows/${WORKFLOW}`, () => workflow.promise);
    mountWork(t, <StatusButton row={row} writer />);
    fireEvent.click(button());
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/workflows/${WORKFLOW}`)).toHaveLength(1));
    // while the default statuses are read the menu still says "Loading": no item changes its name under the person
    const menu = screen.getByRole('menu');
    expect(menu).toHaveAttribute('aria-busy', 'true');
    expect(within(menu).getByRole('menuitem')).toHaveTextContent('Loading the moves …');
    expect(screen.queryByTestId('task.status.button.item')).toBeNull();
    await act(async () =>
      workflow.resolve({
        workflow: { statuses: [{ status_id: DONE, category: 'completed', category_default: true }] },
      }),
    );
    await waitFor(() => expect(items()[2]).toHaveTextContent('Completed – needs a person'));
    expect(items()[0]).toHaveFocus();
    // read once per workflow
    expect(t.client.of(`GET /v1/orgs/${t.org}/workflows/${WORKFLOW}`)).toHaveLength(1);
  });

  it('moves through the menu with the keyboard and closes it with Escape, the focus back on the button', async () => {
    const { t, row } = await world();
    mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    const menu = screen.getByRole('menu');
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(items()[1]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'End' });
    expect(items()[3]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(items()[0]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'ArrowUp' });
    expect(items()[3]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'Home' });
    expect(items()[0]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'a' });
    expect(items()[0]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(button()).toHaveFocus();
    // the button closes the menu it opened; the focus going to the button keeps it open until the click
    await openMenu();
    fireEvent.blur(screen.getByRole('menu'), { relatedTarget: button() });
    expect(screen.getByRole('menu')).toBeInTheDocument();
    fireEvent.click(button());
    expect(screen.queryByRole('menu')).toBeNull();
    // the focus leaving to elsewhere closes it
    await openMenu();
    fireEvent.blur(screen.getByRole('menu'), { relatedTarget: document.body });
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('keeps a move pending until the hub answers, then shows the hub status and reads the moves again', async () => {
    const { t, row } = await world();
    const answer = held<unknown>();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => answer.promise);
    const view = mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    fireEvent.click(items()[0]!);
    expect(screen.queryByRole('menu')).toBeNull();
    expect(button()).toHaveFocus();
    expect(screen.getByTestId('task.status.pending')).toHaveTextContent('Waiting for confirmation');
    expect(button()).toHaveAttribute('aria-disabled', 'true');
    // the status the task comes into, as the lozenge will show it - not the transition's name "Send to review"
    expect(live()).toHaveTextContent('#9 Fix the login moved to In review, waiting for confirmation.');
    // nothing the hub has not answered: the lozenge keeps the status the hub holds
    expect(screen.getByTestId('task.status.lozenge')).toHaveTextContent('To do');
    // while it waits, the button opens nothing
    fireEvent.click(button());
    expect(screen.queryByRole('menu')).toBeNull();
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ status_id: STATUS });
    await act(async () => answer.resolve({ task: { ...row, status: 'inProgress', status_id: STATUS } }));
    await waitFor(() => expect(screen.queryByTestId('task.status.pending')).toBeNull());
    expect(live()).toHaveTextContent('#9 Fix the login is now in In review.');
    expect(button()).toHaveFocus();
    expect(t.store.getState().tasks.tasks[TASK]).toMatchObject({ status_id: STATUS });
    // the page passes the store's new row: the moves of the new status are read
    view.update(<StatusButton row={t.store.getState().tasks.tasks[TASK]!} writer />);
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/transitions`)).toHaveLength(2));
  });

  it('reads the moves once after a move: by the new status when accepted, again when refused', async () => {
    const { t, row } = await world();
    const reads = () => t.client.of(`GET /v1/tasks/${TASK}/transitions`).length;
    const settle = async () => {
      for (let tick = 0; tick < 5; tick += 1) await act(async () => undefined);
    };
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => ({ task: { ...row, status: 'inProgress', status_id: STATUS } }));
    const view = mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    expect(reads()).toBe(1);
    fireEvent.click(items()[0]!);
    await waitFor(() => expect(live()).toHaveTextContent('is now in In review.'));
    // the task page passes the store's new row: its new version reads the moves of the new status - once
    view.update(<StatusButton row={t.store.getState().tasks.tasks[TASK]!} writer />);
    await waitFor(() => expect(reads()).toBe(2));
    await settle();
    expect(reads()).toBe(2);
    // refused: the task keeps its version, and the moves of the kept status are read again - once
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('conflict', 409, { reason: 'transition' });
    });
    await openMenu();
    fireEvent.click(items()[0]!);
    await screen.findByTestId('task.status.refused');
    await waitFor(() => expect(reads()).toBe(3));
    await settle();
    expect(reads()).toBe(3);
  });

  it('says each event again, also the same refusal of the same move twice in a row', async () => {
    const { t, row } = await world();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('conflict', 409, { reason: 'transition' });
    });
    mountWork(t, <StatusButton row={row} writer />);
    const said = heard(live());
    for (let round = 0; round < 2; round += 1) {
      await openMenu();
      fireEvent.click(items()[0]!);
      await waitFor(() => expect(screen.queryByTestId('task.status.pending')).toBeNull());
    }
    await waitFor(() => expect(said.texts).toHaveLength(4));
    said.stop();
    expect(said.texts[0]).toBe(said.texts[2]);
    expect(said.texts[1]).toBe(said.texts[3]);
    expect(said.texts[0]).toContain('waiting for confirmation');
  });

  it('keeps the items of an open menu while the task changes, and shows the new moves once it closes', async () => {
    const { t, row } = await world();
    const view = mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    expect(items()).toHaveLength(4);
    // someone else moved the task: its moves are read again, the open menu keeps its items
    t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => moves({ transitions: [] }));
    view.update(<StatusButton row={{ ...row, status: 'inProgress' } as TaskRow} writer />);
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/transitions`)).toHaveLength(2));
    await act(async () => undefined);
    expect(items()).toHaveLength(4);
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' });
    fireEvent.click(button());
    expect(await within(screen.getByRole('menu')).findByText('The workflow offers no move from here.')).toBeVisible();
  });

  it('writes the default status of a category by the category alone', async () => {
    const { t, row } = await world();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => ({ task: { ...row, status: 'inProgress' } }));
    mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    fireEvent.click(items()[1]!);
    await waitFor(() => expect(live()).toHaveTextContent('is now in Begun.'));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ status: 'inProgress' });
  });

  it('says the hub refusal in words, keeps the status, and gives the focus back on dismissal', async () => {
    const { t, row } = await world();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('conflict', 409, { reason: 'condition', conditions: ['children_done'] });
    });
    mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    fireEvent.click(items()[0]!);
    const refused = await screen.findByTestId('task.status.refused');
    expect(refused).toHaveAttribute('data-reason', 'condition');
    expect(refused).toHaveTextContent(
      '#9 Fix the login was not moved to Send to review: it first needs all children completed.',
    );
    // said once: by the live region, not by an alert as well
    expect(live()).toHaveTextContent('it first needs all children completed.');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByTestId('task.status.lozenge')).toHaveTextContent('To do');
    expect(button()).toHaveFocus();
    fireEvent.click(within(refused).getByTestId('task.status.refused.dismiss'));
    expect(screen.queryByTestId('task.status.refused')).toBeNull();
    expect(button()).toHaveFocus();
  });

  it('says every other refusal of a move in words', async () => {
    const cases: [HubError | Error, string][] = [
      [new HubError('conflict', 409, { reason: 'transition' }), 'the workflow has no move to Send to review.'],
      [new HubError('conflict', 409, { reason: 'moving' }), 'the workflow of its topic is changing.'],
      [new HubError('conflict', 409, { reason: 'hierarchy' }), 'break the hierarchy'],
      [new HubError('request_invalid', 400), 'the hub did not take the value.'],
      [new HubError('quota_exceeded', 413), 'the parent holds the most children it can take.'],
      [new HubError('forbidden', 403), 'you may not change it.'],
      [new Error('network'), 'the change could not be saved.'],
    ];
    for (const [error, words] of cases) {
      const { t, row } = await world();
      t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
        throw error;
      });
      mountWork(t, <StatusButton row={row} writer />);
      await openMenu();
      fireEvent.click(items()[0]!);
      expect(await screen.findByTestId('task.status.refused')).toHaveTextContent(words);
      cleanup();
    }
  });

  it('does nothing for a move that still needs what the button cannot give', async () => {
    const { t, row } = await world();
    mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    fireEvent.click(items()[2]!);
    expect(screen.getByRole('menu')).toBeInTheDocument();
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(0);
  });

  it('names an unknown condition as one of the workflow', async () => {
    const { t, row } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/transitions`, () =>
      moves({
        transitions: [
          {
            transition_id: 'x',
            to_status_id: null,
            category: 'completed',
            blocked_by: [{ condition: 'points_given', field: null }],
          },
        ],
      }),
    );
    mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    expect(items()[0]).toHaveTextContent('Completed – needs a condition of the workflow');
  });
});

describe('a move that needs a resolution', () => {
  async function asked(resolutions: () => unknown) {
    const { t, row } = await world();
    t.client.on(`GET /v1/orgs/${t.org}/resolutions`, resolutions);
    putSealed(t.store, t.org, [sealed(t.org, 230, 'resolution.profile', 'r1', { name: "Won't do" })]);
    mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    fireEvent.click(items()[3]!);
    return { t, row };
  }

  it('asks for one of the organization resolutions, by name or a neutral label, and moves with it', async () => {
    const { t, row } = await asked(() => ({
      resolutions: [{ resolution_id: 'r1' }, { resolution_id: 'r2' }],
    }));
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => ({ task: { ...row, status: 'completed' } }));
    const step = screen.getByTestId('task.status.resolution');
    expect(within(step).getByText('Resolution for Completed')).toBeInTheDocument();
    expect(screen.getByTestId('task.status.resolution.loading')).toBeInTheDocument();
    const options = await screen.findAllByTestId('task.status.resolution.option');
    expect(options.map((item) => item.closest('label')!.textContent)).toEqual(["Won't do", 'Resolution 2']);
    expect(options[0]).toHaveFocus();
    expect(screen.getByTestId('task.status.resolution.move')).toBeDisabled();
    fireEvent.click(options[0]!);
    fireEvent.click(screen.getByTestId('task.status.resolution.move'));
    await waitFor(() => expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(1));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({
      status: 'completed',
      resolution_id: 'r1',
    });
    expect(screen.queryByTestId('task.status.resolution')).toBeNull();
    await waitFor(() => expect(button()).toHaveFocus());
    // the names of the resolutions are pulled for a reader of the organization's names
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`).some((call) => call.target.includes('resolution'))).toBe(true);
  });

  it('shows ten of more resolutions and finds the others by a search', async () => {
    await asked(() => ({ resolutions: Array.from({ length: 12 }, (_, n) => ({ resolution_id: `r${n + 1}` })) }));
    expect(await screen.findAllByTestId('task.status.resolution.option')).toHaveLength(10);
    fireEvent.change(screen.getByTestId('task.status.resolution.picker.search'), {
      target: { value: 'Resolution 12' },
    });
    expect(screen.getAllByTestId('task.status.resolution.option').map((item) => item.getAttribute('value'))).toEqual([
      'r12',
    ]);
  });

  it('keeps the chosen one of more than ten resolutions named while the search hides its row', async () => {
    await asked(() => ({ resolutions: Array.from({ length: 12 }, (_, n) => ({ resolution_id: `r${n + 1}` })) }));
    const options = await screen.findAllByTestId('task.status.resolution.option');
    expect(screen.queryByTestId('task.status.resolution.picker.chosen')).toBeNull();
    fireEvent.click(options[1]!);
    fireEvent.change(screen.getByTestId('task.status.resolution.picker.search'), {
      target: { value: 'Resolution 12' },
    });
    expect(screen.getAllByTestId('task.status.resolution.option').map((item) => item.getAttribute('value'))).toEqual([
      'r12',
    ]);
    expect(screen.getByTestId('task.status.resolution.picker.chosen')).toHaveTextContent('Resolution 2');
  });

  it('closes on Cancel and on Escape, the focus back on the button', async () => {
    await asked(() => ({ resolutions: [{ resolution_id: 'r1' }] }));
    await screen.findAllByTestId('task.status.resolution.option');
    fireEvent.click(screen.getByTestId('task.status.resolution.cancel'));
    expect(screen.queryByTestId('task.status.resolution')).toBeNull();
    expect(button()).toHaveFocus();
    await openMenu();
    fireEvent.click(items()[3]!);
    fireEvent.keyDown(screen.getByTestId('task.status.resolution'), { key: 'a' });
    expect(screen.getByTestId('task.status.resolution')).toBeInTheDocument();
    fireEvent.keyDown(screen.getByTestId('task.status.resolution'), { key: 'Escape' });
    expect(screen.queryByTestId('task.status.resolution')).toBeNull();
    expect(button()).toHaveFocus();
    // submitting without a choice moves nothing
    await openMenu();
    fireEvent.click(items()[3]!);
    fireEvent.submit(screen.getByTestId('task.status.resolution'));
    expect(screen.getByTestId('task.status.resolution')).toBeInTheDocument();
  });

  it('says that the organization has no resolution, offers no move and keeps the focus in the step', async () => {
    const { t } = await asked(() => ({ resolutions: [] }));
    const none = await screen.findByTestId('task.status.resolution.none');
    expect(none).toHaveTextContent('The organization has no resolution, and this move needs one.');
    expect(screen.queryAllByTestId('task.status.resolution.option')).toHaveLength(0);
    expect(screen.queryByTestId('task.status.resolution.loading')).toBeNull();
    expect(screen.getByTestId('task.status.resolution.move')).toBeDisabled();
    expect(screen.getByTestId('task.status.resolution.group')).toHaveFocus();
    fireEvent.submit(screen.getByTestId('task.status.resolution'));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(0);
    fireEvent.keyDown(screen.getByTestId('task.status.resolution'), { key: 'Escape' });
    expect(screen.queryByTestId('task.status.resolution')).toBeNull();
    expect(button()).toHaveFocus();
  });

  it('closes the step when the button opens the menu again, with the focus on the menu', async () => {
    await asked(() => ({ resolutions: [{ resolution_id: 'r1' }] }));
    await screen.findAllByTestId('task.status.resolution.option');
    fireEvent.click(button());
    expect(screen.queryByTestId('task.status.resolution')).toBeNull();
    await waitFor(() => expect(items()[0]).toHaveFocus());
  });

  it('says when the resolutions cannot be read and reads them again, the focus on the retry and never on the body', async () => {
    let fail = true;
    const { t } = await asked(() => {
      if (fail) throw new HubError('unavailable', 503);
      return { resolutions: [{ resolution_id: 'r1' }] };
    });
    expect(await screen.findByText(/The resolutions could not be read/)).toBeInTheDocument();
    const retry = screen.getByTestId('task.status.resolution.retry');
    // it names what it reads
    expect(retry).toHaveTextContent('Read the resolutions again');
    await waitFor(() => expect(retry).toHaveFocus());
    fail = false;
    fireEvent.click(retry);
    // while they are read again the focus waits on the step
    expect(document.activeElement).not.toBe(document.body);
    const options = await screen.findAllByTestId('task.status.resolution.option');
    expect(options).toHaveLength(1);
    expect(options[0]).toHaveFocus();
    expect(t.client.of(`GET /v1/orgs/${t.org}/resolutions`)).toHaveLength(2);
  });

  it('gives the step the focus while the resolutions are read, and Escape cancels from there', async () => {
    const answer = held<unknown>();
    await asked(() => answer.promise);
    const group = screen.getByTestId('task.status.resolution.group');
    expect(screen.getByTestId('task.status.resolution.loading')).toBeInTheDocument();
    // the group named by its legend has the focus, never the body
    expect(group).toHaveFocus();
    expect(group).toHaveAccessibleName('Resolution for Completed');
    fireEvent.keyDown(group, { key: 'Escape' });
    expect(screen.queryByTestId('task.status.resolution')).toBeNull();
    expect(button()).toHaveFocus();
  });

  it('gives the focus to the first resolution only while the focus is still in the step', async () => {
    const answer = held<unknown>();
    await asked(() => answer.promise);
    // the person moved out of the step meanwhile: the answer leaves the focus where it is
    button().focus();
    await act(async () => answer.resolve({ resolutions: [{ resolution_id: 'r1' }] }));
    await screen.findAllByTestId('task.status.resolution.option');
    expect(button()).toHaveFocus();
  });

  it('asks for the resolutions also when their names cannot be pulled', async () => {
    const { t, row } = await world();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`GET /v1/orgs/${t.org}/resolutions`, () => ({ resolutions: [{ resolution_id: 'r9' }] }));
    mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    fireEvent.click(items()[3]!);
    const [option] = await screen.findAllByTestId('task.status.resolution.option');
    expect(option!.closest('label')).toHaveTextContent('Resolution 1');
  });

  it('names a resolution neutrally for a reader without the organization key, and pulls no names', async () => {
    const { t, row } = await world();
    withoutOrgKey(t);
    t.client.on(`GET /v1/orgs/${t.org}/resolutions`, () => ({ resolutions: [{ resolution_id: 'r1' }] }));
    mountWork(t, <StatusButton row={row} writer />);
    await openMenu();
    fireEvent.click(items()[3]!);
    const [option] = await screen.findAllByTestId('task.status.resolution.option');
    expect(option!.closest('label')).toHaveTextContent('Resolution 1');
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)).toHaveLength(0);
  });
});

describe('the moves as the hub answers them', () => {
  it('says while they are read, when there is none, and when they cannot be read - then reads them again', async () => {
    const { t, row } = await world();
    const first = held<unknown>();
    t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => first.promise);
    mountWork(t, <StatusButton row={row} writer />);
    fireEvent.click(button());
    expect(within(screen.getByRole('menu')).getByText('Loading the moves …')).toBeInTheDocument();
    expect(screen.getByRole('menu')).toHaveAttribute('aria-busy', 'true');
    await act(async () => first.reject(new HubError('unavailable', 503)));
    expect(await screen.findByTestId('task.status.load-failed')).toHaveTextContent('The moves could not be read');
    t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => moves({ transitions: [] }));
    fireEvent.click(screen.getByTestId('task.status.retry'));
    expect(await within(screen.getByRole('menu')).findByText('The workflow offers no move from here.')).toBeVisible();
  });

  it('reads the moves again when the button opens the menu after a failed read', async () => {
    const { t, row } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => {
      throw new HubError('unavailable', 503);
    });
    mountWork(t, <StatusButton row={row} writer />);
    fireEvent.focus(button());
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/transitions`)).toHaveLength(1));
    t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => moves());
    fireEvent.click(button());
    await waitFor(() => expect(items()).toHaveLength(4));
    expect(t.client.of(`GET /v1/tasks/${TASK}/transitions`)).toHaveLength(2);
    expect(items()[0]).toHaveFocus();
  });

  it('reads them again when the task changes, and drops an answer for the task as it was', async () => {
    const { t, row } = await world();
    const slow = held<unknown>();
    t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => slow.promise);
    const view = mountWork(t, <StatusButton row={row} writer />);
    fireEvent.focus(button());
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/transitions`)).toHaveLength(1));
    t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => moves({ transitions: [] }));
    view.update(<StatusButton row={{ ...row, status: 'inProgress' } as TaskRow} writer />);
    // the earlier answer arrives last and is dropped
    await act(async () => slow.resolve(moves()));
    fireEvent.click(button());
    expect(await within(screen.getByRole('menu')).findByText('The workflow offers no move from here.')).toBeVisible();
  });

  it('keeps the focus where the person moved it while the hub answers', async () => {
    const { t, row } = await world();
    const answer = held<unknown>();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => answer.promise);
    mountWork(
      t,
      <>
        <StatusButton row={row} writer />
        <input data-testid="elsewhere" />
      </>,
    );
    await openMenu();
    fireEvent.click(items()[0]!);
    screen.getByTestId('elsewhere').focus();
    await act(async () => answer.resolve({ task: row }));
    expect(screen.getByTestId('elsewhere')).toHaveFocus();
  });

  it('works with a real pointer and keyboard', async () => {
    const { t, row } = await world();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => ({ task: { ...row, status: 'inProgress' } }));
    mountWork(t, <StatusButton row={row} writer />);
    const user = userEvent.setup();
    await user.click(button());
    await waitFor(() => expect(items()[0]).toHaveFocus());
    await user.keyboard('{ArrowDown}{Enter}');
    await waitFor(() => expect(live()).toHaveTextContent('is now in Begun.'));
    expect(button()).toHaveFocus();
  });
});
