// The file changes of one session for their list page (06-web.md section 5.2, HOT-05): the `session.file` events
// between two events of the workgroup, both included, read newest first page by page (`GET
// /v1/scopes/{wg}/events?kinds=session.file&task=…&session=…`). The chat shows a run of them as one row with the
// newest ten and links here with the span of that run. The events are opened by the reader of the page and not stored.
import { parseTime } from '../encoding/time';
import { eventsBefore } from '../net/pages';
import type { SignedClient } from '../net/signedFetch';
import type { StoredEvent } from '../net/sse';
import type { ListPage } from '../org/pages';
import type { EventEntry } from '../store/slices/events';
import type { TimelineItem } from './timeline';

export const FILE_KIND = 'session.file';
/** The file changes of one page. */
export const FILES_READ = 100;

export interface FileSpan {
  readonly org: string;
  readonly wg: string;
  /** The task of the page: a session of another task has no change in it. */
  readonly task: string;
  readonly session: string;
  /** `scope_seq` of the first and of the last event of the span. */
  readonly from: number;
  readonly to: number;
}

export interface FilesContext {
  readonly client: Pick<SignedClient, 'request'>;
  /** Reads events of a scope of `org` without storing them: the member's event reader, for support the reader of a
   *  released workgroup (`supportReader`). */
  readonly read: (org: string, scopeId: string, items: readonly StoredEvent[]) => Promise<EventEntry[]>;
}

/** The address of the list page of the file changes `from` … `to` of a session, below the task's address `pages`
 *  (`ui/task-pages.ts`). */
export const filesPath = (pages: string, session: string, from: number, to: number): string =>
  `${pages}/sessions/${encodeURIComponent(session)}/files?from=${from}&to=${to}`;

/** A file change as the chat shows it; one that could not be read is a neutral item with its code. */
function itemOf(entry: EventEntry, session: string): TimelineItem {
  const base = { key: `e${entry.scopeSeq}`, seq: entry.scopeSeq, sessionId: session, author: null, subagent: null };
  if (entry.status !== 'verified') {
    const code = entry.code ?? entry.status;
    return { ...base, kind: 'unverifiable', source: 'unverifiable', at: 0, body: null, code };
  }
  const at = parseTime(entry.header!.ts);
  return { ...base, kind: FILE_KIND, source: 'event', at, body: entry.body, code: null };
}

/** One page of the span, newest first: the events below `before` (null: from its last event on). */
export async function loadSessionFiles(
  context: FilesContext,
  span: FileSpan,
  before: string | null,
): Promise<ListPage<TimelineItem>> {
  const { org, wg, task, session, from, to } = span;
  const query = { kinds: [FILE_KIND], task, session };
  const below = before === null ? to + 1 : Number(before);
  const page = await eventsBefore(context.client, wg, query, below, FILES_READ);
  const events = page.events.filter((item) => item.scope_seq >= from && item.scope_seq < below);
  // a hub must not slip a change of another task into the list: the signed header names the task
  const read = (await context.read(org, wg, events)).filter(
    ({ status, header }) => status !== 'verified' || header!.task === task,
  );
  const next = page.nextBefore;
  return {
    rows: read.map((entry) => itemOf(entry, session)).sort((a, b) => b.seq - a.seq),
    nextBefore: next === null || next <= from ? null : String(next),
    truncated: false,
  };
}
