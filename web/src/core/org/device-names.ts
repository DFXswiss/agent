// Devices without a label get the hardware name their runner proposed (`name-hint.ts`) as their label – written once
// by an admin's client, without a dialog: labels are sealed and signed `device.profile` events, so only a client can
// write them, never the hub. A label that exists (a person's, or an earlier proposal) is never replaced. It writes
// only after the org's device profiles were pulled completely, only as an admin of the org and at most once per org and
// sign-in; a failure (no current org key, a refusal) is tried again at the next open.
import { DEVICE } from '../log/state';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import { pullOnce, type TasksContext } from '../tasks/pull';
import { actorOf } from './batch';
import { DEVICE_PROFILE, type HubDevice, loadOrgDevices, renameDevice, selectDeviceLabels } from './devices';

/** Pages of the hub's device list read at most (`LIMIT_MAX` devices each). */
export const MAX_PAGES = 50;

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

/** The devices of `rows` that get their proposal: active device members of the log without a label. */
export function unnamed(
  state: StoreState,
  org: string,
  rows: readonly HubDevice[],
): { readonly device: string; readonly name: string }[] {
  const log = orgEntry(state.orgs, org).log;
  if (log === null) return [];
  const labels = selectDeviceLabels(org)(state);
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
  await pullOnce(context, org, org, { kinds: [DEVICE_PROFILE] });
  const rows = await hubDevices(context, org);
  const labelled: string[] = [];
  for (const { device, name } of unnamed(context.store.getState(), org, rows)) {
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
