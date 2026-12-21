// U-WEB-core-session-failover (KOR-58, ADR-087 sections 2, 3 and 6): the interruption of a session by a device failure
// and the continuation of a lost session, tolerant of hubs that do not send `interrupted_at` and `failover_of`; a
// continuation with `cut` repeats a turn cut for a move (ADR-631 section 6 step 4), not a device failure, and one with
// `model_outdated` continues a start the hub ended for the task's chosen model (ADR-641 section 2 as amended).
import { describe, expect, it } from 'vitest';
import { deviceFailure } from '../../../src/core/sessions/failover';
import type { SessionEntry } from '../../../src/core/store/slices/tasks';

const LOST = '0190f000-0000-7000-8000-0000000000a1';
const SINCE = '2026-11-25T05:40:00.000Z';

const entry = (fields: Record<string, unknown>): SessionEntry =>
  ({
    row: { session_id: 's', state: 'working', ...fields },
    transitions: [],
    estimatedAt: null,
  }) as unknown as SessionEntry;

describe('deviceFailure', () => {
  it('reports nothing without a row or without the fields (older hub)', () => {
    expect(deviceFailure(null)).toBeNull();
    expect(deviceFailure(undefined)).toBeNull();
    expect(deviceFailure({ row: null } as unknown as SessionEntry)).toBeNull();
    expect(deviceFailure(entry({}))).toBeNull();
    expect(deviceFailure(entry({ interrupted_at: null, failover_of: null }))).toBeNull();
  });

  it('reports an interrupted session with the time its device was lost', () => {
    expect(deviceFailure(entry({ interrupted_at: SINCE }))).toEqual({
      interruptedAt: Date.parse(SINCE),
      failoverOf: null,
      cut: false,
      modelOutdated: false,
      runnerNotUpdated: false,
    });
    expect(deviceFailure(entry({ state: 'agent_starting', interrupted_at: SINCE }))?.interruptedAt).toBe(
      Date.parse(SINCE),
    );
  });

  it('no longer reports an ended session as interrupted: the hub sends its interrupted_at null', () => {
    for (const state of ['stopped', 'failed']) expect(deviceFailure(entry({ state, interrupted_at: null }))).toBeNull();
  });

  it('ignores a malformed time or session ID', () => {
    for (const value of ['yesterday', 7, '2026-11-25T05:40:00Z'])
      expect(deviceFailure(entry({ interrupted_at: value }))).toBeNull();
    for (const value of ['session', 7, LOST.toUpperCase()])
      expect(deviceFailure(entry({ failover_of: value }))).toBeNull();
  });

  it('reports the lost session a session continues, also while it is interrupted itself', () => {
    expect(deviceFailure(entry({ failover_of: LOST }))).toEqual({
      interruptedAt: null,
      failoverOf: LOST,
      cut: false,
      modelOutdated: false,
      runnerNotUpdated: false,
    });
    expect(deviceFailure(entry({ state: 'stopped', interrupted_at: null, failover_of: LOST }))).toEqual({
      interruptedAt: null,
      failoverOf: LOST,
      cut: false,
      modelOutdated: false,
      runnerNotUpdated: false,
    });
    expect(deviceFailure(entry({ interrupted_at: SINCE, failover_of: LOST }))).toEqual({
      interruptedAt: Date.parse(SINCE),
      failoverOf: LOST,
      cut: false,
      modelOutdated: false,
      runnerNotUpdated: false,
    });
  });

  it('reports a session that repeats a turn cut for a move as cut, not as a device failure (ADR-631)', () => {
    expect(deviceFailure(entry({ failover_of: LOST, cut: true }))).toEqual({
      interruptedAt: null,
      failoverOf: LOST,
      cut: true,
      modelOutdated: false,
      runnerNotUpdated: false,
    });
    expect(deviceFailure(entry({ interrupted_at: SINCE, failover_of: LOST, cut: true }))).toEqual({
      interruptedAt: Date.parse(SINCE),
      failoverOf: LOST,
      cut: true,
      modelOutdated: false,
      runnerNotUpdated: false,
    });
    // only true counts, and only next to a continued session (an older hub sends no cut)
    for (const value of [false, 'true', 1, null])
      expect(deviceFailure(entry({ failover_of: LOST, cut: value }))?.cut).toBe(false);
    expect(deviceFailure(entry({ cut: true }))).toBeNull();
    expect(deviceFailure(entry({ interrupted_at: SINCE, cut: true }))?.cut).toBe(false);
    expect(deviceFailure(entry({ failover_of: 'session', interrupted_at: SINCE, cut: true }))?.cut).toBe(false);
  });

  it('reports a session that continues a start ended for the chosen model as such, not as a device failure', () => {
    expect(deviceFailure(entry({ failover_of: LOST, model_outdated: true }))).toEqual({
      interruptedAt: null,
      failoverOf: LOST,
      cut: false,
      modelOutdated: true,
      runnerNotUpdated: false,
    });
    // only true counts, and only next to a continued session (an older hub sends no model_outdated)
    for (const value of [false, 'true', 1, null])
      expect(deviceFailure(entry({ failover_of: LOST, model_outdated: value }))?.modelOutdated).toBe(false);
    expect(deviceFailure(entry({ model_outdated: true }))).toBeNull();
    expect(deviceFailure(entry({ interrupted_at: SINCE, model_outdated: true }))?.modelOutdated).toBe(false);
  });

  it('reports a session that continues one moved off a device not updated after a release, not a device failure', () => {
    expect(deviceFailure(entry({ failover_of: LOST, runner_not_updated: true }))).toEqual({
      interruptedAt: null,
      failoverOf: LOST,
      cut: false,
      modelOutdated: false,
      runnerNotUpdated: true,
    });
    // only true counts, and only next to a continued session (an older hub sends no runner_not_updated)
    for (const value of [false, 'true', 1, null])
      expect(deviceFailure(entry({ failover_of: LOST, runner_not_updated: value }))?.runnerNotUpdated).toBe(false);
    expect(deviceFailure(entry({ runner_not_updated: true }))).toBeNull();
    expect(deviceFailure(entry({ interrupted_at: SINCE, runner_not_updated: true }))?.runnerNotUpdated).toBe(false);
  });
});
