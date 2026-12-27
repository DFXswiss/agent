// U-WEB-subscriptions: what a page holds of a read it repeats (`core/subscriptions/read.ts`). The newest answered read
// counts, in whatever order the answers arrive; a failure keeps the value, marked as of an earlier read; nothing of a
// read made with another right is shown or comes back.
import { describe, expect, it } from 'vitest';
import {
  amended,
  answered,
  offered,
  quieted,
  type Read,
  type ReadId,
  readFor,
  refused,
  unread,
} from '../../../src/core/subscriptions/read';

const read = (generation: number, turn = 0): ReadId => ({ turn, generation });
const to = (value: string) => () => value;
const none = unread<string>(true);
/** What a page shows of it. */
const shown = ({ value, failed, error }: Read<string>) => [value, failed, error];

describe('the state of a repeated read', () => {
  it('holds the newest answer, whatever order the answers arrive in', () => {
    const newer = answered(none, read(2), to('new'));
    expect(shown(newer)).toEqual(['new', false, null]);
    expect(answered(newer, read(1), to('old'))).toBe(newer);
    expect(offered(newer, read(1), to('old'))).toBe(newer);
    expect(refused(newer, read(1), 'unavailable')).toBe(newer);
    expect(shown(answered(newer, read(3), to('newest')))).toEqual(['newest', false, null]);
    // the pages of one read follow each other
    expect(shown(answered(newer, read(2), (held) => `${String(held)} and more`))).toEqual([
      'new and more',
      false,
      null,
    ]);
  });

  it('keeps the value after a failure, marked until that read or a later one answers', () => {
    const failed = refused(answered(none, read(1), to('old')), read(3), 'unavailable');
    expect(shown(failed)).toEqual(['old', true, 'unavailable']);
    // a slow answer of a read before the failed one is newer than the value, but the newest read still failed
    expect(shown(answered(failed, read(2), to('late')))).toEqual(['late', true, 'unavailable']);
    // an earlier failure that arrives late does not replace the reason
    expect(refused(failed, read(2), 'timeout')).toBe(failed);
    expect(shown(offered(failed, read(4), to('part')))).toEqual(['part', true, 'unavailable']);
    expect(shown(answered(failed, read(3), to('again')))).toEqual(['again', false, null]);
    expect(shown(answered(failed, read(4), to('new')))).toEqual(['new', false, null]);
  });

  it('takes the reason away when the reader asks again, not the mark', () => {
    const failed = refused(none, read(1), 'unavailable');
    expect(shown(quieted(failed))).toEqual([null, true, null]);
  });

  it('ends a failure only with a value of its own: an answer that keeps the one held says nothing', () => {
    const failed = refused(answered(none, read(1), to('old')), read(2), 'unavailable');
    expect(answered(failed, read(3), (held) => held!)).toBe(failed);
    expect(shown(answered(failed, read(3), to('new')))).toEqual(['new', false, null]);
  });

  it('drops everything at every change of the right, also once the reader has the right back', () => {
    const before = refused(answered(none, read(1), to('old')), read(2), 'unavailable');
    expect(readFor(before, true)).toBe(before);
    const without = readFor(before, false);
    const back = readFor(without, true);
    for (const [state, turn] of [
      [without, 1],
      [back, 2],
    ] as const) {
      expect(shown(state)).toEqual([null, false, null]);
      const now = answered(state, read(3, turn), (held) => String(held));
      expect(shown(now)).toEqual(['null', false, null]);
      const failed = refused(state, read(3, turn), 'timeout');
      expect(shown(failed)).toEqual([null, true, 'timeout']);
      // what an earlier turn read comes in neither before nor after the first answer of the turn of now
      for (const known of [state, now, failed]) {
        expect(answered(known, read(4, 0), to('late'))).toBe(known);
        expect(offered(known, read(4, 0), to('late'))).toBe(known);
        expect(refused(known, read(4, 0), 'late')).toBe(known);
      }
    }
  });

  it('adds something only to a value of the same turn', () => {
    const value = answered(none, read(1), to('one'));
    expect(shown(amended(value, read(1), (held) => `${held} two`))).toEqual(['one two', false, null]);
    expect(amended(value, read(1, 1), to('two'))).toBe(value);
    expect(amended(none, read(1), to('two'))).toBe(none);
  });
});
