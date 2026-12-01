// Devices without a label get the hardware name their runner proposed (`name-hint.ts`) as their label – written once
// by an admin's client, without a dialog: labels are sealed and signed `device.profile` events, so only a client can
// write them, never the hub. A label that exists (a person's, or an earlier proposal) is never replaced: it writes only
// after every page of the org's `device.profile` events was read (at most `PROFILE_PAGES`; a longer history writes
// nothing), and a device with any `device.profile` event counts as labelled – whatever the reader makes of it
// (verified, pending, locked or unverifiable): kind and device are taken from the event's raw header. The labelled
// devices are collected from the pages as they are read, not from the store, which evicts its oldest events; the
// store's own `device.profile` events (e.g. from the live channel) count as well. When in doubt nothing is written: a
// `device.profile` event that names no device, or an event of the pages without a kind, writes nothing at all.
// Only an admin of the org writes, at most once per org and sign-in; a failure (no current org key, a refusal) is
// tried again at the next open.
import { DEVICE } from '../log/state';
import { eventsBefore, NEWEST, PAGE_MAX } from '../net/pages';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { actorOf } from './batch';
import { DEVICE_PROFILE, type HubDevice, loadOrgDevices, renameDevice } from './devices';

/** Pages of the hub's device list read at most (`LIMIT_MAX` devices each). */
export const MAX_PAGES = 50;
/** Pages of `device.profile` events read at most (`PAGE_MAX` events each). */
export const PROFILE_PAGES = 20;

/** The raw (unchecked) header of an event, `{}` if it has none. */
const rawHeader = (event: unknown): Record<string, unknown> =>
  isRecord(event) && isRecord(event.header) ? event.header : {};

/** Adds the device a `device.profile` event names (raw header) to `found`; false when it names none (in doubt). Events
 *  of another kind are left out; `strict` (the pages of a `kinds` query) also counts an event without a kind as doubt. */
function addProfiled(found: Set<string>, event: unknown, strict: boolean): boolean {
  const header = rawHeader(event);
  if (header.kind !== DEVICE_PROFILE) return !(strict && typeof header.kind !== 'string');
  if (typeof header.ref !== 'string' || header.ref === '') return false;
  found.add(header.ref);
  return true;
}

/**
 * Reads every page of the org's `device.profile` events (into the store as well) and answers the devices they name,
 * whatever the reader makes of the events; null when there are more than `PROFILE_PAGES` pages or an event names no
 * device (module comment).
 */
async function pullProfiles(context: TasksContext, org: string): Promise<ReadonlySet<string> | null> {
  const found = new Set<string>();
  let before: number = NEWEST;
  for (let page = 0; page < PROFILE_PAGES; page += 1) {
    const read = await eventsBefore(context.client, org, { kinds: [DEVICE_PROFILE] }, before, PAGE_MAX);
    await context.ingest(org, org, read.events);
    if (!read.events.every((item) => addProfiled(found, item.event, true))) return null;
    if (read.nextBefore === null) return found;
    before = read.nextBefore;
  }
  return null;
}

/** The devices `read` names, with those of the `device.profile` events in the store (raw header, any reader status);
 *  null when one of the store's names no device. */
function profiled(state: StoreState, org: string, read: ReadonlySet<string>): ReadonlySet<string> | null {
  const found = new Set(read);
  const scope = state.events[org];
  for (const entry of scope === undefined ? [] : scope.entries.values()) {
    if (!addProfiled(found, entry.event, false)) return null;
  }
  return found;
}

/** Every row of the hub's device list, page by page (at most `MAX_PAGES`). */
async function hubDevices(context: TasksContext, org: string): Promise<HubDevice[]> {
  const rows: HubDevice[] = [];
  let before: string | null = null;
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const read = await loadOrgDevices(context, org, before);
    rows.push(...read.rows);
    if (read.nextBefore === null) break;
    before = read.nextBefore;
  }
  return rows;
}

/** The devices of `rows` that get their proposal: active device members of the log without any `device.profile` – in
 *  `read` (the devices the pages named, `pullProfiles`) or in the store; none when in doubt (module comment). */
export function unnamed(
  state: StoreState,
  org: string,
  rows: readonly HubDevice[],
  read: ReadonlySet<string>,
): { readonly device: string; readonly name: string }[] {
  const log = orgEntry(state.orgs, org).log;
  const labels = profiled(state, org, read);
  if (log === null || labels === null) return [];
  return rows.flatMap((row) =>
    row.name_hint === undefined || labels.has(row.device_id) || log.state.member(row.device_id)?.kind !== DEVICE
      ? []
      : [{ device: row.device_id, name: row.name_hint }],
  );
}

/** Labels every device of `org` without one by its proposal (module comment); the devices labelled. Throws the pull's,
 *  the list's or the hub's error. */
export async function labelUnnamedDevices(context: TasksContext, org: string): Promise<string[]> {
  const actor = actorOf(context.store, org);
  if (!actor.log.state.isAdmin(actor.userId)) return [];
  const read = await pullProfiles(context, org);
  if (read === null) return [];
  const rows = await hubDevices(context, org);
  const labelled: string[] = [];
  for (const { device, name } of unnamed(context.store.getState(), org, rows, read)) {
    await renameDevice(context, org, device, name);
    labelled.push(device);
  }
  return labelled;
}

const attempted = new WeakMap<object, Set<string>>();

/** `labelUnnamedDevices` at most once per org and store (a sign-in) once it succeeded; a failure is tried at the next
 *  open. */
export function labelUnnamedDevicesOnce(context: TasksContext, org: string): Promise<unknown> {
  let done = attempted.get(context.store);
  if (done === undefined) {
    done = new Set();
    attempted.set(context.store, done);
  }
  const key = `${context.store.getState().me.userId} ${org}`;
  if (done.has(key)) return Promise.resolve(null);
  done.add(key);
  return labelUnnamedDevices(context, org).catch(() => {
    done!.delete(key);
    return null;
  });
}
