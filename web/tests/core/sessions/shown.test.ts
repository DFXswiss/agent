// The state a session is shown with (`core/sessions/shown.ts`, ADR-4759).
import { describe, expect, it } from 'vitest';
import de from '../../../src/core/i18n/catalog/task.de.json';
import en from '../../../src/core/i18n/catalog/task.en.json';
import { endWaitsSince, shownState } from '../../../src/core/sessions/shown';

const meaning = (kind: string, cause: string | null = null) => ({
  kind,
  cause,
  since: cause === null ? null : '2026-12-31T12:00:00.000Z',
});

describe('shownState', () => {
  it('never shows a session of a silent device as working', () => {
    expect(shownState({ state: 'working', meaning: meaning('unknown', 'device_silent') })).toBe('unknown');
  });

  it('shows a held session and a due continuation as a wait', () => {
    expect(shownState({ state: 'working', meaning: meaning('wait', 'quota_wait') })).toBe('pending');
    expect(shownState({ state: 'suspended', meaning: meaning('wait', 'urgency_hold') })).toBe('pending');
    expect(shownState({ state: 'idle', meaning: meaning('wait', 'model_retry') })).toBe('pending');
  });

  it('keeps the state of work and of rest, and of a row without a meaning', () => {
    expect(shownState({ state: 'working', meaning: meaning('work') })).toBe('working');
    expect(shownState({ state: 'idle', meaning: meaning('rest') })).toBe('idle');
    expect(shownState({ state: 'suspended', meaning: meaning('rest') })).toBe('suspended');
    expect(shownState({ state: 'working' })).toBe('working');
    expect(shownState({ state: 'working', meaning: 'wait' })).toBe('working');
  });

  it('keeps the word of a start and of an end', () => {
    expect(shownState({ state: 'agent_starting', meaning: meaning('wait', 'starting') })).toBe('agent_starting');
    expect(shownState({ state: 'failed', meaning: meaning('end') })).toBe('failed');
    expect(shownState({ state: 'working', meaning: meaning('end') })).toBe('stopped');
  });

  it('names the running job the end of a session waits for, and since when', () => {
    const waits = { state: 'stopping', meaning: meaning('wait', 'running_job') };
    expect([shownState(waits), endWaitsSince(waits)]).toEqual(['running_job', '2026-12-31T12:00:00.000Z']);
    expect([en, de].every((words) => words['state.running_job'] !== words['state.stopping'])).toBe(true);
    for (const row of [
      { state: 'stopping', meaning: meaning('end') },
      { state: 'stopping' },
      { state: 'stopping', meaning: { ...waits.meaning, since: null } },
    ])
      expect([shownState(row), endWaitsSince(row)]).toEqual(['stopping', null]);
    expect(endWaitsSince({ ...waits, state: 'stopped' })).toBeNull();
  });

  it('calls a resting session by a word of its own, not by one of a wait', () => {
    expect([en['state.idle'], de['state.idle']]).toEqual(['Resting', 'Ruht']);
  });
});
