// U-WEB-work-task-sprint (ADR-906 section 4; WM-21): the section "Sprint and story points" of the task page - why it
// offers no sprint (no topic, no Scrum board, or no planned or active sprint on its Scrum boards), what it names of the
// row, a change of both in one write and the ways out of its form, and a refusal of the sprint in its true words: a
// sub-task follows its parent, every other task meets a sprint that no longer takes tasks.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import type { WorkRow } from '../../../src/core/work/naming';
import { EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import { SprintSection } from '../../../src/ui/screens/task/work/SprintField';
import { TOPIC } from '../../core/work/fixtures';
import { mountWork, workWorld, type WorkWorld } from '../work/world';
import { held, named, stored, TASK } from './kit';
import { explained } from '../explained';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const BOARD = '0190f000-0000-7000-8000-00000000b001';
const COLUMN = '0190f000-0000-7000-8000-00000000b101';
const S1 = '0190f000-0000-7000-8000-00000000c001';
const OLD = '0190f000-0000-7000-8000-00000000c009';
const PARENT = '0190f000-0000-7000-8000-00000000a0f1';

function boardBody(mode: 'scrum' | 'kanban'): Record<string, unknown> {
  return {
    board_id: BOARD,
    topic_id: TOPIC,
    computed: false,
    mode,
    swimlane: 'none',
    position: 1,
    version: 2,
    archived_at: null,
    estimate_unit: 'points',
    columns: [{ column_id: COLUMN, statuses: ['todo'], wip_max: null, archived_at: null }],
    unmapped: [],
  };
}

const sprintBody = (state: 'planned' | 'active') => ({
  sprint_id: S1,
  board_id: BOARD,
  number: 1,
  state,
  start_date: null,
  end_date: null,
  started_at: null,
  started_by: null,
  completed_at: null,
  completed_by: null,
  created_at: null,
  created_by: null,
  archived_at: null,
  archived_by: null,
});

/** A world whose topic has one board of `mode` with the open sprints `sprints`. */
async function world(
  mode: 'scrum' | 'kanban' | null,
  sprints: readonly ('planned' | 'active')[],
  fields: Record<string, unknown> = {},
): Promise<{ readonly t: WorkWorld; readonly row: WorkRow }> {
  const t = await workWorld(true);
  named(t);
  const row = stored(t, { topic_id: TOPIC, issue_type: 'story', ...fields }) as WorkRow;
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => ({
    boards: mode === null ? [] : [boardBody(mode)],
    live: mode === null ? 0 : 1,
    archived: 0,
  }));
  t.client.on(`GET /v1/orgs/${t.org}/boards/${BOARD}/sprints`, (_body, target) => {
    const state = new URLSearchParams(target.split('?')[1]).get('state');
    const found = sprints.filter((item) => item === state).map(sprintBody);
    return { sprints: found, next_before: null, total: found.length };
  });
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null, head: 0 }));
  return { t, row };
}

function opened(t: WorkWorld, row: WorkRow) {
  mountWork(t, <SprintSection row={row} writer directory={EMPTY_DIRECTORY} />);
  fireEvent.click(screen.getByTestId('task.sprint.change'));
}

describe('why the section offers no sprint', () => {
  it('names a task without a topic', async () => {
    const { t, row } = await world('scrum', ['planned'], { topic_id: null });
    opened(t, row);
    expect(await screen.findByTestId('task.sprint.none')).toHaveTextContent(
      'This task has no topic, so it has no sprints.',
    );
  });

  it('names a topic without a Scrum board', async () => {
    const { t, row } = await world('kanban', []);
    opened(t, row);
    expect(await screen.findByTestId('task.sprint.none')).toHaveTextContent(
      "This task's topic has no Scrum board, so it has no sprints.",
    );
  });

  it('names a Scrum board without a planned or active sprint', async () => {
    const { t, row } = await world('scrum', []);
    opened(t, row);
    expect(await screen.findByTestId('task.sprint.none')).toHaveTextContent(
      "The Scrum board of this task's topic has no planned or active sprint.",
    );
  });

  it('says no reason while it offers a sprint', async () => {
    const { t, row } = await world('scrum', ['planned']);
    opened(t, row);
    await waitFor(() => expect(screen.getByTestId('task.sprint.input')).not.toBeDisabled());
    expect(screen.queryByTestId('task.sprint.none')).toBeNull();
  });

  it('keeps what the points take behind the (i) and says points that do not fit beside the field', async () => {
    const { t, row } = await world('scrum', ['planned']);
    opened(t, row);
    const points = screen.getByTestId('task.sprint.points.input');
    expect(points).toHaveAccessibleName('Story points');
    expect(points).not.toHaveAttribute('aria-describedby');
    expect(explained('task.sprint.points.info')).toContain('A whole number from 0 to 999');
    // the explanation closed, the form stays open
    fireEvent.change(points, { target: { value: 'x' } });
    expect(points).toHaveAttribute('aria-describedby', screen.getByTestId('task.sprint.problem').id);
  });
});

