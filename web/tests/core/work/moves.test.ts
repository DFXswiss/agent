// U-WEB-work-moves (ADR-906 section 10, "Drag and drop shows nothing the hub has not answered"; WM-06): the move a place
// keeps in the store while it is not shown - a waiting or refused one, nothing else - and that a sign-out lets go.
import { describe, expect, it } from 'vitest';
import { keepMove, putTypes } from '../../../src/core/store/slices/work';
import { type DragState, IDLE } from '../../../src/core/work/dnd';
import { taskWorld } from '../tasks/world';

const PENDING: DragState = { phase: 'pending', item: 'a', from: 'todo', to: 'completed' };
const REFUSED: DragState = { ...PENDING, phase: 'refused', reason: 'condition', conditions: ['assignee_required'] };

describe('the kept move of a place', () => {
  it('keeps a waiting or refused move, lets any other state go and changes nothing that stays', async () => {
    const t = await taskWorld();
    const moves = () => t.store.getState().work.moves;
    const before = t.store.getState().work;
    keepMove(t.store, 'list', IDLE);
    expect(t.store.getState().work).toBe(before);
    keepMove(t.store, 'list', PENDING);
    keepMove(t.store, 'other', { phase: 'lifted', item: 'b', from: 'todo', over: 'todo' });
    expect(moves()).toEqual({ list: PENDING });
    const kept = t.store.getState().work;
    keepMove(t.store, 'list', PENDING);
    expect(t.store.getState().work).toBe(kept);
    keepMove(t.store, 'list', REFUSED);
    expect(moves()).toEqual({ list: REFUSED });
    // the own types and the moves live side by side in the slice
    putTypes(t.store, 'org', {});
    expect(moves()).toEqual({ list: REFUSED });
    keepMove(t.store, 'list', IDLE);
    expect(moves()).toEqual({});
    // a sign-out lets every kept move go
    keepMove(t.store, 'list', PENDING);
    t.store.reset();
    expect(moves()).toEqual({});
  });
});
