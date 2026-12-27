// Answers of the hub's `GET /v1/me/subscriptions/summary` (contracts/api/subscriptions-summary.response.json) for the
// tests of the web client: every figure is written out as the hub would give it – the tests check that the page shows
// exactly these values and computes none of its own.
import { expect } from 'vitest';

type Json = Record<string, unknown>;

export const SUMMARY = 'GET /v1/me/subscriptions/summary';

export const iso = (at: number): string => new Date(at).toISOString();
const maybe = (at: number | null): string | null => (at === null ? null : iso(at));

/** The one figure of a subscription. */
export const figure = (free: number, usable: boolean, at: number | null = null): Json => ({
  free_percent: free,
  usable,
  at: maybe(at),
});

/** A counted window as a factor. */
export const factor = (
  window: string,
  used: number,
  resets: number | null,
  free: number,
  options: { readonly reset?: boolean; readonly binds?: boolean } = {},
): Json => ({
  window,
  used_percent: used,
  resets_at: maybe(resets),
  free,
  reset: options.reset ?? false,
  binds: options.binds ?? true,
});

/** A window that is no factor. */
export const window = (name: string, used: number, resets: number | null = null): Json => ({
  window: name,
  used_percent: used,
  resets_at: maybe(resets),
});

/** The hub's failure of a measurement no device reported (`outcomes`): what a row without a reading carries here. */
export const NO_DEVICE: Json = { cause: 'no_device', at: null };

/** One subscription: a verified record of "DFX Workspace" without a reading, so with the failure of its measurement,
 *  unless `overrides` say otherwise; a token file is measured by its file (`by_file`). */
export const account = (key: string, overrides: Json = {}): Json => ({
  key,
  by_file: overrides.source === 'operator',
  source: 'record',
  category: 'workspace',
  provider: 'claude',
  verdict: 'verified',
  measured_at: null,
  unreadable: false,
  failure: (overrides.measured_at ?? null) === null ? NO_DEVICE : null,
  state: null,
  release: null,
  figure: null,
  factors: [],
  uncounted: [],
  ...overrides,
});

/** A token file's entry of `GET /v1/orgs/{org}/quotas`. */
export const entry = (label: string, overrides: Json = {}): Json => ({
  label,
  state: 'usable',
  readable: true,
  used_percent: null,
  resets_at: null,
  limited_at: null,
  until: null,
  fetched_at: null,
  ...overrides,
});

/** A subscription's part in a headline. */
export const part = (key: string, free: number | null, left: string | null = null): Json => ({
  key,
  free_percent: free,
  left,
});

/** `left_out` of the totals of `parts`: how many the headline leaves out per reason. */
const leftOut = (parts: readonly Json[]): Json =>
  Object.fromEntries(
    ['unverifiable', 'failed', 'unreadable', 'no-figure'].map((reason) => [
      reason,
      parts.filter((part) => part.left === reason).length,
    ]),
  );

/** Totals of `parts`: no headline, nothing counted unless `overrides` say otherwise; how many they are and how many
 *  the headline leaves out per reason (SUB-OVERVIEW-COUNTS), none of them asking the user (`asked` counts those). */
export const totals = (parts: readonly Json[], overrides: Json = {}): Json => ({
  headline: null,
  unreadable: 0,
  counted: 0,
  view_only: 0,
  unverifiable: 0,
  usable: 0,
  next_release: null,
  total: parts.length,
  asking: 0,
  left_out: leftOut(parts),
  subscriptions: parts,
  ...overrides,
});

/** A headline. */
export const headline = (free: number, accounts: number, measured: number): Json => ({
  free_percent: free,
  accounts,
  measured_at: iso(measured),
});

/** A category with one provider (Claude): the section and its one group with the same totals. */
export const section = (category: string, parts: readonly Json[], overrides: Json = {}): Json => ({
  category,
  ...totals(parts, overrides),
  groups: [{ provider: 'claude', ...totals(parts, overrides) }],
});

/** A preview from `at` over `length` ms (7 days by default) with `lines` (each `{category, provider, values,
 *  milestones}`, one value per point of `x`, by default now and the end). */
export const preview = (
  at: number,
  lines: readonly Json[] = [],
  x?: readonly number[],
  length = 7 * 86_400_000,
): Json => ({
  from: iso(at),
  to: iso(at + length),
  x: (x ?? [at, at + length]).map(iso),
  lines,
});

/** An order of the hub: `{key, rank}` per key, each key its own rank in the order given; a nested list is one rank
 *  shared by its keys. */
