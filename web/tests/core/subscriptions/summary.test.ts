// U-WEB-subscriptions-summary (ADR-091 sections 3b-3d as of 2026-12-04, 03-api.md section 4.8): the figures of "My
// subscriptions" are the hub's (`GET /v1/me/subscriptions/summary`). The query brings what only the browser knows of the
// own records (the ones that do not verify, the ones it could not load, the keys of the sealed names – the first 16 hex
// digits of the SHA-256 of the lower-case name, as `name_key` of the hub) and the window of the chart's range; the
// parser is strict (an answer without its parts is `unavailable`, a malformed item is left out); the page joins the
// figures with its rows by key and sorts them by "Sorted by".
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { formatTime } from '../../../src/core/encoding/time';
import { HubError } from '../../../src/core/net/signedFetch';
import { programRow, type SubscriptionRow } from '../../../src/core/subscriptions/subscriptions';
import {
  centred,
  courseIncomplete,
  entries,
  historyRange,
  HISTORY_RANGES,
  historyWindow,
  leadRange,
  lineOf,
  lineParts,
  loadSummary,
  nameKey,
  parseAccount,
  parseSummary,
  parseTotals,
  sorted,
  summaryTarget,
  SUMMARY,
  type Variant,
  withFiles,
  withoutLead,
  withPreview,
} from '../../../src/core/subscriptions/summary';
import {
  account,
  answer,
  asked,
  assertHubAnswer,
  entry,
  factor,
  figure,
  headline,
  iso,
  part,
  preview,
  ranked,
  requests,
  section,
  totals,
  unchecked,
  variant,
  window,
} from './answer';
import { FakeClient } from '../tasks/world';

const NOW = Date.parse('2026-12-04T10:00:00.000Z');
const DAY = 86_400_000;
const id = (n: number) => `0190f000-0000-7000-8000-0000000005${String(n).padStart(2, '0')}`;

const codeOf = (run: () => unknown) => {
  try {
    run();
  } catch (error) {
    expect(error).toBeInstanceOf(HubError);
    return (error as HubError).code;
  }
  return 'none';
};

/** A row of the page as `loadSubscriptions` gives it. */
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
  use: null,
  state: null,
  reading: null,
  changedAt: null,
  need: null,
  mailbox: false,
  ...overrides,
});

describe('the query', () => {
  it('names a line by its category and provider and reads them back', () => {
    expect(lineOf('view', 'claude')).toBe('view:claude');
    expect(lineParts('workspace:openai')).toEqual({ category: 'workspace', provider: 'openai' });
    expect(historyRange('5h')).toEqual({ id: '5h', seconds: 18_000, step: 300 });
    // an unknown range is the default one
    expect(historyRange('nope').id).toBe('24h');
    expect(HISTORY_RANGES.map((range) => range.id)).toEqual(['1h', '5h', '24h', '7d', '30d', '90d']);
  });

  it('keys a name as the hub does: the first 16 hex digits of the SHA-256 of the lower-case name', async () => {
    // the values of `name_key` of `agent_hub.subscriptions.summary`
    expect(await nameKey('Team')).toBe('ca8b22d0db83a22d');
    expect(await nameKey('team')).toBe('ca8b22d0db83a22d');
    expect(await nameKey('KUNO')).toBe('a960335d314304e1');
    expect(await nameKey('Ä Zürich')).toBe('d51c15f7fc80816b');
  });

  it('asks for nothing but the figures without anything to tell', async () => {
    expect(await summaryTarget([], null, true)).toBe(SUMMARY);
    // a token file and a record without a name have nothing to tell
    expect(await summaryTarget([row(id(1)), row('operator:a', { source: 'operator', name: 'a' })], null, true)).toBe(
      SUMMARY,
    );
  });

  it('sends only the keys of the names it opened, never what it could not open or load (owner rule 2026-12-10)', async () => {
    const rows = [
      row(id(1), { name: 'Team' }),
      row(id(2), { status: 'unverifiable', code: 'author_not_writer' }),
      // not loaded now: no verdict, and its name (none) is not sent
      row(id(3), { status: 'measured', code: 'forbidden' }),
      row(id(4), { status: 'unverifiable', code: 'header_invalid' }),
      row(id(5), { name: 'KUNO', primary: true }),
      row('operator:kuno', { source: 'operator', name: 'kuno' }),
    ];
    const target = await summaryTarget(rows, null, true);
    const query = new URLSearchParams(target.split('?')[1]);
    expect(target.startsWith(`${SUMMARY}?`)).toBe(true);
    expect(Object.fromEntries(query)).toEqual({
      names: `${id(1)}:ca8b22d0db83a22d,${id(5)}:a960335d314304e1`,
    });
    // the keys of the names only where the hub can use them (`operatorOrgs`): never else - and then nothing at all
    expect(await summaryTarget(rows, null, false)).toBe(SUMMARY);
  });

  it('asks for the course of the window of the chosen range', async () => {
    const window = historyWindow(historyRange('1h'), NOW);
    const query = new URLSearchParams((await summaryTarget([], window, false)).split('?')[1]);
    expect(Object.fromEntries(query)).toEqual({
      since: formatTime(window.from),
      until: formatTime(window.to),
      step: '300',
    });
  });

  it('reads the summary with and without the course', async () => {
    const client = new FakeClient();
    client.on(`GET ${SUMMARY}`, () => answer(NOW, variant(NOW, [])));
    // the holder of the platform role `operator` with a granted organization (`operatorOrgs`)
    const store = (operator: boolean) => ({
      getState: () => ({
        me: { userId: 'u', profile: { orgs: [{ org_id: 'o', role: 'admin', private: false, default_wg: 'w' }] } },
        orgs: { platform: { state: { hasRole: () => operator, operatorSubscribed: () => true } } },
      }),
    });
    const context = { client, store: store(true) } as never;
    const found = await loadSummary(context, [row(id(1), { name: 'Team' })], null, NOW);
    expect(found.at).toBe(NOW);
    expect(client.calls[0]!.target).toBe(`${SUMMARY}?names=${encodeURIComponent(`${id(1)}:ca8b22d0db83a22d`)}`);
    // anybody else: no names
    await loadSummary({ client, store: store(false) } as never, [row(id(1), { name: 'Team' })], null, NOW);
    expect(client.calls[1]!.target).toBe(SUMMARY);
    await loadSummary(context, [], historyRange('24h'), NOW);
    // the range with its lead step (`leadRange`), and the chart's preview as long as the range
    const window = historyWindow(leadRange(historyRange('24h')), NOW);
    const query = new URLSearchParams(client.calls[2]!.target.split('?')[1]);
    expect(query.get('since')).toBe(formatTime(window.from));
    expect(window.from).toBe(historyWindow(historyRange('24h'), NOW).from - 300_000);
    expect(query.get('ahead')).toBe('86400');
  });

  it('asks for one variant of the switch "Fable" and refuses an answer without it (SUB-VARIANT)', async () => {
    const client = new FakeClient();
    const both = answer(NOW, variant(NOW, [])) as Record<string, unknown>;
    const one: Record<string, unknown> = { ...both, fable: null };
    client.on(`GET ${SUMMARY}`, () => one);
    const context = { client, store: { getState: () => ({ me: { userId: 'u', profile: null }, orgs: {} }) } } as never;
    const found = await loadSummary(context, [], null, NOW, 'general');
    expect(client.calls[0]!.target).toBe(`${SUMMARY}?variant=general`);
    expect(found.fable).toBeNull();
    expect(found.general).not.toBeNull();
    // the variant asked for is missing, or both were asked for and one is missing: no figures
    await expect(loadSummary(context, [], null, NOW, 'fable')).rejects.toMatchObject({ code: 'unavailable' });
    await expect(loadSummary(context, [], null, NOW)).rejects.toMatchObject({ code: 'unavailable' });
    expect(parseSummary({ ...one, general: null, fable: one.general }).general).toBeNull();
  });
});

