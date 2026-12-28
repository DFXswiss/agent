// U-WEB-urgency-hold (ADR-1148 section 7): the hold of a task by its urgency as the hub names it with the task
// (`urgency_hold`) and the holds of "My subscriptions" (`urgency_holds` of the summary) - taken as the hub sends them,
// a malformed one counts as none, and the summary carries them.
import { describe, expect, it } from 'vitest';
import { parseSummary } from '../../../src/core/subscriptions/summary';
import { urgencyHold, urgencyHolds } from '../../../src/core/urgency/hold';
import { answer, variant } from '../subscriptions/answer';
import { HELD, MEASURED, servedHold, servedHolds } from './served';

describe('the hold of a task', () => {
  it('takes the hold as the hub names it, with or without a figure', () => {
    expect(urgencyHold(servedHold())).toEqual({
      sessionId: '0190f000-0000-7000-8000-0000000000a1',
      urgency: 'normal',
      threshold: 6,
      variant: 'general',
      heldSince: Date.parse(HELD),
      figure: { freePercent: 4.5, measuredAt: Date.parse(MEASURED) },
    });
    expect(urgencyHold(servedHold({ figure: null, urgency: 'low', variant: 'fable' }))).toMatchObject({
      urgency: 'low',
      variant: 'fable',
      figure: null,
    });
    expect(urgencyHold(servedHold({ urgency: 'high', threshold: 0 }))?.threshold).toBe(0);
  });

  it.each(['general', 'fable', 'openai'])('takes a hold of the variant %s of either agent program', (variant) => {
    expect(urgencyHold(servedHold({ variant }))?.variant).toBe(variant);
  });

  it('counts none and every malformed one as none', () => {
    for (const value of [null, undefined, 'hold', []]) expect(urgencyHold(value)).toBeNull();
    const malformed: Record<string, unknown>[] = [
      { session_id: '' },
      { session_id: 7 },
      { urgency: 'urgent' },
      { urgency: 'later' },
      { threshold: -1 },
      { threshold: 101 },
      { threshold: '6' },
      { threshold: Number.NaN },
      { variant: 'opus' },
      { held_since: null },
      { held_since: 'yesterday' },
      { figure: 'low' },
      { figure: { free_percent: 120, measured_at: MEASURED } },
      { figure: { free_percent: 4, measured_at: null } },
    ];
    for (const overrides of malformed) expect(urgencyHold(servedHold(overrides)), JSON.stringify(overrides)).toBeNull();
  });
});

describe('the holds of "My subscriptions"', () => {
  it('takes the thresholds and the count per organization the hub gives, leaving out a malformed organization', () => {
    expect(
      urgencyHolds(
        servedHolds({
          orgs: [
            { org_id: 'o1', held: 2 },
            { org_id: 'o7', held: 1 },
            // the hub names only organizations that hold a task: one with none is left out, as the agent tool does
            { org_id: 'o2', held: 0 },
            { org_id: '', held: 1 },
            { org_id: 'o3', held: -1 },
            { org_id: 'o4', held: 1.5 },
            { org_id: 'o5' },
            'o6',
          ],
        }),
      ),
    ).toEqual({
      thresholds: { low: 10, normal: 6, high: 3 },
      orgs: [
        { orgId: 'o1', held: 2 },
        { orgId: 'o7', held: 1 },
      ],
      total: null,
    });
    expect(urgencyHolds(servedHolds({ orgs_total: 12, next_before: 'WzEsMl0' }))).toMatchObject({ total: 12 });
    expect(urgencyHolds(servedHolds({ orgs: [] }))?.orgs).toEqual([]);
  });

  it('counts none and malformed thresholds or organizations as none', () => {
    for (const value of [null, undefined, 3, []]) expect(urgencyHolds(value)).toBeNull();
    const malformed: Record<string, unknown>[] = [
      { thresholds: null },
      { orgs: null },
      { thresholds: { low: 10, normal: 6 } },
      { thresholds: { low: 'ten', normal: 6, high: 3 } },
      { thresholds: { low: 10, normal: 106, high: 3 } },
    ];
    for (const overrides of malformed)
      expect(urgencyHolds(servedHolds(overrides)), JSON.stringify(overrides)).toBeNull();
  });

  it('come with the summary, and none from a summary without them', () => {
    const NOW = Date.parse(MEASURED);
    const body = answer(NOW, variant(NOW, []));
    expect(parseSummary(body).urgencyHolds).toBeNull();
    expect(parseSummary({ ...body, urgency_holds: servedHolds() }).urgencyHolds?.orgs).toEqual([
      { orgId: 'o1', held: 2 },
    ]);
  });
});