export const ranked = (keys: readonly (unknown | readonly unknown[])[]): Json[] =>
  keys.flatMap((found, rank) => (Array.isArray(found) ? found : [found]).map((key) => ({ key, rank })));

/** The sections the hub's `sections` and `totals` give for `rows` at `at`: one per category that has a row, in the
 *  hub's order, each with the parts of its rows as `_part` gives them and the totals computed from them. */
export function hubSections(at: number, rows: readonly Json[]): Json[] {
  return CATEGORIES.flatMap((category) => {
    const members = byProvider(rows.filter((row) => row.category === category));
    if (members.length === 0) return [];
    const { parts, ...all } = totalsOf(at, members);
    // one group per provider, each with the totals of its own rows (`groups`)
    const groups = providersOf(members).map((provider) => {
      const { parts: own, ...found } = totalsOf(
        at,
        members.filter((row) => String(row.provider) === provider),
      );
      return { provider, ...totals(own, found) };
    });
    return [{ ...section(category, parts, all), groups }];
  });
}

/** The providers of `rows`, by ID (`groups` of `summary.py`). */
const providersOf = (rows: readonly Json[]): string[] => [...new Set(rows.map((row) => String(row.provider)))].sort();

/** The rows of one category in the order of its section (`sections` of `summary.py`): grouped by provider (by ID),
 *  within a provider in the order of the rows. */
export const byProvider = (rows: readonly Json[]): Json[] =>
  providersOf(rows).flatMap((provider) => rows.filter((row) => String(row.provider) === provider));

/** The totals the hub's `totals` gives for the rows of one category at `at` (`_part` for every part). */
function totalsOf(at: number, members: readonly Json[]) {
  const parts = members.map((row) => ({ key: row.key, ...partOf(row) }));
  const figured = members.filter((_row, index) => parts[index]!.free_percent !== null);
  const free = parts.flatMap((part) => (part.free_percent === null ? [] : [part.free_percent]));
  const counted = members.filter((row) => row.category !== 'view' && row.verdict === 'verified');
  const releases = counted
    .filter((row) => row.state === 'exhausted' && row.release !== null && Date.parse(String(row.release)) > at)
    .map((row) => String(row.release))
    .sort();
  return {
    parts,
    headline:
      free.length === 0
        ? null
        : {
            free_percent: free.reduce((sum, value) => sum + value, 0) / free.length,
            accounts: free.length,
            measured_at: figured.map((row) => String(row.measured_at)).sort()[0],
          },
    unreadable: counted.filter((row) => row.measured_at !== null && row.unreadable === true).length,
    counted: counted.length,
    view_only: members.filter((row) => row.category === 'view').length,
    unverifiable: members.filter((row) => row.verdict !== 'verified').length,
    usable: counted.filter((row) => row.state === 'usable').length,
    next_release: releases[0] ?? null,
  };
}

/** The orders of "Sorted by" the hub's `orders` gives for `rows` (`_ranks`): "least free" by the figure ascending, one
 *  without a figure last; "usable again" the usable ones first, then the ones not usable by the time they are usable
 *  again (soonest first, an unknown time after them), one without a figure last. Equal values share a rank. */
export function hubOrders(rows: readonly Json[]): { least_free: Json[]; usable_again: Json[] } {
  const ranks = (value: (figure: Json | null) => [number, number]) => {
    const keyed = rows.map((row) => ({ key: row.key, value: value((row.figure as Json | null) ?? null) }));
    const text = (found: [number, number]) => found.join(':');
    const values = [...new Map(keyed.map((found) => [text(found.value), found.value])).values()].sort(
      (a, b) => a[0] - b[0] || a[1] - b[1],
    );
    const rank = new Map(values.map((found, index) => [text(found), index]));
    return [...keyed]
      .sort((a, b) => rank.get(text(a.value))! - rank.get(text(b.value))!)
      .map((found) => ({ key: found.key, rank: rank.get(text(found.value))! }));
  };
  return {
    least_free: ranks((figure) => (figure === null ? [1, 0] : [0, figure.free_percent as number])),
    usable_again: ranks((figure) =>
      figure === null
        ? [3, 0]
        : figure.usable === true
          ? [0, 0]
          : figure.at === null
            ? [2, 0]
            : [1, Date.parse(String(figure.at))],
    ),
  };
}

/** The lines of a preview the hub's `lines_of` gives for `rows` (one per category and provider of the verified rows),
 *  for a preview in which no subscription recovers: each at the headline of its provider's group from now to the end
 *  (null without a figure), with the marks it reaches at once (`milestones`, null without a figure), and nothing held. */
