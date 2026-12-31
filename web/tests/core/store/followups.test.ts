// Slice `followups` (ADR-4749): a follow-up write that failed is kept with its reason under the ID of its step, a later
// attempt replaces or removes it, the person can close it, and nothing of it survives a sign-out.
import { describe, expect, it, vi } from 'vitest';
import { createStore } from '../../../src/core/store';
import { attempt, dropFollowUp, type FollowUp } from '../../../src/core/store/slices/followups';

const STEP: FollowUp = { id: 'ask 1', kind: 'ask', about: 'org/app#1' };
const codeOf = (error: unknown) => (error as Error).message;
const refuse = (code: string) => async () => {
  throw new Error(code);
};

describe('attempt', () => {
  it('keeps a failure with its reason, one per step in the order they came, and tells whether it was written', async () => {
    const store = createStore();
    const failed = () => store.getState().followups.failed;
    expect(await attempt(store, STEP, async () => 'written', codeOf)).toBe(true);
    expect(failed()).toEqual([]);
    expect(await attempt(store, STEP, refuse('forbidden'), codeOf)).toBe(false);
    expect(await attempt(store, { ...STEP, id: 'ask 2' }, refuse('unavailable'), codeOf)).toBe(false);
    expect(await attempt(store, STEP, refuse('conflict'), codeOf)).toBe(false);
    expect(failed()).toMatchObject([
      { ...STEP, code: 'conflict' },
      { id: 'ask 2', code: 'unavailable' },
    ]);
  });

  it('runs the same write again, which removes the step once it is written', async () => {
    const store = createStore();
    const failed = () => store.getState().followups.failed;
    const write = vi.fn(refuse('unavailable'));
    await attempt(store, STEP, write, codeOf);
    write.mockImplementationOnce(refuse('forbidden'));
    await failed()[0]!.again();
    expect(failed()).toMatchObject([{ id: STEP.id, code: 'forbidden' }]);
    write.mockImplementationOnce(async () => undefined as never);
    await failed()[0]!.again();
    expect(failed()).toEqual([]);
    expect(write).toHaveBeenCalledTimes(3);
  });

  it('writes nothing into the store of the next person, whether it failed or not', async () => {
    for (const fails of [true, false]) {
      const store = createStore();
      const write = async () => {
        store.reset();
        store.update('followups', () => ({ failed: [{ ...STEP, code: 'kept', again: async () => undefined }] }));
        if (fails) throw new Error('unavailable');
      };
      expect(await attempt(store, STEP, write, codeOf)).toBe(!fails);
      expect(store.getState().followups.failed).toMatchObject([{ code: 'kept' }]);
    }
  });
});

describe('dropFollowUp', () => {
  it('closes one step, and changes nothing for an unknown one', async () => {
    const store = createStore();
    await attempt(store, STEP, refuse('forbidden'), codeOf);
    const before = store.getState().followups;
    dropFollowUp(store, 'another');
    expect(store.getState().followups).toBe(before);
    dropFollowUp(store, STEP.id);
    expect(store.getState().followups.failed).toEqual([]);
  });
});
