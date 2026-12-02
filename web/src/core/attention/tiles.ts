// The one overview of the tasks on the start page (06-web.md section 4.0): one set of tiles with one way of counting,
// the hub's situations of the open tasks (`agent_hub.attention.derive.SITUATIONS`, HOT-53;
// contracts/changes/HOME-COUNTS.md).
//
// - The open tiles, one per situation instead of the former collective tile "No agent" (2026-12-01, the owner: "dann
//   muss es auch im system so gebucht und angezeigt werden"): "Waiting for an answer" (`open_answer`: a question or an
//   approval waits for its person), "With a person" (`open_person`: a task assigned to a person who has not begun),
//   "Waiting for the merge" (`open_merge`: its pull request is ready), "Needs a decision" (`open_decision`: a
//   connection, credit, a device or model quota), "Stuck" (`open_stuck`: somebody must push it), "Paused" (`open_paused`: it waits for model
//   quota and continues by itself), "Result ready" (`open_result`: the agent ended its turn and nobody booked the task
//   done), "No agent started" (`open_todo`) and "Running" (`open_working`). Each tile's words are those of the card
//   state of its tasks (`core/attention/agent-state.ts`, #376), so tile, list heading, counter, filter and card agree. Every task that is not closed counts in
//   exactly one of them, so their sum is every open task – the same numbers as the task overview and `task overview`.
// - "Finished today" (`closed_since`, since local midnight) stands beside them and is not part of the sum: the tasks
//   closed today, by a person, by the system (its pull requests ended) or by its agent.
// - The numbers are summed over every organization of the user whose counters are known.
// - A tile names the list that shows exactly its tasks of one organization (`tileList`): an open tile the list of its
//   situation (`?situation=`), "Finished today" the closed tasks since local midnight.
import { formatTime } from '../encoding/time';
import {
  type AttentionSummary,
  type GroupFilter,
  type ListKind,
  NO_FILTER,
  SITUATIONS,
  type Situation,
  situationKind,
} from '../store/slices/attention';
import { localMidnight } from './load';

/** The tiles of the open tasks (the situations of the hub) in their order: what needs a person first. */
export const OPEN_TILES = SITUATIONS;
/** Every tile (also the values of `?show=`). */
export const TILES = [...OPEN_TILES, 'done'] as const;
export type Tile = Situation | 'done';

/** The tile shown while the address names none. */
export const FIRST_TILE: Tile = 'answer';

export const isTile = (value: unknown): value is Tile => (TILES as readonly unknown[]).includes(value);

/** The field of the hub's counters each tile shows. */
export const TILE_FIELD: Readonly<Record<Tile, keyof AttentionSummary>> = {
  answer: 'open_answer',
  person: 'open_person',
  merge: 'open_merge',
  decision: 'open_decision',
  stuck: 'open_stuck',
  paused: 'open_paused',
  result: 'open_result',
  todo: 'open_todo',
  working: 'open_working',
  done: 'closed_since',
};

/** The numbers of the overview (module comment): one per tile and `open`, the sum of the open tiles. */
export type TileCounts = Readonly<Record<Tile, number>> & { readonly open: number };

/** The numbers summed over the orgs whose counters are known; null while none is. */
export function tileCounts(
  orgs: readonly string[],
  summaries: Readonly<Record<string, AttentionSummary>>,
): TileCounts | null {
  const known = orgs.map((org) => summaries[org]).filter((found) => found !== undefined);
  if (known.length === 0) return null;
  const sum = (field: keyof AttentionSummary) => known.reduce((total, summary) => total + summary[field], 0);
  const counts = Object.fromEntries(TILES.map((tile) => [tile, sum(TILE_FIELD[tile])])) as Record<Tile, number>;
  return { ...counts, open: OPEN_TILES.reduce((total, tile) => total + counts[tile], 0) };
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

/** The list of one org that shows exactly the tasks of `tile` at `now` (`_userId`: the signed-in user; no tile narrows
 * by the user since HOT-53, the parameter stays for the callers and the situation filter's signature). */
export function tileList(
  tile: Tile,
  _userId: string,
  now: number,
): { readonly category: ListKind; readonly filter: GroupFilter } {
  if (tile === 'done') return { category: 'closed', filter: { owner: null, after: formatTime(localMidnight(now)) } };
  return { category: situationKind(tile), filter: NO_FILTER };
}