export function hubLines(at: number, rows: readonly Json[]): Json[] {
  const sections = hubSections(at, rows);
  const verified = rows.filter((row) => row.verdict === 'verified');
  return CATEGORIES.flatMap((category) =>
    [...new Set(verified.filter((row) => row.category === category).map((row) => String(row.provider)))]
      .sort()
      .map((provider) => {
        const groups = sections.find((found) => found.category === category)?.groups as Json[] | undefined;
        const headline = groups?.find((group) => group.provider === provider)?.headline as Json | null | undefined;
        const value = (headline?.free_percent as number | undefined) ?? null;
        return {
          category,
          provider,
          values: [value, value],
          milestones:
            value === null ? null : [50, 75, 100].map((mark) => ({ mark, at: value >= mark ? iso(at) : null })),
          held: [],
        };
      }),
  );
}

/** A variant with the subscriptions of `subscriptions`: its orders of "Sorted by", its sections and the lines of its
 *  preview as the hub gives them for these rows (`hubOrders`, `hubSections`, `hubLines`) unless `overrides` name
 *  them. */
export const variant = (at: number, subscriptions: readonly Json[], overrides: Json = {}): Json => ({
  total: subscriptions.length,
  subscriptions,
  orders: hubOrders(subscriptions),
  sections: hubSections(at, subscriptions),
  preview: preview(at, hubLines(at, subscriptions)),
  ahead: null,
  history: null,
  ...overrides,
});

/** An answer as it stands, not checked: only for a stub that deliberately is no answer the hub sends (malformed input
 *  of a parser test, an older hub, robustness, or a world kept as it was), with a comment at the call that says why. */
export const unchecked = (at: number, general: Json, fable: Json = general): Json =>
  Object.defineProperty({ at: iso(at), general, fable }, UNCHECKED, { value: true, enumerable: false });

/** The mark of an answer built `unchecked` (not enumerable: the answer's JSON and its comparisons stay as they are). */
const UNCHECKED = Symbol('unchecked');

/** Whether `found` was built `unchecked`: a stub that says it is no answer the hub sends. */
export const isUnchecked = (found: unknown): boolean =>
  typeof found === 'object' && found !== null && (found as Record<symbol, unknown>)[UNCHECKED] === true;

/** The answer: `general`, and `fable` (the same unless given), checked as the hub sends it (`assertHubAnswer`). */
export const answer = (at: number, general: Json, fable: Json = general): Json => {
  const found = { at: iso(at), general, fable };
  assertHubAnswer(found);
  return found;
};

/** `owner_requests` of an answer: the keys of the subscriptions that ask the user to act, in the order of the hub's
 *  rows (own records, token files), and their number. */
export const requests = (keys: readonly string[]): Json => ({ count: keys.length, subscriptions: keys });

/** `variant` with the number of `keys` in each of its totals (`asking` of the hub's `totals`). */
const withAsking = (variant: Json, keys: readonly string[]): Json => {
  const counted = (totals: Json): Json => ({
    ...totals,
    asking: (totals.subscriptions as Json[]).filter((part) => keys.includes(String(part.key))).length,
  });
  return {
    ...variant,
    sections: (variant.sections as Json[]).map((section) => ({
      ...counted(section),
      groups: (section.groups as Json[]).map(counted),
    })),
  };
};

/** The answer as a hub before SUB-OVERVIEW-COUNTS sent it: without the counts of the totals and of the variants. */
export const withoutCounts = (found: Json): Json => {
  const drop = (value: unknown): unknown =>
    Array.isArray(value)
      ? value.map(drop)
      : typeof value === 'object' && value !== null
        ? Object.fromEntries(
            Object.entries(value)
              .filter(([name]) => !['total', 'asking', 'left_out'].includes(name))
              .map(([name, inner]) => [name, drop(inner)]),
          )
        : value;
  return drop(found) as Json;
};

/** The answer of a hub that names the subscriptions asking the user to act (`owner_requests`, `requests`) and counts
 *  them in its totals, checked against what the hub's order allows (`assertHubAnswer`). */
export const asked = (at: number, keys: readonly string[], general: Json, fable: Json = general): Json => {
  const found = {
    ...unchecked(at, withAsking(general, keys), withAsking(fable, keys)),
    owner_requests: requests(keys),
  };
  assertHubAnswer(found);
  return found;
};

/** The order of the hub's rows by source (`subscription_rows`): its own records, then the second agent program's own
 *  login, then the token files, then the subscriptions of other owners. */
const SOURCES = ['record', 'program', 'operator', 'shared'];

/** Whether `keys` are rows of `order`, each once, in its order. */
const inOrder = (keys: readonly string[], order: readonly string[]): boolean =>
  keys.every((key) => order.includes(key)) &&
  keys.every((key, index) => index === 0 || order.indexOf(keys[index - 1]!) < order.indexOf(key));

