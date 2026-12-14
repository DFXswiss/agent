// The page budget of the volume gate (06-web.md section 12.2a, `e2e/volume/page-budget.ts`): its bounds per project,
// the start page of an in-app visit and what a visit breaks.
import { describe, expect, it } from 'vitest';
import { awayOf, boundOf, HELD, HUB_BUDGET_MS, PAGE_BUDGET_MS, violations } from '../../e2e/volume/page-budget.ts';

describe('the page budget', () => {
  it('is 100 ms on the desktop and four times that on the phone with its CPU ×4, 50 ms at the hub', () => {
    expect(PAGE_BUDGET_MS).toBe(100);
    expect(HUB_BUDGET_MS).toBe(50);
    expect(boundOf({ project: { name: 'volume' } })).toBe(100);
    expect(boundOf({ project: { name: 'volume-mobile' } })).toBe(400);
  });

  it('starts a visit from a light page of the shell, never from the measured page', () => {
    expect(awayOf('/community')).toBe('/settings');
    expect(awayOf('/settings/connections')).toBe('/notifications');
  });

  it('holds pages by their measured id with the selector of their content', () => {
    expect([...HELD.keys()].every((id) => id.startsWith('route:'))).toBe(true);
    expect([...HELD.values()].every((selector) => selector.length > 0)).toBe(true);
  });

  it('names a slow visit, a visit whose content did not show and a request slow at the hub', () => {
    expect(
      violations(
        100,
        [
          { name: '/v1/a', hubMs: 50 },
          { name: '/v1/b', hubMs: null },
        ],
        100,
        50,
      ),
    ).toEqual([]);
    expect(violations(101, [], 100, 50)).toEqual(['in-app visit 101 ms > 100 ms']);
    expect(violations(null, [], 100, 50)).toEqual(['the content did not show']);
    expect(violations(20, [{ name: '/v1/a', hubMs: 51 }], 100, 50)).toEqual(['/v1/a 51 ms at the hub > 50 ms']);
  });
});
