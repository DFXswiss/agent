// The visual review record in an answer (`core/records/model.ts`, docs/platform/pull-request-records.md, "The visual
// review as a record"): its clear facts exactly for the kind `visual_review` - the reviewed head, approved or rejected,
// its defects, the number and digest of its baselines -, never for another kind, and an older hub without the field.
import { describe, expect, it } from 'vitest';
import { isPullRecord, MAX_VISUAL_DEFECTS, MAX_VISUAL_FILES } from '../../../src/core/records/model';
import { HEAD, OLD, otherRecord, R1, R3, reviewRecord } from './fixtures';

const VISUAL = { base_sha: OLD, result: 'approved', defects: 0, files: 2, digest: 'e'.repeat(64) };

describe('a visual review record', () => {
  it('takes the clear facts of the kind', () => {
    expect(isPullRecord(otherRecord(R1, 'visual_review', { visual: VISUAL }))).toBe(true);
    const rejected = { ...VISUAL, result: 'rejected', defects: MAX_VISUAL_DEFECTS };
    expect(isPullRecord(otherRecord(R1, 'visual_review', { visual: rejected }))).toBe(true);
    const most = { ...VISUAL, files: MAX_VISUAL_FILES };
    expect(isPullRecord(otherRecord(R1, 'visual_review', { visual: most }))).toBe(true);
  });

  it('refuses facts out of form, and a visual review without them', () => {
    const bad = [
      undefined,
      null,
      { ...VISUAL, base_sha: HEAD },
      { ...VISUAL, result: 'passed' },
      { ...VISUAL, defects: 1 },
      { ...VISUAL, result: 'rejected' },
      { ...VISUAL, result: 'rejected', defects: MAX_VISUAL_DEFECTS + 1 },
      { ...VISUAL, files: 0 },
      { ...VISUAL, files: MAX_VISUAL_FILES + 1 },
      { ...VISUAL, digest: 'E'.repeat(64) },
      { ...VISUAL, paths: ['a.png'] },
    ];
    for (const visual of bad) {
      expect(isPullRecord(otherRecord(R1, 'visual_review', { visual }))).toBe(false);
    }
  });

  it('names no visual facts for another kind, and takes an older hub without the field', () => {
    expect(isPullRecord(reviewRecord(R1, 1, {}))).toBe(true);
    expect(isPullRecord(reviewRecord(R1, 1, {}, { visual: null }))).toBe(true);
    expect(isPullRecord(otherRecord(R3, 'notice', { visual: null }))).toBe(true);
    expect(isPullRecord(reviewRecord(R1, 1, {}, { visual: VISUAL }))).toBe(false);
    expect(isPullRecord(otherRecord(R3, 'notice', { visual: VISUAL }))).toBe(false);
  });
});
