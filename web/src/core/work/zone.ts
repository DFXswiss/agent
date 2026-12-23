// The reader's time zone in the shared read of the per-reader object (ADR-906 section 12, invariant 15; work package
// WM-09). Whether a task is overdue is a state of the hub for the reader's day (`task_reader.overdue`); the hub takes the
// day of the time zone a read names in `tz` and the UTC day without it. Every read that brings readers - the task list
// of a workgroup (`core/tasks/list.ts`) and `GET /v1/tasks/{task}` (`core/tasks/send.ts`) - names the browser's zone
// through `readerZone`, while the hub has work management on: the hub takes `tz` only then (an older hub and one with
// the switch off refuse it like any parameter a route does not have), so with the switch off every read stays as it
// was and asks nothing new. The client computes no day of its own.
//
// The hub takes `UTC` or the name of a region's zone that its zone database lists (`Europe/Zurich`). A browser that
// reports another form names UTC; one that reports a name the hub's list does not hold (an old name such as
// `Asia/Calcutta`) is refused at `/tz` (`zoneRefused`), and the read is made again without `tz`, for the UTC day.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { StoreState } from '../store/store';
import { workManagementOn } from './features';

/** The form of a zone the hub takes (`ZONE_RE` of `agent_hub.tasks.days`, `common.json#/$defs/reader_tz`). */
export const ZONE =
  /^(UTC|(Africa|America|Antarctica|Arctic|Asia|Atlantic|Australia|Europe|Indian|Pacific|Etc)(\/[A-Za-z0-9_+-]{1,32}){1,2})$/;

/** The zone the browser reports (`Intl`), asked anew on every read: a person who travels gets the day of the place. */
export const reportedZone = (): unknown => Intl.DateTimeFormat().resolvedOptions().timeZone;

/** The browser's zone as the hub takes it: its name when it has the hub's form, else `UTC`. */
export function browserZone(reported: () => unknown = reportedZone): string {
  let name: unknown;
  try {
    name = reported();
  } catch {
    return 'UTC';
  }
  return typeof name === 'string' && ZONE.test(name) ? name : 'UTC';
}

/** The `tz` of a read that brings readers: the browser's zone while the hub has work management on, else none. */
export function readerZone(state: StoreState, reported: () => unknown = reportedZone): string | null {
  return workManagementOn(state) ? browserZone(reported) : null;
}

/** Whether a read was refused for its zone alone (`400 request_invalid` at `/tz`). */
export function zoneRefused(error: unknown): boolean {
  if (!(error instanceof HubError) || error.code !== 'request_invalid' || !isRecord(error.detail)) return false;
  const pointers = error.detail.pointers;
  return Array.isArray(pointers) && pointers.length === 1 && pointers[0] === '/tz';
}

/** The zones the hub refused at `/tz` in this page (`markRefused`): it answered for the UTC day instead. */
const REFUSED = new Set<string>();

/** Remembers that the hub refused `zone` and answered the read again for the UTC day (WM-11). */
export function markRefused(zone: string): void {
  REFUSED.add(zone);
}

/**
 * The zone the hub's answers to a read named with `zone` are for: `zone`, or `UTC` once the hub refused it. The part
 * of a query the browser evaluates takes this one, so one query has one day (ADR-906 section 6, WM-11).
 */
export function servedZone(zone: string): string {
  return REFUSED.has(zone) ? 'UTC' : zone;
}

/**
 * A read that brings readers: `read(tz)` with the reader's zone while the hub has work management on (`readerZone`),
 * else `read(null)` as before; a zone the hub does not list (`zoneRefused`) is read again without it, for the UTC day,
 * and remembered (`markRefused`). The caller makes the request itself, so the module that reads the hub stays the one
 * that names it.
 */
export async function readWithZone(state: StoreState, read: (tz: string | null) => Promise<unknown>): Promise<unknown> {
  const zone = readerZone(state);
  try {
    return await read(zone);
  } catch (error) {
    if (zone === null || !zoneRefused(error)) throw error;
    markRefused(zone);
    return read(null);
  }
}