/** The categories in the hub's order (`CATEGORIES` of `summary.py`): "DFX Workspace" first. */
const CATEGORIES = ['workspace', 'view'];

/** A row's part in the headline of its category as the hub's `_part` gives it: why it is left out, else its figure. */
function partOf(row: Json): { left: string | null; free_percent: number | null } {
  if (row.verdict !== 'verified') return { left: 'unverifiable', free_percent: null };
  if (row.measured_at === null) return { left: 'failed', free_percent: null };
  if (row.unreadable === true) return { left: 'unreadable', free_percent: null };
  const figure = row.figure as Json | null;
  return figure === null
    ? { left: 'no-figure', free_percent: null }
    : { left: null, free_percent: figure.free_percent as number };
}

/** What the hub's `sections`, `totals`, `account_free`, `orders`, `_records`, `shared_rows` and `lines_of` allow in
 *  one variant (`assertHubAnswer`). */
function assertShape(variant: Json, at: number): void {
  const rows = variant.subscriptions as Json[];
  for (const row of rows) {
    // `account_free`: no figure without a reading, unless the hub names the subscription exhausted
    if (row.measured_at === null && row.state !== 'exhausted')
      expect(row.figure ?? null, `figure of ${String(row.key)} without a reading`).toBeNull();
    // `subscription_failure`: a row without a reading names the cause; beside a reading only a failure after it
    const failure = (row.failure ?? null) as Json | null;
    if (row.measured_at === null) expect(failure, `failure of ${String(row.key)} without a reading`).not.toBeNull();
    else if (failure !== null && failure.at !== null)
      expect(Date.parse(String(failure.at)), `failure of ${String(row.key)} after its reading`).toBeGreaterThan(
        Date.parse(String(row.measured_at)),
      );
    if (row.source !== 'operator' && row.verdict !== 'verified') {
      // `_records`, `shared_rows`: no state of one the hub does not verify, so no figure, and always "DFX Workspace"
      expect({ state: row.state, release: row.release, figure: row.figure }, `${String(row.key)} not verified`).toEqual(
        { state: null, release: null, figure: null },
      );
      expect(row.category, `category of ${String(row.key)} not verified`).toBe('workspace');
    }
    if (row.source === 'shared') expect(row.category, `category of the shared ${String(row.key)}`).toBe('workspace');
  }
  // `orders`: every row once in each order, its rank the one its figure gives
  const orders = variant.orders as Json;
  const expected = hubOrders(rows);
  for (const name of ['least_free', 'usable_again'] as const) {
    const given = orders[name] as Json[];
    expect(given.map((entry) => String(entry.key)).sort(), `the keys of the order ${name}`).toEqual(
      rows.map((row) => String(row.key)).sort(),
    );
    const ranks = (entries: Json[]) => new Map(entries.map((entry) => [String(entry.key), entry.rank]));
    expect(ranks(given), `the ranks of the order ${name}`).toEqual(ranks(expected[name] as Json[]));
  }
  for (const name of ['preview', 'ahead']) {
    const found = variant[name] as Json | null | undefined;
    if (found !== null && found !== undefined) expect(found.from, `${name} from the time of the answer`).toBe(iso(at));
  }
  const categories = CATEGORIES.filter((category) => rows.some((row) => row.category === category));
  const sections = variant.sections as Json[];
  expect(
    sections.map((section) => section.category),
    'a section for every category of the rows',
  ).toEqual(categories);
  for (const section of sections) {
    const members = byProvider(rows.filter((row) => row.category === section.category));
    const parts = members.map((row) => ({ key: row.key, ...partOf(row) }));
    const label = `section ${String(section.category)}`;
    expect(
      (section.subscriptions as Json[]).map((part) => ({
        key: part.key,
        left: part.left,
        free_percent: part.free_percent,
      })),
      `${label}: parts`,
    ).toEqual(parts);
    const figures = parts.flatMap((part) => (part.free_percent === null ? [] : [part.free_percent]));
    const headline = section.headline as Json | null;
    if (figures.length === 0) expect(headline, `${label}: headline`).toBeNull();
    else {
      expect(headline, `${label}: headline`).not.toBeNull();
      expect(headline!.free_percent as number, `${label}: headline`).toBeCloseTo(
        figures.reduce((sum, free) => sum + free, 0) / figures.length,
        6,
      );
      expect(headline!.accounts, `${label}: accounts of the headline`).toBe(figures.length);
    }
    const counted = members.filter((row) => row.category !== 'view' && row.verdict === 'verified');
    expect(section.counted, `${label}: counted`).toBe(counted.length);
    expect(section.usable, `${label}: usable`).toBe(counted.filter((row) => row.state === 'usable').length);
    const totals = totalsOf(at, members);
    for (const name of ['unreadable', 'view_only', 'unverifiable', 'next_release'] as const)
      expect(section[name], `${label}: ${name}`).toEqual(totals[name]);
    const groups = (section.groups as Json[] | undefined) ?? [];
    // SUB-OVERVIEW-COUNTS: how many it holds and how many its headline leaves out per reason, of every total that names
    // them (a hub before it names neither)
    for (const total of [section, ...groups]) {
      if (total.total === undefined) continue;
      const held = total.subscriptions as Json[];
      expect(total.total, `${label}: total`).toBe(held.length);
      expect(total.left_out, `${label}: left_out`).toEqual(leftOut(held));
    }
    for (const group of groups) {
      // one provider: its group is the section; several: each group the totals of its own rows (`groups`)
      if (groups.length === 1) {
        for (const name of ['headline', 'counted', 'usable', 'unreadable', 'view_only', 'unverifiable', 'next_release'])
          expect(group[name], `${label}: ${name} of its provider`).toEqual(section[name]);
        continue;
      }
      const own = totalsOf(
        at,
        members.filter((row) => String(row.provider) === String(group.provider)),
      );
      const provider = `${label}, provider ${String(group.provider)}`;
      for (const name of ['counted', 'usable', 'unreadable', 'view_only', 'unverifiable', 'next_release'] as const)
        expect(group[name], `${provider}: ${name}`).toEqual(own[name]);
      const found = group.headline as Json | null;
      if (own.headline === null) expect(found, `${provider}: headline`).toBeNull();
      else expect(found!.free_percent as number, `${provider}: headline`).toBeCloseTo(own.headline.free_percent, 6);
    }
  }
  // `lines_of`: one line for every category and provider of the verified rows, in the preview and in `ahead`
  const verified = rows.filter((row) => row.verdict === 'verified');
  const lines = CATEGORIES.flatMap((category) =>
    [...new Set(verified.filter((row) => row.category === category).map((row) => String(row.provider)))]
      .sort()
      .map((provider) => `${category}/${provider}`),
  );
  for (const name of ['preview', 'ahead']) {
    const found = variant[name] as Json | null | undefined;
    if (found === null || found === undefined) continue;
    expect(
      (found.lines as Json[]).map((line) => `${String(line.category)}/${String(line.provider)}`),
      `the lines of ${name}`,
    ).toEqual(lines);
  }
}

