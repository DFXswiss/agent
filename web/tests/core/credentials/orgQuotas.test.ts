// U-WEB-credentials (KOR-50, ADR-081 section 6): the model access of an organization from `GET /v1/orgs/{org}/quotas` –
// the own subscription with its windows or "not readable" and the last observed limit, the operator's subscriptions,
// DFX access and the summary; malformed rows left out, a malformed answer `unavailable`.
import { describe, expect, it } from 'vitest';
import {
  loadOrgQuotas,
  operatorSubscription,
  parseOrgQuotas,
  subscriptionShare,
} from '../../../src/core/credentials/orgQuotas';
import { credWorld } from './world';

const AT = '2026-11-24T13:05:00.000Z';
const LATER = '2026-11-24T14:05:00.000Z';
const ms = Date.parse;

const subscription = (overrides: Record<string, unknown> = {}) => ({
  label: 'team-a',
  state: 'exhausted',
  readable: true,
  used_percent: 100,
  free_percent: 0,
  release_at: LATER,
  resets_at: LATER,
  limited_at: AT,
  until: LATER,
  fetched_at: AT,
  ...overrides,
});

export const QUOTAS = {
  own: {
    windows: [
      {
        window: 'five_hour',
        used_percent: 100,
        resets_at: LATER,
        severity: 'critical',
        fetched_at: AT,
        device_id: '0190f000-0000-7000-8000-000000000001',
      },
      { window: 'monthly' },
    ],
    unreadable: null,
    limited: { at: AT, until: LATER, readable: true },
  },
  operator: { granted: true, subscriptions: [subscription(), subscription({ label: '' }), 'x'] },
  platform: { available: true },
};

const codeOf = (run: () => unknown) => {
  try {
    run();
  } catch (error) {
    return (error as { code: string }).code;
  }
  return 'none';
};

describe('operator subscriptions', () => {
  it('reads a subscription and leaves malformed ones out', () => {
    expect(operatorSubscription(subscription({ provider: 'claude' }))).toEqual({
      label: 'team-a',
      provider: 'claude',
      state: 'exhausted',
      readable: true,
      usedPercent: 100,
      freePercent: 0,
      releaseAt: ms(LATER),
      resetsAt: ms(LATER),
      limitedAt: ms(AT),
      until: ms(LATER),
      fetchedAt: ms(AT),
      fable: null,
    });
    // for using Fable only (ADR-091 section 3a): the fullest of the three windows and the release of a used-up one
    expect(
      operatorSubscription(subscription({ fable: { used_percent: 100, resets_at: LATER, release: LATER } }))!.fable,
    ).toEqual({ usedPercent: 100, resetsAt: ms(LATER), release: ms(LATER) });
    expect(operatorSubscription(subscription({ fable: {} }))!.fable).toEqual({
      usedPercent: null,
      resetsAt: null,
      release: null,
    });
    for (const fable of [
      { used_percent: -1 },
      { used_percent: 'full' },
      { used_percent: Infinity },
      { used_percent: 5, resets_at: 'soon' },
      { used_percent: 5, release: 'soon' },
      'x',
    ])
      expect(operatorSubscription(subscription({ fable }))!.fable).toBeNull();
    // not readable: no share, no times (also when the fields are absent)
    const unreadable = operatorSubscription({ label: 'b', state: 'usable', readable: false });
    expect(unreadable).toEqual({
      label: 'b',
      provider: null, // an older hub names none
      state: 'usable',
      readable: false,
      usedPercent: null,
      freePercent: null,
      releaseAt: null,
      resetsAt: null,
      limitedAt: null,
      until: null,
      fetchedAt: null,
      fable: null,
    });
    // what is left of the binding window is the hub's `free_percent` as it is (owner rule 2026-12-10): never computed
    // from the used share on the browser's clock, also when the reset has passed meanwhile
    expect(subscriptionShare(unreadable!)).toBeNull();
    expect(subscriptionShare(operatorSubscription(subscription({ free_percent: 60 }))!)).toBe(0.6);
    expect(subscriptionShare(operatorSubscription(subscription({ used_percent: 40, free_percent: null }))!)).toBeNull();
    for (const broken of [
      subscription({ free_percent: -1 }),
      subscription({ free_percent: 101 }),
      subscription({ free_percent: '60' }),
      subscription({ release_at: 'soon' }),
      'x',
      subscription({ label: 3 }),
      subscription({ label: '' }),
      subscription({ state: 1 }),
      subscription({ readable: 'yes' }),
      subscription({ used_percent: 'full' }),
      subscription({ used_percent: -1 }),
      subscription({ used_percent: Infinity }),
      subscription({ until: 'soon' }),
      subscription({ fetched_at: 5 }),
    ]) {
      expect(operatorSubscription(broken)).toBeNull();
    }
  });
});

describe('org quotas', () => {
  it('reads the own subscription, the operator subscriptions and DFX access, and no count', () => {
    const found = parseOrgQuotas(QUOTAS);
    expect(found.own.bars.map((bar) => [bar.window, bar.usedPercent])).toEqual([['five_hour', 100]]);
    expect(found.own).toMatchObject({
      unreadableSince: null,
      limited: { at: ms(AT), until: ms(LATER), readable: true },
    });
    expect(found.operator.granted).toBe(true);
    expect(found.operator.subscriptions.map((row) => row.label)).toEqual(['team-a']);
    expect(found.platformAvailable).toBe(true);
    // the one count is that of "My subscriptions" (ADR-091 section 3b): a count of a hub of an older release, even a
    // malformed one, is ignored
    expect(Object.keys(found).sort()).toEqual(['operator', 'own', 'platformAvailable']);
    for (const summary of [{ usable: 1, exhausted: 1, next_release: LATER }, null, { usable: -1 }])
      expect(parseOrgQuotas({ ...QUOTAS, summary })).toEqual(found);
  });

  it('says "not readable" with the last observed limit and drops malformed limits', () => {
    const unreadable = {
      ...QUOTAS,
      own: { windows: null, unreadable: { since: AT }, limited: { at: AT, until: null, readable: false } },
      operator: { granted: false, subscriptions: null },
    };
    const found = parseOrgQuotas(unreadable);
    expect(found.own).toEqual({
      bars: [],
      unreadableSince: ms(AT),
      limited: { at: ms(AT), until: null, readable: false },
    });
    expect(found.operator).toEqual({ granted: false, subscriptions: [] });
    for (const limited of [
      'x',
      { at: AT, until: null },
      { at: null, until: null, readable: true },
      { at: 'now', until: null, readable: true },
      { at: AT, until: 'soon', readable: true },
    ]) {
      const own = { windows: [], unreadable: 'x', limited };
      expect(parseOrgQuotas({ ...QUOTAS, own }).own).toMatchObject({ limited: null, unreadableSince: null });
    }
  });

  it('refuses a malformed answer', () => {
    for (const broken of [
      null,
      { ...QUOTAS, own: null },
      { ...QUOTAS, operator: 'x' },
      { ...QUOTAS, platform: null },
      { ...QUOTAS, operator: { granted: 1, subscriptions: [] } },
      { ...QUOTAS, platform: { available: null } },
    ]) {
      expect(codeOf(() => parseOrgQuotas(broken))).toBe('unavailable');
    }
  });

  it('loads the answer of the hub', async () => {
    const t = await credWorld();
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => QUOTAS);
    expect((await loadOrgQuotas(t.context, t.org)).operator.granted).toBe(true);
    await expect(loadOrgQuotas(t.context, 'other')).rejects.toMatchObject({ code: 'not_found' });
  });
});
