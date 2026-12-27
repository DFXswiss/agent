// The notes of tasks about a pull request (ADR-2925, docs/platform/pull-request-records.md, "The notes of tasks"):
// `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/notes?limit=&before=` - newest first, `limit` a page (at most 50),
// `before` the `next` of the page before (`{notes, next, total}`), the clear facts of each. One signed request to the
// Agent API, read at the moment a page asks for it; the texts are events of the authors' workgroups, opened in the
// browser (`sealed.ts` `readNoteTexts`).
import { HubError } from '../net/signedFetch';
import type { PullRef } from '../pulls/address';
import { isRecord } from '../registry';
import { pullPath } from './api';
import { isPullNote, isUuid, type PullNote } from './model';
import type { TextContext } from './sealed';

/** The most notes the hub counts (`agent_hub.records.notes`); with more, `total` is null. */
export const NOTES_COUNTED = 1000;

export interface NotePage {
  readonly notes: readonly PullNote[];
  /** The `before` of the older page, null at the end. */
  readonly next: string | null;
  /** The number of notes of the pull request, null when there are more than `NOTES_COUNTED`. */
  readonly total: number | null;
}

/** One page of the notes (module comment), at most `limit`; `not_found` when the hub keeps no row of the pull request. */
export async function readNotes(
  context: Pick<TextContext, 'client'>,
  org: string,
  ref: PullRef,
  limit: number,
  before: string | null = null,
): Promise<NotePage> {
  const query = `limit=${limit}${before === null ? '' : `&before=${encodeURIComponent(before)}`}`;
  const answer = await context.client.request('GET', `${pullPath(org, ref)}/notes?${query}`);
  if (
    !isRecord(answer) ||
    !Array.isArray(answer.notes) ||
    answer.notes.length > limit ||
    !answer.notes.every(isPullNote) ||
    !(answer.next === null || isUuid(answer.next)) ||
    !(answer.total === null || (Number.isInteger(answer.total) && (answer.total as number) >= 0))
  )
    throw new HubError('unavailable', 200);
  return { notes: answer.notes, next: answer.next, total: answer.total as number | null };
}
