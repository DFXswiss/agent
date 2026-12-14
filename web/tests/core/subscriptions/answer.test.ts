// The checks of the test answers (`answer.ts`): a pair of a list and a summary the hub cannot send is refused, so a stub
// of a test cannot claim one.
import { describe, expect, it } from 'vitest';
import {
  account,
  answer,
  assertHubAnswer,
  assertListPair,
  figure,
  headline,
  hubLines,
  hubSections,
  part,
  preview,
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
    // read at two instants: the list names a need the summary, read just before, does not name yet
    assertListPair(list, summary([account(ONE, { measured_at: reading.fetched_at, ...refused }), account(TWO)], [ONE]));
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

  it('refuses a named record without a need that names a blocker in the list', () => {
    const list = { subscriptions: [listed(ONE, { need: need('token_refused', null) }), listed(TWO, {})] };
    expect(() => assertListPair(list, summary([account(ONE)], [ONE]))).toThrow(/need of/);
    expect(() => assertListPair({ subscriptions: [] }, summary([account(ONE)], [ONE]))).toThrow(/listed/);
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

  it('refuses a named record the hub does not verify', () => {
    expect(() => assertHubAnswer(summary([account(ONE, { verdict: 'unverifiable' })], [ONE]))).toThrow(/verdict of/);
  });

  it('refuses a figure without a reading unless the subscription is exhausted', () => {
    expect(check([account(ONE, { state: 'usable', figure: figure(50, true, null) })])).toThrow(/without a reading/);
    check([account(ONE, { state: 'exhausted', figure: figure(0, false, null) })])();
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
    // a row without a reading is "unmeasured", not a figure
    expect(check(rows, parts([part(ONE, 50), part(TWO, 10)]))).toThrow(/parts/);
    // every row of the category, in the order of the rows
    expect(check(rows, parts([part(ONE, 50)]))).toThrow(/parts/);
    expect(check(rows, parts([part(TWO, null, 'unmeasured'), part(ONE, 50)]))).toThrow(/parts/);
    // a record the hub does not verify is "unverifiable", one with an unreadable reading "unreadable", a read one
    // without a figure "no-figure"
    for (const [row, left] of [
      [account(TWO, { verdict: 'unverifiable' }), 'unverifiable'],
      [account(TWO, { measured_at: read, unreadable: true }), 'unreadable'],
      [account(TWO, { measured_at: read }), 'no-figure'],
    ] as const) {
      check([usable(ONE, 50), row])();
      expect(check([usable(ONE, 50), row], parts([part(ONE, 50), part(TWO, null, 'unmeasured')]))).toThrow(/parts/);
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
        sections: [section('workspace', [part(ONE, null, 'unmeasured')], { headline: headline(0, 1, AT), counted: 1 })],
      }),
    ).toThrow(/headline/);
  });

  it('refuses counted and usable numbers the rows do not give', () => {
    const rows = [usable(ONE, 60), account(TWO, { verdict: 'unverifiable' })];
    const totals = (fields: Record<string, unknown>) => ({
      sections: [
        section('workspace', [part(ONE, 60), part(TWO, null, 'unverifiable')], {
          headline: headline(60, 1, Date.parse(read)),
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
    const rows = [usable(ONE, 50), account(TWO, { category: 'view', verdict: 'unverifiable' })];
    expect(check(rows, { preview: preview(AT) })).toThrow(/the lines of preview/);
    // a category whose rows do not verify has no line
    expect(
      check(rows, { preview: preview(AT, hubLines(AT, [usable(ONE, 50), usable(TWO, 50, { category: 'view' })])) }),
    ).toThrow(/the lines of preview/);
    expect(check(rows, { ahead: preview(AT) })).toThrow(/the lines of ahead/);
    check(rows, { ahead: preview(AT, hubLines(AT, rows)) })();
  });
});
