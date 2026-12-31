// U-WEB-monitoring-unassigned: the hub's pages of the entries assigned to no listed device or VM (03-api.md section
// 4.11): the request, the entries in the hub's order with their sessions and work VMs, the total, the next page and
// malformed answers.
import { describe, expect, it, vi } from 'vitest';
import page from '../../../../contracts/fixtures/api/monitoring-overview.response/valid/unassigned.json';
import { entryKey, loadedEntities, loadUnassigned } from '../../../src/core/monitoring/unassigned';
import { HubError } from '../../../src/core/net/signedFetch';
import type { RequestsContext } from '../../../src/core/requests/client';

const ORG = 'org-1';
const VM = page.vms[0]!.vm_id;
const LOOSE = page.sessions[0]!;

const hub = (body: unknown) => {
  const request = vi.fn(async (_method: string, _target: string) => body);
  return { request, context: { client: { request } } as unknown as RequestsContext };
};

describe('loadUnassigned', () => {
  it('asks for one page and reads its entries, its total and the next page', async () => {
    const t = hub(page);
    const read = await loadUnassigned(t.context, ORG, null, 100);
    expect(read.rows.map(entryKey)).toEqual([`vm ${VM}`, `session ${LOOSE.session_id}`]);
    expect(read).toMatchObject({ nextBefore: page.next_before, truncated: false, total: 137 });
    await loadUnassigned(t.context, ORG, 'c/1', 100);
    expect(t.request.mock.calls).toEqual([
      ['GET', '/v1/monitoring/overview?org=org-1&part=unassigned&limit=100'],
      ['GET', '/v1/monitoring/overview?org=org-1&part=unassigned&before=c%2F1&limit=100'],
    ]);
  });

  it('names the order with every page, and reads the list of an older hub without one', async () => {
    const view = { sort: 'oldest', text: '', filters: {} } as const;
    const t = hub(page);
    expect(await loadUnassigned(t.context, ORG, null, 100, view)).toMatchObject({ viewed: true, total: 137 });
    expect(await loadUnassigned(t.context, ORG, 'c1', 100, view)).toMatchObject({ viewed: true });
    expect(t.request.mock.calls.map(([, target]) => target)).toEqual([
      '/v1/monitoring/overview?org=org-1&part=unassigned&sort=oldest&limit=100',
      '/v1/monitoring/overview?org=org-1&part=unassigned&sort=oldest&before=c1&limit=100',
    ]);
    const old = hub(page);
    old.request.mockImplementation(async (_method, target) => {
      if (target.includes('sort=')) throw new HubError('request_invalid', 400);
      return page;
    });
    expect(await loadUnassigned(old.context, ORG, null, 100, view)).toMatchObject({ viewed: false, total: 137 });
    expect(await loadUnassigned(old.context, ORG, 'c1', 100, view)).toMatchObject({ viewed: false });
    // refused once, asked plainly from then on
    expect(old.request.mock.calls.map(([, target]) => target.includes('sort='))).toEqual([true, false, false]);
  });

  it('keeps the sessions of a VM and the work VMs of a session with their entry', async () => {
    const inside = { ...LOOSE, session_id: 'inside', vm_id: VM };
    const workvm = (id: string, session: string) => ({
      workvm_id: id,
      device_id: 'device-1',
      session_id: session,
      task_id: LOOSE.task_id,
      wg_id: LOOSE.wg_id,
      state: 'running',
      latest: null,
    });
    const workvms = [workvm('wvm-1', 'inside'), workvm('wvm-2', LOOSE.session_id)];
    const t = hub({ ...page, sessions: [LOOSE, inside], workvms, truncated: true, next_before: null });
    const { rows, truncated, nextBefore } = await loadUnassigned(t.context, ORG, null, 100);
    expect({ truncated, nextBefore }).toEqual({ truncated: true, nextBefore: null });
    const ids = rows.map((row) => [row.sessions.map((item) => item.session_id), row.workvms.map((i) => i.workvm_id)]);
    expect(ids).toEqual([
      [['inside'], ['wvm-1']],
      [[LOOSE.session_id], ['wvm-2']],
    ]);
    const loaded = loadedEntities(rows);
    expect(loaded.devices).toEqual([]);
    expect(loaded.vms.map((item) => item.vm_id)).toEqual([VM]);
    expect(loaded.sessions.map((item) => item.session_id)).toEqual(['inside', LOOSE.session_id]);
    expect(loaded.workvms.map((item) => item.workvm_id)).toEqual(['wvm-1', 'wvm-2']);
  });

  it('refuses a malformed answer', async () => {
    for (const body of [null, { ...page, sessions: 'x' }, { ...page, next_before: 5 }])
      await expect(loadUnassigned(hub(body).context, ORG, null, 100)).rejects.toEqual(new HubError('unavailable', 200));
  });
});