/**
 * What the hub allows in an answer (a stub of a test that this cannot pass is no answer the hub sends). In every
 * variant:
 * - the rows by source (`SOURCES`) and the token files by label (`subscription_rows`);
 * - no figure on a row without a reading unless it is exhausted (`account_free`);
 * - a failure with its cause on every row without a reading, and beside a reading only one after it
 *   (`subscription_failure`);
 * - a record or shared subscription the hub does not verify without state, release and figure, in "DFX Workspace"
 *   (`_records`, `shared_rows`), and a shared one always in "DFX Workspace";
 * - both orders of "Sorted by" name every row once, each with the rank its figure gives (`orders`, `_ranks`);
 * - a section for every category of the rows and none else (`sections`), its parts the rows of the category in their
 *   order as `_part` gives them, its headline the mean of the parts with a figure and their number (null without
 *   one), `counted` the verified rows that are not view only, `usable` the counted ones whose state is usable,
 *   `unreadable`, `view_only`, `unverifiable` and `next_release` as `totals` counts them, the same in its group;
 * - a line of the preview and of `ahead` for every category and provider of the verified rows (`lines_of`), both
 *   from the time of the answer (`preview`, `compute`);
 * - every list of `held` a subsequence of the rows whose part has a figure (`held_of`, `outlook`).
 * And `owner_requests` a subsequence of the rows (`owner_keys`), never a shared one, only verified records, and
 * `count` their number.
 *
 * Not checked here (the stubs follow them by hand): the values and milestones of a preview line and which rows
 * `outlook` holds; the factors and uncounted windows of a row as the reading gives them (`subscription`, `factors`);
 * the headline's `measured_at`; the category of a verified record (its sealed use); a token file's row from its entry
 * (`file_row`); `history`. Across answers: one answer carries one `owner_requests` for both variants (`compute`); a
 * world that serves another answer later shows a later instant, so it may name others.
 */
