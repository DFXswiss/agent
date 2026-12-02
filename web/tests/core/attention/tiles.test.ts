// U-WEB-core-attention-tiles: the one overview of all tasks on the start page (`core/attention/tiles.ts`, HOT-53: one
// tile per situation) – every open task counts in exactly one tile, the sum of the open tiles is every open task,
// "Finished today" (the tasks closed today, by whoever booked them) is no further share of it, a tile's list holds exactly the tasks the tile counts, and the numbers are summed over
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
  situationOf,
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
  const closed = (row: AttentionRow) => row.category === 'done' && row.reason === 'closed';
  return {
    needs_decision: count((row) => row.category === 'needs_decision'),
    needs_decision_mine: 0,
    blocked: count((row) => row.category === 'blocked'),
    working: count((row) => row.category === 'working'),
    done_since: count((row) => row.category === 'done' && row.since >= after),
    closed_since: count((row) => closed(row) && row.since >= after),
    open_working: count((row) => row.category === 'working'),
    open_waiting: count((row) => row.category === 'needs_decision'),
    open_no_agent: count((row) => row.category === 'blocked' || (row.category === 'done' && !closed(row))),
    open_answer: count((row) => situationOf(row) === 'answer'),
    open_person: count((row) => situationOf(row) === 'person'),
    open_merge: count((row) => situationOf(row) === 'merge'),
    open_decision: count((row) => situationOf(row) === 'decision'),
    open_stuck: count((row) => situationOf(row) === 'stuck'),
    open_paused: count((row) => situationOf(row) === 'paused'),
    open_result: count((row) => situationOf(row) === 'result'),
    open_todo: count((row) => situationOf(row) === 'todo'),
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

  it('gives each situation its reasons: an answer, a person, the merge, a decision, stuck, a result', () => {
    const of = (category: string, reason: string) => situationOf({ category, reason });
    expect(of('needs_decision', 'question')).toBe('answer');
    expect(of('needs_decision', 'approval')).toBe('answer');
    expect(of('needs_decision', 'assigned')).toBe('person');
    expect(of('needs_decision', 'merge')).toBe('merge');
    expect(of('needs_decision', 'credit_empty')).toBe('decision');
    expect(of('needs_decision', 'a_later_reason')).toBe('decision');
    expect(of('blocked', 'session_failed')).toBe('stuck');
    expect(of('blocked', 'quota_wait')).toBe('paused');
    expect(of('done', 'idle')).toBe('result');
    expect(of('done', 'unstarted')).toBe('todo');
    expect(of('done', 'closed')).toBeNull();
    expect(of('working', 'queued')).toBe('working');
    expect(of('a_later_category', 'x')).toBeNull();
  });

  it('sums to every open task, over every organization; "Finished today" is no share of it', () => {
    const a = records('a', 3);
    const b = records('b', 2);
    const summaries = { a: summaryOf(a, at(1)), b: summaryOf(b, at(1)) };
    const open = [...a, ...b].filter((row) => !(row.category === 'done' && row.reason === 'closed')).length;
    const counts = tileCounts(['a', 'b', 'unknown'], summaries)!;
    expect(counts.open).toBe(open);
    expect(OPEN_TILES.reduce((total, tile) => total + counts[tile], 0)).toBe(counts.open);
    expect(openCount(summaries.a) + openCount(summaries.b)).toBe(open);
    // the situations split the three overviews of the hub
    const sum = (field: keyof AttentionSummary) => summaries.a[field] + summaries.b[field];
    expect(counts.answer + counts.person + counts.merge + counts.decision).toBe(sum('open_waiting'));
    expect(counts.stuck + counts.paused + counts.result + counts.todo).toBe(sum('open_no_agent'));
    expect(counts.working).toBe(sum('open_working'));
    // "Finished today": the closed records since the bound, by whoever closed them
    const closedToday = [...a, ...b].filter((row) => row.category === 'done' && row.reason === 'closed');
    expect(counts.done).toBe(closedToday.filter((row) => row.since >= at(1)).length);
    expect(counts.done).toBe(3);
  });

  it('splits a tile into the shown organization, whose tasks its list shows, and all of them', () => {
    // the owner's case: 57 in the tile, 55 in the list, 2 in the private organization
    const base = summaryOf([], at(0));
    const summaries = {
      dfx: { ...base, open_stuck: 55, open_working: 3 },
      private: { ...base, open_stuck: 2 },
    };
    const orgs = ['dfx', 'private', 'unknown'];
    expect(tileSplit('stuck', 'dfx', orgs, summaries)).toEqual({ here: 55, total: 57 });
    expect(tileCounts(orgs, summaries)!.stuck).toBe(tileSplit('stuck', 'dfx', orgs, summaries)!.total);
    // the same number where the other organizations count none of the tile
    expect(tileSplit('working', 'dfx', orgs, summaries)).toEqual({ here: 3, total: 3 });
    // the shown organization is counted once, also when the list of all names it
    expect(tileSplit('stuck', 'private', ['private', 'dfx'], summaries)).toEqual({ here: 2, total: 57 });
    // nothing to say while the shown organization's counters are unknown
    expect(tileSplit('stuck', 'unknown', orgs, summaries)).toBeNull();
    // the subscriptions at the head of "Needs a decision" stand in the tile and in the list: both sides count them
    const waiting = tileSplit('decision', 'dfx', orgs, summaries)!;
    expect(tileSplit('decision', 'dfx', orgs, summaries, 1)).toEqual({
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
    expect(TILES).toEqual([
      'answer',
      'person',
      'merge',
      'decision',
      'stuck',
      'paused',
      'result',
      'todo',
      'working',
      'done',
    ]);
    expect(FIRST_TILE).toBe('answer');
    expect(isTile('done')).toBe(true);
    expect(isTile('no_agent')).toBe(false);
    expect(isTile(null)).toBe(false);
    expect(tileList('merge', 'u', now)).toEqual({ category: 'situation:merge', filter: NO_FILTER });
    expect(tileList('working', 'u', now)).toEqual({ category: 'situation:working', filter: NO_FILTER });
    // "Finished today" is the situation filter "done": the closed tasks of every owner since local midnight
    expect(tileList('done', 'u', now)).toEqual(situationList('done', 'u', now));
    expect(tileList('done', 'u', now)).toEqual({
      category: 'closed',
      filter: { owner: null, after: formatTime(localMidnight(now)) },
    });
  });
});