const frame = () => act(() => new Promise<void>((done) => requestAnimationFrame(() => done())));
const change = () => screen.getByTestId('task.sprint.change');
const points = () => screen.getByTestId('task.sprint.points.input');
const FIELDS = `PUT /v1/tasks/${TASK}/fields`;

describe('the sprint and the points the row holds', () => {
  const shown = (t: WorkWorld, row: WorkRow) =>
    mountWork(t, <SprintSection row={row} writer directory={EMPTY_DIRECTORY} />);

  it('names the sprint by the number the hub answers, and only "Sprint" until then or without it', async () => {
    const { t, row } = await world('scrum', [], { sprint_id: S1, points: 5 });
    const answer = held<unknown>();
    t.client.on(`GET /v1/orgs/${t.org}/sprints/${S1}`, () => answer.promise);
    shown(t, row);
    expect(screen.getByTestId('task.sprint.value')).toHaveTextContent(/^Sprint: Sprint$/);
    expect(screen.getByTestId('task.sprint.points')).toHaveTextContent('Story points: 5 story points');
    await act(async () => answer.resolve({ sprint: sprintBody('active') }));
    expect(screen.getByTestId('task.sprint.value')).toHaveTextContent('Sprint: Sprint 1');
    cleanup();
    t.client.on(`GET /v1/orgs/${t.org}/sprints/${S1}`, () => {
      throw new HubError('unavailable', 503);
    });
    shown(t, row);
    await frame();
    expect(screen.getByTestId('task.sprint.value')).toHaveTextContent(/^Sprint: Sprint$/);
  });

  it('keeps the own sprint a choice when it is no longer open, and shows no late name of the sprint before', async () => {
    const { t, row } = await world('scrum', ['planned'], { sprint_id: OLD, points: 0 });
    const late = held<unknown>();
    t.client.on(`GET /v1/orgs/${t.org}/sprints/${OLD}`, () => late.promise);
    const boards = held<unknown>();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => boards.promise);
    const view = shown(t, row);
    fireEvent.click(change());
    expect(screen.getByTestId('task.sprint.loading')).toHaveTextContent('Loading the sprints');
    expect(points()).toHaveValue('0');
    await act(async () => boards.resolve({ boards: [boardBody('scrum')], live: 1, archived: 0 }));
    await waitFor(() => expect(screen.getByTestId('task.sprint.input')).not.toBeDisabled());
    const options = within(screen.getByTestId('task.sprint.input')).getAllByRole('option');
    expect(options.map((item) => item.textContent)).toEqual(['Backlog (no sprint)', 'Sprint', 'Sprint 1 (Planned)']);
    expect(screen.getByTestId('task.sprint.input')).toHaveValue(OLD);
    // the task moved to another sprint, whose number is not read yet
    t.client.on(`GET /v1/orgs/${t.org}/sprints/${S1}`, () => held<unknown>().promise);
    view.update(<SprintSection row={{ ...row, sprint_id: S1 } as WorkRow} writer directory={EMPTY_DIRECTORY} />);
    await act(async () => late.resolve({ sprint: { ...sprintBody('active'), sprint_id: OLD, number: 7 } }));
    expect(screen.getByTestId('task.sprint.value')).toHaveAttribute('data-sprint', S1);
    expect(screen.getByTestId('task.sprint.value')).toHaveTextContent(/^Sprint: Sprint$/);
  });

  it('says why the sprints could not be read, and nothing of a read that ended after the form closed', async () => {
    const { t, row } = await world('scrum', []);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => {
      throw new HubError('unavailable', 503);
    });
    opened(t, row);
    const failed = await screen.findByTestId('task.sprint.failed');
    expect(failed).toHaveTextContent('The sprints could not be read');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    cleanup();
    for (const end of ['answered', 'failed'] as const) {
      const other = await world('scrum', []);
      const read = held<unknown>();
      other.t.client.on(`GET /v1/orgs/${other.t.org}/topics/${TOPIC}/boards`, () => read.promise);
      opened(other.t, other.row);
      fireEvent.click(screen.getByTestId('task.sprint.cancel'));
      await act(async () => {
        if (end === 'answered') read.resolve({ boards: [boardBody('kanban')], live: 1, archived: 0 });
        else read.reject(new HubError('unavailable', 503));
      });
      await frame();
      // the form opened again reads anew
      const next = held<unknown>();
      other.t.client.on(`GET /v1/orgs/${other.t.org}/topics/${TOPIC}/boards`, () => next.promise);
      fireEvent.click(change());
      expect(screen.getByTestId('task.sprint.loading')).toBeInTheDocument();
      cleanup();
    }
  });

  it('names several Scrum boards without an open sprint', async () => {
    const { t, row } = await world('scrum', []);
    const second = '0190f000-0000-7000-8000-00000000b002';
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => ({
      boards: [boardBody('scrum'), { ...boardBody('scrum'), board_id: second, position: 2 }],
      live: 2,
      archived: 0,
    }));
    t.client.on(`GET /v1/orgs/${t.org}/boards/${second}/sprints`, () => ({ sprints: [], next_before: null, total: 0 }));
    opened(t, row);
    expect(await screen.findByTestId('task.sprint.none')).toHaveTextContent(
      "The Scrum boards of this task's topic have no planned or active sprint.",
    );
  });
});

