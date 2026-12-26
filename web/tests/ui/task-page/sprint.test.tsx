// U-WEB-work-task-sprint (ADR-906 section 4; WM-21): the section "Sprint and story points" of the task page - why it
// offers no sprint (no topic, no Scrum board, or no planned or active sprint on its Scrum boards), and a refusal of the
// sprint in its true words: a sub-task follows its parent, every other task meets a sprint that no longer takes tasks.
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import type { WorkRow } from '../../../src/core/work/naming';
import { EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import { SprintSection } from '../../../src/ui/screens/task/work/SprintField';
import { TOPIC } from '../../core/work/fixtures';
import { mountWork, workWorld, type WorkWorld } from '../work/world';
import { named, stored, TASK } from './kit';
import { explained } from '../explained';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const BOARD = '0190f000-0000-7000-8000-00000000b001';
const COLUMN = '0190f000-0000-7000-8000-00000000b101';
const S1 = '0190f000-0000-7000-8000-00000000c001';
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
