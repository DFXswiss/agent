// The task dashboard grouped by responsible person (06-web.md section 5.1a; only while the hub has the feature
// `work_management` on, which carries the hub's `people` and `query`):
//
// - The responsible person of a task is its person (`assignee_id`) when it has one, else the person who opened it: the
//   signed author of its first `task.meta` (`selectOwner`), an agent read as its user through the row's verified org
//   log (`OrgState.acting`) ; when only devices wrote its `task.meta` (a task a person request
//   captured), the row's `owner_id`, read the same way - the person the hub counts it for (coordinator decision of
//   Review 2). A captured task without an agent has its opener too, so every
//   task has a person; a row whose opener is not read yet waits in the group "not read yet" (`UNKNOWN`), never in a
//   group "without a person". A row whose opener can never be known (`attributionOf`: `unresolvable`) is a defect: it
//   stands in no group, and the screen names it in an alert.
// - The counts of a group are the hub's (`people=1` of the counters, `agent_hub.tasks.people`): the open tasks of the
//   person that match every hub filter of the list, and how many of them work now, over the same organizations and
//   workgroups as the counters (`countsTarget`) - complete, never the rows of the loaded pages (owner rule 2026-12-10:
//   the client counts nothing). The rows below a group header are the loaded ones. A hub of DFX-WORK-STATES also
//   names those open tasks per task state of the design DFX Work (`byWorkState`, "Members": Open, Waiting, Running).
// - An answer of another form, also an entry without a person, is `unavailable`: the screen shows that the counts
//   failed instead of guessing a group. While the hub is counting them (`counting`, KEPT-COUNTS) it answers no figure,
//   and the screen says so calmly and asks again (`usePeopleCounts`).
import { AGENT, DEVICE, USER } from '../log/state';
import { isRecord } from '../registry';
import { HubError } from '../net/signedFetch';
import { orgEntry } from '../store/slices/orgs';
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { throwIfCounting, countsTarget } from './counts';
import { selectMetaAuthors, selectOwner, selectTitle, TITLE_KIND } from './directory';
import { titleList } from './list';
import { pagesKey } from './paged-list';
import { pullEvents, type TasksContext } from './pull';
import { taskAssignee } from './tickets';
import { WAIT_STATES, WORK_STATES, type WorkState } from './workStates';

/** The grouping by responsible person (not a `view_group_by`: a saved view does not keep it). */
export const PERSON = 'person';

/** The open tasks of one person and how many of them work now, as the hub counts them. */
export interface PersonCount {
  readonly open: number;
  readonly active: number;
  /** Those open tasks per task state of the design DFX Work (DFX-WORK-STATES; a task without an attention record yet
   *  in none, so they add up to `open` at most); absent from an older hub. */
  readonly byWorkState?: Readonly<Record<WorkState, number>>;
}

