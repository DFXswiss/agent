// Whether the hub leads the pull requests of a workgroup (owner order of 2026-12-28, `core/wg-settings/hubLeads.ts`):
// the read and the change exactly in the form of the contracts (`workgroup-hub-leads.response.json`,
// `workgroup-hub-leads-put.request.json`, `workgroup-hub-leads-put.response.json`), the setting as the hub answers it,
// every refusal of the hub passed on, and an answer outside the contract refused.
import { readFileSync } from 'node:fs';
import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { RequestError } from '../../../src/core/requests/client';
import { loadHubLeads, parseHubLeads, setHubLeads } from '../../../src/core/wg-settings/hubLeads';
import { taskWorld } from '../tasks/world';

const AT = '2026-12-28T10:00:00.000Z';

const contract = (path: string): object =>
  JSON.parse(readFileSync(new URL(`../../../../contracts/${path}`, import.meta.url), 'utf8')) as object;

function check(path: string) {
  const checker = new Ajv2020({ strict: false });
  checker.addSchema(contract('common.json'));
  checker.addSchema(contract('api/objects.json'));
  return checker.compile(contract(path));
}

describe('the setting of the workgroup', () => {
  it('reads it as the hub holds it: never set is off without a time', async () => {
    const t = await taskWorld();
    const never = { enabled: false, set_by: null, set_at: null };
    const read = check('api/workgroup-hub-leads.response.json');
    expect(read(never), JSON.stringify(read.errors)).toBe(true);
    t.client.on(`GET /v1/workgroups/${t.wg}/hub-leads`, () => never);
    expect(await loadHubLeads(t.context, t.wg)).toEqual({ enabled: false, setBy: null, setAt: null });
  });

  it('switches it on and off with the body of the contract and takes the hub’s answer', async () => {
    const t = await taskWorld();
    t.client.on(`PUT /v1/workgroups/${t.wg}/hub-leads`, (body) => ({
      enabled: (body as { enabled: boolean }).enabled,
      set_by: t.me.id,
      set_at: AT,
    }));
    expect(await setHubLeads(t.context, t.wg, true)).toEqual({ enabled: true, setBy: t.me.id, setAt: AT });
    expect(await setHubLeads(t.context, t.wg, false)).toEqual({ enabled: false, setBy: t.me.id, setAt: AT });
    const bodies = t.client.of(`PUT /v1/workgroups/${t.wg}/hub-leads`).map((call) => call.body);
    expect(bodies).toEqual([{ enabled: true }, { enabled: false }]);
    const request = check('api/workgroup-hub-leads-put.request.json');
    for (const body of bodies) expect(request(body), JSON.stringify(request.errors)).toBe(true);
    const answer = check('api/workgroup-hub-leads-put.response.json');
    expect(answer({ enabled: true, set_by: t.me.id, set_at: AT }), JSON.stringify(answer.errors)).toBe(true);
  });

  it('passes on every refusal of the hub', async () => {
    const t = await taskWorld();
    for (const code of ['forbidden', 'not_found', 'mode_needs_instruction']) {
      t.client.on(`PUT /v1/workgroups/${t.wg}/hub-leads`, () => {
        throw new HubError(code, code === 'not_found' ? 404 : 403);
      });
      await expect(setHubLeads(t.context, t.wg, true)).rejects.toMatchObject({ code });
    }
  });

  it('refuses an answer outside the contract', () => {
    for (const wrong of [
      null,
      'on',
      { enabled: 'yes', set_by: null, set_at: null },
      { enabled: true, set_by: 1, set_at: null },
      { enabled: true, set_by: null, set_at: 1 },
    ]) {
      expect(() => parseHubLeads(wrong)).toThrow(RequestError);
    }
  });
});
