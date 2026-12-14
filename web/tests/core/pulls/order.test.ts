// The order, the filters and the summary of the open pull requests of a workgroup (calm pages WP-6,
// `core/pulls/order.ts`): only what the hub serves on a link decides them (E-58).
import { describe, expect, it } from 'vitest';
import { byAge, byNeed, hasState, matchesFilters, needRank, summaryOf } from '../../../src/core/pulls/order';
import type { PullLink } from '../../../src/core/pulls/state';
import type { AutoMerge, PullWatch } from '../../../src/core/store/slices/pulls';

const watch = (state: PullWatch['state']): PullWatch => ({ state, checkedAt: '2026-12-14T08:00:00Z', current: true });
const auto = (state: AutoMerge['state']): AutoMerge => ({
  setting: 'on',
  conditions: null,
  effective: true,
  state,
  reason: null,
  refusals: 0,
  updatedAt: null,
});

function link(tag: string, extra: Partial<PullLink> = {}): PullLink {
  return {
    wg: 'wg',
    epoch: 1,
    tag,
    taskId: 'task',
    sessionId: 'session',
    linkedBy: null,
    createdAt: '2026-12-14T08:00:00Z',
    pull: { repo: 'o/r', number: 1 },
    code: null,
    outcome: null,
    outcomeAt: null,
    ...extra,
  };
}

const untold = { since: '2026-12-14T08:00:00Z', basis: 'read' as const, reason: 'unread' };

describe('needRank and byNeed', () => {
  it('puts what needs a person first and keeps the hub order within a rank', () => {
    const links = [
      link('clean', { watch: watch('clean') }),
      link('ended', { watch: watch('clean'), outcome: 'merged', outcomeAt: '2026-12-14T08:00:00Z' }),
      link('merged', { watch: watch('merged') }),
      link('closed', { watch: watch('closed') }),
      link('checking', { watch: watch('checking') }),
      link('unknown'),
      link('unavailable', { watch: watch('clean'), pull: null, code: 'legacy' }),
      link('stopped', { watch: watch('clean'), autoMerge: auto('stopped') }),
      link('untold', { watch: watch('clean'), untold }),
      link('conflict', { watch: watch('conflict'), untold }),
      link('clean-2', { watch: watch('clean'), autoMerge: auto('waiting') }),
    ];
    expect(byNeed(links, (item) => item).map((item) => item.tag)).toEqual([
      'conflict',
      'untold',
      'stopped',
      'checking',
      'unknown',
      'unavailable',
      'clean',
      'clean-2',
      'ended',
      'merged',
      'closed',
    ]);
    expect(needRank(links[0]!)).toBeGreaterThan(needRank(links[9]!));
  });
});

describe('filters and summary', () => {
  const links = [
    link('a', { watch: watch('conflict'), untold }),
    link('b', { watch: watch('clean'), autoMerge: auto('waiting') }),
    link('c', { watch: watch('checking') }),
    link('d'),
    link('e', { watch: watch('clean'), autoMerge: auto('stopped') }),
  ];

  it('filters by one exact value of the hub', () => {
    const pass = (values: Record<string, string>) =>
      links.filter((item) => matchesFilters(item, values)).map((item) => item.tag);
    expect(pass({})).toEqual(['a', 'b', 'c', 'd', 'e']);
    expect(pass({ state: '', auto: '' })).toEqual(['a', 'b', 'c', 'd', 'e']);
    expect(pass({ state: 'conflict' })).toEqual(['a']);
    expect(pass({ state: 'untold' })).toEqual(['a']);
    expect(pass({ state: 'checking' })).toEqual(['c']);
    expect(pass({ state: 'clean' })).toEqual(['b', 'e']);
    expect(pass({ state: 'unknown' })).toEqual(['d']);
    expect(pass({ auto: 'waiting' })).toEqual(['b']);
    expect(pass({ state: 'clean', auto: 'stopped' })).toEqual(['e']);
    expect(hasState(links[3]!, 'clean')).toBe(false);
  });

  it('filters by the age the hub decided (PR-AGE-RESPONSIBLE)', () => {
    const aged = [link('old', { stale: true }), link('new', { stale: false }), link('older-hub')];
    const pass = (values: Record<string, string>) =>
      aged.filter((item) => matchesFilters(item, values)).map((item) => item.tag);
    expect(pass({ age: 'stale' })).toEqual(['old']);
    expect(pass({ age: '' })).toEqual(['old', 'new', 'older-hub']);
    expect(pass({ age: 'unknown-value' })).toEqual([]);
  });

  it('counts the delivered rows per value, as the filters select them, from a hub without figures', () => {
    const counted = [...links, link('f', { stale: true })];
    expect(summaryOf(counted)).toEqual({
      open: 6,
      conflict: 1,
      untold: 1,
      waiting: 1,
      stale: 1,
      complete: false,
    });
    expect(summaryOf([])).toEqual({ open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0, complete: false });
  });

  it("takes the hub's figures over every open link when it sends them", () => {
    const counts = { open: 250, conflict: 3, untold: 2, waiting: 4, stale: 7 };
    expect(summaryOf(links, counts)).toEqual({ ...counts, complete: true });
  });
});

describe('byAge', () => {
  it('orders the oldest link first', () => {
    const items = [
      link('b', { createdAt: '2026-12-14T09:00:00.000Z' }),
      link('a', { createdAt: '2026-12-13T09:00:00.000Z' }),
      link('c', { createdAt: '2026-12-14T09:00:00.000Z' }),
    ];
    expect([...items].sort(byAge).map((item) => item.tag)).toEqual(['a', 'b', 'c']);
  });
});
