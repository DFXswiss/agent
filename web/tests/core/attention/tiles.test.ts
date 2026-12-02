// U-WEB-core-attention-tiles: the one overview of all tasks on the start page (`core/attention/tiles.ts`) – every open
// task counts in exactly one tile, the sum of the open tiles is every open task, "Finished today" and "of which stuck"
// are no further share of it, a tile's list holds exactly the tasks the tile counts, and the numbers are summed over
// every organization. The records cover every category and reason of contracts/enums/attention.json.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { localMidnight } from '../../../src/core/attention/load';
import { situationList } from '../../../src/core/attention/situation';
import {
  FIRST_TILE,
  isTile,
  OPEN_TILES,
  openCount,
  TILE_FIELD,
  TILES,
  tileCounts,
  tileList,
  tileSplit,
} from '../../../src/core/attention/tiles';
import { formatTime } from '../../../src/core/encoding/time';
import {
  type AttentionRow,
  type AttentionSummary,
  inList,
  NO_FILTER,
  overviewOf,
} from '../../../src/core/store/slices/attention';
import { WEB_DIR } from '../../helpers';
import { at, record } from './rows';

const ENUMS = JSON.parse(readFileSync(join(WEB_DIR, '../contracts/enums/attention.json'), 'utf8')) as {
  readonly categories: readonly { readonly category: string; readonly reasons: readonly string[] }[];
};

/** Every category and reason of the contracts, `copies` times each, in one org. */
function records(org: string, copies: number): AttentionRow[] {
  return ENUMS.categories.flatMap(({ category, reasons }) =>
    reasons.flatMap((reason) =>
      Array.from({ length: copies }, (_, index) =>
        record(`${org}-${category}-${reason}-${index}`, { category, reason, since: at(index % 60) }),
      ),
    ),
  );
}

/** The counters as the hub counts them (`agent_hub.attention.read.summary`): by record, `done_since` from `after`. */
function summaryOf(rows: readonly AttentionRow[], after: string): AttentionSummary {
  const count = (test: (row: AttentionRow) => boolean) => rows.filter(test).length;
  return {
    needs_decision: count((row) => row.category === 'needs_decision'),
    needs_decision_mine: 0,
    blocked: count((row) => row.category === 'blocked'),
    working: count((row) => row.category === 'working'),
    done_since: count((row) => row.category === 'done' && row.since >= after),
    open_working: count((row) => overviewOf(row) === 'working'),
    open_waiting: count((row) => overviewOf(row) === 'waiting'),
    open_no_agent: count((row) => overviewOf(row) === 'no_agent'),
  };
}

/** The tile of a record by the list each tile shows (null: in no open tile). */
function tilesOf(row: AttentionRow): string[] {
  return OPEN_TILES.filter((tile) => inList(tileList(tile, 'u', Date.parse(at(0))).category, row));
}

