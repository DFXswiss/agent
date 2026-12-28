// The page budget of the volume gate (06-web.md section 12.2a, `e2e/volume/page-budget.ts`): its bounds per project,
// the start page of an in-app visit, what a visit breaks and how its times over a bound are reported (ADR-3753).
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { over, reportTimes, TIME_OVER_BOUND } from '../../e2e/helpers/time-report.ts';
import {
  awayOf,
  boundOf,
  HELD,
  HUB_BUDGET_MS,
  overruns,
  PAGE_BUDGET_MS,
  pageTimeLine,
  violations,
} from '../../e2e/volume/page-budget.ts';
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

  it('reports a slow visit and a request slow at the hub, and never fails a visit for its time (ADR-3753)', () => {
    const read = [{ name: '/v1/a', hubMs: 50 }];
    expect(overruns(100, read, 100, 50)).toEqual([]);
    expect(overruns(101, read, 100, 50)).toEqual(['in-app visit 101 ms > 100 ms']);
    expect(overruns(20, [{ name: '/v1/a', hubMs: 51 }], 100, 50)).toEqual(['/v1/a 51 ms at the hub > 50 ms']);
    expect(overruns(null, [{ name: '/v1/a', hubMs: null }], 100, 50)).toEqual([]);
    expect(violations(101, [{ name: '/v1/a', hubMs: 51 }])).toEqual([]);
  });

  it('reports a time over its bound as an annotation of the test and fails nothing (`helpers/time-report.ts`)', () => {
    const info: { annotations: { type: string; description?: string }[] } = { annotations: [] };
    expect(over('usable', 100, 100)).toEqual([]);
    reportTimes('KOR-35 volume route:/x', over('usable', 100, 100), info);
    expect(info.annotations).toEqual([]);
    reportTimes('KOR-35 volume route:/x', over('usable', 101, 100).concat(over('gap', 600.4, 499.6)), info);
    expect(info.annotations).toEqual([
      { type: TIME_OVER_BOUND, description: 'KOR-35 volume route:/x: usable 101 ms > 100 ms; gap 600 ms > 500 ms' },
    ]);
  });

  it('fails a visit whose content did not show', () => {
    expect(violations(null, [])).toEqual(['the content did not show']);
  });

  it('names a visit that read nothing and a request that names no hub time: the check would be blind to them', () => {
    expect(violations(20, [])).toEqual(['the visit read nothing from the hub']);
    expect(
      violations(20, [
        { name: '/v1/a', hubMs: 10 },
        { name: '/v1/b', hubMs: null },
      ]),
    ).toEqual(['/v1/b names no hub time']);
  });

  it('writes the line of a visit for the list of the page times, with its times as measured (ADR-3753)', () => {
    const at = new Date('2026-12-28T16:00:00.123Z');
    const read = [
      { name: '/v1/a', hubMs: 7 },
      { name: '/v1/b', hubMs: 61 },
    ];
    expect(pageTimeLine(at, 'volume-mobile', 'route:/community', 412, read)).toBe(
      'PAGE-TIME 2026-12-28T16:00:00.123Z volume-mobile route:/community visit=412 hub=61',
    );
    expect(pageTimeLine(at, 'volume', 'route:/o/:org/topics', null, [])).toBe(
      'PAGE-TIME 2026-12-28T16:00:00.123Z volume route:/o/:org/topics visit=- hub=-',
    );
    expect(pageTimeLine(at, 'volume', 'route:/o/:org/topics', 0, [{ name: '/v1/a', hubMs: null }, ...read])).toBe(
      'PAGE-TIME 2026-12-28T16:00:00.123Z volume route:/o/:org/topics visit=0 hub=-',
    );
  });

  it('keeps a time just over each bound over it: nothing is rounded before the list judges it', () => {
    const at = new Date('2026-12-28T16:00:00.123Z');
    const read = [{ name: '/v1/a', hubMs: 50.4 }];
    expect(pageTimeLine(at, 'volume', 'route:/community', 100.4, read)).toBe(
      'PAGE-TIME 2026-12-28T16:00:00.123Z volume route:/community visit=100.4 hub=50.4',
    );
    expect(pageTimeLine(at, 'volume-mobile', 'route:/community', 400.4, read)).toBe(
      'PAGE-TIME 2026-12-28T16:00:00.123Z volume-mobile route:/community visit=400.4 hub=50.4',
    );
    expect(overruns(100.4, read, PAGE_BUDGET_MS, HUB_BUDGET_MS)).toEqual([
      'in-app visit 100.4 ms > 100 ms',
      '/v1/a 50.4 ms at the hub > 50 ms',
    ]);
    expect(overruns(100, [{ name: '/v1/a', hubMs: 50 }], PAGE_BUDGET_MS, HUB_BUDGET_MS)).toEqual([]);
  });
});
