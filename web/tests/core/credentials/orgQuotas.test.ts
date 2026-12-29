// U-WEB-credentials (KOR-50, ADR-081 section 6): the model access of an organization from `GET /v1/orgs/{org}/quotas` –
// the own subscription of every provider with its windows or "not readable" and the last observed limit, whether the organization may use
// the shared subscriptions and DFX access; the list of token files and the count of an older hub ignored, a malformed
// answer `unavailable`.
import { describe, expect, it } from 'vitest';
import { loadOrgQuotas, parseOrgQuotas } from '../../../src/core/credentials/orgQuotas';
import { SUBSCRIPTIONS } from '../../../src/core/subscriptions/kinds';
import { credWorld } from './world';

const AT = '2026-11-24T13:05:00.000Z';
const LATER = '2026-11-24T14:05:00.000Z';
const ms = Date.parse;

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
  operator: { granted: true, subscriptions: [] },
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

describe('org quotas', () => {
  it('reads the own subscription, the grant of the shared subscriptions and DFX access, and no count', () => {
    const found = parseOrgQuotas(QUOTAS);
    // a hub of an older release names one own subscription, without its provider
    expect(found.own).toHaveLength(1);
    expect(found.own[0]!.bars.map((bar) => [bar.window, bar.usedPercent])).toEqual([['five_hour', 100]]);
    expect(found.own[0]).toMatchObject({
      provider: null,
      unreadableSince: null,
      limited: { at: ms(AT), until: ms(LATER), readable: true },
    });
    expect(found.operator).toEqual({ granted: true });
    expect(found.platformAvailable).toBe(true);
    // the one count is that of "My subscriptions" (ADR-091 section 3b): a count of a hub of an older release, even a
    // malformed one, is ignored
    expect(Object.keys(found).sort()).toEqual(['operator', 'own', 'platformAvailable']);
    for (const summary of [{ usable: 1, exhausted: 1, next_release: LATER }, null, { usable: -1 }])
      expect(parseOrgQuotas({ ...QUOTAS, summary })).toEqual(found);
  });

  it.each(SUBSCRIPTIONS)('reads the own quota of $family from the providers, never the older fields', ({ family }) => {
    const { windows, limited } = QUOTAS.own;
    const none = { windows: [], unreadable: null, limited: null };
    // the limit is the one of this provider alone; the fields for older clients say something else
    const providers = SUBSCRIPTIONS.map((entry) => ({
      provider: entry.family,
      ...(entry.family === family ? { windows, unreadable: { since: AT }, limited } : none),
    }));
    const { own } = parseOrgQuotas({ ...QUOTAS, own: { ...none, providers } });
    expect(own.map((item) => item.provider)).toEqual(SUBSCRIPTIONS.map((entry) => entry.family));
    for (const item of own)
      expect(item).toMatchObject(
        item.provider === family
          ? {
              bars: [{ window: 'five_hour', usedPercent: 100 }],
              unreadableSince: ms(AT),
              limited: { at: ms(AT), until: ms(LATER), readable: true },
            }
          : { bars: [], unreadableSince: null, limited: null },
      );
  });

  it('drops malformed providers and shows no older field beside a list of them', () => {
    const own = { ...QUOTAS.own, providers: ['x', { limited: QUOTAS.own.limited }, { provider: 1 }] };
    expect(parseOrgQuotas({ ...QUOTAS, own }).own).toEqual([]);
    for (const providers of [[], null, 'x'])
      expect(parseOrgQuotas({ ...QUOTAS, own: { ...QUOTAS.own, providers } }).own).toEqual([]);
  });

  it('reads the grant alone from an older hub that lists token files', () => {
    const file = {
      label: 'team-a',
      state: 'exhausted',
      readable: true,
      used_percent: 100,
      resets_at: LATER,
      limited_at: AT,
      until: LATER,
      fetched_at: AT,
    };
    for (const granted of [true, false])
      for (const subscriptions of [[file], [file, { ...file, label: '' }, 'x'], [], null, 'x', undefined]) {
        const found = parseOrgQuotas({ ...QUOTAS, operator: { granted, subscriptions } });
        expect(found.operator).toEqual({ granted });
        expect({ ...found, operator: null }).toEqual({ ...parseOrgQuotas(QUOTAS), operator: null });
      }
  });

  it('says "not readable" with the last observed limit and drops malformed limits', () => {
    const unreadable = {
      ...QUOTAS,
      own: { windows: null, unreadable: { since: AT }, limited: { at: AT, until: null, readable: false } },
      operator: { granted: false, subscriptions: null },
    };
    const found = parseOrgQuotas(unreadable);
    expect(found.own).toEqual([
      {
        provider: null,
        bars: [],
        unreadableSince: ms(AT),
        limited: { at: ms(AT), until: null, readable: false },
      },
    ]);
    expect(found.operator).toEqual({ granted: false });
    for (const limited of [
      'x',
      { at: AT, until: null },
      { at: null, until: null, readable: true },
      { at: 'now', until: null, readable: true },
      { at: 5, until: null, readable: true },
      { at: AT, until: 'soon', readable: true },
    ]) {
      const own = { windows: [], unreadable: 'x', limited };
      expect(parseOrgQuotas({ ...QUOTAS, own }).own).toMatchObject([{ limited: null, unreadableSince: null }]);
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