export function assertHubAnswer(found: Json): void {
  for (const variant of [found.general, found.fable] as (Json | null)[]) {
    if (variant === null) continue;
    assertShape(variant, Date.parse(String(found.at)));
    const rows = variant.subscriptions as Json[];
    const sources = rows.map((row) => SOURCES.indexOf(String(row.source)));
    expect(sources).toEqual([...sources].sort((a, b) => a - b));
    const files = rows.filter((row) => row.source === 'operator').map((row) => String(row.key));
    expect(files).toEqual([...files].sort());
    const order = rows.map((row) => String(row.key));
    const sections = variant.sections as Json[];
    for (const section of sections) {
      const parts = (section.subscriptions as Json[]).map((part) => String(part.key));
      // the rows of the category grouped by provider (`sections`)
      const grouped = byProvider(rows.filter((row) => row.category === section.category)).map((row) => String(row.key));
      expect(inOrder(parts, grouped), `parts of ${String(section.category)}`).toBe(true);
    }
    for (const line of ((variant.preview as Json).lines as Json[]) ?? []) {
      const parts = sections.find((section) => section.category === line.category)?.subscriptions as Json[] | undefined;
      const figured = new Set((parts ?? []).filter((part) => part.left === null).map((part) => String(part.key)));
      for (const item of (line.held as Json[] | undefined) ?? []) {
        const keys = (item.subscriptions as string[] | undefined) ?? [];
        expect(inOrder(keys, order) && keys.every((key) => figured.has(key)), `held ${String(item.reason)}`).toBe(true);
      }
    }
  }
  const requested = found.owner_requests as { count: number; subscriptions: string[] } | undefined;
  if (requested === undefined) return;
  const rows = (found.general ?? found.fable) as Json;
  const owned = (rows.subscriptions as Json[]).filter((row) => row.source !== 'shared').map((row) => String(row.key));
  expect(requested.count).toBe(requested.subscriptions.length);
  expect(inOrder(requested.subscriptions, owned), 'owner_requests').toBe(true);
  // `owner_keys` names only records the hub verifies (`verdict.py`)
  for (const row of rows.subscriptions as Json[])
    if (row.source === 'record' && requested.subscriptions.includes(String(row.key)))
      expect(row.verdict, `verdict of ${String(row.key)}`).toBe('verified');
}

export const LIST = 'GET /v1/me/subscriptions';

/** How a pair of a list and a summary came about: `instants` 2 for a summary read just before the list, when a device
 *  stored a need between both reads (the list names it, the summary not yet). */
export interface PairOptions {
  readonly instants?: 1 | 2;
}

/** The time of a list item's last change, null when it is no time (a stub of the page's robustness). */
const changed = (item: Json): number | null => {
  const at = Date.parse(String(item.updated_at));
  return Number.isNaN(at) ? null : at;
};

/**
 * The hub's order of the caller's own records (`owner_records`: newest change first, then the ID descending), which
 * `rows_for` keeps in the list and `_records`, `subscription_rows` and `owner_keys` keep in the summary: the list's
 * items are in that order, and so are the summary's rows of source `record` that the list names. An item whose
 * `updated_at` is no time (a stub of the page's robustness, never the hub's) is left out.
 */
export function assertRecordOrder(list: Json, found: Json): void {
  const items = (list.subscriptions as Json[]).filter((item) => changed(item) !== null);
  const hub = [...items]
    .sort((a, b) => changed(b)! - changed(a)! || (String(b.id) < String(a.id) ? -1 : 1))
    .map((item) => String(item.id));
  expect(
    items.map((item) => String(item.id)),
    'the list in the order of `owner_records`',
  ).toEqual(hub);
  for (const variant of [found.general, found.fable] as (Json | null | undefined)[]) {
    if (variant === null || variant === undefined || !Array.isArray(variant.subscriptions)) continue;
    const records = (variant.subscriptions as Json[])
      .filter((row) => row.source === 'record' && hub.includes(String(row.key)))
      .map((row) => String(row.key));
    expect(records, 'the records of the summary in the order of `owner_records`').toEqual(
      hub.filter((key) => records.includes(key)),
    );
  }
}

/**
 * What the hub's `need_of` allows for the items of a list of `GET /v1/me/subscriptions` on its own (for a test that
 * serves no summary beside it; `assertListPair` runs it too): a need `provider_refused` is the hub's own and has the
 * blocker `manual`; a need `unreadable` too, with an unreadable reading and `since` the first refusal, so never after
 * the `fetched_at` of that reading (ADR-1892 section 6f); and an item whose reading is unreadable always has a need -
 * the device's stored one, `provider_refused`, or else `unreadable`.
 */
