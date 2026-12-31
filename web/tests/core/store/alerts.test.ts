// U-WEB-alerts-slice (ADR-4754): the live frame `platform_alerts` names no rule; the slice counts the frames with a
// change, keeps the times of the newest evaluation and ignores a frame out of form.
import { describe, expect, it } from 'vitest';
import { applyFrame } from '../../../src/core/net/frames';
import { createStore } from '../../../src/core/store';

const frame = (minute: number, changed: boolean) => ({
  evaluated_at: `2026-12-31T10:0${minute}:00.000Z`,
  stale_at: `2026-12-31T10:0${minute + 2}:30.000Z`,
  changed,
});
const times = (minute: number) => ({
  evaluatedAt: Date.parse(frame(minute, false).evaluated_at),
  staleAt: Date.parse(frame(minute, false).stale_at),
});

describe('the signal of the alert rules', () => {
  it('counts the frames with a change and keeps the newest times', () => {
    const store = createStore();
    expect(store.getState().alerts).toEqual({ changes: 0, evaluated: null });
    expect(applyFrame(store, 'platform_alerts', frame(1, true), 0)).toBe(1);
    expect(store.getState().alerts).toEqual({ changes: 1, evaluated: times(1) });
    applyFrame(store, 'platform_alerts', frame(2, false), 0);
    expect(store.getState().alerts).toEqual({ changes: 1, evaluated: times(2) });
  });

  it('ignores a frame out of form', () => {
    const store = createStore();
    for (const data of [
      null,
      {},
      { ...frame(1, true), changed: 1 },
      { ...frame(1, true), evaluated_at: 'x' },
      { ...frame(1, true), stale_at: 5 },
    ])
      applyFrame(store, 'platform_alerts', data, 0);
    expect(store.getState().alerts).toEqual({ changes: 0, evaluated: null });
  });
});
