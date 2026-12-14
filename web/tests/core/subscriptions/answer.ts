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

/** One subscription: a verified record of "DFX Workspace" without a reading unless `overrides` say otherwise; a token
 *  file is measured by its file (`by_file`). */
export const account = (key: string, overrides: Json = {}): Json => ({
  key,
  by_file: overrides.source === 'operator',
  source: 'record',
  category: 'workspace',
  provider: 'claude',
  verdict: 'verified',
  measured_at: null,
  unreadable: false,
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

/** Totals of `parts`: no headline, nothing counted unless `overrides` say otherwise. */
export const totals = (parts: readonly Json[], overrides: Json = {}): Json => ({
  headline: null,
  unreadable: 0,
  counted: 0,
  view_only: 0,
  unverifiable: 0,
  usable: 0,
  next_release: null,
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

/** A variant with the subscriptions of `subscriptions`, in their order also for both orders of "Sorted by" unless
 *  `overrides` name them. */
export const variant = (at: number, subscriptions: readonly Json[], overrides: Json = {}): Json => ({
  subscriptions,
  orders: {
    least_free: ranked(subscriptions.map((found) => found.key)),
    usable_again: ranked(subscriptions.map((found) => found.key)),
  },
  sections: [],
  preview: preview(at),
  ahead: null,
  history: null,
  ...overrides,
});

/** The answer: `general`, and `fable` (the same unless given). */
export const answer = (at: number, general: Json, fable: Json = general): Json => ({ at: iso(at), general, fable });

/** `owner_requests` of an answer: the keys of the subscriptions that ask the user to act, in the order of the hub's
 *  rows (own records, token files), and their number. */
export const requests = (keys: readonly string[]): Json => ({ count: keys.length, subscriptions: keys });

/** The answer of a hub that names the subscriptions asking the user to act (`owner_requests`, `requests`), checked
 *  against what the hub's order allows (`assertHubAnswer`). */
export const asked = (at: number, keys: readonly string[], general: Json, fable: Json = general): Json => {
  const found = { ...answer(at, general, fable), owner_requests: requests(keys) };
  assertHubAnswer(found);
  return found;
};

/** The order of the hub's rows by source (`subscription_rows`): its own records, then the token files, then the
 *  subscriptions of other owners. */
const SOURCES = ['record', 'operator', 'shared'];

/** Whether `keys` are rows of `order`, each once, in its order. */
const inOrder = (keys: readonly string[], order: readonly string[]): boolean =>
  keys.every((key) => order.includes(key)) &&
  keys.every((key, index) => index === 0 || order.indexOf(keys[index - 1]!) < order.indexOf(key));

/**
 * What the hub's order allows in an answer (a stub of a test that this cannot pass is no answer the hub sends): in
 * every variant the rows by source (`SOURCES`) and the token files by label (`subscription_rows`), every section's
 * parts in the order of the rows, every list of `held` a subsequence of the rows whose part has a figure
 * (`held_of`, `outlook`); `owner_requests` a subsequence of the rows (`owner_keys`), never a shared one, and `count`
 * their number.
 */
export function assertHubAnswer(found: Json): void {
  for (const variant of [found.general, found.fable] as (Json | null)[]) {
    if (variant === null) continue;
    const rows = variant.subscriptions as Json[];
    const sources = rows.map((row) => SOURCES.indexOf(String(row.source)));
    expect(sources).toEqual([...sources].sort((a, b) => a - b));
    const files = rows.filter((row) => row.source === 'operator').map((row) => String(row.key));
    expect(files).toEqual([...files].sort());
    const order = rows.map((row) => String(row.key));
    const sections = variant.sections as Json[];
    for (const section of sections) {
      const parts = (section.subscriptions as Json[]).map((part) => String(part.key));
      expect(inOrder(parts, order), `parts of ${String(section.category)}`).toBe(true);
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

/**
 * What the hub's rules allow for a list of `GET /v1/me/subscriptions` beside the summary `found` (a stub of a test
 * that this cannot pass is no pair the hub sends): a need `provider_refused` is the hub's own and has the blocker
 * `manual` (`need_of`); a record with a reading and that need is refused by its provider, so the summary shows it
 * `exhausted` without a release at 0 % (`usage_of` with the block); and every record `owner_requests` names is in the
 * list with a need that names a blocker (`owner_keys` over `need_of`). Two reads of different instants may differ the
 * other way only: a record whose need the list names that the summary, read before, does not name yet.
 */
export function assertListPair(list: Json, found: Json): void {
  const items = list.subscriptions as Json[];
  const variants = [found.general, found.fable].filter((variant): variant is Json => variant !== null);
  for (const item of items) {
    const need = item.need as Json | null | undefined;
    if (need?.cause !== 'provider_refused') continue;
    expect(need.blocker, `blocker of ${String(item.id)}`).toBe('manual');
    if (item.reading === null || item.reading === undefined) continue;
    for (const variant of variants) {
      const row = (variant.subscriptions as Json[]).find((candidate) => candidate.key === item.id);
      if (row === undefined) continue;
      expect(row, `refused ${String(item.id)}`).toMatchObject({
        state: 'exhausted',
        release: null,
        figure: { free_percent: 0, usable: false },
      });
    }
  }
  const requested = (found.owner_requests as { subscriptions: string[] } | undefined)?.subscriptions ?? [];
  const records = new Set(
    variants.flatMap((variant) =>
      (variant.subscriptions as Json[]).filter((row) => row.source === 'record').map((row) => String(row.key)),
    ),
  );
  for (const key of requested.filter((named) => records.has(named))) {
    const item = items.find((candidate) => candidate.id === key);
    expect(item, `listed ${key}`).toBeDefined();
    expect((item!.need as Json | null | undefined)?.blocker ?? null, `need of ${key}`).not.toBeNull();
  }
}

/** `assertListPair` of the list and the summary a world serves (its client's `routes`), read without a call. */
export async function assertServedPair(client: {
  readonly routes: ReadonlyMap<string, (body: never, target: string) => unknown>;
}): Promise<void> {
  const read = async (route: string) => (await client.routes.get(route)!(undefined as never, route)) as Json;
  assertListPair(await read(LIST), await read(SUMMARY));
}
