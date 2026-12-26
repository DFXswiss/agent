// The notes of tasks about a pull request (ADR-2925, docs/platform/pull-request-records.md, "The notes of tasks"):
// `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/notes?before=` - newest first, 50 a page, `before` the `next` of the
// page before (`{notes, next}`), the clear facts of each. One signed request to the Agent API, read at the moment a page
// asks for it; the texts are events of the authors' workgroups, opened in the browser (`sealed.ts` `readNoteTexts`).
import { HubError } from '../net/signedFetch';
import type { PullRef } from '../pulls/address';
import { isRecord } from '../registry';
import { pullPath } from './api';
import { isPullNote, isUuid, PAGE, type PullNote } from './model';
import type { TextContext } from './sealed';

export interface NotePage {
  readonly notes: readonly PullNote[];
  /** The `before` of the older page, null at the end. */
  readonly next: string | null;
}

/** One page of the notes (module comment); `not_found` when the hub keeps no row of the pull request. */
export async function readNotes(
  context: Pick<TextContext, 'client'>,
  org: string,
  ref: PullRef,
  before: string | null,
): Promise<NotePage> {
  const query = before === null ? '' : `?before=${encodeURIComponent(before)}`;
  const answer = await context.client.request('GET', `${pullPath(org, ref)}/notes${query}`);
  if (
    !isRecord(answer) ||
    !Array.isArray(answer.notes) ||
    answer.notes.length > PAGE ||
    !answer.notes.every(isPullNote) ||
    !(answer.next === null || isUuid(answer.next))
  )
    throw new HubError('unavailable', 200);
  return { notes: answer.notes, next: answer.next };
}
