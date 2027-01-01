// U-WEB-lists-window (ADR-086 section 1): the sliding window of every list – follow and anchored modes, the `maxRows`
// cap, moves by a page, a missing anchor, both display orders, the focused row kept – and the closed set of list ids.
import { describe, expect, it, vi } from 'vitest';
import { isListId, LIST_IDS } from '../../../src/core/lists/ids';
import {
  holdWindow,
  initialWindow,
  keepRow,
  keptPlace,
  sameWindow,
  settleWindow,
  showNewer,
  showNewest,
  showOlder,
  showRow,
  type WindowConfig,
  windowConfig,
  type WindowState,
  windowRange,
} from '../../../src/core/lists/window';

const keys = (from: number, count: number) => Array.from({ length: count }, (_, index) => `k${from + index}`);
const ASC: WindowConfig = { size: 4, page: 2, maxRows: 6, newest: 'end' };
const DESC: WindowConfig = { ...ASC, newest: 'start' };

/** The shown keys of `state` over `list`. */
function shown(list: readonly string[], state: WindowState, config: WindowConfig): string[] {
  const { from, to } = windowRange(list, state, config);
  return list.slice(from, to);
}

describe('windowConfig', () => {
  it('keeps every number between 1 and maxRows', () => {
    expect(windowConfig({ size: 0, page: 500, maxRows: 0.5, newest: 'end' })).toEqual({
      size: 1,
      page: 1,
      maxRows: 1,
      newest: 'end',
    });
    expect(windowConfig({ size: 100.7, page: 50, maxRows: 150, newest: 'start' })).toEqual({
      size: 100,
      page: 50,
      maxRows: 150,
      newest: 'start',
    });
  });
});

describe('follow mode (newest at the end)', () => {
  it('shows the newest rows, keeps its oldest row while it grows and drops beyond maxRows', () => {
    let state = initialWindow(ASC);
    expect(state).toEqual({ mode: 'follow', anchor: null, at: 0, size: 4 });
    // an empty list
    expect(windowRange([], state, ASC)).toEqual({ from: 0, to: 0, before: 0, after: 0, newer: 0, older: 0 });
    expect(settleWindow([], state, ASC)).toEqual({ mode: 'follow', anchor: null, at: 0, size: 4 });
    let list = keys(0, 10);
    expect(shown(list, state, ASC)).toEqual(['k6', 'k7', 'k8', 'k9']);
    expect(windowRange(list, state, ASC)).toEqual({ from: 6, to: 10, before: 6, after: 0, newer: 0, older: 6 });
    state = settleWindow(list, state, ASC);
    expect(state).toEqual({ mode: 'follow', anchor: 'k6', at: 6, size: 4 });
    // two new items: the window grows, its first row stays
    list = keys(0, 12);
    expect(shown(list, state, ASC)).toEqual(['k6', 'k7', 'k8', 'k9', 'k10', 'k11']);
    state = settleWindow(list, state, ASC);
    expect(state).toEqual({ mode: 'follow', anchor: 'k6', at: 6, size: 6 });
    // past maxRows rows drop at the oldest end
    list = keys(0, 13);
    expect(shown(list, state, ASC)).toEqual(['k7', 'k8', 'k9', 'k10', 'k11', 'k12']);
    // idempotent
    const settled = settleWindow(list, state, ASC);
    expect(settleWindow(list, settled, ASC)).toEqual(settled);
  });

  it('starts at the newest rows again when its anchor disappears', () => {
    const state: WindowState = { mode: 'follow', anchor: 'gone', at: 3, size: 4 };
    expect(shown(keys(0, 10), state, ASC)).toEqual(['k6', 'k7', 'k8', 'k9']);
  });

  it('shows a short list completely', () => {
    expect(shown(keys(0, 2), initialWindow(ASC), ASC)).toEqual(['k0', 'k1']);
    expect(settleWindow(keys(0, 2), initialWindow(ASC), ASC)).toEqual({
      mode: 'follow',
      anchor: 'k0',
      at: 0,
      size: 4,
    });
  });
});

