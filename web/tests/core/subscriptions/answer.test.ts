// The checks of the test answers (`answer.ts`): a pair of a list and a summary the hub cannot send is refused, so a stub
// of a test cannot claim one.
import { describe, expect, it } from 'vitest';
import {
  account,
  answer,
  assertHubAnswer,
  assertListItems,
  assertListPair,
  blockedRelease,
  figure,
  headline,
  iso,
  hubLines,
  hubOrders,
  hubSections,
  part,
  preview,
  ranked,
  requests,
  section,
  unchecked,
  variant,
} from './answer';

const AT = Date.UTC(2026, 11, 14, 12, 0, 0);
const [ONE, TWO] = ['0190f000-0000-7000-8000-0000000007a1', '0190f000-0000-7000-8000-0000000007a2'];
const need = (cause: string, blocker: string | null) => ({ cause, blocker, since: '2026-12-14T08:00:00.000Z' });
const reading = { fetched_at: '2026-12-14T11:55:00.000Z', device_id: null, unreadable: false, windows: [] };
const listed = (id: string, fields: Record<string, unknown>) => ({ id, reading: null, need: null, ...fields });
const summary = (rows: Record<string, unknown>[], keys?: string[]) => ({
  ...answer(AT, variant(AT, rows)),
  ...(keys === undefined ? {} : { owner_requests: { count: keys.length, subscriptions: keys } }),
});
const refused = { state: 'exhausted', release: null, figure: figure(0, false, null) };

