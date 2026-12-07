// U-WEB-subscriptions (history, SUB-HISTORY, ADR-091 section 3c): the course of "net free" – the answer of
// `GET /v1/me/subscriptions/history` checked item by item (token files only of granted organizations, the newest per
// step), the measurement of a row up to a step's end (its newest, whatever its age, or a token file named like it), and
// the chart computed with the page's own totals: one line per category and provider, the switch "Fable", gaps for steps
// in which no subscription of a line was measured.
import { describe, expect, it } from 'vitest';
import { RANGES, seriesWindow, type SeriesWindow } from '../../../src/core/monitoring/series';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  DEFAULT_HISTORY_RANGE,
  entryAt,
  fresh,
  HISTORY_RANGES,
  historyChart,
  historyRange,
  historyTarget,
  lineOf,
  lineParts,
  loadHistory,
  MAX_PAGES,
  measuredLines,
  parseHistory,
  rowsAt,
  sampleAt,
  STALE_MS,
  stateAt,
} from '../../../src/core/subscriptions/history';
import { FULLEST, type SubscriptionRow } from '../../../src/core/subscriptions/subscriptions';

const T = Date.parse('2026-12-02T12:00:00.000Z');
const MIN = 60_000;
const iso = (at: number) => new Date(at).toISOString();
const ORG = '0190f000-0000-7000-8000-0000000000aa';
const OTHER = '0190f000-0000-7000-8000-0000000000bb';
/** Six 5-minute steps from 11:30 to 12:00. */
const WINDOW: SeriesWindow = { from: T - 30 * MIN, to: T, step: 300 };

const win = (name: string, used: number, resets: number | null = T + 3 * 3600_000) => ({
  window: name,
  used_percent: used,
  resets_at: resets === null ? null : iso(resets),
  severity: null,
});

const state = (usable: boolean, binding: string | null = null) => ({ usable, binding, release: null });

const sample = (at: number, windows: unknown[], usable = true, fable = usable, overrides = {}) => ({
  at: iso(at),
  reading: { fetched_at: iso(at), device_id: ORG, unreadable: false, windows },
  state: state(usable),
  fable_state: state(fable),
  ...overrides,
});

const entry = (label: string, at: number, used: number | null, overrides: Record<string, unknown> = {}) => ({
  label,
  state: 'usable',
  readable: true,
  used_percent: used,
  resets_at: null,
  limited_at: null,
  until: null,
  fetched_at: iso(at),
  fable: { used_percent: used, resets_at: null, release: null },
  ...overrides,
});

const row = (key: string, overrides: Partial<SubscriptionRow> = {}): SubscriptionRow => ({
  key,
  provider: 'claude',
  source: 'record',
  primary: false,
  name: null,
  note: null,
  email: null,
  status: 'logged_in',
  code: null,
  use: { pool: true, orgs: [] },
  state: null,
  reading: null,
  usage: null,
  fableUsage: null,
  fableWindows: null,
  changedAt: null,
  need: null,
  mailbox: false,
  ...overrides,
});

const codeOf = (run: () => unknown) => {
  try {
    run();
  } catch (error) {
    return (error as HubError).code;
  }
  return 'none';
};