describe('moves', () => {
  it('shows older rows by a page, keeps following while the newest row stays and drops past maxRows', () => {
    const list = keys(0, 20);
    let state = settleWindow(list, initialWindow(ASC), ASC);
    state = showOlder(list, state, ASC);
    expect(state).toEqual({ mode: 'follow', anchor: 'k14', at: 14, size: 6 });
    expect(shown(list, state, ASC)).toEqual(['k14', 'k15', 'k16', 'k17', 'k18', 'k19']);
    // the next page would exceed maxRows: the newest rows drop, the window is anchored
    state = showOlder(list, state, ASC);
    expect(state).toEqual({ mode: 'anchored', anchor: 'k12', at: 12, size: 6 });
    expect(windowRange(list, state, ASC)).toEqual({ from: 12, to: 18, before: 12, after: 2, newer: 2, older: 12 });
    // an anchored window keeps its rows while new items arrive
    const grown = keys(0, 25);
    expect(shown(grown, state, ASC)).toEqual(['k12', 'k13', 'k14', 'k15', 'k16', 'k17']);
    // newer rows by a page; the oldest drop
    state = showNewer(grown, state, ASC);
    expect(state).toEqual({ mode: 'anchored', anchor: 'k14', at: 14, size: 6 });
    // reaching the newest item follows again
    state = showNewer(grown, showNewer(grown, showNewer(grown, state, ASC), ASC), ASC);
    expect(state.mode).toBe('follow');
    expect(shown(grown, state, ASC)).toEqual(['k19', 'k20', 'k21', 'k22', 'k23', 'k24']);
    // older stops at the first row
    let top: WindowState = { mode: 'anchored', anchor: 'k1', at: 1, size: 4 };
    top = showOlder(grown, top, ASC);
    expect(shown(grown, top, ASC)).toEqual(['k0', 'k1', 'k2', 'k3', 'k4']);
    expect(showNewest(ASC)).toEqual(initialWindow(ASC));
  });

  it('keeps an anchored window anchored when an older page still reaches the newest row', () => {
    const list = keys(0, 6);
    const state: WindowState = { mode: 'anchored', anchor: 'k2', at: 2, size: 4 };
    expect(showOlder(list, state, ASC)).toEqual({ mode: 'anchored', anchor: 'k0', at: 0, size: 6 });
  });
});

describe('anchored mode', () => {
  it('falls back to the nearest end when its anchor disappears', () => {
    const list = keys(0, 10);
    const near: WindowState = { mode: 'anchored', anchor: 'gone', at: 2, size: 4 };
    expect(shown(list, near, ASC)).toEqual(['k0', 'k1', 'k2', 'k3']);
    expect(settleWindow(list, near, ASC)).toEqual({ mode: 'anchored', anchor: 'k0', at: 0, size: 4 });
    const far: WindowState = { mode: 'anchored', anchor: 'gone', at: 8, size: 4 };
    expect(shown(list, far, ASC)).toEqual(['k6', 'k7', 'k8', 'k9']);
    expect(settleWindow(list, far, ASC).mode).toBe('follow');
  });

  it('starts at the newest end after the list was empty', () => {
    const empty = settleWindow([], { mode: 'anchored', anchor: 'k3', at: 3, size: 4 }, ASC);
    expect(empty).toEqual({ mode: 'follow', anchor: null, at: 0, size: 4 });
    // an anchored state without an anchor (nothing shown yet) starts at the newest end as well
    const unset: WindowState = { mode: 'anchored', anchor: null, at: 3, size: 4 };
    expect(shown(keys(0, 10), unset, ASC)).toEqual(['k6', 'k7', 'k8', 'k9']);
  });

  it('keeps the asked size near the newest end', () => {
    const list = keys(0, 10);
    const state: WindowState = { mode: 'anchored', anchor: 'k8', at: 8, size: 6 };
    expect(shown(list, state, ASC)).toEqual(['k8', 'k9']);
    expect(settleWindow(list, state, ASC)).toEqual(state);
  });
});

