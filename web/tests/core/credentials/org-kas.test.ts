// U-WEB-credentials-org-kas: the organization's KAS login (ADR-418 and ADR-1892 as amended on 2026-12-23, behind the
// switch `org_kas`). An active admin stores it under the organization's key, a second admin opens it and gets the
// password only after the hub recorded the reveal, an admin deletes it, and a user moves its own record from before
// to the organization with the same ID and body; `exists` keeps the user's record. With the switch off, and for a
// member who is no admin, there is no organization to manage. No password in an error or a summary.
import { describe, expect, it } from 'vitest';
import { openCredential } from '../../../src/core/crypto/credential';
import { parseJson } from '../../../src/core/encoding/json';
import {
  deleteOrgKas,
  KAS_EXISTS,
  kasAdminOrgs,
  loadOrgKas,
  moveKasToOrg,
  orgKasOn,
  putOrgKas,
  revealOrgKas,
} from '../../../src/core/credentials/orgkas';
import { HubError } from '../../../src/core/net/signedFetch';
import { requestErrorCode } from '../../../src/core/requests/client';
import { Secret } from '../../../src/core/crypto/secret';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { KAS, kasWorld, ORG_RECORD_ID, OTHER_KAS, OWN_RECORD_ID, seedOrgKas } from './org-kas-hub';
import type { Actor } from '../log/world';
import { seed } from './world';

async function bodyOf(key: Secret, record: unknown, author: Actor) {
  return parseJson(await openCredential(key, record, b64uDecode(author.identity.public().sig)));
}

async function failure(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  throw new Error('no failure');
}

describe('the organization of the KAS login', () => {
  it('is every organization the user is an active admin of while both switches are on', async () => {
    const w = await kasWorld();
    expect(orgKasOn(w.t.store.getState())).toBe(true);
    expect(kasAdminOrgs(w.t.store.getState())).toEqual([w.t.org]);
  });

  it('is none with the switch off (the behaviour of today)', async () => {
    const w = await kasWorld({ on: false });
    expect(orgKasOn(w.t.store.getState())).toBe(false);
    expect(kasAdminOrgs(w.t.store.getState())).toEqual([]);
  });

  it('is none for a member who is no admin', async () => {
    const w = await kasWorld({ member: true });
    expect(kasAdminOrgs(w.t.store.getState())).toEqual([]);
  });
});

