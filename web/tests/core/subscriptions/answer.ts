// Answers of the hub's `GET /v1/me/subscriptions/summary` (contracts/api/subscriptions-summary.response.json) for the
// tests of the web client: every figure is written out as the hub would give it – the tests check that the page shows
// exactly these values and computes none of its own.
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

/** The answer of a hub that names the subscriptions asking the user to act (`owner_requests`, `requests`). */
export const asked = (at: number, keys: readonly string[], general: Json, fable: Json = general): Json => ({
  ...answer(at, general, fable),
  owner_requests: requests(keys),
});