describe('assertListPair', () => {
  it('takes a pair the hub sends', () => {
    const list = {
      subscriptions: [
        listed(ONE, { reading, need: need('provider_refused', 'manual') }),
        listed(TWO, { need: need('token_expired', 'human_check') }),
      ],
    };
    assertListPair(
      list,
      summary([account(ONE, { measured_at: reading.fetched_at, ...refused }), account(TWO)], [ONE, TWO]),
    );
    // read at two instants: the list names a need the summary, read just before, does not name yet - only so
    const later = summary([account(ONE, { measured_at: reading.fetched_at, ...refused }), account(TWO)], [ONE]);
    assertListPair(list, later, { instants: 2 });
    expect(() => assertListPair(list, later)).toThrow(/named exactly when its need names a blocker/);
  });

  it('refuses a need `provider_refused` whose blocker is not `manual`', () => {
    const list = { subscriptions: [listed(ONE, { need: need('provider_refused', 'human_check') })] };
    expect(() => assertListPair(list, summary([account(ONE)], [ONE]))).toThrow(/blocker of/);
  });

  it('refuses a read record the provider refuses that the summary does not show used up at 0 %', () => {
    const list = { subscriptions: [listed(ONE, { reading, need: need('provider_refused', 'manual') })] };
    expect(() => assertListPair(list, summary([account(ONE, { measured_at: reading.fetched_at })], [ONE]))).toThrow(
      /refused/,
    );
  });

  it('takes the release the hub gives a refused record: none, or the latest later reset of a used-up window', () => {
    const refusedWith = (windows: Record<string, unknown>[]) => ({
      subscriptions: [listed(ONE, { reading: { ...reading, windows }, need: need('provider_refused', 'manual') })],
    });
    const reset = (minutes: number) => new Date(AT + minutes * 60_000).toISOString();
    const window = (name: string, used: number, resets: string | null) => ({
      window: name,
      used_percent: used,
      resets_at: resets,
      severity: null,
    });
    const row = (at: number | null, fable: number | null = at) => {
      const of = (release: number | null) =>
        account(ONE, {
          measured_at: reading.fetched_at,
          state: 'exhausted',
          release: release === null ? null : new Date(release).toISOString(),
          figure: figure(0, false, release),
        });
      return { ...answer(AT, variant(AT, [of(at)]), variant(AT, [of(fable)])), owner_requests: requests([ONE]) };
    };
    // nothing used up: the block has no end, so no release
    const free = [window('five_hour', 30, reset(60))];
    expect(blockedRelease(free, AT, false)).toBeNull();
    assertListPair(refusedWith(free), row(null));
    // the week used up until 2 h from now, the 5 hours until 1 h: the latest of them
    const used = [window('five_hour', 100, reset(60)), window('seven_day', 100, reset(120))];
    expect(blockedRelease(used, AT, false)).toBe(AT + 120 * 60_000);
    assertListPair(refusedWith(used), row(AT + 120 * 60_000));
    expect(() => assertListPair(refusedWith(used), row(null))).toThrow(/refused .* general/);
    expect(() => assertListPair(refusedWith(used), row(AT + 60 * 60_000))).toThrow(/refused/);
    // a reset that has passed releases nothing
    expect(blockedRelease([window('seven_day', 100, reset(-1))], AT, false)).toBeNull();
    // the week of Fable counts in the variant `fable` only, and used up without a known reset there is no release
    const fable = [window('five_hour', 100, reset(60)), window('weekly:Fable', 100, reset(180))];
    assertListPair(refusedWith(fable), row(AT + 60 * 60_000, AT + 180 * 60_000));
    expect(() => assertListPair(refusedWith(fable), row(AT + 60 * 60_000))).toThrow(/refused .* fable/);
    expect(blockedRelease([...free, window('weekly:Fable', 100, null)], AT, true)).toBeNull();
  });

  it("refuses a summary row whose state is not the list's", () => {
    const state = { usable: false, binding: 'seven_day', release: new Date(AT + 3600_000).toISOString() };
    const exhausted = account(ONE, {
      measured_at: reading.fetched_at,
      state: 'exhausted',
      release: state.release,
      figure: figure(0, false, AT + 3600_000),
    });
    assertListPair({ subscriptions: [listed(ONE, { reading, state, fable_state: state })] }, summary([exhausted], []));
    expect(() =>
      assertListPair(
        { subscriptions: [listed(ONE, { reading, state: { ...state, usable: true, release: null } })] },
        summary([exhausted], []),
      ),
    ).toThrow(/the state of .* general/);
  });

  it('takes a read record the provider refuses that the hub does not verify: no state, no figure (`_records`)', () => {
    const list = { subscriptions: [listed(ONE, { reading, need: need('provider_refused', 'manual') })] };
    assertListPair(list, summary([account(ONE, { measured_at: reading.fetched_at, verdict: 'unverifiable' })], []));
  });

  it('refuses a named record without a need that names a blocker in the list, and a verified one left out', () => {
    const list = { subscriptions: [listed(ONE, { need: need('token_refused', null) }), listed(TWO, {})] };
    expect(() => assertListPair(list, summary([account(ONE)], [ONE]))).toThrow(/named exactly when/);
    expect(() => assertListPair({ subscriptions: [] }, summary([account(ONE)], [ONE]))).toThrow(/listed/);
    // a verified record whose need names a blocker that the summary of the same instant does not name
    const asking = { subscriptions: [listed(ONE, { need: need('token_expired', 'manual') })] };
    expect(() => assertListPair(asking, summary([account(ONE)], []))).toThrow(/named exactly when/);
    // one the hub does not verify is never named, whatever its need
    assertListPair(asking, summary([account(ONE, { verdict: 'unverifiable' })], []));
  });

  it('refuses an unreadable reading without a need: the hub names one itself (`need_of`)', () => {
    const unreadable = { ...reading, unreadable: true };
    expect(() => assertListItems({ subscriptions: [listed(ONE, { reading: unreadable })] })).toThrow(
      /with an unreadable reading/,
    );
    expect(() =>
      assertListPair(
        { subscriptions: [listed(ONE, { reading: unreadable })] },
        summary([account(ONE, { measured_at: reading.fetched_at, unreadable: true })], []),
      ),
    ).toThrow(/with an unreadable reading/);
    // its own need, the stored one or the hub's
    for (const found of [
      need('token_expired', 'human_check'),
      need('provider_refused', 'manual'),
      { cause: 'unreadable', blocker: 'manual', since: unreadable.fetched_at },
    ])
      assertListItems({ subscriptions: [listed(ONE, { reading: unreadable, need: found })] });
    // a readable one without a need asks nobody
    assertListItems({ subscriptions: [listed(ONE, { reading })] });
  });

  it('refuses a need `unreadable` that is not the one of an unreadable reading', () => {
    const unreadable = { ...reading, unreadable: true };
    const own = { cause: 'unreadable', blocker: 'manual', since: unreadable.fetched_at };
    const row = account(ONE, { measured_at: reading.fetched_at, unreadable: true });
    assertListPair({ subscriptions: [listed(ONE, { reading: unreadable, need: own })] }, summary([row], [ONE]));
    // since the first refusal, which later refused readings do not move (ADR-1892 section 6f)
    const first = { ...own, since: '2026-12-14T08:00:00.000Z' };
    assertListPair({ subscriptions: [listed(ONE, { reading: unreadable, need: first })] }, summary([row], [ONE]));
    for (const item of [
      listed(ONE, { reading: unreadable, need: { ...own, blocker: 'human_check' } }),
      listed(ONE, { reading: unreadable, need: { ...own, since: new Date(AT).toISOString() } }),
    ])
      expect(() => assertListPair({ subscriptions: [item] }, summary([row], [ONE]))).toThrow(/unreadable reading/);
    expect(() =>
      assertListPair(
        { subscriptions: [listed(ONE, { reading, need: own })] },
        summary([account(ONE, { measured_at: reading.fetched_at })], [ONE]),
      ),
    ).toThrow(/unreadable reading/);
  });

  it("refuses a summary row whose reading is not the list's", () => {
    const list = { subscriptions: [listed(ONE, { reading })] };
    assertListPair(list, summary([account(ONE, { measured_at: reading.fetched_at })], []));
    expect(() => assertListPair(list, summary([account(ONE)], []))).toThrow(/the reading of/);
    expect(() =>
      assertListPair(
        { subscriptions: [listed(ONE, {})] },
        summary([account(ONE, { measured_at: reading.fetched_at })], []),
      ),
    ).toThrow(/the reading of/);
  });

  it("refuses records out of the hub's order: newest change first, then the ID descending", () => {
    const at = (minutes: number) => new Date(AT - minutes * 60_000).toISOString();
    const items = [listed(ONE, { updated_at: at(1) }), listed(TWO, { updated_at: at(2) })];
    assertListPair({ subscriptions: items }, summary([account(ONE), account(TWO)], []));
    // the list in another order, the summary in another order
    expect(() =>
      assertListPair({ subscriptions: [...items].reverse() }, summary([account(ONE), account(TWO)], [])),
    ).toThrow(/the list in the order/);
    expect(() => assertListPair({ subscriptions: items }, summary([account(TWO), account(ONE)], []))).toThrow(
      /the records of the summary in the order/,
    );
    // one time: the ID descending
    const tie = [listed(TWO, { updated_at: at(1) }), listed(ONE, { updated_at: at(1) })];
    assertListPair({ subscriptions: tie }, summary([account(TWO), account(ONE)], []));
    expect(() => assertListPair({ subscriptions: tie }, summary([account(ONE), account(TWO)], []))).toThrow(
      /the records of the summary in the order/,
    );
  });
});

