// The timeline of a topic in the web client (ADR-906 section 5; work package WM-22). The hub computes it
// (`GET /v1/orgs/{org}/topics/{topic}/timeline`, WM-09, `org:member`): the epics of the topic in the workgroups the
// reader reads, by rank - or with `parent` the children of one epic -, each with its span (its own dates, else the span
// of its direct children), the `blocks` links between two rows of the page with `late`, a summary over the topic, the
// window the figures are for, and a cursor of the next page with the number of all rows. A link to a task the reader
// cannot read is neither answered nor counted (invariant 2); the client counts nothing of its own (invariant 7).
//
// - **The window and the zoom.** A zoom is a number of days the page shows at once: a week view of four weeks, a month
//   view of 91 days (the hub's default window) and a quarter view of 364 days. The page pages through time by whole
//   windows instead of scrolling sideways (calm pages C12). The reader's day is the hub's: a read that names no window
//   gets the 91 days from the reader's day, and the page takes its start as "today"; a later window names `from` and
//   `to` (at most 731 days apart, the hub's bound). The read names the reader's time zone in `tz` (`core/work/zone.ts`),
//   and once the hub refused a zone the read is made again for the UTC day.
// - **The rows** enter the store like the rows of every list (`putTasks`), with their per-reader objects; the page shows
//   them through the shared parts (the key before the title, the overdue state of the hub).
// - **A change of the dates** is the one write of a task's fields (`PUT /v1/tasks/{task}/fields` with `start_date` and
//   `due_date`, `putFields`): the hub judges it (the start never after the due date) and answers the row; the page then
//   reads its timeline again, whose spans and links the hub computes anew.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { isTaskRow, putTasks, type TaskRow } from '../store/slices/tasks';
import type { TasksContext } from '../tasks/pull';
import { putFields, type WorkFields } from '../tasks/tickets';
import { addDays, isDay } from './days';
import { putListReaders } from './reader';
import { markRefused, readerZone, servedZone, zoneRefused } from './zone';

/** The zooms of the page and the days each shows at once (module comment). */
export const ZOOMS = ['week', 'month', 'quarter'] as const;
export type Zoom = (typeof ZOOMS)[number];
export const ZOOM_DAYS: Readonly<Record<Zoom, number>> = { week: 28, month: 91, quarter: 364 };
/** The zoom of a page whose address names none: the hub's default window. */
export const DEFAULT_ZOOM: Zoom = 'month';

/** The rows of the landing page (calm pages C3: at most ten, the rest on the full list). */
export const TIMELINE_SHOWN = 10;
/** The rows of a page of the full list (the hub's bound of a page). */
export const TIMELINE_PAGE = 100;

export const isZoom = (value: unknown): value is Zoom => (ZOOMS as readonly unknown[]).includes(value);

/** The span of a row: its own dates, else from its children; null where neither the task nor a child has a date. */
export interface Span {
  readonly start: string;
  readonly due: string;
  readonly fromChildren: boolean;
}

/** A `blocks` link between two rows of the page: `from` blocks `to`; `late` where `from` ends after `to` starts. */
export interface TimelineLink {
  readonly id: string;
  readonly from: string;
  readonly to: string;
  readonly late: boolean;
}

export interface TimelineSummary {
  readonly epicsOpen: number;
  readonly dueInWindow: number;
  readonly lateLinks: number;
}

/** One page of the timeline as the hub answers it. */
export interface TimelinePage {
  /** The task IDs of the rows in the hub's order. */
  readonly ids: readonly string[];
  readonly spans: Readonly<Record<string, Span | null>>;
  readonly links: readonly TimelineLink[];
  readonly summary: TimelineSummary;
  readonly window: { readonly from: string; readonly to: string };
  readonly next: string | null;
  readonly total: number;
}

/** What a read asks: the window (both or none), the epic whose children it lists, the page. */
export interface TimelineAsk {
  readonly window: { readonly from: string; readonly to: string } | null;
  readonly parent?: string | null;
  readonly cursor?: string | null;
  readonly limit: number;
}

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

const CURSOR = /^[A-Za-z0-9_-]{1,256}$/;

function spanOf(value: unknown): Span | null | undefined {
  if (value === null) return null;
  if (!isRecord(value) || !isDay(value.start) || !isDay(value.due) || typeof value.from_children !== 'boolean') {
    return undefined;
  }
  return { start: value.start, due: value.due, fromChildren: value.from_children };
}

function linkOf(value: unknown): TimelineLink | null {
  if (
    !isRecord(value) ||
    typeof value.link_id !== 'string' ||
    typeof value.from_task_id !== 'string' ||
    typeof value.to_task_id !== 'string' ||
    typeof value.late !== 'boolean'
  ) {
    return null;
  }
  return { id: value.link_id, from: value.from_task_id, to: value.to_task_id, late: value.late };
}