export function assertListItems(list: Json): void {
  for (const item of list.subscriptions as Json[]) {
    const need = item.need as Json | null | undefined;
    const reading = (item.reading as Json | null | undefined) ?? null;
    if (reading?.unreadable === true)
      expect(need ?? null, `the need of ${String(item.id)} with an unreadable reading`).not.toBeNull();
    if (need?.cause === 'unreadable') {
      const label = `the need of ${String(item.id)} from its unreadable reading`;
      expect({ blocker: need.blocker, unreadable: reading?.unreadable }, label).toEqual({
        blocker: 'manual',
        unreadable: true,
      });
      expect(Date.parse(String(need.since)), label).toBeLessThanOrEqual(Date.parse(String(reading?.fetched_at)));
    }
    if (need?.cause === 'provider_refused') expect(need.blocker, `blocker of ${String(item.id)}`).toBe('manual');
  }
}

/**
 * What the hub's rules allow for a list of `GET /v1/me/subscriptions` beside the summary `found` (a stub of a test
 * that this cannot pass is no pair the hub sends):
 * - what the list allows on its own (`assertListItems`);
 * - the order of the own records in both (`assertRecordOrder`);
 * - a verified record with a reading and the need `provider_refused` is refused by its provider, so the summary shows
 *   it `exhausted` at 0 % (`usage_of` with the block), its release and the figure's `at` the one `blockedRelease`
 *   gives for its listed reading (`subscription_state` of `further_usage`/`own_usage` with a block without an end); the
 *   stubs keep no other limit - the primary record's device limit (`quota_limit`), which `own_release` adds with its
 *   own end - and such a stub fails this check; one the hub does not verify has no state;
 * - a verified record's `state` (`fable_state` in the variant `fable`) of the list, where the stub names one, is the
 *   summary row's: `usable` or `exhausted` (`other` with the need `unreadable`), with its release (`usage_of`);
 * - a record of the summary has the list's reading: `measured_at` its `fetched_at` (none without one), unless it takes
 *   a token file's reading (`by_file`, `subscription_rows`);
 * - a verified record of the summary is in `owner_requests` exactly when its item's need names a blocker (`owner_keys`
 *   over `need_of`; also a record the list does not name yet is named only with such a need). Two reads of two
 *   instants (`instants` 2) may differ one way only: a record whose need the list names that the summary, read before,
 *   does not name yet.
 * Not checked: the list item's `state` against its own windows and limits (`further_state`) beyond a refused record,
 * its windows against the row's factors, `duplicate` and `owner_id`.
 */
export function assertListPair(list: Json, found: Json, options: PairOptions = {}): void {
  assertListItems(list);
  assertRecordOrder(list, found);
  const items = list.subscriptions as Json[];
  const at = Date.parse(String(found.at));
  const variants = (['general', 'fable'] as const).flatMap((name) => {
    const variant = found[name] as Json | null | undefined;
    return variant === null || variant === undefined ? [] : [{ name, variant }];
  });
  const rowOf = (variant: Json, key: unknown) =>
    (variant.subscriptions as Json[]).find((candidate) => candidate.source === 'record' && candidate.key === key);
  const time = (value: unknown) => (value === null || value === undefined ? null : Date.parse(String(value)));
  for (const item of items) {
    const need = item.need as Json | null | undefined;
    const reading = (item.reading as Json | null | undefined) ?? null;
    for (const { name, variant } of variants) {
      const row = rowOf(variant, item.id);
      if (row === undefined || row.by_file === true) continue;
      expect(row.measured_at, `the reading of ${String(item.id)}`).toBe(reading === null ? null : reading.fetched_at);
      const state = item[name === 'fable' ? 'fable_state' : 'state'] as Json | null | undefined;
      if (row.verdict === 'verified' && state !== undefined && state !== null)
        expect(
          { state: row.state, release: time(row.release) },
          `the state of ${String(item.id)} in the variant ${name}`,
        ).toEqual({
          state: state.usable === true ? 'usable' : need?.cause === 'unreadable' ? 'other' : 'exhausted',
          release: time(state.release),
        });
    }
    if (need?.cause !== 'provider_refused' || reading === null) continue;
    for (const { name, variant } of variants) {
      const row = rowOf(variant, item.id);
      if (row === undefined || row.verdict !== 'verified') continue;
      const release = blockedRelease((reading.windows as Json[]) ?? [], at, name === 'fable');
      expect(
        { state: row.state, release: time(row.release), figure: row.figure },
        `refused ${String(item.id)} in the variant ${name}`,
      ).toEqual({
        state: 'exhausted',
        release,
        figure: { free_percent: 0, usable: false, at: release === null ? null : iso(release) },
      });
    }
  }
  const requested = (found.owner_requests as { subscriptions: string[] } | undefined)?.subscriptions;
  if (requested === undefined) return;
  for (const { variant } of variants)
    for (const row of variant.subscriptions as Json[]) {
      if (row.source !== 'record' || row.verdict !== 'verified') continue;
      const item = items.find((candidate) => candidate.id === row.key);
      const asks = ((item?.need as Json | null | undefined)?.blocker ?? null) !== null;
      const named = requested.includes(String(row.key));
      if (item === undefined || (options.instants === 2 && asks && !named)) {
        if (named) expect(item, `listed ${String(row.key)}`).toBeDefined();
        continue;
      }
      expect(named, `${String(row.key)} named exactly when its need names a blocker`).toBe(asks);
    }
}