describe('a change of the sprint and the points', () => {
  it('sends nothing for points that do not fit or nothing new, and closes with "Cancel" and Escape alone', async () => {
    const { t, row } = await world('scrum', ['planned'], { points: 3 });
    opened(t, row);
    fireEvent.change(points(), { target: { value: 'x' } });
    fireEvent.click(screen.getByTestId('task.sprint.save'));
    expect(screen.getByTestId('task.sprint.form')).toBeInTheDocument();
    fireEvent.keyDown(points(), { key: 'a' });
    expect(screen.getByTestId('task.sprint.form')).toBeInTheDocument();
    fireEvent.keyDown(points(), { key: 'Escape' });
    expect(screen.queryByTestId('task.sprint.form')).toBeNull();
    await frame();
    expect(change()).toHaveFocus();
    fireEvent.click(change());
    fireEvent.click(screen.getByTestId('task.sprint.cancel'));
    expect(screen.queryByTestId('task.sprint.form')).toBeNull();
    fireEvent.click(change());
    fireEvent.click(screen.getByTestId('task.sprint.save'));
    expect(screen.queryByTestId('task.sprint.form')).toBeNull();
    expect(t.client.of(FIELDS)).toHaveLength(0);
  });

  it('writes the sprint and the points in one request, waits with the mark and says what the task now has', async () => {
    const { t, row } = await world('scrum', ['planned']);
    const answer = held<unknown>();
    t.client.on(FIELDS, () => answer.promise);
    opened(t, row);
    await waitFor(() => expect(screen.getByTestId('task.sprint.input')).not.toBeDisabled());
    fireEvent.change(screen.getByTestId('task.sprint.input'), { target: { value: S1 } });
    fireEvent.change(points(), { target: { value: '8' } });
    fireEvent.click(screen.getByTestId('task.sprint.save'));
    expect(t.client.of(FIELDS)[0]!.body).toEqual({ sprint_id: S1, points: 8 });
    expect(screen.getByTestId('task.sprint.pending')).toBeInTheDocument();
    const live = screen.getByTestId('task.sprint.live');
    expect(live).toHaveTextContent('Saving Sprint 1 and Story points: 8 story points for');
    // a click while the write waits opens nothing
    fireEvent.click(change());
    expect(screen.queryByTestId('task.sprint.form')).toBeNull();
    await act(async () => answer.resolve({ task: { ...row, sprint_id: S1, points: 8 } }));
    await waitFor(() => expect(screen.queryByTestId('task.sprint.pending')).toBeNull());
    expect(live).toHaveTextContent('now has Sprint 1 and Story points: 8 story points.');
    expect(t.client.of(FIELDS)).toHaveLength(1);
  });

  it('takes the task out of its sprint and says that it is in the backlog now', async () => {
    const { t, row } = await world('scrum', ['planned'], { sprint_id: S1, points: 5 });
    t.client.on(FIELDS, () => ({ task: { ...row, sprint_id: null } }));
    opened(t, row);
    await waitFor(() => expect(screen.getByTestId('task.sprint.input')).not.toBeDisabled());
    expect(screen.getByTestId('task.sprint.input')).toHaveValue(S1);
    fireEvent.change(screen.getByTestId('task.sprint.input'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('task.sprint.save'));
    expect(t.client.of(FIELDS)[0]!.body).toEqual({ sprint_id: null });
    await waitFor(() =>
      expect(screen.getByTestId('task.sprint.live')).toHaveTextContent(
        'now has Backlog and Story points: 5 story points.',
      ),
    );
  });

  it('takes points away while the sprints are still read', async () => {
    const { t, row } = await world('scrum', [], { points: 3 });
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => held<unknown>().promise);
    t.client.on(FIELDS, () => ({ task: { ...row, points: null } }));
    opened(t, row);
    fireEvent.change(points(), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('task.sprint.save'));
    expect(t.client.of(FIELDS)[0]!.body).toEqual({ points: null });
    await waitFor(() =>
      expect(screen.getByTestId('task.sprint.live')).toHaveTextContent('now has Backlog and Story points: none.'),
    );
  });

  it('offers an epic its points alone, and says a refusal of them until it is dismissed', async () => {
    const { t, row } = await world('scrum', ['planned'], { issue_type: 'epic' });
    t.client.on(FIELDS, () => {
      throw new HubError('request_invalid', 400, { pointers: ['/points'] });
    });
    opened(t, row);
    expect(screen.queryByTestId('task.sprint.value')).toBeNull();
    expect(screen.queryByTestId('task.sprint.input')).toBeNull();
    expect(points()).toHaveFocus();
    fireEvent.change(points(), { target: { value: '13' } });
    fireEvent.click(screen.getByTestId('task.sprint.save'));
    expect(t.client.of(FIELDS)[0]!.body).toEqual({ points: 13 });
    expect(screen.getByTestId('task.sprint.live')).toHaveTextContent('Saving Story points: 13 story points for');
    expect(await screen.findByTestId('task.sprint.refused')).toHaveTextContent('story points are a whole number');
    expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`)).toHaveLength(0);
    fireEvent.click(screen.getByTestId('task.sprint.refused.dismiss'));
    expect(screen.queryByTestId('task.sprint.refused')).toBeNull();
    expect(change()).toHaveFocus();
  });
});

describe('a refused sprint', () => {
  async function planned(fields: Record<string, unknown>) {
    const { t, row } = await world('scrum', ['planned'], fields);
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('request_invalid', 400, { pointers: ['/sprint_id'] });
    });
    opened(t, row);
    await waitFor(() => expect(screen.getByTestId('task.sprint.input')).not.toBeDisabled());
    fireEvent.change(screen.getByTestId('task.sprint.input'), { target: { value: S1 } });
    fireEvent.click(screen.getByTestId('task.sprint.save'));
    return (await screen.findByTestId('task.sprint.refused')).textContent;
  }

  it('says that the sprint no longer takes tasks for a task that follows no parent', async () => {
    const text = await planned({});
    expect(text).toMatch(/no longer takes tasks/);
    expect(text).not.toMatch(/sub-task/);
  });

  it('says that a sub-task stays in the sprint of its parent', async () => {
    const text = await planned({ issue_type: 'subtask', parent_id: PARENT });
    expect(text).toMatch(/stays in the sprint of its parent/);
  });
});
