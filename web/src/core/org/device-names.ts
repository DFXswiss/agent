// Devices without a label get the hardware name their runner proposed (`name-hint.ts`) as their label – written once
// by an admin's client, without a dialog: labels are sealed and signed `device.profile` events, so only a client can
// write them, never the hub. A label that exists (a person's, or an earlier proposal) is never replaced. The set of
// labelled devices is built from the unchecked headers (`kind`, `ref`) of every page of the org's `device.profile`
// events as the hub answered them – not from the store, which evicts old entries – plus the `device.profile` events the
// store holds (live inflow), whatever their reader status: a label that is unverifiable or still pending counts as
// much as a verified one. More than `PROFILE_PAGES` pages, or an event whose header names no device, writes nothing.
// Only an admin of the org writes, at most once per org and sign-in; a failure (no current org key, a refusal) is
// tried again at the next open.
import { DEVICE } from '../log/state';
import { eventsBefore, NEWEST, PAGE_MAX } from '../net/pages';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import { assertStoreGeneration, type TasksContext } from '../tasks/pull';
import { actorOf } from './batch';
import { DEVICE_PROFILE, type HubDevice, loadOrgDevices, renameDevice } from './devices';

/** Pages of the hub's device list read at most (`LIMIT_MAX` devices each). */
export const MAX_PAGES = 50;
/** Pages of `device.profile` events read at most (`PAGE_MAX` events each). */
export const PROFILE_PAGES = 20;

/** The device an event names as a `device.profile` in its unchecked header; null when the event has no header, is of
 *  another kind or names no device. */
function profileRef(event: unknown): string | null {
  const header = isRecord(event) && isRecord(event.header) ? event.header : null;
  if (header === null || header.kind !== DEVICE_PROFILE) return null;
  return typeof header.ref === 'string' && header.ref !== '' ? header.ref : null;
}

/**
 * Reads every page of the org's `device.profile` events (also into the store, for the names on screen); the devices
 * they name, from the events as answered. Null when there are more than `PROFILE_PAGES` pages or an event names no
 * device: then a label of any device cannot be ruled out.
 */
async function pullProfiles(context: TasksContext, generation: number, org: string): Promise<Set<string> | null> {
  const found = new Set<string>();
  let before: number = NEWEST;
  for (let page = 0; page < PROFILE_PAGES; page += 1) {
    assertStoreGeneration(context.store, generation);
    const read = await eventsBefore(context.client, org, { kinds: [DEVICE_PROFILE] }, before, PAGE_MAX);
    assertStoreGeneration(context.store, generation);
    for (const item of read.events) {
      const ref = profileRef(item.event);
      if (ref === null) return null;
      found.add(ref);
    }
    await context.ingest(org, org, read.events);
    assertStoreGeneration(context.store, generation);
    if (read.nextBefore === null) return found;
    before = read.nextBefore;
  }
  return null;
}

/** The devices a `device.profile` event in the store names, whatever its reader status (unchecked header). */
export function profiled(state: StoreState, org: string): ReadonlySet<string> {
  const scope = state.events[org];
  const found = new Set<string>();
  for (const entry of scope === undefined ? [] : scope.entries.values()) {
    const ref = profileRef(entry.event);
    if (ref !== null) found.add(ref);
  }
  return found;
}

/** Every row of the hub's device list, page by page (at most `MAX_PAGES`). */
async function hubDevices(context: TasksContext, generation: number, org: string): Promise<HubDevice[]> {
  const rows: HubDevice[] = [];
  let before: string | null = null;
  for (let page = 0; page < MAX_PAGES; page += 1) {
    assertStoreGeneration(context.store, generation);
    const read = await loadOrgDevices(context, org, before);
    assertStoreGeneration(context.store, generation);
    rows.push(...read.rows);
    if (read.nextBefore === null) break;
    before = read.nextBefore;
  }
  return rows;
}

/** The devices of `rows` that get their proposal: active device members of the log that neither `read` (the devices
 *  the pages of `device.profile` events name) nor a `device.profile` event in the store names. */
export function unnamed(
  state: StoreState,
  org: string,
  rows: readonly HubDevice[],
  read: ReadonlySet<string>,
): { readonly device: string; readonly name: string }[] {
  const log = orgEntry(state.orgs, org).log;
  if (log === null) return [];
  const stored = profiled(state, org);
  return rows.flatMap((row) =>
    row.name_hint === undefined ||
    read.has(row.device_id) ||
    stored.has(row.device_id) ||
    log.state.member(row.device_id)?.kind !== DEVICE
      ? []
      : [{ device: row.device_id, name: row.name_hint }],
  );
}

/** Labels every device of `org` without one by its proposal (module comment); the devices labelled. Throws the pull's,
 *  the list's or the hub's error. */
export async function labelUnnamedDevices(context: TasksContext, org: string): Promise<string[]> {
  const generation = context.store.generation;
  const actor = actorOf(context.store, org);
  if (!actor.log.state.isAdmin(actor.userId)) return [];
  const read = await pullProfiles(context, generation, org);
  if (read === null) return [];
  const rows = await hubDevices(context, generation, org);
  const labelled: string[] = [];
  for (const { device, name } of unnamed(context.store.getState(), org, rows, read)) {
    assertStoreGeneration(context.store, generation);
    await renameDevice(context, org, device, name);
    assertStoreGeneration(context.store, generation);
    labelled.push(device);
  }
  return labelled;
}

const attempted = new WeakMap<object, Set<string>>();

/** `labelUnnamedDevices` at most once per org and store generation (a sign-in) once it succeeded; a failure is tried
 *  at the next open. */
export function labelUnnamedDevicesOnce(context: TasksContext, org: string): Promise<unknown> {
  let done = attempted.get(context.store);
  if (done === undefined) {
    done = new Set();
    attempted.set(context.store, done);
  }
  const key = `${context.store.generation} ${context.store.getState().me.userId} ${org}`;
  if (done.has(key)) return Promise.resolve(null);
  done.add(key);
  return labelUnnamedDevices(context, org).catch(() => {
    done!.delete(key);
    return null;
  });
}