describe('ranges and the read', () => {
  it('offers 1 and 5 hours in 5-minute steps, then the ranges of the monitoring read from the rollups', () => {
    expect(HISTORY_RANGES.map((range) => range.id)).toEqual(['1h', '5h', '24h', '7d', '30d', '90d']);
    expect(HISTORY_RANGES.slice(2)).toEqual(RANGES.filter((range) => range.rollup));
    expect(HISTORY_RANGES.slice(2).every((range) => RANGES.includes(range))).toBe(true);
    // the hub's smallest step and at most `MAX_POINTS` (400) steps: 12 and 60
    expect(HISTORY_RANGES.map((range) => range.seconds / range.step)).toEqual([12, 60, 288, 336, 360, 360]);
    expect(HISTORY_RANGES.every((range) => range.step >= 300 && range.step % 300 === 0)).toBe(true);
    // the monitoring's own 1 h stays in raw 15-second steps
    expect(historyRange('1h').step).toBe(300);
    expect(RANGES.find((range) => range.id === '1h')!.step).toBe(15);
    expect(historyRange('5h').seconds).toBe(18_000);
    expect(seriesWindow(historyRange('5h'), T + 1000)).toEqual({
      from: T + 300_000 - 18_000_000,
      to: T + 300_000,
      step: 300,
    });
    expect(historyRange('7d').step).toBe(1800);
    expect(historyRange('1y').id).toBe(DEFAULT_HISTORY_RANGE);
    const target =
      '/v1/me/subscriptions/history?since=2026-12-02T11%3A30%3A00.000Z&until=2026-12-02T12%3A00%3A00.000Z&step=300';
    expect(historyTarget(WINDOW)).toBe(`${target}&cursor=start`);
    expect(historyTarget(WINDOW, 'abc')).toBe(`${target}&cursor=abc`);
  });

  it('reads the pages of up to 200 subscriptions: every page its records, the token files of the first', async () => {
    const ids = ['0190f000-0000-7000-8000-000000000501', '0190f000-0000-7000-8000-000000000502'];
    // a record of another owner the user's sessions may use, on the page the hub cut it into (ADR-703)
    const shared = '0190f000-0000-7000-8000-000000000503';
    const asked: string[] = [];
    const answers: Record<string, unknown> = {
      start: { subscriptions: [{ id: ids[0], samples: [] }], operator: [], next_cursor: ids[0] },
      [ids[0]!]: {
        subscriptions: [{ id: ids[1], samples: [] }],
        shared: [{ id: shared, samples: [] }],
        operator: [],
        next_cursor: null,
      },
    };
    const contextOf = (answer: (cursor: string) => unknown) =>
      ({
        store: { getState: () => ({ me: { userId: null, profile: null }, orgs: { platform: null } }) },
        client: {
          request: async (_method: string, target: string) => {
            asked.push(target);
            return answer(new URL(target, 'https://hub.invalid').searchParams.get('cursor')!);
          },
        },
      }) as never;
    const found = await loadHistory(
      contextOf((cursor) => answers[cursor]),
      historyRange('24h'),
      T + 1000,
    );
    expect(asked).toEqual([historyTarget(found.window), historyTarget(found.window, ids[0])]);
    expect([...found.records.keys()]).toEqual([...ids, shared]);
    // a page without `next_cursor` (as a hub from before answers) is the last one
    asked.length = 0;
    const whole = await loadHistory(
      contextOf(() => ({ subscriptions: [], operator: [] })),
      historyRange('1h'),
      T,
    );
    expect(whole.records.size).toBe(0);
    expect(asked).toHaveLength(1);
    // cursors that do not grow, a cursor that is no text, too many pages and a malformed page are no answer
    const code = (answer: (cursor: string) => unknown) =>
      loadHistory(contextOf(answer), historyRange('1h'), T).then(
        () => 'none',
        (error: { code: string }) => error.code,
      );
    const again = { subscriptions: [], operator: [], next_cursor: ids[0] };
    expect(await code(() => again)).toBe('unavailable');
    expect(await code(() => ({ subscriptions: [], operator: [], next_cursor: 5 }))).toBe('unavailable');
    expect(await code((cursor) => (cursor === 'start' ? answers.start : null))).toBe('unavailable');
    let count = 0;
    const endless = () => ({ subscriptions: [], operator: [], next_cursor: `c${String(++count).padStart(4, '0')}` });
    expect(await code(endless)).toBe('unavailable');
    expect(count).toBe(MAX_PAGES);
  });

  it('reads the range up to now with the granted organizations', async () => {
    const asked: string[] = [];
    const store = {
      getState: () => ({ me: { userId: null, profile: null }, orgs: { platform: null } }),
    };
    const context = {
      store,
      client: {
        request: async (_method: string, target: string) => {
          asked.push(target);
          return { subscriptions: [], operator: [{ org_id: ORG, subscriptions: [] }] };
        },
      },
    } as never;
    const found = await loadHistory(context, historyRange('24h'), T + 1000);
    expect(found.window).toEqual(seriesWindow(historyRange('24h'), T + 1000));
    expect(asked).toEqual([historyTarget(found.window)]);
    expect(found.files.size).toBe(0); // no role `operator`: no token file
  });
});