describe('the order of the figures (SUB-SUMMARY-ORDER)', () => {
  afterEach(() => vi.useRealTimers());
  const context = (client: FakeClient) =>
    ({ client, store: { getState: () => ({ me: { userId: 'u', profile: null }, orgs: {} }) } }) as never;
  const placed = (order: unknown) => ({ at: iso(NOW), general: null, fable: null, order });
  const order = (name: string) => placed({ id: name.repeat(22), state: 'waiting' });
  const serve = (answers: unknown[]) => {
    const client = new FakeClient();
    client.on(`GET ${SUMMARY}`, () => (answers.length > 1 ? answers.shift() : answers[0]));
    return client;
  };

  it('asks again with the order of the newest answer and the same query until the figures are there', async () => {
    vi.useFakeTimers();
    const client = serve([order('a'), order('a'), order('b'), answer(NOW, variant(NOW, []))]);
    const read = loadSummary(context(client), [], historyRange('24h'), NOW);
    await vi.advanceTimersByTimeAsync(99);
    expect(client.calls).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(client.calls).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(400);
    expect((await read).general).not.toBeNull();
    const [first, ...rest] = client.calls.map((call) => call.target);
    expect(rest).toEqual(['a', 'a', 'b'].map((name) => `${first}&order=${name.repeat(22)}`));
  });

  it('asks without another parameter as well, and stops once the read was replaced', async () => {
    vi.useFakeTimers();
    const client = serve([order('a'), order('a')]);
    let live = true;
    const read = loadSummary(context(client), [], null, NOW, null, undefined, () => live);
    const refused = expect(read).rejects.toMatchObject({ code: 'unavailable' });
    await vi.advanceTimersByTimeAsync(100);
    expect(client.calls.map((call) => call.target)).toEqual([SUMMARY, `${SUMMARY}?order=${'a'.repeat(22)}`]);
    live = false;
    await vi.advanceTimersByTimeAsync(5000);
    await refused;
    expect(client.calls).toHaveLength(2); // replaced during its pause: it sends nothing more
  });

  it('gives up after about a minute and refuses a malformed order', async () => {
    vi.useFakeTimers();
    const client = serve([order('a')]);
    const refused = expect(loadSummary(context(client), [], null, NOW)).rejects.toMatchObject({ code: 'unavailable' });
    await vi.advanceTimersByTimeAsync(61_000);
    await refused;
    expect(client.calls).toHaveLength(121);
    for (const bad of ['x', null, { state: 'waiting' }, { id: 5, state: 'waiting' }]) {
      const read = loadSummary(context(serve([placed(bad)])), [], null, NOW);
      await expect(read).rejects.toMatchObject({ code: 'unavailable' });
    }
  });
});

describe('the course in pages (SUB-COURSE-PAGED)', () => {
  const CURSOR = 'Qm9vdGgtY3Vyc29yLXRlc3';
  const context = (client: FakeClient) =>
    ({ client, store: { getState: () => ({ me: { userId: 'u', profile: null }, orgs: {} }) } }) as never;
  const paged = (next: string | null, counted: number, total = 3) => ({
    ...(answer(NOW, variant(NOW, [])) as Record<string, unknown>),
    history_page: { next, counted, total, restarted: false },
  });

  it('reads the pages one after the other with the cursor of the one before and hands on the incomplete ones', async () => {
    const client = new FakeClient();
    client.on(`GET ${SUMMARY}`, (_body, target) => {
      const cursor = new URLSearchParams(target.split('?')[1]).get('cursor');
      if (cursor === null) return paged(`${CURSOR}.1`, 1);
      return cursor === `${CURSOR}.1` ? paged(`${CURSOR}.2`, 2) : paged(null, 3);
    });
    const partial: number[] = [];
    const found = await loadSummary(context(client), [], historyRange('24h'), NOW, null, (summary) => {
      expect(courseIncomplete(summary)).toBe(true);
      partial.push(summary.coursePage!.counted);
    });
    expect(partial).toEqual([1, 2]);
    expect(found.coursePage).toEqual({ next: null, counted: 3, total: 3, prepared: true });
    expect(courseIncomplete(found)).toBe(false);
    const queries = client.calls.map((call) => new URLSearchParams(call.target.split('?')[1]));
    expect(queries.map((query) => query.get('cursor'))).toEqual([null, `${CURSOR}.1`, `${CURSOR}.2`]);
    // every page with the same window
    for (const name of ['since', 'until', 'step', 'ahead']) {
      expect(new Set(queries.map((query) => query.get(name))).size).toBe(1);
    }
  });

  it('stops after the page in flight once the read was replaced, and needs no page without a course', async () => {
    const client = new FakeClient();
    client.on(`GET ${SUMMARY}`, () => paged(`${CURSOR}.1`, 1));
    let live = true;
    const found = await loadSummary(
      context(client),
      [],
      historyRange('24h'),
      NOW,
      null,
      () => (live = false),
      () => live,
    );
    expect(client.calls).toHaveLength(2);
    expect(courseIncomplete(found)).toBe(true);
    const whole = new FakeClient();
    whole.on(`GET ${SUMMARY}`, () => answer(NOW, variant(NOW, [])));
    const one = await loadSummary(context(whole), [], null, NOW);
    expect(one.coursePage).toBeNull();
    expect(courseIncomplete(one)).toBe(false);
    expect(await summaryTarget([], null, false, null, null, `${CURSOR}.1`)).toBe(SUMMARY);
  });

  it('refuses a malformed page, so a part of the course is never taken for all of it', () => {
    const base = answer(NOW, variant(NOW, [])) as Record<string, unknown>;
    for (const page of [
      'x',
      null,
      { next: 5, counted: 1, total: 3 },
      { next: null, counted: -1, total: 3 },
      { next: null, counted: 1.5, total: 3 },
      { next: null, counted: 1, total: 'all' },
      { next: null, counted: 4, total: 3 },
      { next: null, counted: 3, total: 3, prepared: 'no' },
    ]) {
      expect(codeOf(() => parseSummary({ ...base, history_page: page }))).toBe('unavailable');
    }
    expect(
      parseSummary({ ...base, history_page: { next: null, counted: 3, total: 3, restarted: true } }).coursePage,
    ).toEqual({ next: null, counted: 3, total: 3, prepared: true });
    // the hub still prepares the course (SUB-COURSE-PREPARED)
    expect(
      parseSummary({ ...base, history_page: { next: null, counted: 3, total: 3, restarted: false, prepared: false } })
        .coursePage,
    ).toEqual({ next: null, counted: 3, total: 3, prepared: false });
  });
});

