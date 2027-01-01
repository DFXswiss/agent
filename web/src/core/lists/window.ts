// The sliding window of every list of the web client (ADR-086 section 1): which rows of an ordered list are rendered.
// Pure; the React side is `ui/lists/WindowedList.tsx`.
//
// The functions work on the list's keys in display order. `newest` says at which end new items appear: `end` for
// ascending lists (chat, logs), `start` for the newest-first lists (tasks, audit, notifications). Internally every
// index is "oriented": 0 is the oldest item and `n - 1` the newest, whatever the display order.
//
// Two modes:
// - follow: the window ends at the newest item and moves with new items. It keeps its oldest row while it grows (no
//   jump under the reader) until it holds `maxRows` rows; beyond that it drops rows at the oldest end.
// - anchored: the window keeps its oldest row while items arrive; newer items stay hidden behind a count. Any move
//   away from the newest end switches to it.
// The window never holds more than `maxRows` rows: a move past it drops rows at the other end. A missing anchor (the
// row left the list) falls back to the nearest end. A follow window that would drop the focused row becomes anchored
// (`keepRow`). When the rows change under a reader, the window is computed from the topmost row in view (`holdWindow`).

export type WindowMode = 'follow' | 'anchored';
export type NewestAt = 'start' | 'end';

export interface WindowConfig {
  /** Rows shown at first and after "Jump to the newest". */
  readonly size: number;
  /** Rows added by one move towards an end. */
  readonly page: number;
  /** The most rows the window ever holds. */
  readonly maxRows: number;
  /** The display end at which new items appear. */
  readonly newest: NewestAt;
}

export interface WindowState {
  readonly mode: WindowMode;
  /** Key of the oldest shown row; `null` before the first row is known. */
  readonly anchor: string | null;
  /** Oriented index of the anchor when it was last seen: decides the nearest end when it disappears. */
  readonly at: number;
  /** Rows the window holds (between `size` and `maxRows`). */
  readonly size: number;
}

export interface WindowRange {
  /** First shown row in display order (inclusive). */
  readonly from: number;
  /** End of the shown rows in display order (exclusive). */
  readonly to: number;
  /** Hidden rows before `from` and after `to` in display order. */
  readonly before: number;
  readonly after: number;
  /** Hidden rows on the newest and on the oldest side. */
  readonly newer: number;
  readonly older: number;
}

/** A configuration with sane numbers: every value at least 1, `size` and `page` at most `maxRows`. */
export function windowConfig(config: WindowConfig): WindowConfig {
  const maxRows = Math.max(1, Math.floor(config.maxRows));
  const clamp = (value: number) => Math.min(maxRows, Math.max(1, Math.floor(value)));
  return { size: clamp(config.size), page: clamp(config.page), maxRows, newest: config.newest };
}

/** The start state: following the newest items with `size` rows. */
export function initialWindow(config: WindowConfig): WindowState {
  return { mode: 'follow', anchor: null, at: 0, size: config.size };
}

const oriented = (keys: readonly string[], key: string, newest: NewestAt): number => {
  const index = keys.indexOf(key);
  return index < 0 || newest === 'end' ? index : keys.length - 1 - index;
};

const keyAt = (keys: readonly string[], at: number, newest: NewestAt): string =>
  keys[newest === 'end' ? at : keys.length - 1 - at]!;

interface Span {
  readonly mode: WindowMode;
  readonly lo: number;
  readonly hi: number;
  /** Rows the window asks for (an anchored window near the newest end shows fewer). */
  readonly size: number;
}

/** The oriented span `[lo, hi)` the state shows. */
function span(keys: readonly string[], state: WindowState, config: WindowConfig): Span {
  const n = keys.length;
  const size = Math.min(config.maxRows, Math.max(config.size, state.size));
  const at = state.anchor === null ? -1 : oriented(keys, state.anchor, config.newest);
  const tail = Math.max(0, n - size);
  // an empty list leaves no anchor: start again at the newest end
  if (state.mode === 'follow' || state.anchor === null) {
    const lo = at < 0 ? tail : Math.min(Math.max(at, n - config.maxRows), tail);
    return { mode: 'follow', lo, hi: n, size: n - lo };
  }
  if (at >= 0) return { mode: 'anchored', lo: at, hi: Math.min(n, at + size), size };
  // the anchor left the list: the nearest end
  if (state.at <= n - state.at) return { mode: 'anchored', lo: 0, hi: Math.min(n, size), size };
  return { mode: 'follow', lo: tail, hi: n, size: n - tail };
}

