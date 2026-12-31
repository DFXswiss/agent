// The one overview of the tasks on the start page (06-web.md section 4.0): one set of tiles with one way of counting,
// the hub's situations of the open tasks (`agent_hub.attention.derive.SITUATIONS`, HOT-53;
// contracts/changes/HOME-COUNTS.md).
//
// - The open tiles, one per situation instead of the former collective tile "No agent" (2026-12-01, the owner: "dann
//   muss es auch im system so gebucht und angezeigt werden"): "Waiting for an answer" (`open_answer`: a question or an
//   approval waits for its person), "With a person" (`open_person`: a task assigned to a person who has not begun),
//   "Waiting for the merge" (`open_merge`: its pull requests are ready and a person merges them), "Needs a decision"
//   (`open_decision`: a connection, credit, a device or model quota), "Stuck" (`open_stuck`: somebody must push it),
//   "Paused" (`open_paused`: it waits for model quota and continues by itself), "Pull request open" (`open_pull`:
//   its pull request lacks something else), "Result ready" (`open_result`: the agent ended its turn and nobody booked the
//   task done), "No agent started" (`open_todo`), "Not known" (`open_unknown`: its device does not answer), "Goes on by
//   itself" (`open_pending`: it waits for something other than a person) and "Running" (`open_working`: a part of it
//   really works, ADR-4759). Each tile's words are those of the card
//   state of its tasks (`core/attention/agent-state.ts`, #376), so tile, list heading, counter, filter and card agree. Every task that is not closed counts in
//   exactly one of them, so their sum, the hub's `open_total`, is every open task – the same numbers as the task
//   overview and `task overview`.
// - "Finished today" (`closed_since`, since local midnight) stands beside them and is not part of the sum: the tasks
//   closed today, by a person, by the system (its pull requests ended) or by its agent.
// - The numbers are those of every organization of the user, summed by the hub (`GET /v1/me/attention/summary`,
//   HOME-TOTALS, rule E-58): the client shows them and adds nothing up.
// - A tile names the list that shows exactly its tasks of one organization (`tileList`): an open tile the list of its
//   situation (`?situation=`), "Finished today" the closed tasks since local midnight.
import { formatTime } from '../encoding/time';
import {
  type AttentionAcross,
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

/** The tiles of before HOT-53 that an old address or bookmark may name, and the tile that holds their tasks now. */
const FORMER_TILES: Readonly<Record<string, Tile>> = { no_agent: 'stuck', waiting: 'answer' };

/** The situation an address names (`?show=`; anything else: the first one). */
export const shownTile = (value: string | null): Tile =>
  isTile(value) ? value : (FORMER_TILES[value ?? ''] ?? FIRST_TILE);

/** The field of the hub's counters each tile shows. */
export const TILE_FIELD: Readonly<Record<Tile, keyof AttentionSummary>> = {
  answer: 'open_answer',
  person: 'open_person',
  merge: 'open_merge',
  decision: 'open_decision',
  stuck: 'open_stuck',
  paused: 'open_paused',
  pull: 'open_pull',
  result: 'open_result',
  todo: 'open_todo',
  unknown: 'open_unknown',
  pending: 'open_pending',
  working: 'open_working',
  done: 'closed_since',
};

/** The hub's counter of `tile`; 0 for one an older hub does not name, because it names no such task (ADR-4759). */
const tileField = (summary: AttentionSummary, tile: Tile): number => summary[TILE_FIELD[tile]] ?? 0;

/** A tile's number split into the shown org (`here`, what its list shows) and every org of the tile (`total`). */
export interface TileSplit {
  readonly here: number;
  readonly total: number;
}

/**
 * The number of `tile` in `org` and over every org of the user as the hub counted them (06-web.md section 4.0: the
 * list below a tile shows the shown org's tasks, the tile counts every org; where they differ the list says so); null
 * while the counters are unknown or name no `org`. `lead` counts the entries that stand both in the tile and at the
 * head of the list (the subscriptions that need their owner in "Needs a decision"), so the split adds up to the tile's
 * number.
 */
export function tileSplit(tile: Tile, org: string, across: AttentionAcross | null, lead = 0): TileSplit | null {
  if (across === null) return null;
  const shown = across.orgs.find((entry) => entry.org_id === org);
  if (shown === undefined) return null;
  return { here: tileField(shown.summary, tile) + lead, total: tileField(across.total, tile) + lead };
}

/**
 * The number a tile shows: the hub's counter of `tile` over every org of the user (`counts`, the `total` of
 * `GET /v1/me/attention/summary`), "Needs a decision" with the user's subscriptions that need their owner
 * (`requests`, the hub's `subscription_requests`; no task, so not in `open_total`); null while the counters are
 * unknown. The start page's tiles and, while the start page of net free is on (ADR-1189), the numbers of its overview
 * of the tasks show it.
 * The open deploy requests that lead the list of "Needs a decision" (ADR-849 section 7) are not in the tile: they are
 * no tasks, and the hub's summary over every org names no count of them of its own (it adds them to `needs_decision`
 * of each org, not to `open_decision`); the list counts them as its entries (`leading`) once they were read, so after a
 * good read it never says that nothing waits while one does (while their first read is open or failed it counts 0 of
 * them). Counting them here needs that counter field of the summary, a contract change of its own.
 */
export function tileCount(tile: Tile, counts: AttentionSummary | null, requests: number): number | null {
  return counts === null ? null : tileField(counts, tile) + (tile === 'decision' ? requests : 0);
}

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
