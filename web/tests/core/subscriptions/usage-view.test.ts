// U-WEB-subscriptions (ADR-103, calm pages ADR-796): how "Who used how much" presents the hub's answer – the period
// of the page in its address, how full a subscription is, which ones are used, the order "fullest first", the counts
// the page opens with, the people who used most of one and the parts of a token count.
import { describe, expect, it } from 'vitest';
import type { PersonUsage, SubscriptionUsage, UsageFigures } from '../../../src/core/subscriptions/usage';
import {
  byFullest,
  byShare,
  byTokens,
  defaultRange,
  isUsed,
  periodOf,
  periodQuery,
  TOKEN_PARTS,
  tokenPart,
  topPeople,
  usageCounts,
  usageLevel,
  usageTokens,
} from '../../../src/core/subscriptions/usage-view';

const figures = (tokens: number): UsageFigures => ({
  requests: 1,
  inputTokens: 1,
  outputTokens: 2,
  cacheReadTokens: 3,
  cacheWriteTokens: 4,
  tokens,
  sessions: 1,
});

const person = (userId: string, tokens: number, tokenShare: number): PersonUsage => ({
  ...figures(tokens),
  userId,
  tokenShare,
  estimatedPercent: null,
  bySession: [],
  bySessionTruncated: false,
});

function usage(
  id: string,
  used: number | null,
  people: readonly PersonUsage[] = [],
  total?: number,
): SubscriptionUsage {
  return {
    subscriptionId: id,
    ownerId: 'owner',
    primary: false,
    own: total !== undefined,
    since: 0,
    until: 1,
    measured: used === null ? null : { usedPercent: used, resetsAt: 2, fetchedAt: 1 },
    total: total === undefined ? null : figures(total),
    people,
  };
}

describe('the period of the page in its address', () => {
  it('reads the period, the default for none or an unknown one', () => {
    expect(periodOf('week')).toBe('week');
    expect(periodOf('range')).toBe('range');
    expect(periodOf('')).toBe('five_hour');
    expect(periodOf('month')).toBe('five_hour');
  });

  it('keeps the period in the query of a link, a span only for a chosen one', () => {
    const range = { from: '2026-12-01', to: '2026-12-07' };
    expect(periodQuery('five_hour', range)).toBe('');
    expect(periodQuery('week', range)).toBe('?period=week');
    expect(periodQuery('range', range)).toBe('?period=range&from=2026-12-01&to=2026-12-07');
    expect(periodQuery('range', null)).toBe('?period=range');
  });

  it('proposes the last seven days up to today', () => {
    const noon = new Date(2026, 11, 8, 12).getTime();
    expect(defaultRange(noon)).toEqual({ from: '2026-12-02', to: '2026-12-08' });
  });
});

describe('how full a subscription is', () => {
  it('is full from 100 %, nearly full from 90 %, open below, unmeasured without a reading', () => {
    expect(usageLevel(usage('a', 100))).toBe('full');
    expect(usageLevel(usage('a', 140))).toBe('full');
    expect(usageLevel(usage('a', 99.9))).toBe('near');
    expect(usageLevel(usage('a', 90))).toBe('near');
    expect(usageLevel(usage('a', 89.9))).toBe('open');
    expect(usageLevel(usage('a', 0))).toBe('open');
    expect(usageLevel(usage('a', null))).toBe('unmeasured');
  });

  it('counts a subscription as used when the hub lists a person, and its tokens by the total or the listed people', () => {
    expect(isUsed(usage('a', 10))).toBe(false);
    expect(isUsed(usage('a', 10, [person('p', 5, 1)]))).toBe(true);
    expect(usageTokens(usage('a', 10, [person('p', 5, 1)], 9))).toBe(9);
    expect(usageTokens(usage('a', 10, [person('p', 5, 0.5), person('q', 2, 0.5)]))).toBe(7);
    expect(usageTokens(usage('a', 10))).toBe(0);
  });
});

describe('the order and the counts', () => {
  const list = [
    usage('c', null, [person('p', 50, 1)], 50),
    usage('b', 40, [person('p', 5, 1)], 5),
    usage('a', 40, [person('p', 9, 1)], 9),
    usage('d', 100),
    usage('f', 95),
    usage('e', 95),
  ];

  it('puts the fullest first, then the most tokens, then by ID; an unmeasured one after every measured one', () => {
    expect([...list].sort(byFullest).map((item) => item.subscriptionId)).toEqual(['d', 'e', 'f', 'a', 'b', 'c']);
    expect(byFullest(list[0]!, list[0]!)).toBe(0);
  });

  it('orders by tokens, then as fullest first', () => {
    expect([...list].sort(byTokens).map((item) => item.subscriptionId)).toEqual(['c', 'a', 'b', 'd', 'e', 'f']);
  });

  it('counts all, the full, the nearly full, the used and the unused ones', () => {
    expect(usageCounts(list)).toEqual({ all: 6, full: 1, near: 2, used: 3, unused: 3 });
    expect(usageCounts([])).toEqual({ all: 0, full: 0, near: 0, used: 0, unused: 0 });
  });
});

describe('the people of a subscription', () => {
  const people = [person('b', 10, 0.2), person('a', 10, 0.2), person('c', 60, 0.5), person('d', 20, 0.2)];

  it('orders by the share of the tokens, then the tokens, then the ID', () => {
    expect([...people].sort(byShare).map((item) => item.userId)).toEqual(['c', 'd', 'a', 'b']);
    expect(byShare(people[0]!, people[0]!)).toBe(0);
  });

  it('names the people who used most and counts the rest', () => {
    const top = topPeople(usage('a', 10, people), 3);
    expect(top.shown.map((item) => item.userId)).toEqual(['c', 'd', 'a']);
    expect(top.more).toBe(1);
    expect(topPeople(usage('a', 10, people.slice(0, 2)), 3)).toMatchObject({ more: 0 });
    expect(topPeople(usage('a', 10), 3)).toEqual({ shown: [], more: 0 });
  });
});

describe('the parts of a token count', () => {
  it('lists input, output, cache read, cache write and their sum', () => {
    expect(TOKEN_PARTS.map((part) => tokenPart(figures(10), part))).toEqual([1, 2, 3, 4, 10]);
  });
});