describe("an admin and the organization's KAS login", () => {
  it('stores it under the organization key and shows the login, never the password', async () => {
    const w = await kasWorld();
    expect(await loadOrgKas(w.t.context, w.t.org)).toEqual({ status: 'none', org: w.t.org });
    expect(await putOrgKas(w.t.context, w.t.org, KAS)).toBe(1);
    const stored = w.kas.stored!;
    const header = stored.record.header as Record<string, unknown>;
    expect(header).toMatchObject({ owner: w.t.org, kind: 'kas', version: 1, epoch: 1, author: w.t.me.id });
    expect(await bodyOf(w.key, stored.record, w.t.me)).toEqual(KAS);
    expect(w.t.client.of(`PUT /v1/orgs/${w.t.org}/kas`)[0]!.body).toMatchObject({ expected_version: 0 });
    const shown = await loadOrgKas(w.t.context, w.t.org);
    expect(shown).toMatchObject({ status: 'stored', login: KAS.login, version: 1 });
    expect(JSON.stringify(shown)).not.toContain(KAS.password);
  });

  it('replaces it with the same record ID and the next version', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    expect(await putOrgKas(w.t.context, w.t.org, OTHER_KAS)).toBe(2);
    const header = w.kas.stored!.record.header as Record<string, unknown>;
    expect(header).toMatchObject({ id: ORG_RECORD_ID, version: 2 });
    expect(await bodyOf(w.key, w.kas.stored!.record, w.t.me)).toEqual(OTHER_KAS);
  });

  it('refuses a body the contract does not allow before any request', async () => {
    const w = await kasWorld();
    const error = await failure(putOrgKas(w.t.context, w.t.org, { login: 'W-1', password: 'x' }));
    expect(requestErrorCode(error)).toBe('invalid_argument');
    expect(w.t.client.of(`PUT /v1/orgs/${w.t.org}/kas`)).toEqual([]);
  });

  it('lets a second admin reveal the password only after the hub recorded the reveal', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS, { author: w.cara });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login });
    const opened = await revealOrgKas(w.t.context, w.t.org);
    expect(opened).toEqual({ login: KAS.login, password: KAS.password });
    expect(w.kas.reveals).toEqual([1]);
    const order = w.t.client.calls.map((call) => `${call.method} ${call.target.split('?')[0]}`);
    expect(order.lastIndexOf(`POST /v1/orgs/${w.t.org}/kas/reveal`)).toBe(order.length - 1);
  });

  it('returns no password when the hub refuses the reveal', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    w.t.client.on(`POST /v1/orgs/${w.t.org}/kas/reveal`, () => {
      throw new HubError('forbidden', 403, { reason: 'human_only' });
    });
    const error = await failure(revealOrgKas(w.t.context, w.t.org));
    expect(requestErrorCode(error)).toBe('forbidden');
    expect(String(error)).not.toContain(KAS.password);
    expect(JSON.stringify(error)).not.toContain(KAS.password);
  });

  it('marks a record that does not open here, without its content', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS, { key: Secret.random() });
    const shown = await loadOrgKas(w.t.context, w.t.org);
    expect(shown.status).toBe('unverifiable');
    expect(JSON.stringify(shown)).not.toContain(KAS.login);
  });

  it('deletes it, and a missing one counts as deleted', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    await deleteOrgKas(w.t.context, w.t.org);
    expect(w.kas.stored).toBeNull();
    await deleteOrgKas(w.t.context, w.t.org);
    expect(await loadOrgKas(w.t.context, w.t.org)).toEqual({ status: 'none', org: w.t.org });
  });
});

describe("the move of the user's own KAS login", () => {
  it('seals the same body under the organization key with the same ID and the next version', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID, version: 3 });
    expect(await moveKasToOrg(w.t.context, w.t.org)).toBe(4);
    const call = w.t.client.of(`POST /v1/orgs/${w.t.org}/kas/move`)[0]!;
    expect(call.body).toMatchObject({ expected_version: 3 });
    const header = w.kas.stored!.record.header as Record<string, unknown>;
    expect(header).toMatchObject({ id: OWN_RECORD_ID, owner: w.t.org, kind: 'kas', version: 4, epoch: 1 });
    // no data lost: the organization's record holds exactly the user's body
    expect(await bodyOf(w.key, w.kas.stored!.record, w.t.me)).toEqual(KAS);
    expect(w.t.hub.records.has('kas')).toBe(false);
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login, version: 4 });
  });

  it('keeps the user record when the organization holds one already (exists)', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    await seedOrgKas(w, OTHER_KAS);
    const error = await failure(moveKasToOrg(w.t.context, w.t.org));
    expect(requestErrorCode(error)).toBe(KAS_EXISTS);
    expect(w.t.hub.records.has('kas')).toBe(true);
    expect(await bodyOf(w.key, w.kas.stored!.record, w.cara)).toEqual(OTHER_KAS);
    expect(JSON.stringify(error)).not.toContain(KAS.password);
  });

  it('names a concurrent change of the user record', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    w.t.client.on(`POST /v1/orgs/${w.t.org}/kas/move`, () => {
      throw new HubError('version_conflict', 409, { expected: 2 });
    });
    expect(requestErrorCode(await failure(moveKasToOrg(w.t.context, w.t.org)))).toBe('version_conflict');
    expect(w.t.hub.records.has('kas')).toBe(true);
  });

  it('is not_found without a record of the user', async () => {
    const w = await kasWorld();
    expect(requestErrorCode(await failure(moveKasToOrg(w.t.context, w.t.org)))).toBe('not_found');
  });
});
