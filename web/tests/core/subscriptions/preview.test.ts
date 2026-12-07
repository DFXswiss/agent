// U-WEB-core-subscriptions (ADR-091 section 3d): the preview – the page's own total (`sections`) evaluated at the
// resets of the counted windows and the releases ahead, as steps, over the next 7 days with the milestones 50 %, 75 %
// and 100 % free, or as long as the range of the chart with "now" in the middle of its axis, and the course of the
// chart continued by it. Invented subscriptions and times only.
import { describe, expect, it } from 'vitest';
import { lineTotals } from '../../../src/core/subscriptions/history';
import {
  centred,
  changes,
  leadRange,
  MARKS,
  milestones,
  preview,
  PREVIEW_MS,
  releasedAt,
  withoutLead,
  withPreview,
} from '../../../src/core/subscriptions/preview';
import {
  forFable,
  type QuotaWindow,
  sections,
  type SubscriptionRow,
  type Usage,
} from '../../../src/core/subscriptions/subscriptions';

const T = Date.UTC(2030, 0, 7, 12, 0, 0);
const H = 3600_000;
const D = 24 * H;
const WORK = 'workspace:claude';
const VIEW = 'view:claude';

const win = (window: string, usedPercent: number, resetsAt: number | null): QuotaWindow => ({
  window,
  usedPercent,
  resetsAt,
});
const usable: Usage = { state: 'usable', binding: 'five_hour', release: null };
const exhausted = (release: number | null): Usage => ({ state: 'exhausted', binding: 'five_hour', release });

const row = (key: string, windows: QuotaWindow[] | null, usage: Usage | null, extra: Partial<SubscriptionRow> = {}) =>
  ({
    key,
    provider: 'claude',
    source: 'record',
    primary: false,
    name: key,
    note: null,
    email: null,
    status: 'logged_in',
    code: null,
    use: { pool: true, orgs: [] },
    state: null,
    reading: windows === null ? null : { fetchedAt: T - 60_000, deviceId: null, unreadable: false, windows },
    usage,
    fableUsage: usage,
    fableWindows: null,
    changedAt: null,
    need: null,
    mailbox: false,
    ...extra,
  }) satisfies SubscriptionRow;

const look = { use: { pool: false, orgs: [] } } as const;

/** The figure the page lists for a line now (`sections`). */
const listed = (rows: readonly SubscriptionRow[], line: string) => {
  const [category, provider] = line.split(':');
  const section = sections(rows, T).find((found) => found.category === category)!;
  return section.groups.find((group) => group.provider === provider)!.headline!.freePercent;
};

// A: 5 hours 60 % used until T+2h, week 50 % used until T+3d: 40 % × 50 % = 20 % now
const A = row('a', [win('five_hour', 60, T + 2 * H), win('seven_day', 50, T + 3 * D)], usable);
// B: exhausted until its release T+1h (the 5 hours), week 20 % used until T+5d: 0 % now, then 100 % × 80 %
const B = row('b', [win('five_hour', 100, T + H), win('seven_day', 20, T + 5 * D)], exhausted(T + H));
// C, only to look at: exhausted without a known release – 0 % for the whole preview
const C = row('c', [win('five_hour', 100, null), win('seven_day', 10, T + 2 * D)], exhausted(null), look);

describe('the steps of the preview', () => {
  it('are the resets of the counted windows and the releases in (now, now + 7 days], each once', () => {
    const late = row(
      'late',
      [win('five_hour', 10, T + 8 * D), win('weekly:Opus', 90, T + 4 * H)],
      exhausted(T + 9 * D),
    );
    const passed = row('passed', [win('five_hour', 10, T - H), win('seven_day', 10, T + PREVIEW_MS)], exhausted(T - H));
    expect(changes([A, B, C, late, passed, row('none', null, null)], T)).toEqual([
      T + H,
      T + 2 * H,
      T + 2 * D,
      T + 3 * D,
      T + 5 * D,
      T + PREVIEW_MS,
    ]);
    // a week of another model is no factor: its reset is no step; a release or reset beyond the 7 days none either
    expect(changes([late], T)).toEqual([]);
  });

  it('count an exhausted subscription as usable from its release on, never before and never without one', () => {
    const [b, c] = releasedAt([B, C], T, T + H);
    expect(b!.usage).toEqual({ state: 'usable', binding: 'five_hour', release: null });
    expect(c).toBe(C);
    expect(releasedAt([B], T, T + H - 1)[0]).toBe(B);
    // a release that has passed already is unknown on the page: it stays exhausted
    const passed = row('passed', [win('five_hour', 10, null)], exhausted(T - H));
    expect(releasedAt([passed, A], T, T + D)).toEqual([passed, A]);
  });
});