describe('parseHistory', () => {
  it('refuses a malformed answer and leaves out malformed items and samples', () => {
    expect(codeOf(() => parseHistory(null, WINDOW, []))).toBe('unavailable');
    expect(codeOf(() => parseHistory({ subscriptions: [] }, WINDOW, []))).toBe('unavailable');
    expect(codeOf(() => parseHistory({ operator: [] }, WINDOW, []))).toBe('unavailable');
    const found = parseHistory(
      {
        subscriptions: [
          'noise',
          { id: 7 },
          {
            id: 'a',
            samples: [
              sample(T - 5 * MIN, [win('five_hour', 10)]),
              sample(T - 20 * MIN, [win('five_hour', 30)]),
              'noise',
              { ...sample(T, []), at: 'noon' },
              { ...sample(T, []), at: T },
              { ...sample(T, []), reading: null },
              { ...sample(T, []), state: null },
              { ...sample(T, []), fable_state: null },
            ],
          },
          { id: 'a', samples: [sample(T, [])] },
          { id: 'b', samples: 'noise' },
        ],
        operator: [],
      },
      WINDOW,
      [],
    );
    expect([...found.records.keys()]).toEqual(['a', 'b']);
    // oldest first
    expect(found.records.get('a')!.map((item) => item.at)).toEqual([T - 20 * MIN, T - 5 * MIN]);
    expect(found.records.get('a')![0]!.usage).toEqual({ state: 'usable', binding: null, release: null });
    expect(found.records.get('b')).toEqual([]);
  });

  it('counts the samples of the subscriptions of other owners like the own records (ADR-703)', () => {
    const shared = { id: 'theirs', samples: [sample(T - 5 * MIN, [win('five_hour', 40)])] };
    const found = parseHistory({ subscriptions: [], shared: [shared, { id: 'a' }], operator: [] }, WINDOW, []);
    expect([...found.records.keys()]).toEqual(['theirs', 'a']);
    expect(found.records.get('theirs')!.map((item) => item.at)).toEqual([T - 5 * MIN]);
    // an older hub sends none; a malformed one is none
    expect(parseHistory({ subscriptions: [], shared: 'x', operator: [] }, WINDOW, []).records.size).toBe(0);
  });

  it('keeps the token files of granted organizations, the newest per step', () => {
    const files = (label: string, ...ats: number[]) => ({
      label,
      samples: ats.map((at) => ({ at: iso(at), entry: entry(label, at, 20) })),
    });
    const found = parseHistory(
      {
        subscriptions: [],
        operator: [
          'noise',
          { org_id: 3 },
          { org_id: ORG, subscriptions: [files('seat-a', T - 9 * MIN, T - 7 * MIN), 'noise', { label: 4 }] },
          // the same label in a second granted org: per step the newest of both
          { org_id: OTHER, subscriptions: [files('seat-a', T - 8 * MIN, T - 1 * MIN)] },
          { org_id: 'not-granted', subscriptions: [files('seat-z', T - 2 * MIN)] },
          { org_id: ORG },
          {
            org_id: ORG,
            subscriptions: [
              { label: 'seat-b', samples: [{ at: 'noon', entry: entry('seat-b', T, 1) }, { at: iso(T) }, 'noise'] },
            ],
          },
        ],
      },
      WINDOW,
      [ORG, OTHER],
    );
    expect([...found.files.keys()]).toEqual(['seat-a', 'seat-b']);
    expect(found.files.get('seat-a')!.map((item) => item.at)).toEqual([T - 7 * MIN, T - MIN]);
    expect(found.files.get('seat-b')).toEqual([]);
  });
});

describe('sampleAt', () => {
  const samples = [{ at: T - 50 * MIN }, { at: T - 12 * MIN }];
  it('takes the newest sample before the end, whatever its age', () => {
    expect(sampleAt(samples, T - 10 * MIN)).toEqual({ at: T - 12 * MIN });
    expect(sampleAt(samples, T + 600 * MIN)).toEqual({ at: T - 12 * MIN });
    expect(sampleAt(samples, T - 12 * MIN)).toEqual({ at: T - 50 * MIN });
    expect(sampleAt(samples, T - 55 * MIN)).toBeNull();
    expect(sampleAt([], T)).toBeNull();
  });

  it('calls a sample fresh in its step or at most half an hour before the end of the step', () => {
    expect(fresh({ at: T - 12 * MIN }, T - 15 * MIN, T - 10 * MIN)).toBe(true);
    expect(fresh({ at: T - 12 * MIN }, T - 5 * MIN, T)).toBe(true);
    expect(fresh({ at: T - 12 * MIN }, T + 15 * MIN, T + 20 * MIN)).toBe(false); // 32 minutes old
    expect(fresh({ at: T - 12 * MIN }, T + 13 * MIN, T + 18 * MIN)).toBe(true); // exactly 30 minutes
    expect(STALE_MS).toBe(30 * MIN);
    expect(fresh(null, T, T + MIN)).toBe(false);
  });
});

