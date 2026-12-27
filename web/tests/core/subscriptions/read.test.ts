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

const read = (generation: number, right = true): ReadId => ({ right, generation });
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

  it('shows nothing of a read made with another right, neither its value nor its failure', () => {
    const before = refused(answered(none, read(1), to('old')), read(2), 'unavailable');
    expect(readFor(before, true)).toBe(before);
    expect(shown(readFor(before, false))).toEqual([null, false, null]);
    const now = answered(before, read(3, false), (held) => String(held));
    expect(shown(now)).toEqual(['null', false, null]);
    expect(shown(refused(before, read(3, false), null))).toEqual([null, true, null]);
    // late answers of the earlier right come back over neither an answer nor a failure of the right of now
    for (const state of [now, refused(before, read(3, false), 'timeout')]) {
      expect(answered(state, read(2), to('late'))).toBe(state);
      expect(refused(state, read(2), 'late')).toBe(state);
    }
  });

  it('adds something only to a value of the same right', () => {
    const value = answered(none, read(1), to('one'));
    expect(shown(amended(value, read(1), (held) => `${held} two`))).toEqual(['one two', false, null]);
    expect(amended(value, read(1, false), to('two'))).toBe(value);
    expect(amended(none, read(1), to('two'))).toBe(none);
  });
});
