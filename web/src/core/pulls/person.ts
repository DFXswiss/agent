// The responsible person of a linked pull request (contracts/changes/PR-AGE-RESPONSIBLE.md; the owner's order of
// 2026-12-14: every pull request has one responsible person, as every task has one). It is the same concept as a
// task's (`core/tasks/people.ts` `attributionOf`), with the link's own person first:
//
// - the person a member set for the link by hand (`assigneeId`, `PUT …/assignee`, `core/pulls/links.ts` `setAssignee`);
// - else the responsible person of the link's task: the task's person (`assignee_id`), else who opened it (the signed
//   author of its first `task.meta`, KOR-04; an agent read as its user), as the task pages say;
// - `pending` while the task row or its opener is not read yet, `unresolvable` ("nobody") when it can never be known.
//
// While the hub has the feature `pulls_stale_by_person` on, every row of a list carries the hub's answer of that rule
// (`personId`, contracts/changes/PR-STALE-BY-PERSON.md: the link's person, else the task's `assignee_id`, else its
// `owner_id`, an agent read as its user); the row then shows that person and the filter "Responsible" takes it, so a
// row, the filter and the hub's count of the person's old pull requests (`stale_people`) agree - the client applies no
// rule of its own to such a row and reads nothing for it. The rule below only differs from the hub's where the signed
// author of a task's first `task.meta` is another person than its `owner_id` (the hub never reads who signed it), and
// it waits (`pending`) or gives up (`unresolvable`) where the hub always names a person.
//
// `readPeople` reads what that needs for every loaded link at once - the task rows and the `task.meta` of the tasks
// whose opener is not read yet - for the filter "Responsible" of the full list, which filters every loaded row, not only
// the rendered ones.
import { ensureTask } from '../attention/load';
import type { StoreState } from '../store/store';
import { TITLE_KIND } from '../tasks/directory';
import { type Attribution, attributionOf } from '../tasks/people';
import { pullOnce, type TasksContext } from '../tasks/pull';
import { idOf, type PullLink } from './state';

const PENDING: Attribution = { kind: 'pending' };

/** The hub's feature switch under which every row of a list carries the hub's person (module comment): while it is
 *  on every link has a person, so the filter "Responsible" offers no "nobody". */
export const STALE_BY_PERSON = 'pulls_stale_by_person';

/** The responsible person of `link` (module comment). */
export function linkPerson(state: StoreState, link: PullLink): Attribution {
  const known = link.personId ?? link.assigneeId;
  if (known !== undefined) return { kind: 'person', person: known };
  const row = state.tasks.tasks[link.taskId];
  return row === undefined ? PENDING : attributionOf(state, row);
}

const textOf = (found: Attribution): string => (found.kind === 'person' ? found.person : found.kind);

/** The responsible person of each of `links` by link ID (one selector; the same map while none changed). */
export function selectLinkPeople(links: readonly PullLink[]): (state: StoreState) => ReadonlyMap<string, Attribution> {
  let last: ReadonlyMap<string, Attribution> | null = null;
  let lastText = '';
  return (state) => {
    const next = new Map(links.map((link) => [idOf(link), linkPerson(state, link)]));
    const text = [...next].map(([id, found]) => `${id}=${textOf(found)}`).join(',');
    if (last === null || text !== lastText) {
      last = next;
      lastText = text;
    }
    return last;
  };
}

/** Reads the task rows of `links` that follow their task's person and the `task.meta` of each task whose opener is not
 *  read yet (module comment); a failed read leaves the link pending for the next call. */
export async function readPeople(context: TasksContext, links: readonly PullLink[]): Promise<void> {
  const unknown = links.filter((link) => link.personId === undefined && link.assigneeId === undefined);
  const tasks = [...new Set(unknown.map((link) => link.taskId))];
  await Promise.all(
    tasks.map(async (task) => {
      await ensureTask(context, task);
      const state = context.store.getState();
      const row = state.tasks.tasks[task];
      if (row === undefined || attributionOf(state, row).kind !== 'pending') return;
      await pullOnce(context, row.org_id, row.wg_id, { kinds: [TITLE_KIND], task }).catch(() => 0);
    }),
  );
}

/** Whether a link's person passes the filter "Responsible": `mine` (the user), `nobody` (none can ever be known), or
 *  one person's ID; '' or absent passes everything. A person not read yet passes only the empty filter. */
export function matchesPerson(found: Attribution, filter: string | undefined, me: string | null): boolean {
  if (filter === undefined || filter === '') return true;
  if (filter === 'nobody') return found.kind === 'unresolvable';
  if (found.kind !== 'person') return false;
  return filter === 'mine' ? me !== null && found.person === me : found.person === filter;
}