describe('the answer', () => {
  const good = () =>
    answer(
      NOW,
      variant(
        NOW,
        [
          account(id(1), {
            measured_at: iso(NOW - 60_000),
            state: 'usable',
            figure: figure(40, true, NOW + DAY),
            factors: [factor('seven_day', 50, NOW + DAY, 50), factor('five_hour', 20, NOW - 1, 100, { reset: true })],
            uncounted: [window('weekly:opus', 70)],
          }),
          account('operator:team-a', {
            source: 'operator',
            measured_at: iso(NOW),
            state: 'exhausted',
            release: iso(NOW + 3600_000),
            figure: figure(0, false, NOW + 3600_000),
            factors: [factor('fullest', 100, NOW + 3600_000, 0)],
            entry: entry('team-a', { state: 'exhausted', used_percent: 100, fetched_at: iso(NOW) }),
          }),
        ],
        {
          // the hub's orders (`orders`): 0 % before 40 %; usable now before usable again in an hour
          orders: {
            least_free: ranked(['operator:team-a', id(1)]),
            usable_again: ranked([id(1), 'operator:team-a']),
          },
          sections: [
            section('workspace', [part(id(1), 40), part('operator:team-a', 0)], {
              headline: headline(20, 2, NOW - 60_000),
              counted: 2,
              usable: 1,
              next_release: iso(NOW + 3600_000),
            }),
          ],
          preview: preview(
            NOW,
            [
              {
                category: 'workspace',
                provider: 'claude',
                values: [20, 70, 100],
                milestones: [
                  { mark: 50, at: iso(NOW + 3600_000) },
                  { mark: 75, at: iso(NOW + 7 * DAY) },
                  { mark: 100, at: null },
                ],
              },
            ],
            [NOW, NOW + 3600_000, NOW + 7 * DAY],
          ),
          history: {
            since: iso(NOW - 3600_000),
            until: iso(NOW + 300_000),
            step: 1800,
            x: [iso(NOW - 3600_000), iso(NOW - 1800_000)],
            lines: [{ category: 'workspace', provider: 'claude', values: [null, 20] }],
          },
        },
      ),
      variant(NOW, []),
    );

  /** A copy of the good answer to break (any shape: the parser sees the hub's JSON). */
  const copy = () => JSON.parse(JSON.stringify(good()));

  it('reads every figure of a good answer', () => {
    // a malformed item of an order is left out, a repeated key keeps its first rank (no answer the hub sends: these
    // items are added to its answer only here, for the parser)
    const body = copy();
    body.general.orders.usable_again.push(
      { key: id(1), rank: 3 },
      { key: 5, rank: 1 },
      { key: 'x', rank: -1 },
      { key: 'y', rank: 1.5 },
      'x',
    );
    const found = parseSummary(body);
    expect(found.at).toBe(NOW);
    expect(found.fable!.accounts).toEqual([]);
    const general = found.general!;
    expect(general.accounts[0]).toEqual({
      key: id(1),
      source: 'record',
      category: 'workspace',
      provider: 'claude',
      verdict: 'verified',
      measuredAt: NOW - 60_000,
      unreadable: false,
      failure: null,
      state: 'usable',
      release: null,
      figure: { freePercent: 40, usable: true, at: NOW + DAY },
      // ordered as the page shows windows: 5 hours, week, per model
      factors: [
        { window: 'five_hour', usedPercent: 20, resetsAt: NOW - 1, free: 100, reset: true, binds: true },
        { window: 'seven_day', usedPercent: 50, resetsAt: NOW + DAY, free: 50, reset: false, binds: true },
      ],
      uncounted: [{ window: 'weekly:opus', usedPercent: 70, resetsAt: null }],
      entry: null,
      // only the second agent program's own login carries one
      program: null,
      byFile: false,
    });
    expect(general.accounts[1]).toMatchObject({
      key: 'operator:team-a',
      source: 'operator',
      release: NOW + 3600_000,
      entry: { label: 'team-a', state: 'exhausted', usedPercent: 100, fetchedAt: NOW },
      byFile: true,
    });
    // a key that is no text is left out of an order
    expect(general.orders).toEqual({
      leastFree: new Map([
        ['operator:team-a', 0],
        [id(1), 1],
      ]),
      usableAgain: new Map([
        [id(1), 0],
        ['operator:team-a', 1],
      ]),
    });
    expect(general.sections).toEqual([
      {
        category: 'workspace',
        headline: { freePercent: 20, accounts: 2, measuredAt: NOW - 60_000 },
        unreadable: 0,
        counted: 2,
        viewOnly: 0,
        unverifiable: 0,
        usable: 1,
        nextRelease: NOW + 3600_000,
        total: 2,
        asking: 0,
        leftOut: { unverifiable: 0, failed: 0, unreadable: 0, 'no-figure': 0 },
        parts: [
          { key: id(1), freePercent: 40, left: null },
          { key: 'operator:team-a', freePercent: 0, left: null },
        ],
        groups: [expect.objectContaining({ provider: 'claude', counted: 2 })],
      },
    ]);
    expect(general.preview).toEqual({
      from: NOW,
      to: NOW + 7 * DAY,
      x: [NOW, NOW + 3600_000, NOW + 7 * DAY],
      lines: new Map([['workspace:claude', [20, 70, 100]]]),
      milestones: new Map([
        [
          'workspace:claude',
          [
            { mark: 50, at: NOW + 3600_000 },
            { mark: 75, at: NOW + 7 * DAY },
            { mark: 100, at: null },
          ],
        ],
      ]),
      // an answer without `held` (an older hub) names none
      held: new Map([['workspace:claude', []]]),
    });
    // the course as chart data: x the start of each step in Unix seconds
    expect(general.history).toEqual({
      x: [(NOW - 3600_000) / 1000, (NOW - 1800_000) / 1000],
      series: [{ metric: 'workspace:claude', values: [null, 20] }],
    });
  });

  it("reads every valid answer of the contract's fixtures whole and refuses one without its orders", () => {
    const dir = join(import.meta.dirname, '../../../../contracts/fixtures/api/subscriptions-summary.response');
    const read = (path: string): unknown => JSON.parse(readFileSync(join(dir, path), 'utf8'));
    for (const name of readdirSync(join(dir, 'valid'))) {
      const body = read(`valid/${name}`) as { general: { subscriptions: unknown[] } | null };
      if (body.general === null) continue; // an answer that only names its order (SUB-SUMMARY-ORDER) holds no figures
      // nothing of a valid answer is left out
      expect(parseSummary(body).general!.accounts, name).toHaveLength(body.general.subscriptions.length);
    }
    expect(codeOf(() => parseSummary(read('invalid/missing-orders.json')))).toBe('unavailable');
  });

  it('refuses an answer without its parts', () => {
    const broken = (change: (body: ReturnType<typeof copy>) => void) => {
      const body = copy();
      change(body);
      return codeOf(() => parseSummary(body));
    };
    expect(codeOf(() => parseSummary(null))).toBe('unavailable');
    expect(broken((body) => (body.at = 'soon'))).toBe('unavailable');
    expect(broken((body) => (body.general = 'x'))).toBe('unavailable');
    expect(broken((body) => (body.fable.orders = null))).toBe('unavailable');
    expect(broken((body) => (body.general.subscriptions = {}))).toBe('unavailable');
    expect(broken((body) => (body.general.orders.least_free = 'x'))).toBe('unavailable');
    expect(broken((body) => (body.general.sections = null))).toBe('unavailable');
    expect(broken((body) => (body.general.preview = null))).toBe('unavailable');
    expect(broken((body) => (body.general.preview.from = 'x'))).toBe('unavailable');
    expect(broken((body) => (body.general.preview.to = null))).toBe('unavailable');
    expect(broken((body) => (body.general.preview.x = 'x'))).toBe('unavailable');
    expect(broken((body) => (body.general.preview.x = ['soon']))).toBe('unavailable');
    expect(broken((body) => (body.general.preview.lines = null))).toBe('unavailable');
    expect(broken((body) => (body.general.history = 'x'))).toBe('unavailable');
    expect(broken((body) => (body.general.history.x = [5]))).toBe('unavailable');
    expect(broken((body) => (body.general.history.lines = null))).toBe('unavailable');
    expect(broken((body) => (body.general.sections[0].subscriptions = 'x'))).toBe('none');
  });

  it('leaves a malformed line of the preview or the course out', () => {
    const body = copy();
    const good_ = body.general.preview.lines[0];
    body.general.preview.lines = [
      'x',
      { ...good_, category: 'other' },
      { ...good_, provider: 'Claude' },
      { ...good_, values: 'x' },
      { ...good_, values: [1, 2] },
      { ...good_, values: [1, 2, 101] },
      { ...good_, milestones: 'x' },
      { ...good_, milestones: [] },
      { ...good_, milestones: [good_.milestones[1], good_.milestones[0], good_.milestones[2]] },
      { ...good_, milestones: ['x', good_.milestones[1], good_.milestones[2]] },
      { ...good_, milestones: [{ mark: 50, at: 'soon' }, good_.milestones[1], good_.milestones[2]] },
      // a line without a figure in the whole preview has no milestones
      { ...good_, provider: 'openai', values: [null, null, null], milestones: null },
    ];
    const line = body.general.history.lines[0];
    body.general.history.lines = [
      'x',
      { ...line, category: 5 },
      { ...line, provider: 'x y' },
      { ...line, values: [1] },
      { ...line, provider: 'openai' },
    ];
    const found = parseSummary(body).general!;
    expect([...found.preview.lines.keys()]).toEqual(['workspace:openai']);
    expect(found.preview.milestones.get('workspace:openai')).toBeNull();
    expect(found.history!.series.map((series) => series.metric)).toEqual(['workspace:openai']);
  });

  it('reads the subscriptions of a line that do not recover, leaving a malformed part out', () => {
    const body = copy();
    body.general.preview.lines[0].held = [
      { reason: 'blocked', count: 3 },
      { reason: 'unknown_release', count: 1 },
      { reason: 'tired', count: 2 },
      { reason: 'blocked', count: 0 },
      { reason: 'blocked', count: 1.5 },
      'x',
    ];
    expect(parseSummary(body).general!.preview.held.get('workspace:claude')).toEqual([
      { reason: 'blocked', count: 3 },
      { reason: 'unknown_release', count: 1 },
    ]);
    body.general.preview.lines[0].held = 'x';
    expect(parseSummary(body).general!.preview.held.get('workspace:claude')).toEqual([]);
  });

  it('reads the held subscriptions with and without the keys the hub names (the page lists them by their need)', () => {
    // the good answer with its token file refused by the provider (state `blocked`), as the hub sends it: not usable
    // without a release (`other`, 0 %), no next release; it counts at now and leaves the line just after now (the
    // usable one alone, 40 %, 100 % after its week resets), named in `held` by its key
    const body = copy();
    const file = body.general.subscriptions.find((found: { key: string }) => found.key === 'operator:team-a');
    Object.assign(file, {
      state: 'other',
      release: null,
      figure: figure(0, false, null),
      entry: entry('team-a', { state: 'blocked', used_percent: 100, fetched_at: iso(NOW) }),
    });
    for (const totals_ of [body.general.sections[0], body.general.sections[0].groups[0]]) totals_.next_release = null;
    const held = { reason: 'blocked', count: 1, subscriptions: ['operator:team-a'] };
    const line = {
      category: 'workspace',
      provider: 'claude',
      values: [20, 40, 100, 100],
      milestones: [
        { mark: 50, at: iso(NOW + DAY) },
        { mark: 75, at: iso(NOW + DAY) },
        { mark: 100, at: iso(NOW + DAY) },
      ],
      held: [held],
    };
    body.general.preview = preview(NOW, [line], [NOW, NOW + 1, NOW + DAY, NOW + 7 * DAY]);
    // the chart's preview of a range of 7 days: the same
    body.general.ahead = structuredClone(body.general.preview);
    assertHubAnswer(body);
    const found = parseSummary(body).general!;
    expect(found.preview.held.get('workspace:claude')).toEqual([{ reason: 'blocked', count: 1 }]);
    expect(found.ahead!.held.get('workspace:claude')).toEqual([{ reason: 'blocked', count: 1 }]);
    // an older hub names no keys
    body.general.preview.lines[0].held = [{ reason: 'blocked', count: 1 }];
    expect(parseSummary(body).general!.preview.held.get('workspace:claude')).toEqual([{ reason: 'blocked', count: 1 }]);
  });

  it('reads the keys of the subscriptions the hub names as asking the user to act, none from an older hub', () => {
    const body = copy();
    // an older hub sends no `owner_requests`
    expect(parseSummary(body)).toMatchObject({ asking: null, requests: null });
    // the record whose need names a blocker (the token file can be read: it asks nobody)
    body.owner_requests = requests([id(1)]);
    assertHubAnswer(body);
    expect(parseSummary(body)).toMatchObject({ asking: [id(1)], requests: 1 });
    body.owner_requests = requests([]);
    expect(parseSummary(body)).toMatchObject({ asking: [], requests: 0 });
    // a malformed one names none: no object, no list, a count that is not their number, a key that is no text
    for (const value of [
      'x',
      { count: 0 },
      { count: 0, subscriptions: 'x' },
      { count: 2, subscriptions: [id(1)] },
      { count: 1, subscriptions: [5] },
    ]) {
      body.owner_requests = value;
      expect(parseSummary(body)).toMatchObject({ asking: null, requests: null });
    }
    // an answer of one variant (SUB-VARIANT) names them as well
    body.owner_requests = requests([id(1)]);
    body.fable = null;
    expect(parseSummary(body)).toMatchObject({ asking: [id(1)], fable: null });
  });

  it('leaves a malformed subscription out', () => {
    const good_ = account(id(1), {
      measured_at: iso(NOW),
      figure: figure(10, true, null),
      factors: [factor('five_hour', 90, null, 10)],
    });
    const file = account('operator:a', { source: 'operator', entry: entry('a') });
    const malformed: unknown[] = [
      'x',
      { ...good_, key: 5 },
      { ...good_, key: '' },
      { ...good_, source: 'file' },
      { ...good_, category: 'other' },
      { ...good_, provider: 'Claude' },
      { ...good_, verdict: 'maybe' },
      { ...good_, verdict: 5 },
      { ...good_, unreadable: 'no' },
      // `by_file` is required: an answer of an older hub without it is no figure to explain
      { ...good_, by_file: undefined },
      { ...good_, by_file: 'yes' },
      { ...good_, state: 'later' },
      { ...good_, measured_at: 'soon' },
      { ...good_, release: 5 },
      { ...good_, figure: 'x' },
      { ...good_, figure: { free_percent: 101, usable: true, at: null } },
      { ...good_, figure: { free_percent: 10, usable: 'yes', at: null } },
      { ...good_, figure: { free_percent: 10, usable: true, at: 'soon' } },
      { ...good_, factors: 'x' },
      { ...good_, uncounted: null },
      // a record has no entry; a token file needs one, of its own label
      { ...good_, entry: entry('a') },
      { ...file, entry: undefined },
      { ...file, entry: { label: '' } },
      { ...file, key: 'operator:b' },
    ];
    expect(malformed.map(parseAccount)).toEqual(malformed.map(() => null));
    expect(parseAccount(file)).toMatchObject({ key: 'operator:a', entry: { label: 'a' }, figure: null });
    expect(parseAccount({ ...good_, state: 'other' })?.state).toBe('other');
    expect(parseAccount({ ...good_, release: null, measured_at: null })).toMatchObject({
      release: null,
      measuredAt: null,
    });
  });

  it('reads why the newest measurement failed, without a reading and beside one', () => {
    const failure = (value: unknown, measured: string | null = null) =>
      parseAccount({ ...account(id(1)), measured_at: measured, failure: value })!.failure;
    expect(failure({ cause: 'rate_limited', at: iso(NOW) })).toEqual({ cause: 'rate_limited', at: NOW });
    expect(failure({ cause: 'no_device', at: null })).toEqual({ cause: 'no_device', at: null });
    // a cause this client does not know is kept, the page says the general sentence; an older hub names none
    expect(failure({ cause: 'later', at: null })).toEqual({ cause: 'later', at: null });
    expect(failure(undefined)).toBeNull();
    expect(failure({ cause: 'unnamed', at: null })).toEqual({ cause: 'unnamed', at: null });
    // beside a reading: the newest measurement after it failed, and the reading stays
    const both = { ...account(id(1)), measured_at: iso(NOW - 1000), failure: { cause: 'unreachable', at: iso(NOW) } };
    expect(parseAccount(both)).toMatchObject({ measuredAt: NOW - 1000, failure: { cause: 'unreachable', at: NOW } });
    expect(failure(null, iso(NOW))).toBeNull();
  });

  it('leaves a malformed factor or window out', () => {
    const found = parseAccount(
      account(id(1), {
        factors: [
          'x',
          { ...factor('five_hour', 10, null, 90), window: 5 },
          { ...factor('five_hour', 10, null, 90), window: 'monthly' },
          { ...factor('five_hour', 10, null, 90), used_percent: -1 },
          { ...factor('five_hour', 10, null, 90), used_percent: 'x' },
          { ...factor('five_hour', 10, null, 90), used_percent: Infinity },
          { ...factor('five_hour', 10, null, 90), resets_at: 'soon' },
          { ...factor('five_hour', 10, null, 90), free: 120 },
          { ...factor('five_hour', 10, null, 90), reset: 'no' },
          { ...factor('five_hour', 10, null, 90), binds: null },
          // more than 100 % used is kept as measured
          factor('weekly:Fable', 130, NOW, 0, { binds: false }),
          factor('fullest', 10, null, 90),
        ],
        uncounted: ['x', window('weekly:sonnet', 1), { ...window('x', 1), window: 'daily' }],
      }),
    )!;
    expect(found.factors).toEqual([
      { window: 'fullest', usedPercent: 10, resetsAt: null, free: 90, reset: false, binds: true },
      { window: 'weekly:Fable', usedPercent: 130, resetsAt: NOW, free: 0, reset: false, binds: false },
    ]);
    expect(found.uncounted).toEqual([{ window: 'weekly:sonnet', usedPercent: 1, resetsAt: null }]);
  });

  it('leaves malformed totals, parts, groups and sections out', () => {
    const good_ = totals([part(id(1), 40)], { headline: headline(40, 1, NOW), counted: 1, usable: 1 });
    const malformed: unknown[] = [
      'x',
      { ...good_, subscriptions: 'x' },
      { ...good_, headline: 'x' },
      { ...good_, headline: { ...headline(40, 1, NOW), accounts: 0 } },
      { ...good_, headline: { ...headline(40, 1, NOW), accounts: 1.5 } },
      { ...good_, headline: { ...headline(40, 1, NOW), free_percent: -1 } },
      { ...good_, headline: { ...headline(40, 1, NOW), measured_at: null } },
      { ...good_, next_release: 'soon' },
      { ...good_, counted: -1 },
      { ...good_, usable: 'x' },
      { ...good_, view_only: 0.5 },
    ];
    expect(malformed.map(parseTotals)).toEqual(malformed.map(() => null));
    // the counts of SUB-OVERVIEW-COUNTS: absent from an older hub, and one that is no count is not known either
    expect(parseTotals(good_)).toMatchObject({ total: 1, asking: 0, leftOut: { failed: 0 } });
    // an older hub's word for a failed measurement
    const older = { unverifiable: 0, unmeasured: 3, unreadable: 0, 'no-figure': 0 };
    expect(parseTotals({ ...good_, left_out: older })).toMatchObject({ leftOut: { failed: 3 } });
    for (const unknown of [undefined, 'x', -1, 0.5])
      expect(parseTotals({ ...good_, total: unknown, asking: unknown, left_out: { failed: unknown } })).toMatchObject({
        total: null,
        asking: null,
        leftOut: null,
        counted: 1,
      });
    expect(
      parseTotals({
        ...good_,
        subscriptions: [
          'x',
          part('k', 10),
          { key: 5, free_percent: 1, left: null },
          part('k2', null),
          part('k3', 10, 'failed'),
          // an older hub's word for a failed measurement
          part('k6', null, 'unmeasured'),
          part('k7', null, 'failed'),
          part('k4', null, 'later'),
          part('k5', null, 'no-figure'),
        ],
      })!.parts,
    ).toEqual([
      { key: 'k', freePercent: 10, left: null },
      { key: 'k6', freePercent: null, left: 'failed' },
      { key: 'k7', freePercent: null, left: 'failed' },
      { key: 'k5', freePercent: null, left: 'no-figure' },
    ]);
    const body = copy();
    const sec = body.general.sections[0];
    body.general.sections = [
      'x',
      { ...sec, counted: 'x' },
      { ...sec, category: 'other' },
      { ...sec, groups: 'x' },
      // no provider left: no section
      { ...sec, groups: ['x', { ...sec.groups[0], provider: 5 }] },
      { ...sec, category: 'view', groups: [{ ...sec.groups[0], counted: 'x' }, sec.groups[0]] },
    ];
    const found = parseSummary(body).general!;
    expect(found.sections.map((found_) => [found_.category, found_.groups.length])).toEqual([['view', 1]]);
  });
});