/** The answer in its form, or null (module comment: an answer of another form is no answer of the hub). */
export function timelineOf(body: unknown): (TimelinePage & { readonly rows: readonly TaskRow[] }) | null {
  if (!isRecord(body) || !Array.isArray(body.rows) || !Array.isArray(body.links)) return null;
  const rows: TaskRow[] = [];
  const spans: Record<string, Span | null> = {};
  for (const item of body.rows) {
    if (!isRecord(item) || !isTaskRow(item.task)) return null;
    const span = spanOf(item.span);
    if (span === undefined) return null;
    rows.push(item.task);
    spans[item.task.task_id] = span;
  }
  const links = body.links.map(linkOf);
  if (links.some((link) => link === null)) return null;
  const { summary, window } = body;
  if (
    !isRecord(summary) ||
    !isCount(summary.epics_open) ||
    !isCount(summary.due_in_window) ||
    !isCount(summary.late_links) ||
    !isRecord(window) ||
    !isDay(window.from) ||
    !isDay(window.to) ||
    !isCount(body.total) ||
    !(body.next_cursor === null || (typeof body.next_cursor === 'string' && CURSOR.test(body.next_cursor)))
  ) {
    return null;
  }
  return {
    rows,
    ids: rows.map((row) => row.task_id),
    spans,
    links: links as TimelineLink[],
    summary: { epicsOpen: summary.epics_open, dueInWindow: summary.due_in_window, lateLinks: summary.late_links },
    window: { from: window.from, to: window.to },
    next: body.next_cursor as string | null,
    total: body.total,
  };
}

/** The address of a read (module comment). */
export function timelinePath(org: string, topic: string, ask: TimelineAsk, zone: string | null): string {
  const params = new URLSearchParams();
  if (ask.window !== null) {
    params.set('from', ask.window.from);
    params.set('to', ask.window.to);
  }
  if (ask.parent != null) params.set('parent', ask.parent);
  if (ask.cursor != null) params.set('cursor', ask.cursor);
  params.set('limit', String(ask.limit));
  if (zone !== null) params.set('tz', zone);
  return `/v1/orgs/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/timeline?${params}`;
}

/** Reads one page of the timeline of `topic` (module comment); its rows and readers enter the store. */
export async function loadTimeline(
  context: TasksContext,
  org: string,
  topic: string,
  ask: TimelineAsk,
): Promise<TimelinePage> {
  const generation = context.store.generation;
  const reported = readerZone(context.store.getState());
  const zone = reported === null ? null : servedZone(reported);
  let body: unknown;
  try {
    body = await context.client.request('GET', timelinePath(org, topic, ask, zone));
  } catch (failure) {
    // a zone the hub does not list: the read again, for the UTC day (`core/work/zone.ts`)
    if (zone === null || zone === 'UTC' || !zoneRefused(failure)) throw failure;
    markRefused(zone);
    body = await context.client.request('GET', timelinePath(org, topic, ask, 'UTC'));
  }
  const page = timelineOf(body);
  if (page === null) throw new HubError('unavailable', 200);
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation === generation) {
    putTasks(context.store, page.rows);
    putListReaders(context.store, body, page.ids);
  }
  const { rows: _rows, ...rest } = page;
  return rest;
}

/** The window of a zoom that starts on `from`. */
export const windowOf = (from: string, zoom: Zoom): { readonly from: string; readonly to: string } => ({
  from,
  to: addDays(from, ZOOM_DAYS[zoom] - 1),
});

/** The dates of a task as the timeline moves its bar: the own dates it holds, each moved by `days`. */
export function movedDates(row: TaskRow, days: number): WorkFields {
  const own = row as TaskRow & { readonly start_date?: string | null; readonly due_date?: string | null };
  return {
    ...(isDay(own.start_date) && { start_date: addDays(own.start_date, days) }),
    ...(isDay(own.due_date) && { due_date: addDays(own.due_date, days) }),
  };
}

/** The own dates of a task row (null where it has none). */
export function ownDates(row: TaskRow): { readonly start: string | null; readonly due: string | null } {
  const own = row as TaskRow & { readonly start_date?: unknown; readonly due_date?: unknown };
  return { start: isDay(own.start_date) ? own.start_date : null, due: isDay(own.due_date) ? own.due_date : null };
}

/** Writes the dates of `row` (module comment); the store holds the hub's row once it answers. */
export function writeDates(context: TasksContext, row: TaskRow, dates: WorkFields): Promise<TaskRow> {
  return putFields(context, row, dates);
}
