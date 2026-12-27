// U-WEB-credentials-orchestrator-mission: the four documents every orchestrator of the user shares (`agent-platform
// mission` of the agent tool) are credential kinds of their own; the web checks their bodies exactly as
// contracts/credentials/orchestrator_*.json allow, so it lists, rotates and deletes the records, and shows their size.
import { describe, expect, it } from 'vitest';
import { isCredentialKind, summarize, validBody } from '../../../src/core/credentials/records';
import { KINDS } from '../../../src/core/crypto/credential';

const TEXTS = [
  ['orchestrator_mission', 20000],
  ['orchestrator_state', 40000],
] as const;

describe('the mission of the orchestrators', () => {
  it('has four known kinds', () => {
    for (const kind of [
      'orchestrator_mission',
      'orchestrator_repositories',
      'orchestrator_instructions',
      'orchestrator_state',
    ]) {
      expect(KINDS).toContain(kind);
      expect(isCredentialKind(kind)).toBe(true);
    }
  });

  it.each(TEXTS)('accepts exactly the text of %s', (kind, limit) => {
    expect(validBody(kind, { text: 'a' })).toBe(true);
    expect(validBody(kind, { text: '😀'.repeat(limit) })).toBe(true);
    for (const broken of [
      { text: 'a'.repeat(limit + 1) },
      { text: '' },
      { text: ' \t\r\n' },
      { text: 'a\u0000' },
      { text: 7 },
      { text: 'a', more: 1 },
      { words: 'a' },
      {},
      'a',
    ]) {
      expect(validBody(kind, broken)).toBe(false);
    }
    expect(summarize(kind, { text: 'abc' })).toEqual({ kind, characters: 3 });
  });

  it('accepts exactly the repositories of the contract', () => {
    const kind = 'orchestrator_repositories';
    const many = (count: number): string[] => Array.from({ length: count }, (_, index) => `o/r${index}`);
    expect(validBody(kind, { repositories: [] })).toBe(true);
    expect(validBody(kind, { repositories: many(200) })).toBe(true);
    for (const broken of [
      { repositories: many(201) },
      { repositories: ['example-org/a', 'Example-Org/A'] },
      { repositories: ['no-repository'] },
      { repositories: [7] },
      { repositories: 'o/r' },
      { repositories: [], more: 1 },
      { list: [] },
      'x',
    ]) {
      expect(validBody(kind, broken)).toBe(false);
    }
    expect(summarize(kind, { repositories: ['o/a', 'o/b'] })).toEqual({ kind, entries: 2 });
  });

  it('accepts exactly the instructions of the contract', () => {
    const kind = 'orchestrator_instructions';
    const entry = { text: 'Ask one question at a time.', date: '2024-02-29' };
    expect(validBody(kind, { instructions: [] })).toBe(true);
    expect(validBody(kind, { instructions: Array.from({ length: 100 }, () => entry) })).toBe(true);
    for (const broken of [
      { instructions: Array.from({ length: 101 }, () => entry) },
      { instructions: [{ ...entry, text: 'a'.repeat(4001) }] },
      { instructions: [{ ...entry, text: ' ' }] },
      { instructions: [{ ...entry, date: '2026-02-29' }] },
      { instructions: [{ ...entry, date: '0000-01-01' }] },
      { instructions: [{ ...entry, date: '1.12.2026' }] },
      { instructions: [{ ...entry, date: 20261201 }] },
      { instructions: [{ text: 'a' }] },
      { instructions: ['a'] },
      { instructions: 'a' },
      { instructions: [], more: 1 },
      'x',
    ]) {
      expect(validBody(kind, broken)).toBe(false);
    }
    expect(summarize(kind, { instructions: [entry] })).toEqual({ kind, entries: 1 });
  });
});
