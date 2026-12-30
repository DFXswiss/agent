// The page budget of the volume gate (06-web.md section 12.2a, `e2e/volume/page-budget.ts`): the maximum of each page and
// endpoint and where it comes from (`e2e/volume/maximum.ts`), the start page of an in-app visit, what a visit breaks and
// how its times over a maximum are reported (ADR-3753).
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { over, reportTimes, TIME_OVER_BOUND } from '../../e2e/helpers/time-report.ts';
import { defaultMaxMs, maximaOf, pageMaximaOf } from '../../e2e/volume/maximum.ts';
import {
  awayOf,
  HELD,
  overruns,
  pageTimeLine,
  type ResourceEntry,
  violations,
  visitMs,
  waitedOf,
} from '../../e2e/volume/page-budget.ts';
import { WEB_DIR } from '../helpers';

const HEADER = 'endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason';
const list = (...rows: string[]): string => `${[HEADER, ...rows].join('\n\n').replace('\n\n', '\n')}\n`;
const volume = join(WEB_DIR, 'e2e', 'volume');

describe('the maximum response times', () => {
  it('reads the default from its one place', () => {
    expect(defaultMaxMs('A = 1\nDEFAULT_MAX_MS = 250.0\n')).toBe(250);
    expect(() => defaultMaxMs('OTHER = 250.0\n')).toThrow('names no DEFAULT_MAX_MS');
    expect(defaultMaxMs()).toBeGreaterThan(0);
  });

  it('gives each page the maximum of its row on each project, and the default to one without a row', () => {
    const pages = list(
      'volume route:/a visit,42,2026-12-28T16:06:45.634Z,,300,',
      'volume-mobile route:/a visit,0,0,2027-01-10T00:00:00Z,900,"it draws the log, all of it"',
    );
    const maximum = pageMaximaOf(pages, 250);
    expect(maximum('volume', 'route:/a')).toBe(300);
    expect(maximum('volume-mobile', 'route:/a')).toBe(900);
    expect(maximum('volume', 'route:/new')).toBe(250);
    expect(() => pageMaximaOf('endpoint,duration_ms\n', 250)).toThrow('page-times.csv has another header');
    // the list of the repository: every held page on both projects, the phone never below the desktop
    const own = pageMaximaOf(undefined, NaN);
    for (const id of HELD.keys()) expect(own('volume-mobile', id), id).toBeGreaterThanOrEqual(own('volume', id));
  });

  it('gives a request the maximum of the endpoint it calls, by its method and address', () => {
    const maximum = maximaOf(
      list(
        'GET /v1/tasks/{task},1,2026-12-28T16:06:45.634Z,,300,',
        'PUT /v1/tasks/{task},0,0,,700,a reason',
        'GET /v1/tasks/rank,0,0,,200,',
        'GET /assets/{name:path},0,0,,100,',
      ),
    );
    expect(maximum('GET', '/v1/tasks/7')).toBe(300);
    expect(maximum('PUT', '/v1/tasks/7')).toBe(700);
    expect(maximum('GET', '/v1/tasks/rank')).toBe(200);
    expect(maximum('GET', '/assets/a/b.js')).toBe(100);
    expect(() => maximum('GET', '/v1/tasks/7/more')).toThrow('no row of GET /v1/tasks/7/more');
    expect(() => maximaOf('endpoint\n')).toThrow('response-times.csv has another header');
    expect(maximaOf()('GET', '/v1/community')).toBeGreaterThan(0);
  });

  it('has no copy of a maximum in the gate: neither the default nor a former bound stands in its code', () => {
    for (const name of ['page-budget.ts', 'maximum.ts'])
      expect(readFileSync(join(volume, name), 'utf8'), name).not.toMatch(
        new RegExp(`(?<![\\d_.])(50|100|400|${defaultMaxMs()})(?![\\d_])`),
      );
  });
});

