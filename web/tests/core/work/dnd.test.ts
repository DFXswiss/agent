// U-WEB-work-dnd (ADR-906 section 10, "Drag and drop shows nothing the hub has not answered"; WM-06): the state of a
// move - lifted, over a target, dropped and pending until the hub answers, then idle or refused with the hub's reason.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  type DragAction,
  dragReducer,
  type DragState,
  IDLE,
  isPending,
  placeOf,
  refusalOf,
  stepTarget,
} from '../../../src/core/work/dnd';

const run = (actions: readonly DragAction[], from: DragState = IDLE): DragState => actions.reduce(dragReducer, from);

describe('the state of a move', () => {
  it('lifts an item, moves it over targets and drops it pending at the target', () => {
    const lifted = run([{ type: 'lift', item: 't1', from: 'todo' }]);
    expect(lifted).toEqual({ phase: 'lifted', item: 't1', from: 'todo', over: 'todo' });
    const over = run([{ type: 'over', target: 'completed' }], lifted);
    expect(over).toEqual({ ...lifted, over: 'completed' });
    // the same target again changes nothing
    expect(dragReducer(over, { type: 'over', target: 'completed' })).toBe(over);
    const pending = dragReducer(over, { type: 'drop' });
    expect(pending).toEqual({ phase: 'pending', item: 't1', from: 'todo', to: 'completed' });
    expect(placeOf(pending, 't1', 'todo')).toBe('completed');
    expect(placeOf(pending, 't2', 'todo')).toBe('todo');
    expect([isPending(pending, 't1'), isPending(pending, 't2'), isPending(over, 't1')]).toEqual([true, false, false]);
    // accepted: idle again, the store holds the hub's answer
    expect(dragReducer(pending, { type: 'accepted' })).toBe(IDLE);
  });

  it('drops on a named target, and a drop at its own place is no move', () => {
    const lifted = run([{ type: 'lift', item: 't1', from: 'todo' }]);
    expect(dragReducer(lifted, { type: 'drop', target: 'inProgress' })).toMatchObject({
      phase: 'pending',
      to: 'inProgress',
    });
    expect(dragReducer(lifted, { type: 'drop' })).toBe(IDLE);
    expect(dragReducer(lifted, { type: 'drop', target: 'todo' })).toBe(IDLE);
    expect(dragReducer(lifted, { type: 'cancel' })).toBe(IDLE);
  });

  it('shows a refusal at the old place until it is dismissed', () => {
    const pending = run([
      { type: 'lift', item: 't1', from: 'todo' },
      { type: 'drop', target: 'completed' },
    ]);
    const refused = dragReducer(pending, { type: 'refused', reason: 'condition', conditions: ['assignee_required'] });
    expect(refused).toEqual({
      phase: 'refused',
      item: 't1',
      from: 'todo',
      to: 'completed',
      reason: 'condition',
      conditions: ['assignee_required'],
    });
    expect(placeOf(refused, 't1', 'todo')).toBe('todo');
    expect(dragReducer(refused, { type: 'dismiss' })).toBe(IDLE);
    // a new lift after a refusal starts over
    expect(dragReducer(refused, { type: 'lift', item: 't2', from: 'completed' })).toMatchObject({ item: 't2' });
  });

  it('moves one item at a time and ignores what does not fit the state', () => {
    const pending = run([
      { type: 'lift', item: 't1', from: 'todo' },
      { type: 'drop', target: 'completed' },
    ]);
    for (const action of [
      { type: 'lift', item: 't2', from: 'todo' },
      { type: 'over', target: 'todo' },
      { type: 'cancel' },
      { type: 'drop' },
      { type: 'dismiss' },
    ] as DragAction[]) {
      expect(dragReducer(pending, action)).toBe(pending);
    }
    for (const action of [
      { type: 'over', target: 'todo' },
      { type: 'cancel' },
      { type: 'drop' },
      { type: 'accepted' },
      { type: 'refused', reason: 'failed', conditions: [] },
      { type: 'dismiss' },
    ] as DragAction[]) {
      expect(dragReducer(IDLE, action)).toBe(IDLE);
    }
  });
});

describe('the refusal of a move', () => {
  it('names the reason of a 409 conflict with its conditions', () => {
    expect(refusalOf(new HubError('conflict', 409, { reason: 'transition' }))).toEqual({
      reason: 'transition',
      conditions: [],
    });
    expect(
      refusalOf(new HubError('conflict', 409, { reason: 'condition', conditions: ['children_done', 5, 'x'] })),
    ).toEqual({ reason: 'condition', conditions: ['children_done', 'x'] });
    expect(refusalOf(new HubError('conflict', 409, { reason: 'hierarchy' }))).toEqual({
      reason: 'hierarchy',
      conditions: [],
    });
    expect(refusalOf(new HubError('conflict', 409, { reason: 'moving' }))).toEqual({
      reason: 'conflict',
      conditions: [],
    });
    expect(refusalOf(new HubError('conflict', 409))).toEqual({ reason: 'conflict', conditions: [] });
  });

  it('names a refused right, a gone task and every other failure', () => {
    expect(refusalOf(new HubError('forbidden', 403)).reason).toBe('forbidden');
    expect(refusalOf(new HubError('not_found', 404)).reason).toBe('not_found');
    expect(refusalOf(new HubError('unavailable', 503)).reason).toBe('failed');
    expect(refusalOf(new Error('network')).reason).toBe('failed');
  });
});

describe('the keyboard step between targets', () => {
  it('steps forward and back and stays at the ends', () => {
    const targets = ['todo', 'inProgress', 'completed'];
    expect(stepTarget(targets, 'todo', 1)).toBe('inProgress');
    expect(stepTarget(targets, 'completed', 1)).toBe('completed');
    expect(stepTarget(targets, 'todo', -1)).toBe('todo');
    expect(stepTarget(targets, 'inProgress', -1)).toBe('todo');
    // a target the list does not hold starts at the first; no targets keep the current one
    expect(stepTarget(targets, 'gone', 1)).toBe('todo');
    expect(stepTarget([], 'gone', 1)).toBe('gone');
  });
});
