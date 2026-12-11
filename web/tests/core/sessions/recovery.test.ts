// U-WEB-core-session-recovery (HOT-51, ADR-371): the platform's automatic next attempt after a failure of its own,
// tolerant of hubs that do not send `recovery_of`, `recovery_cause` and `recovery_attempt`.
import { describe, expect, it } from 'vitest';
import { recovery } from '../../../src/core/sessions/recovery';
import type { SessionEntry } from '../../../src/core/store/slices/tasks';

const FAILED = '0190f000-0000-7000-8000-0000000000b2';

const entry = (fields: Record<string, unknown>): SessionEntry =>
  ({
    row: { session_id: 's', state: 'requested', ...fields },
    transitions: [],
    estimatedAt: null,
  }) as unknown as SessionEntry;

const complete = { recovery_of: FAILED, recovery_cause: 'agent_start_failed', recovery_attempt: 2 };

describe('recovery', () => {
  it('reports nothing without a row or without the fields (older hub, a session a person started)', () => {
    expect(recovery(null)).toBeNull();
    expect(recovery(undefined)).toBeNull();
    expect(recovery({ row: null } as unknown as SessionEntry)).toBeNull();
    expect(recovery(entry({}))).toBeNull();
    expect(recovery(entry({ recovery_of: null, recovery_cause: null, recovery_attempt: null }))).toBeNull();
  });

  it('reports the failed session, its reason and the number of the attempt', () => {
    expect(recovery(entry(complete))).toEqual({ of: FAILED, cause: 'agent_start_failed', attempt: 2, notBefore: null });
  });

  it('reports when a waiting attempt continues by itself, and nothing for a malformed time', () => {
    const at = '2026-12-11T10:47:43.359Z';
    expect(recovery(entry({ ...complete, recovery_not_before: at }))?.notBefore).toBe(Date.parse(at));
    for (const value of [null, 7, '2026-12-11 10:47', 'soon'])
      expect(recovery(entry({ ...complete, recovery_not_before: value }))?.notBefore).toBeNull();
  });

  it('ignores a malformed session ID, reason or number', () => {
    for (const value of ['session', 7, FAILED.toUpperCase()])
      expect(recovery(entry({ ...complete, recovery_of: value }))).toBeNull();
    for (const value of ['Agent Start', '', 3, null])
      expect(recovery(entry({ ...complete, recovery_cause: value }))).toBeNull();
    for (const value of [0, 1.5, '1', null])
      expect(recovery(entry({ ...complete, recovery_attempt: value }))).toBeNull();
  });
});