describe('assertHubAnswer', () => {
  const read = '2026-12-14T11:55:00.000Z';
  const usable = (key: string, free: number, extra: Record<string, unknown> = {}) =>
    account(key, { measured_at: read, state: 'usable', figure: figure(free, true, null), ...extra });
  /** `assertHubAnswer` of an answer whose variant is `variant(AT, rows, overrides)`, built without the check. */
  const check =
    (rows: Record<string, unknown>[], overrides: Record<string, unknown> = {}) =>
    () =>
      assertHubAnswer(unchecked(AT, variant(AT, rows, overrides)));

  it('takes the sections and lines the hub gives for the rows', () => {
    const rows = [
      usable(ONE, 60),
      usable(TWO, 20),
      account('0190f000-0000-7000-8000-0000000007a3', { verdict: 'unverifiable' }),
      usable('0190f000-0000-7000-8000-0000000007a4', 90, { category: 'view' }),
    ];
    const [workspace, view] = hubSections(AT, rows);
    expect(workspace).toMatchObject({ headline: { free_percent: 40, accounts: 2 }, counted: 2, usable: 2 });
    expect(view).toMatchObject({ headline: { free_percent: 90, accounts: 1 }, counted: 0, view_only: 1 });
    expect(hubLines(AT, rows).map((line) => [line.category, line.values])).toEqual([
      ['workspace', [40, 40]],
      ['view', [90, 90]],
    ]);
    check(rows)();
  });

  it('refuses a row or a reading of a token file: only an older hub sent them', () => {
    const file = usable('operator:team-a', 50, { source: 'operator' });
    expect(check([file])).toThrow(/the source of operator:team-a/);
    expect(check([usable(ONE, 50, { by_file: true })])).toThrow(/by_file of/);
    check([usable(ONE, 50)])();
  });

  it('refuses a named record the hub does not verify', () => {
    expect(() => assertHubAnswer(summary([account(ONE, { verdict: 'unverifiable' })], [ONE]))).toThrow(/verdict of/);
  });

  it('refuses a figure without a reading unless the subscription is exhausted', () => {
    expect(check([account(ONE, { state: 'usable', figure: figure(50, true, null) })])).toThrow(/without a reading/);
    check([account(ONE, { state: 'exhausted', figure: figure(0, false, null) })])();
  });

  it('refuses a row with neither a reading nor a failure, and a failure before the reading beside it', () => {
    expect(check([account(ONE, { failure: null })])).toThrow(/without a reading/);
    const at = (ms: number) => ({ failure: { cause: 'unreachable', at: iso(ms) } });
    expect(check([usable(ONE, 50, at(Date.parse(read) - 1000))])).toThrow(/after its reading/);
    check([usable(ONE, 50, at(Date.parse(read) + 1000))])();
    check([account(ONE, { failure: { cause: 'unreachable', at: read } })])();
  });

  it('refuses a missing section, one of a category without rows, and sections out of order', () => {
    expect(check([usable(ONE, 50)], { sections: [] })).toThrow(/a section for every category/);
    const view = hubSections(AT, [usable(TWO, 50, { category: 'view' })]);
    expect(check([usable(ONE, 50)], { sections: [...hubSections(AT, [usable(ONE, 50)]), ...view] })).toThrow(
      /a section for every category/,
    );
    const both = [usable(ONE, 50), usable(TWO, 50, { category: 'view' })];
    expect(check(both, { sections: [...hubSections(AT, both)].reverse() })).toThrow(/a section for every category/);
  });

  it('refuses parts that are not the rows of the category as `_part` gives them', () => {
    const rows = [usable(ONE, 50), account(TWO)];
    const parts = (given: Record<string, unknown>[]) => ({
      sections: [section('workspace', given, { headline: headline(50, 1, Date.parse(read)), counted: 2, usable: 1 })],
    });
    // a row without a reading is "failed", not a figure
    expect(check(rows, parts([part(ONE, 50), part(TWO, 10)]))).toThrow(/parts/);
    // every row of the category, in the order of the rows
    expect(check(rows, parts([part(ONE, 50)]))).toThrow(/parts/);
    expect(check(rows, parts([part(TWO, null, 'failed'), part(ONE, 50)]))).toThrow(/parts/);
    // a record the hub does not verify is "unverifiable", one with an unreadable reading "unreadable", a read one
    // without a figure "no-figure"
    for (const [row, left] of [
      [account(TWO, { verdict: 'unverifiable' }), 'unverifiable'],
      [account(TWO, { measured_at: read, unreadable: true }), 'unreadable'],
      [account(TWO, { measured_at: read }), 'no-figure'],
    ] as const) {
      check([usable(ONE, 50), row])();
      expect(check([usable(ONE, 50), row], parts([part(ONE, 50), part(TWO, null, 'failed')]))).toThrow(/parts/);
      expect(hubSections(AT, [row])[0]!.subscriptions).toEqual([{ key: TWO, free_percent: null, left }]);
    }
  });

  it('refuses a headline that is not the mean of the figures, and one without a figure', () => {
    const rows = [usable(ONE, 60), usable(TWO, 20)];
    const totals = (fields: Record<string, unknown>) => ({
      sections: [section('workspace', [part(ONE, 60), part(TWO, 20)], { counted: 2, usable: 2, ...fields })],
    });
    expect(check(rows, totals({ headline: headline(50, 2, Date.parse(read)) }))).toThrow(/headline/);
    expect(check(rows, totals({ headline: headline(40, 1, Date.parse(read)) }))).toThrow(/accounts/);
    expect(check(rows, totals({ headline: null }))).toThrow(/headline/);
    const none = [account(ONE)];
    expect(
      check(none, {
        sections: [section('workspace', [part(ONE, null, 'failed')], { headline: headline(0, 1, AT), counted: 1 })],
      }),
    ).toThrow(/headline/);
  });

  it('refuses counted and usable numbers the rows do not give', () => {
    const rows = [usable(ONE, 60), account(TWO, { verdict: 'unverifiable' })];
    const totals = (fields: Record<string, unknown>) => ({
      sections: [
        section('workspace', [part(ONE, 60), part(TWO, null, 'unverifiable')], {
          headline: headline(60, 1, Date.parse(read)),
          unverifiable: 1,
          ...fields,
        }),
      ],
    });
    // the one it does not verify is not counted
    expect(check(rows, totals({ counted: 2, usable: 1 }))).toThrow(/counted/);
    expect(check(rows, totals({ counted: 1, usable: 0 }))).toThrow(/usable/);
    check(rows, totals({ counted: 1, usable: 1 }))();
  });

  it('refuses a preview or `ahead` without the line of every category and provider of the verified rows', () => {
    const rows = [account(TWO, { verdict: 'unverifiable' }), usable(ONE, 50, { category: 'view' })];
    expect(check(rows, { preview: preview(AT) })).toThrow(/the lines of preview/);
    // a category whose rows do not verify ("DFX Workspace" here) has no line
    expect(
      check(rows, { preview: preview(AT, hubLines(AT, [usable(TWO, 50), usable(ONE, 50, { category: 'view' })])) }),
    ).toThrow(/the lines of preview/);
    expect(check(rows, { ahead: preview(AT) })).toThrow(/the lines of ahead/);
    check(rows, { ahead: preview(AT, hubLines(AT, rows)) })();
    // both from the time of the answer
    expect(check(rows, { preview: preview(AT + 1, hubLines(AT, rows)) })).toThrow(/preview from the time/);
  });

  it('refuses a state or a figure of a subscription the hub does not verify, and one outside "DFX Workspace"', () => {
    const broken = { verdict: 'unverifiable' };
    check([account(ONE, broken)])();
    expect(check([account(ONE, { ...broken, state: 'usable' })])).toThrow(/not verified/);
    expect(check([account(ONE, { ...broken, measured_at: read, figure: figure(50, true, null) })])).toThrow(
      /not verified/,
    );
    expect(check([account(ONE, { ...broken, category: 'view' })])).toThrow(/category of .* not verified/);
    expect(check([account(ONE, { source: 'shared', category: 'view' })])).toThrow(/category of the shared/);
  });

  it('refuses orders that leave a row out, name one twice, or rank it against its figure', () => {
    const rows = [usable(ONE, 60), usable(TWO, 20), account('0190f000-0000-7000-8000-0000000007a3')];
    check(rows)();
    // the hub's ranks: 20 %, 60 %, then the one without a figure; the usable ones share rank 0 of "usable again"
    expect(hubOrders(rows)).toEqual({
      least_free: [
        { key: TWO, rank: 0 },
        { key: ONE, rank: 1 },
        { key: '0190f000-0000-7000-8000-0000000007a3', rank: 2 },
      ],
      usable_again: [
        { key: ONE, rank: 0 },
        { key: TWO, rank: 0 },
        { key: '0190f000-0000-7000-8000-0000000007a3', rank: 1 },
      ],
    });
    const orders = (least_free: unknown[]) => ({ orders: { ...hubOrders(rows), least_free } });
    expect(check(rows, orders(ranked([TWO, ONE])))).toThrow(/the keys of the order least_free/);
    expect(check(rows, orders(ranked([TWO, ONE, ONE, '0190f000-0000-7000-8000-0000000007a3'])))).toThrow(
      /the keys of the order least_free/,
    );
    expect(check(rows, orders(ranked([ONE, TWO, '0190f000-0000-7000-8000-0000000007a3'])))).toThrow(
      /the ranks of the order least_free/,
    );
    // used up with and without a known release: the known one first in "usable again"
    const used = [
      account(ONE, { measured_at: read, state: 'exhausted', figure: figure(0, false, null) }),
      account(TWO, { measured_at: read, state: 'exhausted', figure: figure(0, false, AT + 60_000) }),
    ];
    expect(hubOrders(used).usable_again).toEqual([
      { key: TWO, rank: 0 },
      { key: ONE, rank: 1 },
    ]);
  });

  it('refuses the counts of a section the rows do not give', () => {
    const rows = [
      usable(ONE, 60),
      account(TWO, { measured_at: read, unreadable: true }),
      account('0190f000-0000-7000-8000-0000000007a3', { verdict: 'unverifiable' }),
      account('0190f000-0000-7000-8000-0000000007a4', {
        measured_at: read,
        state: 'exhausted',
        release: new Date(AT + 60_000).toISOString(),
        figure: figure(0, false, AT + 60_000),
      }),
    ];
    const [workspace] = hubSections(AT, rows);
    expect(workspace).toMatchObject({
      unreadable: 1,
      unverifiable: 1,
      view_only: 0,
      next_release: new Date(AT + 60_000).toISOString(),
    });
    check(rows)();
    for (const name of ['unreadable', 'unverifiable', 'view_only', 'next_release'])
      expect(check(rows, { sections: [{ ...workspace, [name]: 7 }] })).toThrow(new RegExp(name));
  });
});