describe('newest first', () => {
  it('mirrors every move: the newest rows at the start, older rows at the end', () => {
    const list = keys(0, 10).reverse(); // k9 … k0
    let state = settleWindow(list, initialWindow(DESC), DESC);
    expect(state).toEqual({ mode: 'follow', anchor: 'k6', at: 6, size: 4 });
    expect(windowRange(list, state, DESC)).toEqual({ from: 0, to: 4, before: 0, after: 6, newer: 0, older: 6 });
    // new items at the start: the window grows there
    const grown = ['k11', 'k10', ...list];
    expect(shown(grown, state, DESC)).toEqual(['k11', 'k10', 'k9', 'k8', 'k7', 'k6']);
    state = showOlder(grown, settleWindow(grown, state, DESC), DESC);
    expect(state.mode).toBe('anchored');
    expect(shown(grown, state, DESC)).toEqual(['k9', 'k8', 'k7', 'k6', 'k5', 'k4']);
    expect(windowRange(grown, state, DESC)).toEqual({ from: 2, to: 8, before: 2, after: 4, newer: 2, older: 4 });
    // loaded older items at the end do not move the window
    const loaded = [...grown, 'm1', 'm0'];
    expect(shown(loaded, state, DESC)).toEqual(['k9', 'k8', 'k7', 'k6', 'k5', 'k4']);
    expect(shown(loaded, showNewer(loaded, state, DESC), DESC)).toEqual(['k11', 'k10', 'k9', 'k8', 'k7', 'k6']);
  });
});

describe('sameWindow', () => {
  it('compares every field', () => {
    const base: WindowState = { mode: 'follow', anchor: 'a', at: 1, size: 4 };
    expect(sameWindow(base, { ...base })).toBe(true);
    expect(sameWindow(base, { ...base, mode: 'anchored' })).toBe(false);
    expect(sameWindow(base, { ...base, anchor: 'b' })).toBe(false);
    expect(sameWindow(base, { ...base, at: 2 })).toBe(false);
    expect(sameWindow(base, { ...base, size: 5 })).toBe(false);
  });
});

describe('keptPlace', () => {
  it('is the longest run of rows in their order: a row that moved alone is none of it, nor one that came or went', () => {
    expect(keptPlace(['a', 'b', 'c', 'd'], ['d', 'a', 'x', 'b', 'c'])).toEqual(['a', 'b', 'c']);
    expect(keptPlace(['a', 'b', 'c', 'd'], ['b', 'd', 'a'])).toEqual(['b', 'd']);
    expect(keptPlace(['a', 'b', 'c'], ['c', 'b', 'a'])).toHaveLength(1);
    expect(keptPlace([], ['a'])).toEqual([]);
    expect(keptPlace(['a'], [])).toEqual([]);
  });
});

