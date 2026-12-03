import { describe, expect, it } from 'vitest';
import { waitsForAnswer } from '../../src/ui/screens/tasks/board';

describe('waitsForAnswer', () => {
  it.each([
    { overview: 'waiting', expected: true },
    { overview: 'answer', expected: true },
    { overview: 'decision', expected: true },
    { overview: 'working', expected: false },
    { overview: 'stuck', expected: false },
    { overview: 'unknown', expected: false },
    { overview: null, expected: false },
  ] as const)('returns $expected for $overview', ({ overview, expected }) => {
    expect(waitsForAnswer(overview)).toBe(expected);
  });
});