describe('the one overview of all tasks', () => {
  it('puts every open task into exactly one open tile and a closed one into none', () => {
    const rows = records('a', 1);
    expect(rows.length).toBe(ENUMS.categories.reduce((total, item) => total + item.reasons.length, 0));
    for (const row of rows) {
      const tiles = tilesOf(row);
      if (row.category === 'done' && row.reason === 'closed') expect(tiles).toEqual([]);
      else expect(tiles).toHaveLength(1);
    }
  });

  it('shows in a tile exactly the tasks it counts', () => {
    const rows = records('a', 2);
    const summary = summaryOf(rows, at(0));
    for (const tile of OPEN_TILES)
      expect(rows.filter((row) => tilesOf(row).includes(tile)).length).toBe(summary[TILE_FIELD[tile]]);
  });

  it('sums to every open task, over every organization; "Finished today" and "stuck" are no share of it', () => {
    const a = records('a', 3);
    const b = records('b', 2);
    const summaries = { a: summaryOf(a, at(1)), b: summaryOf(b, at(1)) };
    const open = [...a, ...b].filter((row) => !(row.category === 'done' && row.reason === 'closed')).length;
    const counts = tileCounts(['a', 'b', 'unknown'], summaries)!;
    expect(counts.open).toBe(open);
    expect(counts.waiting + counts.no_agent + counts.working).toBe(counts.open);
    expect(openCount(summaries.a) + openCount(summaries.b)).toBe(open);
    // every stuck task is one of "No agent"
    expect(counts.blocked).toBe([...a, ...b].filter((row) => row.category === 'blocked').length);
    expect(counts.blocked).toBeLessThanOrEqual(counts.no_agent);
    // "Finished today": the finished records since the bound, closed or not
    expect(counts.done).toBe([...a, ...b].filter((row) => row.category === 'done' && row.since >= at(1)).length);
    // 5 records per reason of the contracts; of the finished ones (idle, closed) 3 each from minute 1 on
    const reasons = (category: string) => ENUMS.categories.find((item) => item.category === category)!.reasons.length;
    const per = (category: string) => 5 * reasons(category);
    expect(counts).toEqual({
      waiting: per('needs_decision'),
      no_agent: per('blocked') + 5,
      working: per('working'),
      done: 3 * reasons('done'),
      open: per('needs_decision') + per('blocked') + 5 + per('working'),
      blocked: per('blocked'),
    });
  });

  it('splits a tile into the shown organization, whose tasks its list shows, and all of them', () => {
    // the owner's case: 57 in the tile, 55 in the list, 2 in the private organization
    const base = summaryOf([], at(0));
    const summaries = {
      dfx: { ...base, open_no_agent: 55, open_working: 3 },
      private: { ...base, open_no_agent: 2 },
    };
    const orgs = ['dfx', 'private', 'unknown'];
    expect(tileSplit('no_agent', 'dfx', orgs, summaries)).toEqual({ here: 55, total: 57 });
    expect(tileCounts(orgs, summaries)!.no_agent).toBe(tileSplit('no_agent', 'dfx', orgs, summaries)!.total);
    // the same number where the other organizations count none of the tile
    expect(tileSplit('working', 'dfx', orgs, summaries)).toEqual({ here: 3, total: 3 });
    // the shown organization is counted once, also when the list of all names it
    expect(tileSplit('no_agent', 'private', ['private', 'dfx'], summaries)).toEqual({ here: 2, total: 57 });
    // nothing to say while the shown organization's counters are unknown
    expect(tileSplit('no_agent', 'unknown', orgs, summaries)).toBeNull();
    // the subscriptions at the head of "Needs a decision" stand in the tile and in the list: both sides count them
    const waiting = tileSplit('waiting', 'dfx', orgs, summaries)!;
    expect(tileSplit('waiting', 'dfx', orgs, summaries, 1)).toEqual({
      here: waiting.here + 1,
      total: waiting.total + 1,
    });
  });

  it('knows no number while no organization has counters', () => {
    expect(tileCounts(['a'], {})).toBeNull();
    expect(tileCounts([], {})).toBeNull();
  });

  it('names the tiles, the first one and the list of each', () => {
    const now = Date.parse('2026-12-01T15:30:00.000Z');
    expect(TILES).toEqual(['waiting', 'no_agent', 'working', 'done']);
    expect(FIRST_TILE).toBe('waiting');
    expect(isTile('done')).toBe(true);
    expect(isTile('blocked')).toBe(false);
    expect(isTile(null)).toBe(false);
    expect(tileList('waiting', 'u', now)).toEqual({ category: 'needs_decision', filter: NO_FILTER });
    expect(tileList('no_agent', 'u', now)).toEqual({ category: 'no_agent', filter: NO_FILTER });
    expect(tileList('working', 'u', now)).toEqual({ category: 'working', filter: NO_FILTER });
    // "Finished today" is the situation filter "done": every owner, since local midnight
    expect(tileList('done', 'u', now)).toEqual(situationList('done', 'u', now));
    expect(tileList('done', 'u', now)).toEqual({
      category: 'done',
      filter: { owner: null, after: formatTime(localMidnight(now)) },
    });
  });
});
