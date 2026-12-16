// U-WEB-work-transitions (ADR-906 section 1; WM-08): the moves of a task as the hub answers them - the answer's form,
// the move's fields, the conditions that still fail, and the hub's refusals in the page's reasons.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  loadDefaults,
  loadMoves,
  type Move,
  MOVES_MAX,
  moveFields,
  moveTask,
  needsResolution,
  otherBlocks,
  pageRefusal,
  parseMoves,
} from '../../../src/core/work/transitions';
import { taskRow, taskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-00000000a001';
const S1 = '0190f000-0000-7000-8000-00000000f101';
const S2 = '0190f000-0000-7000-8000-00000000f102';

const answer = (over: Record<string, unknown> = {}) => ({
  task_id: TASK,
  workflow_id: 'wf',
  category: 'todo',
  status_id: null,
  transitions: [
    // the status the task stands in: no move
    { transition_id: 't0', to_status_id: null, category: 'todo', blocked_by: [] },
    { transition_id: 't1', to_status_id: S1, category: 'inProgress', blocked_by: [] },
    {
      transition_id: 't2',
      to_status_id: S2,
      category: 'completed',
      blocked_by: [
        { condition: 'resolution_required', field: 'resolution_id' },
        { condition: 'assignee_required', field: null },
      ],
    },
  ],
  ...over,
});

describe('the moves of a task', () => {
  it('reads the moves without the status the task stands in', () => {
    const moves = parseMoves(answer(), TASK)!;
    expect(moves).toMatchObject({ task: TASK, workflow: 'wf', category: 'todo', status: null });
    expect(moves.moves.map((move) => move.transition)).toEqual(['t1', 't2']);
    expect(moves.moves[1]!.blockedBy).toEqual([
      { condition: 'resolution_required', field: 'resolution_id' },
      { condition: 'assignee_required', field: null },
    ]);
    // a move to another status of the same category is a move
    const same = parseMoves(answer({ status_id: S1, category: 'inProgress' }), TASK)!;
    expect(same.moves.map((move) => move.transition)).toEqual(['t0', 't2']);
  });

  it('takes no answer out of form, never half of one', () => {
    const out = [
      null,
      answer({ task_id: 'other' }),
      answer({ workflow_id: 5 }),
      answer({ status_id: '' }),
      answer({ category: 'done' }),
      answer({ transitions: 'none' }),
      answer({ transitions: Array.from({ length: MOVES_MAX + 1 }, () => ({})) }),
      answer({ transitions: [null] }),
      answer({ transitions: [{ transition_id: 1, to_status_id: null, category: 'todo', blocked_by: [] }] }),
      answer({ transitions: [{ transition_id: null, to_status_id: 2, category: 'todo', blocked_by: [] }] }),
      answer({ transitions: [{ transition_id: null, to_status_id: null, category: 'x', blocked_by: [] }] }),
      answer({ transitions: [{ transition_id: null, to_status_id: null, category: 'todo', blocked_by: {} }] }),
      answer({ transitions: [{ transition_id: null, to_status_id: null, category: 'todo', blocked_by: [null] }] }),
      answer({
        transitions: [{ transition_id: null, to_status_id: null, category: 'todo', blocked_by: [{ condition: '' }] }],
      }),
      answer({
        transitions: [
          { transition_id: null, to_status_id: null, category: 'todo', blocked_by: [{ condition: 'x', field: 3 }] },
        ],
      }),
    ];
    for (const body of out) expect(parseMoves(body, TASK)).toBeNull();
  });

  it('reads them from the hub and refuses an answer out of form', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => answer());
    expect((await loadMoves(t.context, TASK)).moves).toHaveLength(2);
    t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => ({}));
    await expect(loadMoves(t.context, TASK)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('writes an own status by its ID and a default status by its category, with a resolution where one is named', async () => {
    const own: Move = { transition: 't', to: S1, category: 'inProgress', blockedBy: [] };
    const fallback: Move = { transition: null, to: null, category: 'completed', blockedBy: [] };
    expect(moveFields(own)).toEqual({ status_id: S1 });
    expect(moveFields(fallback)).toEqual({ status: 'completed' });
    expect(moveFields(fallback, 'r1')).toEqual({ status: 'completed', resolution_id: 'r1' });
    const t = await taskWorld();
    const row = taskRow(t, { task_id: TASK });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => ({ task: { ...row, status: 'inProgress', status_id: S1 } }));
    const moved = await moveTask(t.context, row, own);
    expect(moved).toMatchObject({ status_id: S1 });
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ status_id: S1 });
    expect(t.store.getState().tasks.tasks[TASK]).toMatchObject({ status_id: S1 });
  });

  it('reads the default statuses of a workflow', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/workflows/wf`, () => ({
      workflow: {
        statuses: [
          { status_id: S1, category: 'inProgress', category_default: true },
          { status_id: S2, category: 'completed', category_default: false },
          { status_id: 7, category: 'todo', category_default: true },
          null,
        ],
      },
    }));
    expect([...(await loadDefaults(t.context, t.org, 'wf'))]).toEqual([S1]);
    t.client.on(`GET /v1/orgs/${t.org}/workflows/wf`, () => ({ workflow: {} }));
    await expect(loadDefaults(t.context, t.org, 'wf')).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on(`GET /v1/orgs/${t.org}/workflows/wf`, () => null);
    await expect(loadDefaults(t.context, t.org, 'wf')).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('tells a move that needs a resolution from one that needs what the button cannot give', () => {
    const move = parseMoves(answer(), TASK)!.moves[1]!;
    expect(needsResolution(move)).toBe(true);
    expect(otherBlocks(move)).toEqual([{ condition: 'assignee_required', field: null }]);
    const free = parseMoves(answer(), TASK)!.moves[0]!;
    expect(needsResolution(free)).toBe(false);
    expect(otherBlocks(free)).toEqual([]);
  });
});

describe('the refusals of the page', () => {
  it('reads the reason of a conflict and its failing conditions', () => {
    const conflict = (detail: unknown) => pageRefusal(new HubError('conflict', 409, detail));
    expect(conflict({ reason: 'condition', conditions: ['assignee_required', 7] })).toEqual({
      reason: 'condition',
      conditions: ['assignee_required'],
    });
    expect(conflict({ reason: 'condition' })).toEqual({ reason: 'condition', conditions: [] });
    expect(conflict({ reason: 'transition', conditions: ['x'] })).toEqual({ reason: 'transition', conditions: [] });
    expect(conflict({ reason: 'hierarchy' })).toEqual({ reason: 'hierarchy', conditions: [] });
    expect(conflict({ reason: 'moving' })).toEqual({ reason: 'moving', conditions: [] });
    expect(conflict({ reason: 'rank' })).toEqual({ reason: 'conflict', conditions: [] });
    expect(conflict(null)).toEqual({ reason: 'conflict', conditions: [] });
  });

  it('names every other refusal by its kind', () => {
    expect(pageRefusal(new HubError('request_invalid', 400))).toEqual({ reason: 'invalid', conditions: [] });
    expect(pageRefusal(new HubError('quota_exceeded', 413))).toEqual({ reason: 'quota', conditions: [] });
    expect(pageRefusal(new HubError('forbidden', 403))).toEqual({ reason: 'forbidden', conditions: [] });
    expect(pageRefusal(new HubError('not_found', 404))).toEqual({ reason: 'not_found', conditions: [] });
    expect(pageRefusal(new HubError('unavailable', 503))).toEqual({ reason: 'failed', conditions: [] });
    expect(pageRefusal(new Error('network'))).toEqual({ reason: 'failed', conditions: [] });
  });
});
