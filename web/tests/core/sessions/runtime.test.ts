// The runtime the hub serves on a task or session row (contracts/changes/TASK-SESSION-FACTS.md): the whole runtime of
// an ended object, the clock from the hub's start while it runs, nothing otherwise.
import { describe, expect, it } from 'vitest';
import { runtimeRuns, runtimeSeconds } from '../../../src/core/sessions/runtime';

const NOW = Date.parse('2026-11-21T13:02:03.000Z');

describe('runtimeSeconds', () => {
  it('shows the whole runtime the hub serves', () => {
    expect(runtimeSeconds({ runtime_ms: 1_800_999, runtime_since: null }, NOW)).toBe(1800);
    expect(runtimeRuns({ runtime_ms: 1_800_999, runtime_since: null })).toBe(false);
  });

  it('counts the clock from the hub start while it runs', () => {
    const row = { runtime_ms: null, runtime_since: '2026-11-21T12:00:00.000Z' };
    expect(runtimeSeconds(row, NOW)).toBe(3723);
    expect(runtimeRuns(row)).toBe(true);
    // a start after now (two clocks) is no negative runtime
    expect(runtimeSeconds({ runtime_since: '2026-11-21T14:00:00.000Z' }, NOW)).toBe(0);
  });

  it('shows nothing without a runtime, from an older hub or for malformed values', () => {
    expect(runtimeSeconds({ runtime_ms: null, runtime_since: null }, NOW)).toBeNull();
    expect(runtimeSeconds({}, NOW)).toBeNull();
    expect(runtimeSeconds({ runtime_ms: -1, runtime_since: 'garbage' }, NOW)).toBeNull();
    expect(runtimeSeconds({ runtime_ms: 1.5 }, NOW)).toBeNull();
    expect(runtimeRuns({})).toBe(false);
  });
});
