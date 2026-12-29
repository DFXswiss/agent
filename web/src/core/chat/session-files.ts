// The file changes of one session for their list page (06-web.md section 5.2, HOT-05): the `session.file` events
// between two events of the workgroup, both included, read newest first page by page (`GET
// /v1/scopes/{wg}/events?kinds=session.file&task=…&session=…`). The chat shows a run of them as one row with the
// newest ten and links here with the span of that run. The events are opened by the reader of the page and not stored.
// A run is a stretch of the timeline, whose order is the time and then the event (`timeline.ts`): its events need not
// follow each other, and a change of another run can lie between them. So the address names the range of the events,
// which the pages are read by, and the place of the first and of the last change in the order of the timeline, which
// decides what belongs to the run.
import { eventsBefore } from '../net/pages';
import type { SignedClient } from '../net/signedFetch';
import type { StoredEvent } from '../net/sse';
import type { ListPage } from '../org/pages';
import type { EventEntry } from '../store/slices/events';
import { eventTime, type TimelineItem } from './timeline';

export const FILE_KIND = 'session.file';
/** The file changes of one page. */
export const FILES_READ = 100;

/** A place in the order of the timeline: the time of an event, then its `scope_seq`. */
export interface Place {
  readonly at: number;
  readonly seq: number;
}

/** What the address of a list page names of its run. */
export interface FileRun {
  /** The lowest and the highest `scope_seq` of the run, both included. */
  readonly from: number;
  readonly to: number;
  /** The places of the first and of the last change of the run; null where the address names none (every change of the
   *  range belongs to the list then). */
  readonly first: Place | null;
  readonly last: Place | null;
}

export interface FileSpan extends FileRun {
  readonly org: string;
  readonly wg: string;
  /** The task of the page: a session of another task has no change in it. */
  readonly task: string;
  readonly session: string;
}

export interface FilesContext {
  readonly client: Pick<SignedClient, 'request'>;
  /** Reads events of a scope of `org` without storing them: the member's event reader, for support the reader of a
   *  released workgroup (`supportReader`). */
  readonly read: (org: string, scopeId: string, items: readonly StoredEvent[]) => Promise<EventEntry[]>;
}

/** The run of these changes, which stand in the order of the timeline (at least one). */
export function runOf(files: readonly Place[]): FileRun {
  const place = ({ at, seq }: Place): Place => ({ at, seq });
  const first = place(files[0]!);
  // no spread into `Math.min`: a run may hold more files than a call takes arguments
  const from = files.reduce((lowest, { seq }) => Math.min(lowest, seq), first.seq);
  const to = files.reduce((highest, { seq }) => Math.max(highest, seq), first.seq);
  return { from, to, first, last: place(files[files.length - 1]!) };
}

const placeText = ({ at, seq }: Place): string => `${at}.${seq}`;

/** The address of the list page of a run of file changes of a session, below the task's address `pages`
 *  (`ui/task-pages.ts`). */
export function filesPath(pages: string, session: string, { from, to, first, last }: FileRun): string {
  const places = first === null || last === null ? '' : `&first=${placeText(first)}&last=${placeText(last)}`;
  return `${pages}/sessions/${encodeURIComponent(session)}/files?from=${from}&to=${to}${places}`;
}

/** A whole number of an address, else null. */
function integer(value: string | null | undefined): number | null {
  const number = value === null || value === undefined || value === '' ? Number.NaN : Number(value);
  return Number.isSafeInteger(number) ? number : null;
}

/** A whole number of an address from 0 on, else null. */
function whole(value: string | null | undefined): number | null {
  const number = integer(value);
  return number !== null && number >= 0 ? number : null;
}

/** A place `placeText` wrote: the time counts from 1970, so one before it is below 0. */
function placeIn(value: string | null): Place | null {
  const parts = (value ?? '').split('.');
  const at = integer(parts[0]);
  const seq = whole(parts[1]);
  return at === null || seq === null ? null : { at, seq };
}

/** The run the query of a list page names (`filesPath`); a range it does not name is the whole session. */
export const runIn = (query: URLSearchParams): FileRun => ({
  from: whole(query.get('from')) ?? 0,
  to: whole(query.get('to')) ?? Number.MAX_SAFE_INTEGER - 1,
  first: placeIn(query.get('first')),
  last: placeIn(query.get('last')),
});

/** Whether `a` stands at `b` or before it in the timeline (`compare` of `timeline.ts`). */
const upTo = (a: Place, b: Place): boolean => a.at < b.at || (a.at === b.at && a.seq <= b.seq);

/** A file change as the chat shows it; one that could not be read is a neutral item with its code. */
function itemOf(entry: EventEntry, session: string): TimelineItem {
  const { scopeSeq: seq } = entry;
  const base = { key: `e${seq}`, seq, at: eventTime(entry), sessionId: session, author: null, subagent: null };
  if (entry.status !== 'verified') {
    const code = entry.code ?? entry.status;
    return { ...base, kind: 'unverifiable', source: 'unverifiable', body: null, code };
  }
  return { ...base, kind: FILE_KIND, source: 'event', body: entry.body, code: null };
}

/** One page of the span, newest first: the events below `before` (null: from its last event on). */
export async function loadSessionFiles(
  context: FilesContext,
  span: FileSpan,
  before: string | null,
): Promise<ListPage<TimelineItem>> {
  const { org, wg, task, session, from, to, first, last } = span;
  const query = { kinds: [FILE_KIND], task, session };
  const below = before === null ? to + 1 : Number(before);
  const page = await eventsBefore(context.client, wg, query, below, FILES_READ);
  const events = page.events.filter((item) => item.scope_seq >= from && item.scope_seq < below);
  // a hub must not slip a change of another task into the list: the signed header names the task
  const read = (await context.read(org, wg, events)).filter(
    ({ status, header }) => status !== 'verified' || header!.task === task,
  );
  const next = page.nextBefore;
  const rows = read
    .map((entry) => itemOf(entry, session))
    // a change of another run between the events of this one is not of it
    .filter((item) => (first === null || upTo(first, item)) && (last === null || upTo(item, last)));
  return {
    rows: rows.sort((a, b) => b.seq - a.seq),
    nextBefore: next === null || next <= from ? null : String(next),
    truncated: false,
  };
}