describe('what the page shows', () => {
  // kept as it was, no answer the hub sends (`unchecked`): figures without a reading; its tests read the join and the
  // orders, written before the check of `answer`
  const general = (): Variant =>
    parseSummary(
      unchecked(
        NOW,
        variant(
          NOW,
          [
            account(id(1), { figure: figure(70, true) }),
            account(id(2), { figure: figure(10, true) }),
            account(id(3)),
            account('operator:zed', {
              source: 'operator',
              figure: figure(0, false, NOW + 60_000),
              entry: entry('zed'),
            }),
            account(id(9)),
          ],
          {
            orders: {
              // the used-up ones share rank 0 of least free, the usable ones rank 0 of usable again
              least_free: ranked([['operator:zed', id(2)], id(1), id(3)]),
              usable_again: ranked([[id(2), id(1)], 'operator:zed', id(3)]),
            },
          },
        ),
      ),
    ).general!;
  const rows = [
    row(id(3), { name: 'Beta' }),
    row(id(1), { name: 'alpha' }),
    row(id(2), { primary: true, name: 'Own' }),
    // a row the summary does not name yet
    row(id(8), { name: 'New' }),
  ];

  it('joins the rows with the figures by key, a token file from its entry, in the order of the hub', () => {
    const found = entries(rows, general());
    // a key the browser did not list (yet) is left out, as is a row the hub did not count (yet)
    expect([...found.keys()]).toEqual([id(1), id(2), id(3), 'operator:zed']);
    expect(found.get(id(1))!.row.name).toBe('alpha');
    expect(found.get(id(1))!.account.figure).toEqual({ freePercent: 70, usable: true, at: null });
    expect(found.get('operator:zed')!.row).toMatchObject({ key: 'operator:zed', source: 'operator', name: 'zed' });
  });

  it('gives every one with a refused reading its need, also when the list was read before the refusal', () => {
    const read = iso(NOW - 60_000);
    const refused = { measured_at: read, unreadable: true, state: 'other' };
    const listed = { cause: 'token_expired', blocker: 'human_check', since: NOW - 120_000 };
    const general = parseSummary(
      answer(
        NOW,
        variant(NOW, [
          account(id(1), refused),
          account(id(2), refused),
          account(id(3), { ...refused, state: null }),
          account(id(4), { measured_at: read, state: 'usable' }),
          account(id(5), { ...refused, source: 'shared' }),
        ]),
      ),
    ).general!;
    const found = entries(
      [
        row(id(1)),
        row(id(2), { status: 'check_needed', need: listed }),
        row(id(3), { status: 'unverifiable', code: 'header_invalid' }),
        row(id(4)),
        row(id(5), { source: 'shared', status: 'measured' }),
      ],
      general,
    );
    const shown = (n: number) => [found.get(id(n))!.row.status, found.get(id(n))!.row.need];
    const need = { cause: 'unreadable', blocker: 'manual', since: NOW - 60_000 };
    expect(shown(1)).toEqual(['login_needed', need]);
    expect(shown(5)).toEqual(['login_needed', need]);
    // the need the list names stays, one that does not verify says nothing else, and one that was read needs nothing
    expect(shown(2)).toEqual(['check_needed', listed]);
    expect(shown(3)).toEqual(['unverifiable', null]);
    expect(shown(4)).toEqual(['logged_in', null]);
    // robustness only, no answer the hub sends: a refusal without its time gives no time to name
    const timeless = { ...general, accounts: [{ ...general.accounts[0]!, measuredAt: null }] };
    expect(entries([row(id(1))], timeless).get(id(1))!.row.need).toBeNull();
  });

  it('sorts by name, or by the rank of the hub and within one rank by name; it never leaves one out', () => {
    const variant_ = general();
    const found = entries(rows, variant_);
    const keys = [id(3), 'operator:zed', id(1), id(2), id(7)];
    const order = (name: 'name' | 'least-free' | 'usable-again') =>
      sorted(found, keys, name, variant_.orders).map((entry_) => entry_.row.key);
    // alphabetical: the own subscription first, then by the name in lower case (a token file by its label)
    expect(order('name')).toEqual([id(2), id(1), id(3), 'operator:zed']);
    // rank 0 of least free holds the own one and zed: the own one first
    expect(order('least-free')).toEqual([id(2), 'operator:zed', id(1), id(3)]);
    expect(order('usable-again')).toEqual([id(2), id(1), 'operator:zed', id(3)]);
    // a key without a rank comes last, alphabetical among them
    const partial = { leastFree: new Map([[id(1), 0]]), usableAgain: new Map<string, number>() };
    expect(sorted(found, keys, 'least-free', partial).map((entry_) => entry_.row.key)).toEqual([
      id(1),
      id(2),
      id(3),
      'operator:zed',
    ]);
    // the same name in another case: by key
    const twins = entries([row(id(2), { name: 'Same' }), row(id(1), { name: 'same' })], variant_);
    expect(sorted(twins, [id(2), id(1)], 'name', partial).map((entry_) => entry_.row.key)).toEqual([id(1), id(2)]);
  });

  it('names a subscription for "alphabetical" as the tool does: code points, the key where no own name counts', () => {
    const variant_ = parseSummary(
      answer(
        NOW,
        variant(
          NOW,
          [1, 2, 3, 9].map((n) => account(id(n))),
        ),
      ),
    ).general!;
    const order = (rows_: SubscriptionRow[]) =>
      sorted(
        entries(rows_, variant_),
        rows_.map((found) => found.key),
        'name',
        variant_.orders,
      ).map((entry_) => entry_.row.key);
    // code point order, never the locale's: "é" comes after "f"
    expect(order([row(id(1), { name: 'éa' }), row(id(2), { name: 'fa' })])).toEqual([id(2), id(1)]);
    // code points, never UTF-16 code units: "ｶ" (U+FF76) before "😀" (U+1F600, the code units D83D DE00 before FF76)
    expect(order([row(id(1), { name: '😀' }), row(id(2), { name: 'ｶ' })])).toEqual([id(2), id(1)]);
    // a name that starts like a longer one comes first
    expect(order([row(id(1), { name: 'ab' }), row(id(2), { name: 'a' })])).toEqual([id(2), id(1)]);
    // a record that does not verify or was not loaded sorts by its key, whatever name it carries; one without a name too
    expect(
      order([
        row(id(1), { name: '0' }),
        row(id(2), { name: 'a', status: 'unverifiable', code: 'header_invalid' }),
        row(id(3), { name: 'b', status: 'measured', code: 'forbidden' }),
        row(id(9)),
      ]),
    ).toEqual([id(1), id(2), id(3), id(9)]);
  });

  it('adds the token files of the summary to the records for "Needs your decision"', () => {
    const records = [row(id(1))];
    expect(withFiles(records, null)).toEqual(records);
    const summary = parseSummary(
      answer(
        NOW,
        variant(NOW, [
          account(id(1)),
          account('operator:x', { source: 'operator', entry: entry('x', { readable: false }) }),
        ]),
      ),
    );
    expect(withFiles(records, summary).map((found) => [found.key, found.status])).toEqual([
      [id(1), 'logged_in'],
      ['operator:x', 'login_needed'],
    ]);
  });

  // the user's own login of the second agent program, as the hub names it while `multi_agent` is on
  const PROGRAM = id(40);
  const refused = { cause: 'provider_refused', blocker: 'manual', since: iso(NOW - 60_000) };
  const programAccount = (need: unknown = null, overrides: Record<string, unknown> = {}) =>
    account(PROGRAM, {
      source: 'program',
      provider: 'openai',
      measured_at: iso(NOW - 60_000),
      state: 'usable',
      figure: figure(48, true, NOW + 3600_000),
      program: { need },
      ...overrides,
    });

  it("joins the second program's login from the summary itself, as a token file from its entry", () => {
    const found = parseSummary(answer(NOW, variant(NOW, [account(id(1)), programAccount()])));
    const [, program] = found.general!.accounts;
    expect(program).toMatchObject({
      key: PROGRAM,
      source: 'program',
      provider: 'openai',
      entry: null,
      program: { key: PROGRAM, provider: 'openai', measuredAt: NOW - 60_000, unreadable: false, need: null },
    });
    // a record has no `program`
    expect(found.general!.accounts[0]!.program).toBeNull();
    const joined = entries([row(id(1))], found.general!);
    expect([...joined.keys()]).toEqual([id(1), PROGRAM]);
    // its row is the summary's: its own subscription, by its provider, nothing only a record holds
    expect(joined.get(PROGRAM)!.row).toEqual({
      key: PROGRAM,
      provider: 'openai',
      source: 'program',
      primary: false,
      name: null,
      note: null,
      // the summary alone names no address: it is opened from the owner's record afterwards (`loadSummary`)
      email: null,
      status: 'measured',
      code: null,
      use: 'own',
      state: null,
      reading: { fetchedAt: NOW - 60_000, deviceId: null, unreadable: false, windows: [] },
      changedAt: null,
      need: null,
      mailbox: false,
    });
    // once its record is opened the row names its address
    const login = program!.program!;
    expect(programRow({ ...login, address: 'own-gpt@example.com' }).email).toBe('own-gpt@example.com');
    // before its first reading it has none
    const unread = parseSummary(
      answer(NOW, variant(NOW, [programAccount(null, { measured_at: null, state: null, figure: null })])),
    );
    expect(entries([], unread.general!).get(PROGRAM)!.row.reading).toBeNull();
  });

  it('shows a login of the second program the hub does not verify as not verifiable and nothing else', () => {
    // the hub's verdict (the rule of the first program's records): no state, no figure, no need
    const found = parseSummary(
      answer(NOW, variant(NOW, [programAccount(null, { verdict: 'unverifiable', state: null, figure: null })])),
    );
    const login = found.general!.accounts[0]!.program!;
    expect(login.verified).toBe(false);
    const shown = entries([], found.general!).get(PROGRAM)!.row;
    expect(shown).toMatchObject({ source: 'program', status: 'unverifiable', use: null, need: null });
    // a need is never shown for it, whatever it is handed
    expect(programRow({ ...login, need: { cause: 'unreadable', blocker: 'manual', since: NOW } }).need).toBeNull();
  });

  it('asks for the second program\'s login by the hub\'s need, also on "Needs your decision"', () => {
    const summary = parseSummary(
      asked(
        NOW,
        [PROGRAM],
        variant(NOW, [account(id(1)), programAccount(refused, { state: 'exhausted', figure: figure(0, false) })]),
      ),
    );
    const found = withFiles([row(id(1))], summary);
    expect(found.map((item) => [item.key, item.source, item.status])).toEqual([
      [id(1), 'record', 'logged_in'],
      [PROGRAM, 'program', 'login_needed'],
    ]);
    expect(found[1]!.need).toEqual({ cause: 'provider_refused', blocker: 'manual', since: NOW - 60_000 });
  });

  const reported = ['token_expiring', 'token_expired', 'token_refused', 'renewal_failed'];
  it.each(reported)("shows %s of the second program's login as of a record", (cause) => {
    const need = { cause, blocker: 'manual', since: iso(NOW - 60_000) };
    const summary = parseSummary(asked(NOW, [PROGRAM], variant(NOW, [account(id(1)), programAccount(need)])));
    const [, found] = withFiles([row(id(1))], summary);
    expect([found!.key, found!.status]).toEqual([PROGRAM, 'login_needed']);
    expect(found!.need).toEqual({ cause, blocker: 'manual', since: NOW - 60_000 });
  });

  it('leaves a malformed login of the second program out, and a `program` of any other subscription', () => {
    const parse = (value: unknown) => parseAccount(value);
    expect(parse(programAccount())).not.toBeNull();
    // without its `program`, or with a need the hub never names
    expect(parse({ ...programAccount(), program: undefined })).toBeNull();
    expect(parse(programAccount(undefined, { program: 'x' }))).toBeNull();
    expect(parse(programAccount(undefined, { program: {} }))).toBeNull();
    expect(parse(programAccount({ cause: 'weather', blocker: 'manual', since: iso(NOW) }))).toBeNull();
    // a record or a token file never carries one
    expect(parse(account(id(1), { program: { need: null } }))).toBeNull();
  });

  it('continues the course by the preview on the same time axis', () => {
    const chart = {
      x: [(NOW - 600_000) / 1000, (NOW - 300_000) / 1000, NOW / 1000],
      series: [
        { metric: 'workspace:claude', values: [10, 20, 30] },
        { metric: 'view:claude', values: [null, 5, 6] },
      ],
    };
    const ahead = {
      from: NOW,
      to: NOW + 7 * DAY,
      x: [NOW, NOW + DAY],
      lines: new Map([['workspace:claude', [40, 100]]]),
      milestones: new Map(),
      held: new Map(),
    };
    expect(withPreview(chart, ahead)).toEqual({
      x: [(NOW - 600_000) / 1000, (NOW - 300_000) / 1000, NOW / 1000, (NOW + DAY) / 1000],
      series: [
        { metric: 'workspace:claude', values: [10, 20, 40, 100] },
        // a line the preview does not name has no foreseen value
        { metric: 'view:claude', values: [null, 5, null, null] },
      ],
    });
  });

  it('centres "now" on the axis of a preview as long as the range, from the step that holds the left end', () => {
    const minute = 60_000;
    // steps of 5 minutes from 17 minutes before now; the preview runs 10 minutes
    const chart = {
      x: [-17, -12, -7, -2].map((at) => (NOW + at * minute) / 1000),
      series: [{ metric: 'workspace:claude', values: [1, 2, 3, 4] }],
    };
    const ahead = {
      from: NOW,
      to: NOW + 10 * minute,
      x: [NOW, NOW + 10 * minute],
      lines: new Map([['workspace:claude', [5, 6]]]),
      milestones: new Map(),
      held: new Map(),
    };
    expect(centred(ahead)).toEqual([(NOW - 10 * minute) / 1000, (NOW + 10 * minute) / 1000]);
    // the step at -12 holds the left end (-10); the one before it is left out
    expect(withPreview(chart, ahead)).toEqual({
      x: [-12, -7, -2, 0, 10].map((at) => (NOW + at * minute) / 1000),
      series: [{ metric: 'workspace:claude', values: [2, 3, 4, 5, 6] }],
    });
    // a course that starts inside the left half has no step at the left end
    expect(withPreview({ x: chart.x.slice(2), series: [{ ...chart.series[0]!, values: [3, 4] }] }, ahead).x).toEqual(
      [-7, -2, 0, 10].map((at) => (NOW + at * minute) / 1000),
    );
    // without the preview: the course without its lead step
    expect(withoutLead(chart)).toEqual({
      x: chart.x.slice(1),
      series: [{ metric: 'workspace:claude', values: [2, 3, 4] }],
    });
  });
});
