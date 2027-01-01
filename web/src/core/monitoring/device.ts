// What the detail of one device reads (03-api.md section 4.11, contracts/changes/LISTS-ADMIN.md): the device with its
// newest sample and the first VMs on it (`part=device`), and of an opened VM the first sessions with the first work VMs
// of each (`part=vm`), in the hub's order and with the hub's number of all of them - `vms_total` of the device,
// `sessions_total` of a VM, `workvms_total` of a session (`overview.ts`).
import { type HubView, readViewed } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { LIMIT, type ListPage, pageTotal } from '../org/pages';
import {
  type Entities,
  entitiesOf,
  type MonitoredDevice,
  type MonitoredSession,
  type MonitoredVm,
  type MonitoredWorkvm,
} from './overview';

type Query = Readonly<Record<string, string>>;

async function answered(context: RequestsContext, query: Query): Promise<Readonly<Record<string, unknown>>> {
  const target = `/v1/monitoring/overview?${new URLSearchParams(query).toString()}`;
  const body = await context.client.request('GET', target);
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  return body;
}

const load = async (context: RequestsContext, query: Query): Promise<Entities> =>
  entitiesOf(await answered(context, query));

/** One page of a list of `query` after `before` in the order of `view`: the rows `rowsOf` takes from its entities. */
async function page<T, M>(
  context: RequestsContext,
  query: Query,
  before: string | null,
  rowsOf: (found: Entities) => { readonly rows: T[]; readonly meta?: M | undefined },
  view?: HubView,
): Promise<ListPage<T, M>> {
  return readViewed(context.client, `/v1/monitoring/overview?part=${query.part}`, view, before, async (asked) => {
    const body = await answered(context, {
      ...query,
      ...(asked !== null && { sort: asked.sort }),
      ...(before !== null && { before }),
      limit: String(LIMIT),
    });
    const next = body.next_before;
    if (!(next === null || typeof next === 'string')) throw new HubError('unavailable', 200);
    return { ...rowsOf(entitiesOf(body)), nextBefore: next, truncated: body.truncated === true, ...pageTotal(body) };
  });
}

/** One page of the VMs on a device, the newest first or as `view` asks, each with the number of its sessions; beside
 *  them the device. The overview of the organization holds only its most recently active sessions, so no list of a
 *  device is cut from it. */
export const loadDeviceVms = (
  context: RequestsContext,
  org: string,
  device: string,
  before: string | null,
  view?: HubView,
): Promise<ListPage<MonitoredVm, MonitoredDevice>> =>
  page(
    context,
    { org, part: 'device', device },
    before,
    (found) => ({ rows: [...found.vms], meta: found.devices[0] }),
    view,
  );

/** A session of a VM with its work VMs. */
export interface VmSession {
  readonly session: MonitoredSession;
  readonly workvms: readonly MonitoredWorkvm[];
}

/** One page of the sessions on a VM, the most recently active first or as `view` asks. */
export const loadSessionsOfVm = (
  context: RequestsContext,
  org: string,
  vm: string,
  before: string | null,
  view?: HubView,
): Promise<ListPage<VmSession>> =>
  page(
    context,
    { org, part: 'vm', vm },
    before,
    (found) => ({
      rows: found.sessions.map((session) => ({
        session,
        workvms: found.workvms.filter((item) => item.session_id === session.session_id),
      })),
    }),
    view,
  );

/** One page of the work VMs of a session, by ID; beside them the session. */
export const loadWorkvmsOfSession = (
  context: RequestsContext,
  org: string,
  session: string,
  before: string | null,
): Promise<ListPage<MonitoredWorkvm, MonitoredSession>> =>
  page(context, { org, part: 'session', session }, before, (found) => ({
    rows: [...found.workvms],
    meta: found.sessions[0],
  }));

/** The device and at most `limit` VMs of the user's workgroups on it, the newest first. */
export const loadDevice = (context: RequestsContext, org: string, device: string, limit: number): Promise<Entities> =>
  load(context, { org, part: 'device', device, limit: String(limit) });

/** At most `limit` sessions on the VM, the most recently active first, and as many work VMs of each. */
export const loadVmSessions = (context: RequestsContext, org: string, vm: string, limit: number): Promise<Entities> =>
  load(context, { org, part: 'vm', vm, limit: String(limit) });

/** The device's answer with the sessions of its VMs that were read (`sessions`: by VM). */
export function withSessions(device: Entities, sessions: ReadonlyMap<string, Entities>): Entities {
  const read = device.vms.flatMap((vm) => sessions.get(vm.vm_id) ?? []);
  return {
    ...device,
    sessions: read.flatMap((part) => part.sessions),
    workvms: read.flatMap((part) => part.workvms),
  };
}
