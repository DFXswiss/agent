// The page budget of the volume gate (06-web.md section 12.2a, `e2e/volume/page-budget.ts`): its bounds per project,
// the start page of an in-app visit and what a visit breaks.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { awayOf, boundOf, HELD, HUB_BUDGET_MS, PAGE_BUDGET_MS, violations } from '../../e2e/volume/page-budget.ts';
import { WEB_DIR } from '../helpers';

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

  it('holds pages by an id a volume spec measures with `openView`, with the selector of their content', () => {
    // a typo in an id would switch the check off: every held id is in the COVERS of a volume spec that opens views
    const volume = join(WEB_DIR, 'e2e', 'volume');
    const specs = readdirSync(volume)
      .filter((name) => name.endsWith('.spec.ts'))
      .map((name) => readFileSync(join(volume, name), 'utf8'))
      .filter((text) => text.includes('openView('));
    expect(specs.length).toBeGreaterThan(0);
    for (const id of HELD.keys()) {
      // a page is held by its route, or by a tab of a page, as its spec measures it (06-web.md section 12.2a)
      expect(/^(route|tab):/.test(id), id).toBe(true);
      expect(
        specs.some((text) => text.includes(`'${id}'`)),
        id,
      ).toBe(true);
    }
    expect([...HELD.values()].every((selector) => selector.length > 0)).toBe(true);
  });

  it('names a slow visit, a visit whose content did not show and a request slow at the hub', () => {
    const read = [{ name: '/v1/a', hubMs: 50 }];
    expect(violations(100, read, 100, 50)).toEqual([]);
    expect(violations(101, read, 100, 50)).toEqual(['in-app visit 101 ms > 100 ms']);
    expect(violations(null, [], 100, 50)).toEqual(['the content did not show']);
    expect(violations(20, [{ name: '/v1/a', hubMs: 51 }], 100, 50)).toEqual(['/v1/a 51 ms at the hub > 50 ms']);
  });

  it('names a visit that read nothing and a request that names no hub time: the check would be blind to them', () => {
    expect(violations(20, [], 100, 50)).toEqual(['the visit read nothing from the hub']);
    expect(
      violations(
        20,
        [
          { name: '/v1/a', hubMs: 10 },
          { name: '/v1/b', hubMs: null },
        ],
        100,
        50,
      ),
    ).toEqual(['/v1/b names no hub time']);
  });
});