function stateOf(keys: readonly string[], { mode, lo, hi, size }: Span, config: WindowConfig): WindowState {
  return {
    mode,
    anchor: lo < hi ? keyAt(keys, lo, config.newest) : null,
    at: lo,
    size: Math.min(config.maxRows, Math.max(config.size, size)),
  };
}

/**
 * The state normalised to the current keys (anchor = oldest shown row). Idempotent; a list renders with the settled
 * state so that the anchor follows the rows that are actually shown.
 */
export function settleWindow(keys: readonly string[], state: WindowState, config: WindowConfig): WindowState {
  return stateOf(keys, span(keys, state, config), config);
}

/** Whether two states are the same (to skip a state update). */
export function sameWindow(a: WindowState, b: WindowState): boolean {
  return a.mode === b.mode && a.anchor === b.anchor && a.at === b.at && a.size === b.size;
}

/** The shown rows in display order and the hidden counts. */
export function windowRange(keys: readonly string[], state: WindowState, config: WindowConfig): WindowRange {
  const n = keys.length;
  const { lo, hi } = span(keys, state, config);
  const from = config.newest === 'end' ? lo : n - hi;
  const to = config.newest === 'end' ? hi : n - lo;
  return { from, to, before: from, after: n - to, newer: n - hi, older: lo };
}

/** One page more on the oldest side; past `maxRows` rows drop at the newest end (the window becomes anchored). */
export function showOlder(keys: readonly string[], state: WindowState, config: WindowConfig): WindowState {
  const n = keys.length;
  const current = span(keys, state, config);
  const lo = Math.max(0, current.lo - config.page);
  const hi = Math.min(current.hi, lo + config.maxRows);
  const mode = hi === n && current.mode === 'follow' ? 'follow' : 'anchored';
  return stateOf(keys, { mode, lo, hi, size: hi - lo }, config);
}

/** One page more on the newest side; past `maxRows` rows drop at the oldest end. Reaching the newest item follows. */
export function showNewer(keys: readonly string[], state: WindowState, config: WindowConfig): WindowState {
  const n = keys.length;
  const current = span(keys, state, config);
  const hi = Math.min(n, current.hi + config.page);
  const lo = Math.max(current.lo, hi - config.maxRows);
  return stateOf(keys, { mode: hi === n ? 'follow' : 'anchored', lo, hi, size: hi - lo }, config);
}

/** "Jump to the newest": follow again with `size` rows. */
export function showNewest(config: WindowConfig): WindowState {
  return initialWindow(config);
}

/**
 * Keeps the row `key` (the row that has focus) shown: a follow window that would drop it (new items pushed it past
 * `maxRows`) becomes anchored – at the oldest row shown before when that window still holds the row, else at the row
 * itself – so focus is never lost to live inflow. Any other state is returned unchanged.
 */
export function keepRow(
  keys: readonly string[],
  previous: WindowState,
  next: WindowState,
  config: WindowConfig,
  key: string | null,
): WindowState {
  if (key === null || next.mode !== 'follow') return next;
  const at = oriented(keys, key, config.newest);
  if (at < 0 || at >= span(keys, next, config).lo) return next;
  const held = settleWindow(keys, { ...previous, mode: 'anchored' }, config);
  const { lo, hi } = span(keys, held, config);
  if (held.mode === 'anchored' && lo <= at && at < hi) return held;
  return settleWindow(keys, { mode: 'anchored', anchor: key, at, size: previous.size }, config);
}

/**
 * The rows of `before` that `after` still holds and that kept their place among each other, in their order: the longest
 * such run. A row that alone moved elsewhere (new activity carries it to the top) is none of them.
 */
export function keptPlace(before: readonly string[], after: readonly string[]): readonly string[] {
  const places = new Map(after.map((key, index) => [key, index]));
  const rows = before.flatMap((key) => {
    const place = places.get(key);
    return place === undefined ? [] : [{ key, place }];
  });
  /** For each length the row that ends a run of it at the lowest place, and for each row the one before it in its run. */
  const ends: number[] = [];
  const previous: number[] = [];
  rows.forEach(({ place }, index) => {
    let low = 0;
    let high = ends.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (rows[ends[middle]!]!.place < place) low = middle + 1;
      else high = middle;
    }
    previous[index] = ends[low - 1] ?? -1;
    ends[low] = index;
  });
  const kept: string[] = [];
  for (let index = ends.at(-1) ?? -1; index >= 0; index = previous[index]!) kept.push(rows[index]!.key);
  return kept.reverse();
}

/**
 * The rows a reader's place can be kept by when the rows change from `before` to `after`: those that kept theirs among each
 * other. In an ascending list only the ones of the `window`: a row that stands beside it, the focused one it left, has the
 * older lines come in below it.
 */
