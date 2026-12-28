// The decision history of a merge request (ADR-1660; contracts/changes/HUB-MERGE-REQUESTS.md): the audit rows
// `pr.merge_request` the hub writes for every transition, filtered by the hub to the request (`GET
// /v1/orgs/{org}/audit?action=&wg=&target=&from=`), one page at a time, newest first. The card of the pull request
// reads the newest ones, the list page (`ui/merges/MergeHistoryAll.tsx`) reads on. The hub names the number of the
// transitions, counted up to a bound (`HISTORY_COUNTED`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { nextOf, totalOf } from './api';
import { AUDIT_ACTION, eventOfAuditRow, type MergeEvent, type MergeRequest } from './model';

/** The most transitions the hub counts exactly: one more says that there are more. */
export const HISTORY_COUNTED = 1000;

/** One page of a request's decision history, or why it is not shown. */
export type History =
  | {
      readonly kind: 'events';
      readonly events: readonly MergeEvent[];
      /** The hub's place of the next page, null at the end. */
      readonly next: string | null;
      /** The hub's number of all of them; above `HISTORY_COUNTED` it says "more than" that bound; null where the hub
       *  names none (a very long audit). */
      readonly total: number | null;
    }
  /** The audit refused the reader (`forbidden`) or is not there (`not_found`): the request stays shown. */
  | { readonly kind: 'refused'; readonly code: string };

/** One page of the decision history of a request, newest first: at most `limit` transitions since the request was
 *  created, from `before` on; a row of another request is left out here as well. The hub may answer a page without a
 *  transition that names a next one: it reads on, so a page without one is the end; a cursor that repeats is
 *  `unavailable` (a hub cannot keep the browser looping). */
export async function loadHistory(
  context: Pick<TasksContext, 'client'>,
  org: string,
  wg: string,
  request: Pick<MergeRequest, 'id' | 'created_at'>,
  limit: number,
  before: string | null = null,
): Promise<History> {
  const query = new URLSearchParams({
    action: AUDIT_ACTION,
    wg,
    target: request.id,
    from: request.created_at,
    limit: String(limit),
    ...(before !== null && { before }),
  });
  const seen = new Set<string>();
  // the hub counts on the first page only
  let total: number | null = null;
  for (;;) {
    let answer: unknown;
    try {
      answer = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/audit?${query.toString()}`);
    } catch (caught) {
      if (caught instanceof HubError && (caught.code === 'forbidden' || caught.code === 'not_found')) {
        return { kind: 'refused', code: caught.code };
      }
      throw caught;
    }
    if (!isRecord(answer) || !Array.isArray(answer.rows)) throw new HubError('unavailable', 200);
    const events = answer.rows
      .filter((row) => isRecord(row) && row.target_id === request.id)
      .map((row) => {
        const event = eventOfAuditRow(row);
        if (event === null) throw new HubError('unavailable', 200);
        return event;
      });
    const next = nextOf(answer);
    total ??= totalOf(answer);
    if (events.length > 0 || next === null) return { kind: 'events', events, next, total };
    if (seen.has(next)) throw new HubError('unavailable', 200);
    seen.add(next);
    query.set('before', next);
  }
}