describe('holdWindow', () => {
  const list = keys(0, 20);
  /** k10 … k15, of which the reader sees k13. */
  const state: WindowState = { mode: 'anchored', anchor: 'k10', at: 10, size: 6 };
  /** `order`: the rows as they come into question to keep their place, the topmost one in view first. */
  const reading = (order: string[], near: string[], atNewest = false) =>
    vi.fn(() => ({ near, atNewest, anchor: (stays: ReadonlySet<string>) => order.find((row) => stays.has(row)) }));
  const around13 = reading(['k13', 'k14', 'k15', 'k12', 'k11', 'k10'], ['k12', 'k13', 'k14']);
  const after = (row: string, count: number) => {
    const at = list.indexOf(row) + 1;
    return [...list.slice(0, at), ...Array.from({ length: count }, (_, index) => `x${index}`), ...list.slice(at)];
  };
  const held = (next: readonly string[], from = state, config = ASC, read = around13, before = list) =>
    shown(next, holdWindow(before, next, from, config, null, read), config);

  it('keeps the older rows of the topmost row in view, whatever comes in above it', () => {
    expect(held(['x', ...list])).toEqual(keys(10, 6));
    expect(held([...list, 'x'])).toEqual(keys(10, 6));
    expect(held(after('k11', 1))).toEqual(['k11', 'x0', ...keys(12, 4)]);
  });

  it('keeps the rows near the reader, and the row in view before all others', () => {
    expect(held(after('k13', 3))).toEqual(['k12', 'k13', 'x0', 'x1', 'x2', 'k14']);
    expect(held(after('k12', 8))).toEqual(keys(13, 6));
  });

  it('goes on with the nearest row when that one is gone, and holds nothing without one', () => {
    const without = (from: number, count: number) => list.filter((row) => !keys(from, count).includes(row));
    // k14 has as many older rows above it as before
    expect(held(without(13, 1))).toEqual(['k9', 'k10', 'k11', 'k12', 'k14', 'k15']);
    expect(held(without(10, 10))).toEqual(keys(4, 6));
    expect(held(keys(30, 5))).toEqual(keys(30, 5));
    // only a row that is none of the lines is in view (the header of a session)
    expect(held(after('k11', 1), state, ASC, reading([], ['k12']))).toEqual(keys(10, 2).concat('x0', keys(12, 3)));
    // a row beside the window holds nothing in an ascending list
    expect(held(['x', ...list], state, ASC, reading(['k2'], ['k2']))).toEqual(keys(10, 6));
    expect(held(['x', ...list], state, ASC, reading(['k2'], ['k2', 'k12']))).toEqual(keys(10, 6));
  });

  it('keeps the rows near a row beside the window that a person works in, in a newest-first list', () => {
    const down = [...list].reverse();
    const from: WindowState = { mode: 'anchored', anchor: 'k4', at: 4, size: 6 };
    const read = reading(['k15', 'k9', 'k8'], ['k15', 'k9', 'k8']);
    const live = ['x', ...down];
    expect(held(live, from, DESC, read, down)).toEqual(keys(4, 6).reverse());
    // every row of the window near the reader goes
    expect(
      held(
        live.filter((row) => row !== 'k9' && row !== 'k8'),
        from,
        DESC,
        read,
        down,
      ),
    ).toHaveLength(6);
  });

  it('follows again once the window holds every row', () => {
    expect(holdWindow(list, keys(11, 4), state, ASC, null, around13).mode).toBe('follow');
  });

  it('holds the row also when the oldest row shown moved to the newest end', () => {
    const down = [...list].reverse();
    const from: WindowState = { mode: 'anchored', anchor: 'k4', at: 4, size: 6 };
    const moved = ['k4', ...down.filter((row) => row !== 'k4')];
    expect(held(moved, from, DESC, reading(['k8'], ['k9', 'k8', 'k7']), down)).toEqual([
      ...['k9', 'k8', 'k7', 'k6', 'k5', 'k3'],
    ]);
  });

  it('follows the newest end while no row near the reader goes, and measures nothing when none goes at all', () => {
    const follow: WindowState = { mode: 'follow', anchor: 'k14', at: 14, size: 6 };
    const grown = [...list, 'x', 'y'];
    const small: WindowState = { mode: 'follow', anchor: 'k16', at: 16, size: 4 };
    const unread = reading([], []);
    expect(held(grown, small, ASC, unread)).toEqual([...keys(16, 4), 'x', 'y']);
    expect(unread).not.toHaveBeenCalled();
    expect(held(grown, follow, ASC, reading(['k17'], ['k16', 'k17']))).toEqual([...keys(16, 4), 'x', 'y']);
    expect(held(grown, follow, ASC, reading(['k15'], ['k15']))).toEqual(keys(14, 6));
    expect(held(grown, follow, ASC, reading(['k15'], ['k15'], true))).toEqual([...keys(16, 4), 'x', 'y']);
  });
});

