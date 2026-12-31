// The state a session is shown with (`core/sessions/shown.ts`, ADR-4759).
import { describe, expect, it } from 'vitest';
import { shownState } from '../../../src/core/sessions/shown';

const SESSION = 's1';
const wait = (cause: string, session: string | null = SESSION, operation: string | null = null) => ({
  cause,
  since: '2026-12-31T12:00:00.000Z',
  until: null,
  session_id: session,
  operation_id: operation,
});

describe('shownState', () => {
  it('never shows a session of a silent device as working', () => {
    expect(shownState(SESSION, 'working', [wait('device_silent')])).toBe('unknown');
  });

  it('shows a held session and a due continuation as a wait', () => {
    expect(shownState(SESSION, 'working', [wait('quota_wait')])).toBe('pending');
    expect(shownState(SESSION, 'suspended', [wait('urgency_hold')])).toBe('pending');
    expect(shownState(SESSION, 'idle', [wait('model_retry')])).toBe('pending');
  });

  it('keeps the state without a wait of the session itself', () => {
    expect(shownState(SESSION, 'working', undefined)).toBe('working');
    expect(shownState(SESSION, 'working', [])).toBe('working');
    expect(shownState(SESSION, 'working', [wait('quota_wait', 's2')])).toBe('working');
    expect(shownState(SESSION, 'working', [wait('test_vm', SESSION, 'o1')])).toBe('working');
    expect(shownState(SESSION, 'working', [wait('github_wait')])).toBe('working');
  });

  it('keeps the word of a start and of an end', () => {
    expect(shownState(SESSION, 'agent_starting', [wait('starting')])).toBe('agent_starting');
    expect(shownState(SESSION, 'stopped', [wait('device_silent')])).toBe('stopped');
  });
});
