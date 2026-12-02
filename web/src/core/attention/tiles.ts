// The one overview of the tasks on the start page (06-web.md section 4.0): one set of tiles with one way of counting,
// the hub's overview of the open tasks (`agent_hub.attention.derive.OVERVIEW`, contracts/changes/HOME-COUNTS.md).
//
// - The open tiles: "Needs a decision" (`open_waiting`: a person must answer, approve or decide), "No agent"
//   (`open_no_agent`: stuck, or finished and not closed) and "Running" (`open_working`). Every task that is not closed
//   counts in exactly one of them, so their sum is every open task.
// - "Finished today" (`done_since`, since local midnight) stands beside them and is not part of the sum: a finished task
//   that is not closed also counts in "No agent".
// - "Stuck" (`blocked`) is only a part of "No agent" (every `blocked` record is open), shown as "of which …".
// - The numbers are summed over every organization of the user whose counters are known; the list below a tile shows
//   the tasks of the shown organization only, so where the tile counts more the list names the split (`tileSplit`).
// - A tile names the list that shows exactly its tasks of one organization (`tileList`): an open tile the list of its
//   overview (`OVERVIEW_LIST`), "Finished today" the list of the situation filter "done" (`situationList`).
import {
  type AttentionSummary,
  type GroupFilter,
  type ListKind,
  NO_FILTER,
  type Overview,
  OVERVIEW_LIST,
} from '../store/slices/attention';
import { situationList } from './situation';

/** The tiles of the open tasks (the overviews of the hub) in their order: what needs a person first. */
export const OPEN_TILES = ['waiting', 'no_agent', 'working'] as const satisfies readonly Overview[];
/** Every tile (also the values of `?show=`). */
export const TILES = [...OPEN_TILES, 'done'] as const;
export type Tile = (typeof TILES)[number];

/** The tile shown while the address names none. */
export const FIRST_TILE: Tile = 'waiting';

export const isTile = (value: unknown): value is Tile => TILES.includes(value as Tile);

/** The field of the hub's counters each tile shows. */
export const TILE_FIELD: Readonly<Record<Tile, keyof AttentionSummary>> = {
  waiting: 'open_waiting',
  no_agent: 'open_no_agent',
  working: 'open_working',
  done: 'done_since',
};

/** The numbers of the overview (module comment). */
export interface TileCounts {
  readonly waiting: number;
  readonly no_agent: number;
  readonly working: number;
  readonly done: number;
  /** Every open task: the sum of the open tiles. */
  readonly open: number;
  /** The stuck tasks, a part of "No agent". */
  readonly blocked: number;
}

/** The numbers summed over the orgs whose counters are known; null while none is. */
export function tileCounts(
  orgs: readonly string[],
  summaries: Readonly<Record<string, AttentionSummary>>,
): TileCounts | null {
  const known = orgs.map((org) => summaries[org]).filter((found) => found !== undefined);
  if (known.length === 0) return null;
  const sum = (field: keyof AttentionSummary) => known.reduce((total, summary) => total + summary[field], 0);
  const counts = {
    waiting: sum(TILE_FIELD.waiting),
    no_agent: sum(TILE_FIELD.no_agent),
    working: sum(TILE_FIELD.working),
    done: sum(TILE_FIELD.done),
    blocked: sum('blocked'),
  };
  return { ...counts, open: counts.waiting + counts.no_agent + counts.working };
}

/** A tile's number split into the shown org (`here`, what its list shows) and every org of the tile (`total`). */
export interface TileSplit {
  readonly here: number;
  readonly total: number;
}

/**
 * The number of `tile` in `org` and in all `orgs` (06-web.md section 4.0: the list below a tile shows the shown org's
 * tasks, the tile counts every org; where they differ the list says so); null while the counters of `org` are unknown.
 * `lead` counts the entries that stand both in the tile and at the head of the list (the subscriptions that need
 * their owner in "Needs a decision"), so the split adds up to the tile's number.
 */
export function tileSplit(
  tile: Tile,
  org: string,
  orgs: readonly string[],
  summaries: Readonly<Record<string, AttentionSummary>>,
  lead = 0,
): TileSplit | null {
  const shown = summaries[org];
  if (shown === undefined) return null;
  const all = new Set([org, ...orgs]);
  const total = [...all].reduce((sum, id) => sum + (summaries[id]?.[TILE_FIELD[tile]] ?? 0), 0);
  return { here: shown[TILE_FIELD[tile]] + lead, total: total + lead };
}

/** The open tasks of one org's counters (the sum of its open tiles). */
export const openCount = (summary: AttentionSummary): number =>
  OPEN_TILES.reduce((total, tile) => total + summary[TILE_FIELD[tile]], 0);

/** The list of one org that shows exactly the tasks of `tile` for `userId` at `now`. */
export function tileList(
  tile: Tile,
  userId: string,
  now: number,
): { readonly category: ListKind; readonly filter: GroupFilter } {
  return tile === 'done' ? situationList('done', userId, now) : { category: OVERVIEW_LIST[tile], filter: NO_FILTER };
}