describe('rowsAt and historyChart', () => {
  const answer = {
    subscriptions: [
      // 5 hours 40 % × week 10 % used: 54 % left; with Fable 5 hours × the fuller week (of Fable, 50 %): 30 %
      {
        id: 'own',
        samples: [sample(T - 13 * MIN, [win('five_hour', 40), win('seven_day', 10), win('weekly:Fable', 50)])],
      },
      // not usable: 0 %
      { id: 'used', samples: [sample(T - 13 * MIN, [win('five_hour', 100)], false)] },
      { id: 'look', samples: [sample(T - 13 * MIN, [win('five_hour', 0)])] },
    ],
    operator: [
      {
        org_id: ORG,
        subscriptions: [
          { label: 'seat-a', samples: [{ at: iso(T - 4 * MIN), entry: entry('seat-a', T - 4 * MIN, 20) }] },
          { label: 'Team', samples: [{ at: iso(T - 13 * MIN), entry: entry('Team', T - 13 * MIN, 60) }] },
        ],
      },
    ],
  };
  const history = parseHistory(answer, WINDOW, [ORG]);
  const rows = [
    row('own', { primary: true, use: 'own' }),
    row('used'),
    row('look', { use: { pool: false, orgs: [] } }),
    row('team', { name: 'team' }),
    row('nameless'),
    row('operator:seat-a', { source: 'operator', name: 'seat-a' }),
    // a token file listed now that has no sample in the range
    row('operator:seat-new', { source: 'operator', name: 'seat-new' }),
    row('other', { provider: 'openai' }),
  ];

  it('shows every row as it was measured in the step', () => {
    const found = rowsAt(history, rows, T);
    const byKey = new Map(found.map((item) => [item.key, item]));
    expect(byKey.get('own')!.reading!.windows).toHaveLength(3);
    expect(byKey.get('used')!.usage!.state).toBe('exhausted');
    // a record named like a token file has its reading (ignoring case) while it has none of its own
    expect(byKey.get('team')!.reading!.windows).toEqual([{ window: FULLEST, usedPercent: 60, resetsAt: null }]);
    expect(byKey.get('team')!.fableWindows).toEqual([{ window: FULLEST, usedPercent: 60, resetsAt: null }]);
    expect(byKey.get('nameless')!.reading).toBeNull();
    expect(byKey.get('operator:seat-a')!.usage).toEqual({ state: 'usable', binding: FULLEST, release: null });
    expect(byKey.get('operator:seat-new')!.reading).toBeNull();
    expect(byKey.get('other')).toMatchObject({ reading: null, usage: null, fableUsage: null, fableWindows: null });
    // before every measurement: nothing
    expect(rowsAt(history, rows, T - 25 * MIN).every((item) => item.reading === null)).toBe(true);
    expect(measuredLines(history, rows, T - 5 * MIN, T)).toEqual(new Set(['workspace:claude', 'view:claude']));
    expect(measuredLines(history, rows, T - 30 * MIN, T - 25 * MIN)).toEqual(new Set());
  });

  it('counts a record the browser could not load in no total, as the page does (ADR-082 section 9.14)', () => {
    const both = parseHistory(
      {
        subscriptions: [
          // the hub's word: 90 % free and usable, for a record nobody signed for (an unknown author, a log missing)
          { id: 'gone', samples: [sample(T - 4 * MIN, [win('five_hour', 10)])] },
          { id: 'fine', samples: [sample(T - 4 * MIN, [win('five_hour', 80)])] },
        ],
        operator: [],
      },
      WINDOW,
      [],
    );
    const shown = [
      row('gone', { status: 'measured', code: 'author_not_writer' }),
      row('fine'),
      row('bad', { status: 'unverifiable', code: 'author_not_writer', use: null }), // left out of every total
    ];
    const [gone] = rowsAt(both, shown, T);
    expect(gone).toMatchObject({ usage: null, fableUsage: null, fableWindows: null });
    expect(gone!.reading).not.toBeNull(); // it keeps its reading
    expect(historyChart(both, shown, false, T).series[0]!.values.at(-1)).toBe(20);
  });

  it('lets a record that does not verify measure no line, as in the CLI (ADR-082 section 9.14)', () => {
    const samples = parseHistory(
      {
        subscriptions: [
          // counted, its device offline for two hours
          { id: 'old', samples: [sample(T - 120 * MIN, [win('five_hour', 40)], false)] },
          // measured now, but it does not verify
          { id: 'bad', samples: [sample(T - 4 * MIN, [win('five_hour', 10)])] },
        ],
        operator: [],
      },
      WINDOW,
      [],
    );
    const bad = row('bad', { status: 'unverifiable', code: 'author_not_writer', use: null });
    // the line has no fresh counted measurement: a gap, not the old figure
    expect(historyChart(samples, [row('old'), bad], false, T).series[0]!.values.at(-1)).toBeNull();
    // only records that do not verify: no line at all
    expect(historyChart(samples, [bad], false, T).series).toEqual([]);
  });

  it('counts an old reading as the page does while another subscription of the provider is measured', () => {
    const old = parseHistory(
      {
        subscriptions: [
          // exhausted, its device offline for two hours (the newest sample before the range)
          { id: 'a', samples: [sample(T - 120 * MIN, [win('five_hour', 100)], false)] },
          // measured now: 100 % left
          { id: 'b', samples: [sample(T - 4 * MIN, [win('five_hour', 0)])] },
        ],
        operator: [],
      },
      WINDOW,
      [],
    );
    const both = [row('a'), row('b')];
    // the page shows (0 + 100) / 2 = 50 %; before b is measured nothing was measured recently: gaps
    expect(historyChart(old, both, false, T).series[0]!.values).toEqual([null, null, null, null, null, 50]);
  });

  it('draws one line per category and provider with the totals of the page and gaps without a measurement', () => {
    const data = historyChart(history, rows, false, T);
    expect(data.x).toEqual([30, 25, 20, 15, 10, 5].map((minutes) => (T - minutes * MIN) / 1000));
    // "DFX Workspace" first, then "View only", as the page's categories
    expect(data.series.map((series) => series.metric)).toEqual(['workspace:claude', 'workspace:openai', 'view:claude']);
    const [claude, openai, view] = data.series;
    // 11:30–11:45 nothing; 11:45–11:55: own 54 %, used 0 %, Team 40 %; 11:55–12:00 also seat-a 80 %
    expect(claude!.values.slice(0, 3)).toEqual([null, null, null]);
    expect(claude!.values[3]).toBeCloseTo((54 + 0 + 40) / 3);
    expect(claude!.values[4]).toBeCloseTo((54 + 0 + 40) / 3);
    expect(claude!.values[5]).toBeCloseTo((54 + 0 + 40 + 80) / 4);
    expect(openai!.values).toEqual([null, null, null, null, null, null]);
    // "View only": the one only to look at, 100 % left, in its own total
    expect(view!.values).toEqual([null, null, null, 100, 100, 100]);
    // the switch "Fable": own 30 %, Team and seat-a by their fullest factor
    const fable = historyChart(history, rows, true, T).series[0]!;
    expect(fable.values[5]).toBeCloseTo((30 + 0 + 40 + 80) / 4);
  });

  it('names a line by its category and provider', () => {
    expect(lineOf('view', 'claude')).toBe('view:claude');
    expect(lineParts('workspace:my:provider')).toEqual({ category: 'workspace', provider: 'my:provider' });
  });

  it('counts a reset that passed by the end of the step (or now), as the page does', () => {
    const resets = T - 2 * MIN;
    const passed = parseHistory(
      { subscriptions: [{ id: 'own', samples: [sample(T - 8 * MIN, [win('five_hour', 90, resets)])] }], operator: [] },
      WINDOW,
      [],
    );
    const own = [row('own', { use: 'own' })];
    expect(historyChart(passed, own, false, T).series[0]!.values.slice(4)).toEqual([10, 100]);
    expect(historyChart(passed, own, false, T - 3 * MIN).series[0]!.values[5]).toBe(10);
    expect(historyChart(passed, [], false, T)).toEqual({ x: data6(), series: [] });
  });

  it('counts a used-up record usable once its release passed, as the list does; a file keeps its state', () => {
    const released = T - 2 * MIN;
    const used = { usable: false, binding: 'five_hour', release: iso(released) };
    const passed = parseHistory(
      {
        subscriptions: [
          {
            id: 'own',
            samples: [
              sample(T - 8 * MIN, [win('five_hour', 100, released)], false, false, {
                state: used,
                fable_state: used,
              }),
            ],
          },
          // used up without a known release: stays at 0 %
          { id: 'unknown', samples: [sample(T - 8 * MIN, [win('five_hour', 100, null)], false)] },
        ],
        operator: [
          {
            org_id: ORG,
            subscriptions: [
              {
                label: 'seat-a',
                samples: [
                  {
                    at: iso(T - 8 * MIN),
                    entry: entry('seat-a', T - 8 * MIN, 100, { state: 'exhausted', until: iso(released) }),
                  },
                ],
              },
            ],
          },
        ],
      },
      WINDOW,
      [ORG],
    );
    const own = [row('own', { use: 'own' })];
    // before the release 0 %, after it the reset window is free again: 100 %, the figure the page shows now
    expect(historyChart(passed, own, false, T).series[0]!.values.slice(4)).toEqual([0, 100]);
    expect(historyChart(passed, own, true, T).series[0]!.values.slice(4)).toEqual([0, 100]);
    expect(historyChart(passed, own, false, T - 3 * MIN).series[0]!.values[5]).toBe(0);
    expect(historyChart(passed, [row('unknown')], false, T).series[0]!.values[5]).toBe(0);
    const file = [row('operator:seat-a', { source: 'operator', name: 'seat-a' })];
    expect(historyChart(passed, file, false, T).series[0]!.values[5]).toBe(0);
    expect(stateAt(null, T)).toBeNull();
    expect(stateAt({ state: 'exhausted', binding: 'five_hour', release: T }, T)).toEqual({
      state: 'usable',
      binding: null,
      release: null,
    });
    expect(stateAt({ state: 'exhausted', binding: 'five_hour', release: T + 1 }, T)!.state).toBe('exhausted');
  });

  it("counts a token file with the hub's entry after a later reset and keeps the newest read of a label", () => {
    const later = (from: number, used: number) => ({ from: iso(from), entry: entry('seat-a', T - 8 * MIN, used) });
    const answer = (samples: unknown[]) => ({
      subscriptions: [],
      operator: [{ org_id: ORG, subscriptions: [{ label: 'seat-a', samples }] }],
    });
    const file = [row('operator:seat-a', { source: 'operator', name: 'seat-a' })];
    // measured 11:52 with 80 % used; from 11:57 on (its 5 hours reset) the week binds with 40 %; malformed ones go
    const measured = parseHistory(
      answer([
        {
          at: iso(T - 8 * MIN),
          entry: entry('seat-a', T - 8 * MIN, 80),
          later: [later(T - 3 * MIN, 40), { from: 'noon', entry: {} }, 'noise'],
        },
      ]),
      WINDOW,
      [ORG],
    );
    const [sample] = measured.files.get('seat-a')!;
    expect(sample!.later.map((item) => item.from)).toEqual([T - 3 * MIN]);
    expect(entryAt(sample!, T - 4 * MIN).usedPercent).toBe(80);
    expect(entryAt(sample!, T - 3 * MIN).usedPercent).toBe(40);
    // the step to 11:55 counts before the reset (20 %), the step that holds now after it (60 %)
    expect(historyChart(measured, file, false, T).series[0]!.values.slice(4)).toEqual([20, 60]);
    // a sample of a device that never read the file, newer in the same step, does not replace the read one
    const unread = entry('seat-a', T - 2 * MIN, null, { fetched_at: null });
    const both = parseHistory(
      {
        subscriptions: [],
        operator: [
          {
            org_id: ORG,
            subscriptions: [
              { label: 'seat-a', samples: [{ at: iso(T - 4 * MIN), entry: entry('seat-a', T - 4 * MIN, 30) }] },
            ],
          },
          { org_id: OTHER, subscriptions: [{ label: 'seat-a', samples: [{ at: iso(T - 2 * MIN), entry: unread }] }] },
        ],
      },
      WINDOW,
      [ORG, OTHER],
    );
    expect(both.files.get('seat-a')!.map((item) => item.sub.usedPercent)).toEqual([30]);
    // two read ones: the newer read wins, also when it arrives first
    const reads = parseHistory(
      {
        subscriptions: [],
        operator: [
          {
            org_id: ORG,
            subscriptions: [
              { label: 'seat-a', samples: [{ at: iso(T - 2 * MIN), entry: entry('seat-a', T - 2 * MIN, 10) }] },
            ],
          },
          {
            org_id: OTHER,
            subscriptions: [
              { label: 'seat-a', samples: [{ at: iso(T - 4 * MIN), entry: entry('seat-a', T - 4 * MIN, 30) }] },
            ],
          },
        ],
      },
      WINDOW,
      [ORG, OTHER],
    );
    expect(reads.files.get('seat-a')!.map((item) => item.sub.usedPercent)).toEqual([10]);
  });

  it('orders later entries, keeps a read sample over later unread ones and breaks a tie by the measurement', () => {
    const later = (from: number, used: number) => ({ from: iso(from), entry: entry('seat-a', T - 8 * MIN, used) });
    const file = [row('operator:seat-a', { source: 'operator', name: 'seat-a' })];
    const unread = (at: number) => ({ at: iso(at), entry: entry('seat-a', at, null, { fetched_at: null }) });
    const history = parseHistory(
      {
        subscriptions: [],
        operator: [
          {
            org_id: ORG,
            subscriptions: [
              {
                label: 'seat-a',
                samples: [
                  // later entries given out of order: the newest from before the time counts
                  {
                    at: iso(T - 28 * MIN),
                    entry: entry('seat-a', T - 28 * MIN, 90),
                    later: [later(T - 22 * MIN, 50), later(T - 26 * MIN, 70)],
                  },
                  // a device that never read the file reports later, in the following steps: the read one stays
                  unread(T - 18 * MIN),
                  unread(T - 8 * MIN),
                  unread(T - 7 * MIN),
                ],
              },
            ],
          },
        ],
      },
      WINDOW,
      [ORG],
    );
    const samples = history.files.get('seat-a')!;
    expect(samples[0]!.later.map((item) => item.sub.usedPercent)).toEqual([70, 50]);
    // two unread ones in one step: the newer measurement
    expect(samples.map((item) => item.at)).toEqual([T - 28 * MIN, T - 18 * MIN, T - 7 * MIN]);
    expect(entryAt(samples[0]!, T - 25 * MIN).usedPercent).toBe(70);
    // 11:30–11:35 at 11:35: 30 % (after the reset of 11:34), then 50 %: the read one of 11:32, never an unread one
    expect(historyChart(history, file, false, T).series[0]!.values).toEqual([30, 50, 50, 50, 50, 50]);
  });

  it('keeps a gap while only a token file never read is reported, as the CLI does', () => {
    const unread = (at: number) => ({ at: iso(at), entry: entry('seat-x', at, null, { fetched_at: null }) });
    const stale = parseHistory(
      {
        // a record last measured an hour and a half ago (the newest before the range)
        subscriptions: [{ id: 'pool', samples: [sample(T - 90 * MIN, [win('five_hour', 50)])] }],
        operator: [
          {
            org_id: ORG,
            subscriptions: [
              { label: 'seat-x', samples: [unread(T - 28 * MIN), unread(T - 18 * MIN), unread(T - 8 * MIN)] },
            ],
          },
        ],
      },
      WINDOW,
      [ORG],
    );
    const rows = [row('pool'), row('operator:seat-x', { source: 'operator', name: 'seat-x' })];
    expect(historyChart(stale, rows, false, T).series[0]!.values).toEqual([null, null, null, null, null, null]);
    expect(measuredLines(stale, rows, T - 5 * MIN, T)).toEqual(new Set());
  });

  it('measures the step that holds now at now: no gap just after a step boundary', () => {
    // the 7-day steps of 30 minutes, one minute after a boundary: the window ends 29 minutes in the future
    const now = T + MIN;
    const week: SeriesWindow = { from: T - 30 * MIN, to: T + 30 * MIN, step: 1800 };
    const measured = parseHistory(
      { subscriptions: [{ id: 'own', samples: [sample(T - 9 * MIN, [win('five_hour', 0)])] }], operator: [] },
      week,
      [],
    );
    // measured 10 minutes before now (39 before the end of its step): still the page's figure, no gap
    expect(historyChart(measured, [row('own')], false, now).series[0]!.values).toEqual([100, 100]);
    // half an hour later without a new measurement: a gap
    expect(historyChart(measured, [row('own')], false, T + 25 * MIN).series[0]!.values).toEqual([100, null]);
  });
});

function data6(): number[] {
  return [30, 25, 20, 15, 10, 5].map((minutes) => (T - minutes * MIN) / 1000);
}