export function stayingRows(
  before: readonly string[],
  after: readonly string[],
  window: readonly string[],
  newest: NewestAt,
): ReadonlySet<string> {
  const kept = new Set(keptPlace(before, after));
  return newest === 'end' ? new Set(window.filter((key) => kept.has(key))) : kept;
}

/** What the reader sees of a list (`Eye` of `ui/lists/ends.ts`): keys of rows. */
export interface Reading {
  /** The rows in view or so near to it that they are not dropped, in any order. */
  readonly near: readonly string[];
  /** Nothing newer than the rows in view is above or below them: the reader is at the newest end. */
  readonly atNewest: boolean;
  /** The one of the rows `stays` that keeps its place on the screen; `now`: the positions after the change. */
  readonly anchor: (stays: ReadonlySet<string>, now: ReadonlyMap<string, number>) => string | undefined;
}

/**
 * The window after the rows changed from `before` to `keys`: computed from the row that keeps its place on the screen (the
 * topmost one in view, else the nearest one that stayed: `Reading.anchor`). That row keeps as many older rows in the window
 * as it had, within the list and with the rows near the reader. A window that follows the newest end goes on with it while
 * the reader is there or no row near them goes. Without a row near the reader, or without one that stays, nothing is held.
 */
export function holdWindow(
  before: readonly string[],
  keys: readonly string[],
  state: WindowState,
  config: WindowConfig,
  key: string | null,
  read: () => Reading,
): WindowState {
  const settled = keepRow(keys, state, settleWindow(keys, state, config), config, key);
  const was = windowRange(before, state, config);
  const old = before.slice(was.from, was.to);
  const next = windowRange(keys, settled, config);
  const now = new Map(keys.map((one, index) => [one, index]));
  // the usual case, a few new rows at the newest end: no row goes, so nothing is measured
  const holds = (row: string) => {
    const place = now.get(row);
    return place === undefined || (next.from <= place && place < next.to);
  };
  if (state.mode === 'follow' && old.every(holds)) return settled;
  const reading = read();
  const near = new Set(reading.near);
  if (!old.some((row) => near.has(row)) || (state.mode === 'follow' && reading.atNewest)) return settled;
  const stays = stayingRows(before, keys, old, config.newest);
  const row = reading.anchor(stays, now);
  if (row === undefined) return settled;
  const n = keys.length;
  const at = now.get(row)!;
  // a row beside the window, which a person works in, is no row of it
  const within = old.includes(row);
  const held = old.filter((one) => one === row || (near.has(one) && stays.has(one))).map((one) => now.get(one)!);
  if (held.length === 0) return settled;
  const first = Math.min(...held);
  const last = Math.max(...held);
  if (state.mode === 'follow' && next.from <= first && last < next.to) return settled;
  const size = Math.min(n, config.maxRows, Math.max(config.size, state.size));
  const place = before.indexOf(row);
  let from = config.newest === 'end' ? at - (place - was.from) : at + (was.to - place) - size;
  from = Math.min(first, Math.max(from, last + 1 - size));
  // so many rows came in between the rows near the reader that they do not fit together
  if (within && at >= from + size) from = at;
  from = Math.min(n - size, Math.max(0, from));
  const lo = config.newest === 'end' ? from : n - from - size;
  return stateOf(keys, { mode: size === n ? 'follow' : 'anchored', lo, hi: lo + size, size }, config);
}

/** The window moved as little as needed to show the row `key` of `keys`, with the rows of a page from it on. */
export function showRow(keys: readonly string[], state: WindowState, config: WindowConfig, key: string): WindowState {
  const n = keys.length;
  const at = oriented(keys, key, config.newest);
  const current = span(keys, state, config);
  let { mode, lo, hi } = current;
  if (at < lo) {
    lo = Math.max(0, at + 1 - config.page);
    hi = Math.min(hi, lo + config.maxRows);
    if (hi < n) mode = 'anchored';
  } else if (at >= hi) {
    hi = Math.min(n, at + config.page);
    lo = Math.max(lo, hi - config.maxRows);
    if (hi === n) mode = 'follow';
  }
  return stateOf(keys, { mode, lo, hi, size: hi - lo }, config);
}

// Server paging of a windowed list (ADR-086 section 1): what a list's loader tells the view. A view loads at most what
// it shows plus one page ahead; the window reaching the loaded end asks for the next page.
export interface ListPaging {
  /** The server has items beyond the oldest loaded one. */
  readonly hasMore: boolean;
  /** A page is being loaded. */
  readonly loading: boolean;
  /** The last read failed: the view says so and reads on only when the person asks for it. */
  readonly failed: boolean;
  /** Loads the next older page. */
  readonly loadMore: () => void;
}