describe('showRow', () => {
  const list = keys(0, 20);
  const state: WindowState = { mode: 'anchored', anchor: 'k10', at: 10, size: 6 };
  it('moves the window by as little as shows the row and a page from it on', () => {
    expect(showRow(list, state, ASC, 'k12')).toEqual(state);
    const older = showRow(list, state, ASC, 'k5');
    expect(shown(list, older, ASC)).toEqual(keys(4, 6));
    expect(older.mode).toBe('anchored');
    expect(shown(list, showRow(list, state, ASC, 'k17'), ASC)).toEqual(keys(13, 6));
    const newest = showRow(list, state, ASC, 'k18');
    expect(shown(list, newest, ASC)).toEqual(keys(14, 6));
    expect(newest.mode).toBe('follow');
    // a window that follows goes on with it only while it holds the newest row
    expect(showRow(list, newest, ASC, 'k13').mode).toBe('anchored');
    const small: WindowState = { mode: 'follow', anchor: 'k16', at: 16, size: 4 };
    expect(showRow(list, small, ASC, 'k15').mode).toBe('follow');
  });
});

describe('list ids', () => {
  it('is a closed set of unique dotted names', () => {
    expect(new Set(LIST_IDS).size).toBe(LIST_IDS.length);
    for (const id of LIST_IDS) expect(id).toMatch(/^[a-z][a-z-]*(?:\.[a-z][a-z-]*)*$/);
    expect(isListId('task.chat')).toBe(true);
    expect(isListId('task.unknown')).toBe(false);
    expect(isListId(7)).toBe(false);
  });
});

describe('keepRow', () => {
  const follow = (list: readonly string[], state: WindowState) => settleWindow(list, state, ASC);

  it('leaves a state alone without a focused row, when anchored, or when the row stays or is gone', () => {
    const list = keys(0, 8);
    const before = follow(keys(0, 6), follow(keys(0, 4), initialWindow(ASC)));
    const next = follow(list, before);
    expect(keepRow(list, before, next, ASC, null)).toBe(next);
    const anchored: WindowState = { ...next, mode: 'anchored' };
    expect(keepRow(list, before, anchored, ASC, 'k1')).toBe(anchored);
    expect(keepRow(list, before, next, ASC, 'gone')).toBe(next);
    expect(keepRow(list, before, next, ASC, 'k5')).toBe(next);
  });

  it('anchors a follow window at its oldest row when inflow would drop the focused row', () => {
    // a follow window that grew from 4 to 6 rows
    const before = follow(keys(0, 6), follow(keys(0, 4), initialWindow(ASC)));
    expect(shown(keys(0, 6), before, ASC)).toEqual(keys(0, 6));
    const list = keys(0, 8);
    const next = follow(list, before);
    expect(shown(list, next, ASC)).toEqual(keys(2, 6));
    const kept = keepRow(list, before, next, ASC, 'k1');
    expect(kept.mode).toBe('anchored');
    expect(shown(list, kept, ASC)).toEqual(keys(0, 6));
    // newest first: the same rows
    const desc = [...list].reverse();
    const descBefore = settleWindow(
      [...keys(0, 6)].reverse(),
      settleWindow([...keys(0, 4)].reverse(), initialWindow(DESC), DESC),
      DESC,
    );
    const descKept = keepRow(desc, descBefore, settleWindow(desc, descBefore, DESC), DESC, 'k1');
    expect(shown(desc, descKept, DESC)).toEqual([...keys(0, 6)].reverse());
  });

  it('anchors at the focused row itself when the earlier window does not hold it', () => {
    const list = keys(0, 20);
    // an earlier window whose oldest row is still there but far from the row
    const stale: WindowState = { mode: 'follow', anchor: 'k0', at: 0, size: 4 };
    const next = follow(list, stale);
    expect(shown(list, next, ASC)).toEqual(keys(14, 6));
    expect(shown(list, keepRow(list, stale, next, ASC, 'k10'), ASC)).toEqual(keys(10, 4));
    // an earlier window whose oldest row is gone near the newest end (it would follow again)
    const gone: WindowState = { mode: 'follow', anchor: 'gone', at: 18, size: 4 };
    const after = follow(list, gone);
    const kept = keepRow(list, gone, after, ASC, 'k10');
    expect(kept.mode).toBe('anchored');
    expect(shown(list, kept, ASC)).toEqual(keys(10, 4));
  });
});
