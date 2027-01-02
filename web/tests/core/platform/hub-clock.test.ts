// U-WEB-hub-clock (06-web.md section 7.7): an age counts on the clock that only runs forward alone, an end also on the
// browser's where that says that more time has passed, and a time more than a second ahead of the hub's has no age.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { endTime, type HubClock, hubTime, isAhead, moment, steadyNow } from '../../../src/core/platform/hub-clock';

const clock: HubClock = { asOf: 1_000_000, asked: { steady: 500, wall: 7_000 } };

afterEach(() => void vi.useRealTimers());

describe('the hub’s clock', () => {
  it('counts an age by what has passed on the clock that only runs forward, never to before the answer', () => {
    expect(hubTime(clock, 500)).toBe(1_000_000);
    expect(hubTime(clock, 2_500)).toBe(1_002_000);
    expect(hubTime(clock, 100)).toBe(1_000_000);
  });

  it.each([
    ['both alike', { steady: 2_500, wall: 9_000 }, 1_002_000],
    ['the browser’s set back', { steady: 2_500, wall: 0 }, 1_002_000],
    ['the other one asleep', { steady: 600, wall: 9_000 }, 1_002_000],
  ])('counts an end by the clock on which more has passed: %s', (_, now, expected) => {
    expect(endTime(clock, now)).toBe(expected);
  });

  it('takes a time up to a second ahead for the difference of two clocks', () => {
    expect([isAhead(1_000, 0), isAhead(1_001, 0), isAhead(0, 5)]).toEqual([false, true, false]);
  });

  it('reads a clock that does not move with the browser’s', () => {
    vi.useFakeTimers({ toFake: ['Date', 'performance', 'setTimeout'], now: 50_000 });
    const before = moment();
    vi.setSystemTime(10_000);
    vi.advanceTimersByTime(300);
    expect(moment()).toEqual({ steady: before.steady + 300, wall: 10_300 });
    expect(steadyNow()).toBe(before.steady + 300);
  });
});