describe('the preview of the lines', () => {
  it('starts at the figure of the page and steps at each reset and release until every line is full', () => {
    const rows = [A, B, C];
    const found = preview(rows, [WORK, VIEW], T);
    expect(found.from).toBe(T);
    expect(found.to).toBe(T + PREVIEW_MS);
    // the reset of C's week (T+2d) changes nothing (C stays 0 %): no point of its own
    expect(found.x).toEqual([T, T + H, T + 2 * H, T + 3 * D, T + 5 * D, T + PREVIEW_MS]);
    expect(found.lines.get(WORK)).toEqual([10, 50, 65, 90, 100, 100]);
    expect(found.lines.get(VIEW)).toEqual([0, 0, 0, 0, 0, 0]);
    // the value now is the figure the list shows
    expect(found.lines.get(WORK)![0]).toBe(listed(rows, WORK));
    expect(found.lines.get(VIEW)![0]).toBe(listed(rows, VIEW));
    expect(found.lines.get(WORK)![0]).toBe(lineTotals(rows, T).get(WORK));
  });

  it('keeps an exhausted subscription without a counted window at 0 %, also after its release', () => {
    // no product to count with after its release: it stays in the mean with its 0 %, never drops out of it
    const bare = row('bare', [win('weekly:Opus', 100, T + H)], exhausted(T + H));
    expect(releasedAt([bare, row('unmeasured', null, exhausted(T + H))], T, T + D)).toEqual([
      bare,
      row('unmeasured', null, exhausted(T + H)),
    ]);
    const found = preview([A, bare], [WORK], T);
    expect(found.x).toEqual([T, T + 2 * H, T + 3 * D, T + PREVIEW_MS]);
    expect(found.lines.get(WORK)).toEqual([10, 25, 50, 50]);
    expect(milestones(found, WORK)).toEqual([
      { mark: 50, at: T + 3 * D },
      { mark: 75, at: null },
      { mark: 100, at: null },
    ]);
  });

  it('keeps an exhausted subscription at 0 % whose release lies beyond the 7 days', () => {
    const late = row('late', [win('five_hour', 100, T + 8 * D), win('seven_day', 0, T + 8 * D)], exhausted(T + 8 * D));
    const found = preview([late], [WORK], T);
    expect(found.x).toEqual([T, T + PREVIEW_MS]);
    expect(found.lines.get(WORK)).toEqual([0, 0]);
    expect(milestones(found, WORK)).toEqual(MARKS.map((mark) => ({ mark, at: null })));
  });

  it('never moves a window without a reset, and leaves out a subscription without a figure', () => {
    const stuck = row('stuck', [win('five_hour', 0, T + H), win('seven_day', 50, null)], usable);
    const rows = [
      stuck,
      row('unmeasured', null, usable),
      row('unreadable', [win('five_hour', 0, null)], usable, {
        reading: { fetchedAt: T, deviceId: null, unreadable: true, windows: [] },
      }),
      row('stateless', [win('five_hour', 90, T + H)], null),
    ];
    const found = preview(rows, [WORK], T);
    // the 5 hours were free already: their reset is no step; the week stays at 50 %
    expect(found.x).toEqual([T, T + PREVIEW_MS]);
    expect(found.lines.get(WORK)).toEqual([50, 50]);
    expect(milestones(found, WORK)).toEqual([
      { mark: 50, at: T },
      { mark: 75, at: null },
      { mark: 100, at: null },
    ]);
  });

  it('counts at a reset at the very end of the preview and gives null where a line has no figure', () => {
    const end = row('end', [win('five_hour', 0, null), win('seven_day', 80, T + PREVIEW_MS)], usable);
    const found = preview([end], [WORK, VIEW], T);
    expect(found.x).toEqual([T, T + PREVIEW_MS]);
    expect(found.lines.get(WORK)).toEqual([20, 100]);
    expect(found.lines.get(VIEW)).toEqual([null, null]);
    expect(milestones(found, VIEW)).toBeNull();
    expect(milestones(found, WORK)).toEqual(MARKS.map((mark) => ({ mark, at: T + PREVIEW_MS })));
  });

  it('applies the binding of the week and the week of Fable at each time, and follows the switch "Fable"', () => {
    // 5 hours free; week 30 % used until T+2d; week of Fable 80 % used until T+1d
    const fable = row(
      'fable',
      [win('five_hour', 0, T + H), win('seven_day', 30, T + 2 * D), win('weekly:Fable', 80, T + D)],
      usable,
    );
    const on = preview(forFable([fable], true), [WORK], T);
    // the fuller week of Fable binds now (20 %), after its reset the week (70 %), after that nothing (100 %)
    expect(on.x).toEqual([T, T + D, T + 2 * D, T + PREVIEW_MS]);
    expect(on.lines.get(WORK)).toEqual([20, 70, 100, 100]);
    expect(on.lines.get(WORK)![0]).toBe(listed(forFable([fable], true), WORK));
    // off, no Fable information: 5 hours × week
    const off = preview(forFable([fable], false), [WORK], T);
    expect(off.x).toEqual([T, T + 2 * D, T + PREVIEW_MS]);
    expect(off.lines.get(WORK)).toEqual([70, 100, 100]);
    // the hub's Fable state decides with the switch: exhausted for Fable until the reset of the week of Fable
    const blocked = { ...fable, fableUsage: exhausted(T + D) };
    expect(preview(forFable([blocked], true), [WORK], T).lines.get(WORK)).toEqual([0, 70, 100, 100]);
    expect(preview(forFable([blocked], false), [WORK], T).lines.get(WORK)).toEqual([70, 100, 100]);
  });

  it('names the milestones of a line already full, one that recovers and one that never does', () => {
    const full = row('full', [win('five_hour', 0, T + H), win('seven_day', 0, T + D)], usable);
    const found = preview([full, C], [WORK, VIEW], T);
    expect(milestones(found, WORK)).toEqual(MARKS.map((mark) => ({ mark, at: T })));
    expect(milestones(found, VIEW)).toEqual(MARKS.map((mark) => ({ mark, at: null })));
    expect(milestones(preview([A, B], [WORK], T), WORK)).toEqual([
      { mark: 50, at: T + H },
      { mark: 75, at: T + 3 * D },
      { mark: 100, at: T + 5 * D },
    ]);
  });
});

