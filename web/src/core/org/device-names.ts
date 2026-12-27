// Devices without a label get a label from what their runner names (`name-hint.ts`): "<host name> · <hardware>", or the
// hardware alone while the hub knows no host name (ADR-3033) – written once by an admin's client, without a dialog:
// labels are sealed and signed `device.profile` events, so only a client can write them, never the hub. A label that
// exists is never replaced, with one exception: a device whose newest `device.profile` is verified and names exactly
// its hardware name (an earlier proposal) is relabelled once to "<host name> · <hardware>" when the hub knows its host
// name; the new label no longer equals the hardware name, so this happens once. The set of labelled devices and the
// newest `device.profile` of each are built from the unchecked headers (`kind`, `ref`) of every page of the org's
// `device.profile` events as the hub answered them – not from the store, which evicts old entries – plus the
// `device.profile` events the store holds (live inflow), whatever their reader status: a label that is unverifiable or
// still pending counts as much as a verified one and is never replaced, and so is a newest event the store does not
// hold verified. More than `PROFILE_PAGES` pages, or an event whose header names no device, writes nothing. A label
// a person sets between that read and the write is never replaced either: directly before each write the events are
// read again and the label is written only when the fresh read gives the same one (`stillProposed`).
// Only an admin of the org writes, at most once per org and sign-in; a failure (no current org key, a refusal) is
// tried again at the next open.
import { DEVICE } from '../log/state';
import { eventsBefore, NEWEST, PAGE_MAX } from '../net/pages';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { actorOf, refuse } from './batch';
import { DEVICE_PROFILE, type HubDevice, loadOrgDevices, renameDevice } from './devices';
import { isHostHint, proposedLabel } from './name-hint';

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

/** Keeps the higher of `seq` and the one `found` holds for `ref`. */
function newest(found: Map<string, number>, ref: string, seq: number): void {
  if ((found.get(ref) ?? -1) < seq) found.set(ref, seq);
}

/**
 * Reads every page of the org's `device.profile` events (also into the store, for the names on screen; not after a
 * sign-out); the devices they name with the `scope_seq` of the newest event of each, from the events as answered. Null
 * when there are more than `PROFILE_PAGES` pages or an event names no device: then a label of any device cannot be
 * ruled out.
 */
async function pullProfiles(
  context: TasksContext,
  org: string,
  generation: number,
): Promise<Map<string, number> | null> {
  const found = new Map<string, number>();
  let before: number = NEWEST;
  for (let page = 0; page < PROFILE_PAGES; page += 1) {
    const read = await eventsBefore(context.client, org, { kinds: [DEVICE_PROFILE] }, before, PAGE_MAX);
    for (const item of read.events) {
      const ref = profileRef(item.event);
      if (ref === null) return null;
      newest(found, ref, item.scope_seq);
    }
    // an answer after a sign-out writes nothing into the next person's store
    if (context.store.generation !== generation) refuse('unauthorized');
    await context.ingest(org, org, read.events);
    if (read.nextBefore === null) return found;
    before = read.nextBefore;
  }
  return null;
}

/** The devices a `device.profile` event in the store names, whatever its reader status (unchecked header), with the
 *  `scope_seq` of the newest such event of each. */
export function profiled(state: StoreState, org: string): ReadonlyMap<string, number> {
  const scope = state.events[org];
  const found = new Map<string, number>();
  for (const entry of scope === undefined ? [] : scope.entries.values()) {
    const ref = profileRef(entry.event);
    if (ref !== null) newest(found, ref, entry.scopeSeq);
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

/** The label of the store's entry at `seq` when it is a verified `device.profile` of `device`, else null (also when
 *  the store does not hold it). */
function verifiedLabel(state: StoreState, org: string, device: string, seq: number): string | null {
  const entry = state.events[org]?.entries.get(seq);
  if (entry === undefined || entry.status !== 'verified' || entry.header === null) return null;
  if (entry.header.kind !== DEVICE_PROFILE || entry.header.ref !== device) return null;
  return isRecord(entry.body) && typeof entry.body.label === 'string' ? entry.body.label : null;
}

/** The label `row` gets (module comment), or null: its proposal when no `device.profile` names it; when the newest
 *  one is verified and names exactly its hardware name, "<host name> · <hardware>" if the hub knows its host name -
 *  never when that hardware name is the host name itself (`isHostHint`, a computer without a model). The label
 *  written then always differs from the present one, which is the hardware name alone. */
function labelFor(state: StoreState, org: string, row: HubDevice, seq: number | undefined): string | null {
  if (seq === undefined) return proposedLabel(row.host_name, row.name_hint);
  if (row.host_name === undefined || row.name_hint === undefined || isHostHint(row.host_name, row.name_hint))
    return null;
  if (verifiedLabel(state, org, row.device_id, seq) !== row.name_hint) return null;
  return proposedLabel(row.host_name, row.name_hint, false);
}

/** The devices of `rows` that get a label, with it: active device members of the log, labelled by `labelFor` with the
 *  newest `device.profile` of each that `read` (from the pages of `device.profile` events) or the store names. */
export function unnamed(
  state: StoreState,
  org: string,
  rows: readonly HubDevice[],
  read: ReadonlyMap<string, number>,
): { readonly device: string; readonly name: string }[] {
  const log = orgEntry(state.orgs, org).log;
  if (log === null) return [];
  const stored = profiled(state, org);
  return rows.flatMap((row) => {
    if (log.state.member(row.device_id)?.kind !== DEVICE) return [];
    const seqs = [read.get(row.device_id), stored.get(row.device_id)].filter((seq): seq is number => seq !== undefined);
    const name = labelFor(state, org, row, seqs.length === 0 ? undefined : Math.max(...seqs));
    return name === null ? [] : [{ device: row.device_id, name }];
  });
}

/** Labels every device of `org` without one by its proposal and relabels a hardware-only one once (module comment);
 *  the devices labelled. Throws the pull's, the list's or the hub's error. */
export async function labelUnnamedDevices(context: TasksContext, org: string): Promise<string[]> {
  const generation = context.store.generation;
  const actor = actorOf(context.store, org);
  if (!actor.log.state.isAdmin(actor.userId)) return [];
  const read = await pullProfiles(context, org, generation);
  if (read === null) return [];
  const rows = await hubDevices(context, org);
  // the devices to label come from the store: never from the next person's
  if (context.store.generation !== generation) refuse('unauthorized');
  const labelled: string[] = [];
  const byDevice = new Map(rows.map((row) => [row.device_id, row]));
  for (const { device, name } of unnamed(context.store.getState(), org, rows, read)) {
    if (!(await stillProposed(context, org, generation, byDevice.get(device)!, name))) continue;
    await renameDevice(context, org, device, name);
    labelled.push(device);
  }
  return labelled;
}

/** Whether `row` still gets `name` on a fresh read of the org's `device.profile` events, made directly before its
 *  write: a label a person set since the first read (newer than it, verified or not) is never replaced. */
async function stillProposed(
  context: TasksContext,
  org: string,
  generation: number,
  row: HubDevice,
  name: string,
): Promise<boolean> {
  const fresh = await pullProfiles(context, org, generation);
  if (fresh === null) return false;
  if (context.store.generation !== generation) refuse('unauthorized');
  return unnamed(context.store.getState(), org, [row], fresh)[0]?.name === name;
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
