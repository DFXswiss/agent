// The release record in the answers of the hub (`core/records/model.ts`, docs/platform/pull-request-records.md, kind
// `release`): its clear facts are checked like every other part of an answer, and an answer of a hub before it, which
// names no `release`, stays valid.
import { describe, expect, it } from 'vitest';
import { HEAD_RECORDS, isPullRecord } from '../../../src/core/records/model';

const RECORD = {
  id: '01a2a390-0000-7000-8000-000000000002',
  number: 2351,
  kind: 'release',
  head_sha: 'a'.repeat(40),
  session_id: '01a2a384-7973-7b41-b015-8f38fc1fe329',
  task_id: '01a2a382-0272-7935-b4af-bdffe24cbff2',
  at: '2026-12-23T20:00:00.000Z',
  review: null,
  release: { type: 'release_review', outcome: 'pass', findings: 0, base: 'staging' },
};

describe('the release record', () => {
  it('takes the two types of each head beside the review records', () => {
    expect(HEAD_RECORDS).toBe(8);
  });

  it('accepts a release record with its facts and a record of a hub before it', () => {
    expect(isPullRecord(RECORD)).toBe(true);
    expect(isPullRecord({ ...RECORD, release: { ...RECORD.release, outcome: 'fail', findings: 3 } })).toBe(true);
    const before = Object.fromEntries(Object.entries(RECORD).filter(([key]) => key !== 'release'));
    expect(isPullRecord(before)).toBe(true);
    expect(isPullRecord({ ...RECORD, kind: 'notice', session_id: null, task_id: null, release: null })).toBe(true);
  });

  it('refuses facts out of the closed lists and limits', () => {
    const wrong = [
      { ...RECORD.release, type: 'suites' },
      { ...RECORD.release, outcome: 'maybe' },
      { ...RECORD.release, findings: 2 },
      { ...RECORD.release, outcome: 'fail', findings: 1001 },
      { ...RECORD.release, base: '' },
      null,
    ];
    for (const release of wrong) expect(isPullRecord({ ...RECORD, release })).toBe(false);
    // only a release record names release facts
    expect(isPullRecord({ ...RECORD, kind: 'notice' })).toBe(false);
  });
});
