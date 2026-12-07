// ADR-455: the edits of one key run one at a time, a failed one does not stop the next, and the queue forgets a key
// once its last edit ended.
import { describe, expect, it } from 'vitest';
import { queued, queuedKeys } from '../../../src/core/tasks/queue';

describe('queued', () => {
  it('runs the edits of one key one after another and forgets the key when they ended', async () => {
    const store = {};
    const order: string[] = [];
    let release!: () => void;
    const first = queued(store, 'a', async () => {
      await new Promise<void>((resolve) => (release = resolve));
      order.push('first');
      throw new Error('failed');
    });
    const second = queued(store, 'a', async () => {
      order.push('second');
      return 2;
    });
    const other = queued(store, 'b', async () => {
      order.push('other');
      return 3;
    });
    expect(queuedKeys(store)).toBe(2);
    await other;
    expect(order).toEqual(['other']);
    release();
    await expect(first).rejects.toThrow('failed');
    expect(await second).toBe(2);
    expect(order).toEqual(['other', 'first', 'second']);
    expect(queuedKeys(store)).toBe(0);
    expect(queuedKeys({})).toBe(0);
  });
});