describe('the page budget', () => {
  it('starts a visit from a light page of the shell, never from the measured page', () => {
    expect(awayOf('/community')).toBe('/settings');
    expect(awayOf('/settings/connections')).toBe('/notifications');
  });

  it('holds pages by an id a volume spec measures with `openView`, with the selector of their content', () => {
    // a typo in an id would switch the check off: every held id is in the COVERS of a volume spec that opens views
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

  it('judges a visit by the maximum of its page and each request by the one of its endpoint, failing none', () => {
    const endpoints = (method: string, path: string) => (method === 'PUT' ? 700 : path === '/v1/a' ? 200 : 300);
    const read = [
      { method: 'GET', name: '/v1/a', hubMs: 200 },
      { method: 'GET', name: '/v1/b', hubMs: 300 },
      { method: 'PUT', name: '/v1/a', hubMs: 700 },
    ];
    expect(overruns(500, read, 500, endpoints)).toEqual([]);
    expect(overruns(500.4, read, 500, endpoints)).toEqual(['in-app visit 500.4 ms > 500 ms']);
    const slow = read.map((request) => ({ ...request, hubMs: request.hubMs + 0.5 }));
    expect(overruns(20, slow, 500, endpoints)).toEqual([
      'GET /v1/a 200.5 ms at the hub > 200 ms',
      'GET /v1/b 300.5 ms at the hub > 300 ms',
      'PUT /v1/a 700.5 ms at the hub > 700 ms',
    ]);
    expect(overruns(null, [{ method: 'GET', name: '/v1/a', hubMs: null }], 500, endpoints)).toEqual([]);
    expect(violations(501, slow)).toEqual([]);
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
        { method: 'GET', name: '/v1/a', hubMs: 10 },
        { method: 'GET', name: '/v1/b', hubMs: null },
      ]),
    ).toEqual(['/v1/b names no hub time']);
  });

  it('writes the line of a visit for the list of the page times, with its time as measured (ADR-3753)', () => {
    const at = new Date('2026-12-28T16:00:00.123Z');
    expect(pageTimeLine(at, 'volume-mobile', 'route:/community', 400.4)).toBe(
      'PAGE-TIME 2026-12-28T16:00:00.123Z volume-mobile route:/community visit=400.4',
    );
    expect(pageTimeLine(at, 'volume', 'route:/o/:org/topics', 0)).toBe(
      'PAGE-TIME 2026-12-28T16:00:00.123Z volume route:/o/:org/topics visit=0',
    );
    expect(pageTimeLine(at, 'volume', 'route:/o/:org/topics', null)).toBe(
      'PAGE-TIME 2026-12-28T16:00:00.123Z volume route:/o/:org/topics visit=-',
    );
  });

  it('takes the requests of a visit from the timings of the tab with their hub times unrounded (`inAppVisit`)', () => {
    const entry = (name: string, startTime: number, responseEnd: number, hub?: number): ResourceEntry => ({
      name: `https://hub.test${name}`,
      startTime,
      responseEnd,
      serverTiming: [{ name: 'db', duration: 99 }, ...(hub === undefined ? [] : [{ name: 'hub', duration: hub }])],
    });
    const entries = [
      entry('/v1/a?x=1', 10, 20, 50.4),
      entry('/v1/b', 12, 30),
      entry('/v1/stream', 11, 25, 1),
      entry('/assets/app.js', 11, 25, 1),
      entry('/v1/before', 9.9, 20, 1),
      entry('/v1/after', 15, 40.1, 1),
      entry('/v1/edge', 10, 40, 0.1),
    ];
    const methods = new Map([
      ['https://hub.test/v1/a?x=1', 'GET'],
      ['https://hub.test/v1/b', 'POST'],
    ]);
    const waited = waitedOf(entries, 10, 40, methods);
    expect(waited).toEqual([
      { method: 'GET', name: '/v1/a', hubMs: 50.4 },
      { method: 'POST', name: '/v1/b', hubMs: null },
      { method: 'GET', name: '/v1/edge', hubMs: 0.1 },
    ]);
    // content that did not show: every request from the start on counts
    expect(waitedOf(entries, 10, Infinity, methods).map((request) => request.name)).toContain('/v1/after');
    expect(visitMs(1000.25, 1100.65)).toBeCloseTo(100.4, 10);
    expect(visitMs(1000.25, null)).toBeNull();
    expect(violations(visitMs(1000.25, null), waited)).toEqual(['the content did not show', '/v1/b names no hub time']);
  });
});
