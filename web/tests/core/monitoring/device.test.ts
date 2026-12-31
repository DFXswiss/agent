// U-WEB-monitoring-device: what the detail of one device reads (03-api.md section 4.11): the device with its first VMs,
// the first sessions of an opened VM, the hub's number of each level, and both joined for the tree.
import { describe, expect, it, vi } from 'vitest';
import vmsPage from '../../../../contracts/fixtures/api/monitoring-overview.response/valid/vms-of-a-device.json';
import sessionsPage from '../../../../contracts/fixtures/api/monitoring-overview.response/valid/sessions-of-a-vm.json';
import workvmsPage from '../../../../contracts/fixtures/api/monitoring-overview.response/valid/workvms-of-a-session.json';
import {
  loadDevice,
  loadDeviceVms,
  loadSessionsOfVm,
  loadVmSessions,
  loadWorkvmsOfSession,
  withSessions,
} from '../../../src/core/monitoring/device';
import { HubError } from '../../../src/core/net/signedFetch';
import type { RequestsContext } from '../../../src/core/requests/client';

const DEVICE = vmsPage.devices[0]!.device_id;
const VM = vmsPage.vms[0]!.vm_id;
const SESSION = sessionsPage.sessions[0]!.session_id;

const hub = (body: unknown) => {
  const request = vi.fn(async (_method: string, _target: string) => body);
  return { request, context: { client: { request } } as unknown as RequestsContext };
};

describe('the reads of the detail of a device', () => {
  it('asks for the device with its first VMs and takes the numbers of the hub', async () => {
    const t = hub(vmsPage);
    const read = await loadDevice(t.context, 'org-1', DEVICE, 10);
    expect(t.request.mock.calls).toEqual([
      ['GET', `/v1/monitoring/overview?org=org-1&part=device&device=${DEVICE}&limit=10`],
    ]);
    expect(read.devices).toMatchObject([{ device_id: DEVICE, vms_total: 12 }]);
    expect(read.vms).toMatchObject([{ vm_id: VM, sessions_total: 1 }]);
    expect([read.sessions, read.workvms]).toEqual([[], []]);
  });

  it('asks for the first sessions of a VM and joins them to its device', async () => {
    const t = hub(sessionsPage);
    const sessions = await loadVmSessions(t.context, 'org-1', VM, 10);
    expect(t.request.mock.calls).toEqual([['GET', `/v1/monitoring/overview?org=org-1&part=vm&vm=${VM}&limit=10`]]);
    expect(sessions.sessions).toMatchObject([{ session_id: SESSION, workvms_total: 1 }]);
    const device = await loadDevice(hub(vmsPage).context, 'org-1', DEVICE, 10);
    expect(withSessions(device, new Map())).toEqual(device);
    // the sessions of a VM the device no longer lists are left out
    const read = new Map([VM, 'vm-ffffffff'].map((vm) => [vm, sessions] as const));
    const joined = withSessions(device, read);
    expect(joined).toEqual({ ...device, sessions: sessions.sessions, workvms: sessions.workvms });
  });

  it('reads the work VMs of a session page by page, the session beside them', async () => {
    const t = hub(workvmsPage);
    const first = await loadWorkvmsOfSession(t.context, 'org-1', SESSION, null);
    expect(first).toMatchObject({
      rows: [{ workvm_id: workvmsPage.workvms[0]!.workvm_id }],
      meta: { session_id: SESSION, workvms_total: 101 },
      nextBefore: workvmsPage.next_before,
      total: 101,
    });
    await loadWorkvmsOfSession(t.context, 'org-1', SESSION, 'c1');
    expect(t.request.mock.calls.map(([, target]) => target)).toEqual([
      `/v1/monitoring/overview?org=org-1&part=session&session=${SESSION}&limit=100`,
      `/v1/monitoring/overview?org=org-1&part=session&session=${SESSION}&before=c1&limit=100`,
    ]);
  });

  it('names the order of the VMs and of the sessions; an older hub that refuses one list still gives both', async () => {
    const view = { sort: 'oldest', text: '', filters: {} } as const;
    const answer = (target: string) => (target.includes('part=vm&') ? sessionsPage : vmsPage);
    const request = vi.fn(async (_method: string, target: string): Promise<unknown> => answer(target));
    const context = { client: { request } } as unknown as RequestsContext;
    expect(await loadDeviceVms(context, 'org-1', DEVICE, null, view)).toMatchObject({
      rows: [{ vm_id: VM }],
      meta: { device_id: DEVICE },
      viewed: true,
    });
    expect(await loadSessionsOfVm(context, 'org-1', VM, 'c1', view)).toMatchObject({
      rows: [{ session: { session_id: SESSION } }],
      viewed: true,
    });
    expect(request.mock.calls.map(([, target]) => target)).toEqual([
      `/v1/monitoring/overview?org=org-1&part=device&device=${DEVICE}&sort=oldest&limit=100`,
      `/v1/monitoring/overview?org=org-1&part=vm&vm=${VM}&sort=oldest&before=c1&limit=100`,
    ]);
    request.mockClear();
    request.mockImplementation(async (_method, target) => {
      if (target.includes('part=device') && target.includes('sort=')) throw new HubError('request_invalid', 400);
      return answer(target);
    });
    expect(await loadDeviceVms(context, 'org-1', DEVICE, null, view)).toMatchObject({ viewed: false });
    // the refusal of one part says nothing of the other one
    expect(await loadSessionsOfVm(context, 'org-1', VM, null, view)).toMatchObject({ viewed: true });
    expect(request.mock.calls.map(([, target]) => target.includes('sort='))).toEqual([true, false, true]);
  });

  it('leaves out a malformed number and refuses a malformed answer', async () => {
    const [vm] = vmsPage.vms;
    const read = await loadDevice(hub({ ...vmsPage, vms: [{ ...vm, sessions_total: -1 }] }).context, 'o', DEVICE, 10);
    expect(read.vms[0]).not.toHaveProperty('sessions_total');
    for (const body of [null, { ...vmsPage, vms: 'x' }])
      await expect(loadDevice(hub(body).context, 'o', DEVICE, 10)).rejects.toEqual(new HubError('unavailable', 200));
    // a cursor of another form could not be read on: the page is refused, never shown as the last one
    const page = loadWorkvmsOfSession(hub({ ...workvmsPage, next_before: 5 }).context, 'o', SESSION, null);
    await expect(page).rejects.toEqual(new HubError('unavailable', 200));
  });
});
