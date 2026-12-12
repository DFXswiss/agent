// The task dashboard grouped by responsible person (06-web.md section 5.1a; only while the hub has the feature
// `work_management` on, which carries the hub's `people` and `query`):
//
// - The responsible person of a task is its person (`assignee_id`) when it has one, else the person who opened it: the
//   signed author of its first `task.meta` (`selectOwner`), an agent read as its user through the row's verified org
//   log (`OrgState.acting`) - the rule of "only mine". A captured task without an agent has its opener too, so every
//   task has a person; a row whose opener is not read yet waits in the group "not read yet" (`UNKNOWN`), never in a
//   group "without a person".
// - The counts of a group are the hub's (`people=1` of the counters, `agent_hub.tasks.people`): the open tasks of the
//   person that match every hub filter of the list, and how many of them work now, over the same organizations and
//   workgroups as the counters (`countsTarget`) - complete, never the rows of the loaded pages (owner rule 2026-12-10:
//   the client counts nothing). The rows below a group header are the loaded ones.
// - An answer of another form, also an entry without a person, is `unavailable`: the screen shows that the counts
//   failed instead of guessing a group.
import { isRecord } from '../registry';
import { HubError } from '../net/signedFetch';
import { orgEntry } from '../store/slices/orgs';
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { countsTarget } from './counts';
import { selectOwner } from './directory';
import type { TasksContext } from './pull';
import { taskAssignee } from './tickets';

/** The grouping by responsible person (not a `view_group_by`: a saved view does not keep it). */
export const PERSON = 'person';

/** The open tasks of one person and how many of them work now, as the hub counts them. */
export interface PersonCount {
  readonly open: number;
  readonly active: number;
}

/** The hub's `people`: the counts by person in the hub's order (most open tasks first) and whether those are all. */
export interface PeopleCounts {
  readonly order: readonly string[];
  readonly counts: ReadonlyMap<string, PersonCount>;
  readonly complete: boolean;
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
    counts.set(item.person_id, { open: item.open, active: item.active });
  }
  return { order: [...counts.keys()], counts, complete: people.complete };
}

/** The open tasks per responsible person of the shown organizations (and chosen workgroups) for the list key `filter`,
 *  as the hub counts them; `unavailable` for an answer of another form. */
export async function loadPeopleCounts(
  context: Pick<TasksContext, 'client'>,
  orgs: readonly string[],
  filter: string | null,
  wgs: readonly string[] = [],
  excluded: readonly string[] = [],
): Promise<PeopleCounts> {
  const found = parsePeople(await context.client.request('GET', peopleTarget(orgs, filter, wgs, excluded)));
  if (found === null) throw new HubError('unavailable', 200);
  return found;
}

/**
 * The responsible person of `row` (module comment): its person, else the signed opener, each read through the row's
 * verified org log (an agent as its user); null while the log or the opener is not known yet.
 */
export function responsibleOf(state: StoreState, row: TaskRow): string | null {
  const log = orgEntry(state.orgs, row.org_id).log;
  if (log === null) return null;
  const subject = taskAssignee(row) ?? selectOwner(row.org_id, row.wg_id, row.task_id)(state);
  return subject === null ? null : log.state.acting(subject);
}