/**
 * The reading of `key` in `GET /v1/me/subscriptions` beside the summary `found` (`listed_reading` of the tool's
 * stubs): the one reading both variants of its row come from (`rows_for`, `reading_of`). None for a row without a
 * measurement or with a token file's reading (`by_file`); else `fetched_at` its `measured_at`, `unreadable` its
 * `unreadable`, and every window either variant names - counted (`factors`) or not (`uncounted`) - as the list names a
 * window, ordered by name.
 */
export function listedReading(found: Json, key: string): Json | null {
  const rows = [found.general, found.fable].flatMap((variant) =>
    variant === null || variant === undefined
      ? []
      : ((variant as Json).subscriptions as Json[]).filter((row) => row.key === key),
  );
  const first = rows[0];
  if (first === undefined || first.measured_at === null || first.by_file === true) return null;
  const windows = new Map<string, Json>();
  for (const row of rows)
    for (const window of [...((row.factors as Json[]) ?? []), ...((row.uncounted as Json[]) ?? [])])
      windows.set(String(window.window), {
        window: window.window,
        used_percent: window.used_percent,
        resets_at: window.resets_at,
        severity: null,
      });
  return {
    fetched_at: first.measured_at,
    device_id: null,
    unreadable: first.unreadable,
    windows: [...windows.keys()].sort().map((name) => windows.get(name)!),
  };
}

/** A week per model whose model names Fable (`is_fable` of `agent_hub.models.quotas`: the first family its name
 *  contains, and Fable is the first family). */
const isFable = (window: string): boolean =>
  window.startsWith('weekly:') && window.slice('weekly:'.length).toLowerCase().includes('fable');

/**
 * The release the hub gives a subscription its provider refuses (a `blocked` limit without an end) with these listed
 * windows at `at`, in ms, null for none (`subscription_state` with `limited` and no `until`, `_usage`): the latest of
 * "now" and every later reset of a used-up counted window - the 5 hours and the week, with `fable` also the week of
 * Fable -, shown as none when that is "now". With `fable` a used-up counted window without a known reset blocks for an
 * unknown time: none. For the primary record this holds while its device reported no limit (`quota_limit`, which
 * `own_release` adds with its own end); the stubs keep none.
 */
export function blockedRelease(windows: readonly Json[], at: number, fable: boolean): number | null {
  const counted = (window: string) => window === 'five_hour' || window === 'seven_day' || (fable && isFable(window));
  const usedUp = windows.filter(
    (window) =>
      typeof window === 'object' &&
      window !== null &&
      counted(String(window.window)) &&
      Number(window.used_percent) >= 100,
  );
  if (fable && usedUp.some((window) => window.resets_at === null)) return null;
  const later = usedUp
    .filter((window) => window.resets_at !== null)
    .map((window) => Date.parse(String(window.resets_at)))
    .filter((moment) => moment > at);
  return later.length === 0 ? null : Math.max(...later);
}

/** The list and the summary a world serves (its client's `routes`), read without a call. */
async function served(client: Routes): Promise<[Json, Json]> {
  const read = async (route: string) => (await client.routes.get(route)!(undefined as never, route)) as Json;
  return [await read(LIST), await read(SUMMARY)];
}

type Routes = { readonly routes: ReadonlyMap<string, (body: never, target: string) => unknown> };

/** `assertListPair` of the list and the summary a world serves. */
export async function assertServedPair(client: Routes, options: PairOptions = {}): Promise<void> {
  const [list, found] = await served(client);
  assertListPair(list, found, options);
}

/** `assertRecordOrder` of the list and the summary a world serves: for a world kept as it was (`unchecked`), whose
 *  order is cheap to keep as the hub's. */
export async function assertServedOrder(client: Routes): Promise<void> {
  const [list, found] = await served(client);
  assertRecordOrder(list, found);
}