describe('the preview as long as the range of the chart', () => {
  // the rows of the preview: A and B as above, and one only to look at whose week resets after 10 days (beyond the 7
  // days): 40 % until then
  const later = row('later', [win('five_hour', 0, T + H), win('seven_day', 60, T + 10 * D)], usable, look);
  const ranges = [
    { name: '5 h', length: 5 * H },
    { name: '24 h', length: D },
    { name: '30 days', length: 30 * D },
  ];

  it.each(ranges)('ends exactly at now + $name, with "now" in the middle of the axis', ({ length }) => {
    const found = preview([A, B, later], [WORK], T, length);
    expect(found.from).toBe(T);
    expect(found.to).toBe(T + length);
    expect(found.x[0]).toBe(T);
    expect(found.x.at(-1)).toBe(T + length);
    // every point in [now, now + length], none beyond it
    expect(found.x.every((at) => at >= T && at <= T + length)).toBe(true);
    expect(centred(found)).toEqual([(T - length) / 1000, (T + length) / 1000]);
    const [start, end] = centred(found);
    expect(T / 1000 - start).toBe(end - T / 1000);
  });

  it('steps only at the resets and releases within the range, also beyond 7 days', () => {
    // 5 hours: the release of B (T+1h) and the reset of A's 5 hours (T+2h); nothing later
    expect(changes([A, B, later], T, 5 * H)).toEqual([T + H, T + 2 * H]);
    expect(preview([A, B, later], [WORK], T, 5 * H).x).toEqual([T, T + H, T + 2 * H, T + 5 * H]);
    // 24 hours: the same steps, the end a day later
    expect(preview([A, B, later], [WORK], T, D).x).toEqual([T, T + H, T + 2 * H, T + D]);
    // 30 days: the curve goes on past the 7 days, to the reset of the week after 10 days
    const month = preview([A, B, later], [WORK, VIEW], T, 30 * D);
    expect(month.x).toEqual([T, T + H, T + 2 * H, T + 3 * D, T + 5 * D, T + 10 * D, T + 30 * D]);
    expect(month.lines.get(WORK)).toEqual([10, 50, 65, 90, 100, 100, 100]);
    expect(month.lines.get(VIEW)).toEqual([40, 40, 40, 40, 40, 100, 100]);
    // the default length is the 7 days of the milestones
    expect(preview([A, B, later], [WORK], T).to).toBe(T + PREVIEW_MS);
  });

  it('keeps the course in the left half and the step that holds its left end', () => {
    const found = preview([A, B], [WORK], T, 5 * H);
    const step = 300;
    // from 6 hours before now, the left end in the middle of a step (2.5 minutes after its start)
    const first = (T - 6 * H) / 1000 + 150;
    const chart = {
      x: Array.from({ length: 72 }, (_, index) => first + index * step),
      series: [{ metric: WORK, values: Array.from({ length: 72 }, (_, index) => index) }],
    };
    const both = withPreview(chart, found);
    const [start, end] = centred(found);
    expect(start).toBe((T - 5 * H) / 1000);
    // the step that holds the left end comes first (drawn from there, cut at the end), the older ones are left out
    expect(both.x[0]).toBe(start - 150);
    expect(both.series[0]!.values[0]).toBe(11);
    expect(both.x[1]).toBe(start + 150);
    expect(both.x.at(-1)).toBe(end);
    expect(both.x.filter((x) => x < T / 1000)).toHaveLength(61);
    expect(both.series[0]!.values).toHaveLength(both.x.length);
    // a course that starts inside the left half has no such step
    const late = { x: chart.x.slice(20), series: [{ metric: WORK, values: chart.series[0]!.values.slice(20) }] };
    expect(withPreview(late, found).x[0]).toBe(late.x[0]);
    // a step that starts exactly at the left end holds it: it comes first, once, and the step before it is left out
    const exact = {
      x: Array.from({ length: 72 }, (_, index) => (T - 6 * H) / 1000 + index * step),
      series: [{ metric: WORK, values: Array.from({ length: 72 }, (_, index) => index) }],
    };
    const aligned = withPreview(exact, found);
    expect(aligned.x[0]).toBe(start);
    expect(aligned.series[0]!.values[0]).toBe(12);
    expect(aligned.x.filter((x) => x === start)).toHaveLength(1);
    expect(aligned.x.filter((x) => x < T / 1000)).toHaveLength(60);
  });

  it('reads one step more than the range and drops it again without a preview', () => {
    expect(leadRange({ id: '5h', seconds: 18_000, step: 300, rollup: true })).toEqual({
      id: '5h',
      seconds: 18_300,
      step: 300,
      rollup: true,
    });
    const chart = { x: [1, 2, 3], series: [{ metric: WORK, values: [null, 20, 30] }] };
    expect(withoutLead(chart)).toEqual({ x: [2, 3], series: [{ metric: WORK, values: [20, 30] }] });
  });
});

describe('the course continued by the preview', () => {
  it('keeps the steps before now and appends the points of the preview on the same axis', () => {
    const found = preview([A, B], [WORK], T);
    const chart = {
      x: [(T - 600_000) / 1000, (T - 300_000) / 1000, T / 1000],
      series: [{ metric: WORK, values: [null, 12, 10] }],
    };
    const both = withPreview(chart, found);
    // a step that starts at now is the preview's first point
    expect(both.x).toEqual([(T - 600_000) / 1000, (T - 300_000) / 1000, ...found.x.map((at) => at / 1000)]);
    expect(both.series).toEqual([{ metric: WORK, values: [null, 12, 10, 50, 65, 90, 100, 100] }]);
  });
});