/** The hub's `people`: the counts by person in the hub's order (most open tasks first) and whether those are all. */
export interface PeopleCounts {
  readonly order: readonly string[];
  readonly counts: ReadonlyMap<string, PersonCount>;
  readonly complete: boolean;
  /** Whether the hub counts the task states of DFX Work (DFX-WORK-STATES), read from the answer's form: its
   *  `by_work_state` (also when nobody has an open task) or an entry's; absent from an older hub. */
  readonly workStates?: true;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const isCount = (value: unknown, least: number): value is number =>
  Number.isSafeInteger(value) && (value as number) >= least;

/** The request target of the people of the counters (`countsTarget` with `people=1`). */
export function peopleTarget(
  orgs: readonly string[],
  filter: string | null,
  wgs: readonly string[] = [],
  excluded: readonly string[] = [],
): string {
  const target = countsTarget(orgs, filter, wgs, excluded);
  return `${target}${target.includes('?') ? '&' : '?'}people=1`;
}

/** `people` of an answer of the counters; null for any other form (module comment). */
export function parsePeople(body: unknown): PeopleCounts | null {
  const people = isRecord(body) ? body.people : undefined;
  if (!isRecord(people) || !Array.isArray(people.items) || typeof people.complete !== 'boolean') return null;
  const counts = new Map<string, PersonCount>();
  for (const item of people.items as unknown[]) {
    if (!isRecord(item) || typeof item.person_id !== 'string' || !UUID.test(item.person_id)) return null;
    if (!isCount(item.open, 1) || !isCount(item.active, 0) || item.active > item.open) return null;
    if (counts.has(item.person_id)) return null;
    const byWorkState = personWorkStates(item.by_work_state, item.open);
    if (byWorkState === null) return null;
    const count = { open: item.open, active: item.active };
    counts.set(item.person_id, byWorkState === undefined ? count : { ...count, byWorkState });
  }
  const workStates =
    (isRecord(body) && isRecord(body.by_work_state)) ||
    [...counts.values()].some((count) => count.byWorkState !== undefined);
  return { order: [...counts.keys()], counts, complete: people.complete, ...(workStates && { workStates: true }) };
}

/** `by_work_state` of an entry of `people`: `undefined` when absent (an older hub), null for any other form - a
 *  state missing or out of form, or more tasks than the entry's `open`; a state an older hub does not name
 *  (`WAIT_STATES`) counts 0. */
function personWorkStates(value: unknown, open: number): Record<WorkState, number> | null | undefined {
  if (value === undefined) return undefined;
  if (!isRecord(value)) return null;
  const entries = WORK_STATES.map(
    (state) => [state, value[state] ?? (WAIT_STATES.includes(state) ? 0 : null)] as const,
  );
  if (!entries.every(([, count]) => isCount(count, 0))) return null;
  const sum = entries.reduce((total, [, count]) => total + (count as number), 0);
  return sum > open ? null : (Object.fromEntries(entries) as Record<WorkState, number>);
}

/** The open tasks per responsible person of the shown organizations (and chosen workgroups) for the list key `filter`,
 *  as the hub counts them; `COUNTING` while the hub is counting them (`throwIfCounting`, KEPT-COUNTS), `unavailable`
 *  for an answer of another form. */
export async function loadPeopleCounts(
  context: Pick<TasksContext, 'client'>,
  orgs: readonly string[],
  filter: string | null,
  wgs: readonly string[] = [],
  excluded: readonly string[] = [],
): Promise<PeopleCounts> {
  const body = await context.client.request('GET', peopleTarget(orgs, filter, wgs, excluded));
  throwIfCounting(body);
  const found = parsePeople(body);
  if (found === null) throw new HubError('unavailable', 200);
  return found;
}

/** Who a row is attributed to: a person, not known yet, or never - a defect the screen names (module comment). */
export type Attribution =
  | { readonly kind: 'person'; readonly person: string }
  | { readonly kind: 'pending' }
  | { readonly kind: 'unresolvable' };

const PENDING: Attribution = { kind: 'pending' };
const UNRESOLVABLE: Attribution = { kind: 'unresolvable' };

/** Whether the `task.meta` pages of workgroup `wg` were read to the start (`titles`): no older title is left. */
function titlesReadToStart(state: StoreState, org: string, wg: string): boolean {
  const page = state.pages[pagesKey(titleList(org, wg))];
  return page !== undefined && page.status === 'ready' && page.before === null;
}

/**
 * The responsible person of `row` (module comment): its person, else the signed opener, each read through the row's
 * verified org log (an agent as its user). `pending` while the log or the opener is not read yet; `unresolvable` when
 * it can never be known: verified `task.meta` events of the task are read but their first author that is no device is
 * no user or agent of the log, or only devices wrote them and the row's `owner_id` (the person the hub counts it for)
 * is no user or agent of the log either, or none is verified though its title event
 * is unverifiable, or the row names no title event and every title page of the workgroup was read. A row that names a
 * title event the store does not hold yet stays `pending` (its `task.meta` may arrive after the row, or a dropped live
 * channel lost it): `pullOpeners` reads it.
 */
export function attributionOf(state: StoreState, row: TaskRow): Attribution {
  const log = orgEntry(state.orgs, row.org_id).log;
  if (log === null) return PENDING;
  const subject = taskAssignee(row) ?? selectOwner(row.org_id, row.wg_id, row.task_id)(state);
  if (subject !== null) return { kind: 'person', person: log.state.acting(subject) };
  const authors = selectMetaAuthors(row.wg_id, row.task_id)(state);
  if (authors.length > 0) {
    // only devices wrote its `task.meta` (a task a person request captured, ADR-107): its opener is the row's
    // `owner_id`, the person the hub counts it for (`agent_hub.tasks.people`), when the log knows it as a user or agent
    const { principals } = log.state;
    if (!authors.every((author) => principals.get(author)?.kind === DEVICE)) return UNRESOLVABLE;
    const owner = principals.get(row.owner_id)?.kind;
    return owner === USER || owner === AGENT
      ? { kind: 'person', person: log.state.acting(row.owner_id) }
      : UNRESOLVABLE;
  }
  const title = selectTitle(row.wg_id, row.task_id, row.title_event_id)(state);
  if (title.status === 'unverifiable') return UNRESOLVABLE;
  return row.title_event_id === null && titlesReadToStart(state, row.org_id, row.wg_id) ? UNRESOLVABLE : PENDING;
}

/**
 * The rows whose opener waits for a title event the hub names although every title page of the workgroup was read
 * (`titles` reads no further): their `task.meta` came after the list was read, or a dropped live channel lost it.
 */
export function awaitedOpeners(state: StoreState, rows: readonly TaskRow[]): TaskRow[] {
  return rows.filter(
    (row) =>
      row.title_event_id !== null &&
      titlesReadToStart(state, row.org_id, row.wg_id) &&
      attributionOf(state, row).kind === 'pending',
  );
}

/** Reads the `task.meta` of each row of `awaitedOpeners` (one pull per task, `task=`), so its opener resolves; a
 *  failed pull leaves it pending for the next call. */
export async function pullOpeners(context: TasksContext, rows: readonly TaskRow[]): Promise<void> {
  await Promise.all(
    awaitedOpeners(context.store.getState(), rows).map((row) =>
      pullEvents(context, row.org_id, row.wg_id, { kinds: [TITLE_KIND], task: row.task_id }).catch(() => 0),
    ),
  );
}
