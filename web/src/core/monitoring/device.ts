// What the detail of one device reads (03-api.md section 4.11, contracts/changes/LISTS-ADMIN.md): the device with its
// newest sample and the first VMs on it (`part=device`), and of an opened VM the first sessions with the first work VMs
// of each (`part=vm`), in the hub's order and with the hub's number of all of them - `vms_total` of the device,
// `sessions_total` of a VM, `workvms_total` of a session (`overview.ts`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { type Entities, entitiesOf } from './overview';

async function load(context: RequestsContext, query: Readonly<Record<string, string>>): Promise<Entities> {
  const target = `/v1/monitoring/overview?${new URLSearchParams(query).toString()}`;
  const body = await context.client.request('GET', target);
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  return entitiesOf(body);
}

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
