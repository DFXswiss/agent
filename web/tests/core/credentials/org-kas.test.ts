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
  KasTakeoverRunning,
  loadOrgKas,
  moveKasToOrg,
  ORG_KEY_MISSING,
  ORG_READERS_UNKNOWN,
  orgKasOn,
  putOrgKas,
  revealOrgKas,
} from '../../../src/core/credentials/orgkas';
import { HubError } from '../../../src/core/net/signedFetch';
import { requestErrorCode } from '../../../src/core/requests/client';
import { Secret } from '../../../src/core/crypto/secret';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { unwrapKey, verifyWrap } from '../../../src/core/crypto/wrap';
import {
  KAS,
  kasWorld,
  type KasWorld,
  mixedEpochs,
  ORG_RECORD_ID,
  orgWrap,
  OTHER_KAS,
  OWN_RECORD_ID,
  seedOrgKas,
} from './org-kas-hub';
import { CERT_VERSION_REPLACING, signCert } from '../../../src/core/crypto/agent';
import {
  ensureOrgKey,
  orgAuthorKey,
  orgKasAuthorKey,
  orgKeys,
  orgKeysStrict,
} from '../../../src/core/credentials/orgkeys';
import { setIdentity, setProfile } from '../../../src/core/store/slices/me';
import { openSubscription } from '../../../src/core/credentials/subscriptions';
import type { LogFields } from '../../../src/core/log/entries';
import { setLog } from '../../../src/core/store/slices/orgs';
import { VerifiedPlatformLog } from '../../../src/core/log/platform';
import type { PlatformConfig } from '../../../src/core/config/check';
import { setConfig } from '../../../src/core/store/slices/config';
import { sealed } from '../github/identity-hub';
import { formatTime } from '../../../src/core/encoding/time';
import { buildBatch } from '../../../src/core/log/rotation';
import { epochKey } from '../../../src/core/log/state';
import { actor, actors, type Actor, T0 } from '../log/world';
import { A, body } from './sub-hub';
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

const UPDATED = '2026-12-23T08:00:00.000Z';

/** The path of the organization's KAS login. */
const base = (w: KasWorld) => `/v1/orgs/${w.t.org}/kas`;

describe('every answer form of the hub and every refusal', () => {
  it('refuses a device as the author, assigned now and after its removal', async () => {
    const w = await kasWorld();
    expect(orgAuthorKey(w.t.store, w.t.org, w.t.device.id)).not.toBeNull(); // a current reader of the key
    expect(orgKasAuthorKey(w.t.store, w.t.org, w.t.device.id)).toBeNull();
    await seedOrgKas(w, KAS, { author: w.t.device });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: 'author_not_writer' });
    await w.t.world.batch(w.t.ada, [{ type: 'remove', subject: w.t.device.id }]);
    setLog(w.t.store, w.t.org, w.t.world.log!);
    expect(orgKasAuthorKey(w.t.store, w.t.org, w.t.device.id)).toBeNull();
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: 'author_not_writer' });
  });

  it('names no author key for a member who is no admin, or for an author that is no ID', async () => {
    const member = await kasWorld({ member: true });
    expect(orgKasAuthorKey(member.t.store, member.t.org, member.t.ada.id)).toBeNull();
    const w = await kasWorld();
    expect(orgKasAuthorKey(w.t.store, w.t.org, 7)).toBeNull();
    expect(orgKasAuthorKey(w.t.store, w.t.org, w.t.me.id)).toMatchObject({ former: false });
  });

  it('fails a load on a malformed answer and on a refusal other than not_found', async () => {
    const w = await kasWorld();
    w.t.client.on(`GET ${base(w)}`, () => 'x');
    expect(requestErrorCode(await failure(loadOrgKas(w.t.context, w.t.org)))).toBe('unavailable');
    w.t.client.on(`GET ${base(w)}`, () => ({ record: 'x', updated_at: UPDATED }));
    expect(requestErrorCode(await failure(loadOrgKas(w.t.context, w.t.org)))).toBe('unavailable');
    // the time of the last change belongs to the answer (`org-kas-get.response.json`)
    for (const updated of [undefined, 'yesterday', 7]) {
      w.t.client.on(`GET ${base(w)}`, () => ({ record: {}, updated_at: updated }));
      expect(requestErrorCode(await failure(loadOrgKas(w.t.context, w.t.org)))).toBe('unavailable');
    }
    w.t.client.on(`GET ${base(w)}`, () => {
      throw new HubError('forbidden', 403);
    });
    expect(requestErrorCode(await failure(loadOrgKas(w.t.context, w.t.org)))).toBe('forbidden');
  });

  it('marks a record of another owner or without a header, and one under an epoch the admin lacks', async () => {
    const w = await kasWorld();
    const record = await seedOrgKas(w, KAS, { author: w.t.me });
    const other = { ...record, header: { ...(record.header as Record<string, unknown>), owner: w.t.me.id } };
    w.t.client.on(`GET ${base(w)}`, () => ({ record: other, updated_at: UPDATED }));
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: 'header_invalid' });
    w.t.client.on(`GET ${base(w)}`, () => ({ record: {}, updated_at: UPDATED }));
    expect(await loadOrgKas(w.t.context, w.t.org)).toEqual({
      status: 'unverifiable',
      org: w.t.org,
      code: 'header_invalid',
      updatedAt: UPDATED,
      // a header without an ID or version names none: a delete of it is the hub's `400`
      recordId: '',
      version: 0,
    });
    w.t.client.on(`GET ${base(w)}`, () => w.kas.get());
    // an epoch above every one the admin holds is a key it lacks (ADR-1892, open questions)
    await seedOrgKas(w, KAS, { author: w.t.me, epoch: 5 });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: ORG_KEY_MISSING });
    // an older epoch the admin lacks (it holds epoch 2 only) stays `epoch_stale`
    const kept = w.t.hub.wraps.filter((wrap) => wrap.scope_id !== w.t.org);
    w.t.hub.wraps.splice(0, w.t.hub.wraps.length, ...kept, await orgWrap(w.t.org, w.t.me, Secret.random(), w.t.me, 2));
    await seedOrgKas(w, KAS, { author: w.t.me, epoch: 1 });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: 'epoch_stale' });
  });

  it('marks a body the contract does not allow', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, { login: 'Not-Valid', password: 'x' }, { author: w.t.me });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: 'params_invalid' });
  });

  it('stores over a stored answer without a header as a first version, and refuses a wrong answer of the store', async () => {
    const w = await kasWorld();
    w.t.client.on(`GET ${base(w)}`, () => ({ record: {}, updated_at: UPDATED }));
    const sent: { record: { header: Record<string, unknown> }; expected_version: number }[] = [];
    w.t.client.on(`PUT ${base(w)}`, (body) => {
      sent.push(body as never);
      return { version: 1 };
    });
    expect(await putOrgKas(w.t.context, w.t.org, KAS)).toBe(1);
    expect(sent[0]!.expected_version).toBe(0);
    expect(sent[0]!.record.header).toMatchObject({ version: 1, owner: w.t.org });
    expect(sent[0]!.record.header.id).not.toBe(ORG_RECORD_ID);
    w.t.client.on(`PUT ${base(w)}`, () => ({ version: 7 }));
    expect(requestErrorCode(await failure(putOrgKas(w.t.context, w.t.org, KAS)))).toBe('unavailable');
    w.t.client.on(`PUT ${base(w)}`, () => 'x');
    expect(requestErrorCode(await failure(putOrgKas(w.t.context, w.t.org, KAS)))).toBe('unavailable');
  });

  it('stores again once after a concurrent write, and not after another refusal', async () => {
    const w = await kasWorld();
    let first = true;
    w.t.client.on(`PUT ${base(w)}`, (body) => {
      if (first) {
        first = false;
        throw new HubError('version_conflict', 409, { expected: 0 });
      }
      return w.kas.put(body as never);
    });
    expect(await putOrgKas(w.t.context, w.t.org, KAS)).toBe(1);
    expect(w.t.client.of(`PUT ${base(w)}`)).toHaveLength(2);
    // `epoch_stale` while no newer epoch reaches the admin: a key it lacks, named at once, without a second write
    w.t.client.on(`PUT ${base(w)}`, () => {
      throw new HubError('epoch_stale', 409);
    });
    expect(requestErrorCode(await failure(putOrgKas(w.t.context, w.t.org, KAS)))).toBe(ORG_KEY_MISSING);
    expect(w.t.client.of(`PUT ${base(w)}`)).toHaveLength(3);
    w.t.client.on(`PUT ${base(w)}`, () => {
      throw new HubError('forbidden', 403);
    });
    expect(requestErrorCode(await failure(putOrgKas(w.t.context, w.t.org, KAS)))).toBe('forbidden');
    expect(w.t.client.of(`PUT ${base(w)}`)).toHaveLength(4);
    // a fresh read that finds no epoch at all names the missing key as well
    w.t.client.on(`PUT ${base(w)}`, () => {
      w.t.hub.wraps.splice(0, w.t.hub.wraps.length, ...w.t.hub.wraps.filter((wrap) => wrap.scope_id !== w.t.org));
      throw new HubError('epoch_stale', 409);
    });
    expect(requestErrorCode(await failure(putOrgKas(w.t.context, w.t.org, KAS)))).toBe(ORG_KEY_MISSING);
  });

  it('stores again under the newer epoch of a rotation by an admin who stays, a real concurrent change', async () => {
    const w = await kasWorld();
    const second = Secret.random();
    let rotated = false;
    w.t.client.on(`PUT ${base(w)}`, async (body) => {
      if (!rotated) {
        // the second admin rotates between the user's read and its write, and the user gets a wrap of epoch 2
        rotated = true;
        w.kas.orgEpoch = 2;
        w.t.hub.wraps.push(await orgWrap(w.t.org, w.t.me, second, w.cara, 2));
      }
      return w.kas.put(body as never);
    });
    expect(await putOrgKas(w.t.context, w.t.org, KAS)).toBe(1);
    expect(w.t.client.of(`PUT ${base(w)}`)).toHaveLength(2);
    expect((w.kas.stored!.record.header as Record<string, unknown>).epoch).toBe(2);
    expect(await bodyOf(second, w.kas.stored!.record, w.t.me)).toEqual(KAS);
    // the move reports such a refusal as it is (`epoch_stale`), not as a missing key
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    w.kas.stored = null;
    w.kas.orgEpoch = 3;
    w.t.hub.wraps.push(await orgWrap(w.t.org, w.t.me, Secret.random(), w.cara, 3));
    let sealedUnder = 0;
    w.t.client.on(`POST ${base(w)}/move`, async (body) => {
      sealedUnder = (body as { record: { header: { epoch: number } } }).record.header.epoch;
      // a rotation to epoch 4 lands right before the move, with a wrap for the user
      w.kas.orgEpoch = 4;
      w.t.hub.wraps.push(await orgWrap(w.t.org, w.t.me, Secret.random(), w.cara, 4));
      return w.kas.move(body as never);
    });
    expect(requestErrorCode(await failure(moveKasToOrg(w.t.context, w.t.org)))).toBe('epoch_stale');
    expect(sealedUnder).toBe(3);
    expect(w.t.hub.records.has('kas')).toBe(true);
  });

  it('passes a refusal of the delete other than not_found on', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    w.t.client.on(`DELETE ${base(w)}`, () => {
      throw new HubError('forbidden', 403);
    });
    const shown = { recordId: ORG_RECORD_ID, version: 1 };
    expect(requestErrorCode(await failure(deleteOrgKas(w.t.context, w.t.org, shown)))).toBe('forbidden');
  });

  it('counts a login another admin deleted between the read and the delete as deleted', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    w.t.client.on(`DELETE ${base(w)}`, () => {
      throw new HubError('not_found', 404);
    });
    await deleteOrgKas(w.t.context, w.t.org, { recordId: ORG_RECORD_ID, version: 1 });
    expect(w.t.client.of(`DELETE ${base(w)}`)).toHaveLength(1);
  });

  it('reveals nothing without a record', async () => {
    const w = await kasWorld();
    expect(requestErrorCode(await failure(revealOrgKas(w.t.context, w.t.org)))).toBe('not_found');
    expect(w.t.client.of(`POST ${base(w)}/reveal`)).toEqual([]);
  });

  it('passes every other refusal and a malformed answer of the move on', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    const answers: (() => unknown)[] = [
      () => {
        throw new HubError('conflict', 409, { reason: 'other' });
      },
      () => {
        throw new HubError('conflict', 409);
      },
      () => {
        throw new Error('broken');
      },
    ];
    for (const answer of answers) {
      w.t.client.on(`POST ${base(w)}/move`, answer);
      expect(await failure(moveKasToOrg(w.t.context, w.t.org))).not.toMatchObject({ code: KAS_EXISTS });
    }
    for (const answer of ['x', {}]) {
      w.t.client.on(`POST ${base(w)}/move`, () => answer);
      expect(requestErrorCode(await failure(moveKasToOrg(w.t.context, w.t.org)))).toBe('unavailable');
    }
  });

  it('acts on nothing without a signing identity', async () => {
    const w = await kasWorld({ noKey: true });
    setIdentity(w.t.store, null);
    expect(requestErrorCode(await failure(putOrgKas(w.t.context, w.t.org, KAS)))).toBe('unauthorized');
    expect(requestErrorCode(await failure(moveKasToOrg(w.t.context, w.t.org)))).toBe('unauthorized');
    expect(requestErrorCode(await failure(ensureOrgKey(w.t.context, w.t.org)))).toBe('unauthorized');
  });

  it('passes a refusal of the first epoch other than version_conflict on', async () => {
    const w = await kasWorld({ noKey: true });
    w.t.client.on(`POST /v1/orgs/${w.t.org}/credentials/rotate`, () => {
      throw new HubError('forbidden', 403);
    });
    expect(requestErrorCode(await failure(putOrgKas(w.t.context, w.t.org, KAS)))).toBe('forbidden');
    expect(w.kas.stored).toBeNull();
  });
});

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

  it('is off and none with the switch org_subscriptions off, whatever org_kas says', async () => {
    const w = await kasWorld();
    setConfig(w.t.store, { features: { org_subscriptions: false, org_kas: true } } as unknown as PlatformConfig);
    // the one rule of hub, tool and web: the organization's KAS login is on exactly while both switches are on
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
    expect(opened).toMatchObject({ login: KAS.login, password: KAS.password });
    expect(w.kas.reveals).toEqual([1]);
    const order = w.t.client.calls.map((call) => `${call.method} ${call.target.split('?')[0]}`);
    expect(order.lastIndexOf(`POST /v1/orgs/${w.t.org}/kas/reveal`)).toBe(order.length - 1);
  });

  it('names the record it opened, so a login deleted and stored anew in between is no reveal of it', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS, { author: w.cara });
    const shown = await loadOrgKas(w.t.context, w.t.org);
    if (shown.status !== 'stored') throw new Error('not stored');
    // deleted and stored anew: version 1 again, another record
    const other = '0190f000-0000-7000-8000-0000000000d9';
    await seedOrgKas(w, OTHER_KAS, { author: w.cara, id: other });
    const error = await failure(revealOrgKas(w.t.context, w.t.org, shown));
    expect(requestErrorCode(error)).toBe('version_conflict');
    expect(JSON.stringify(error)).not.toContain(OTHER_KAS.password);
    // refused before any report: nothing was audited
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/kas/reveal`)).toEqual([]);
    // the report names the record by ID and version, which the hub checks once more
    const opened = await revealOrgKas(w.t.context, w.t.org);
    expect(opened).toMatchObject({ recordId: other, version: 1, password: OTHER_KAS.password });
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/kas/reveal`)[0]!.body).toEqual({ record_id: other, version: 1 });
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

  it('deletes the record it shows by ID and version, and a missing one counts as deleted', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    const shown = { recordId: ORG_RECORD_ID, version: 1 };
    await deleteOrgKas(w.t.context, w.t.org, shown);
    expect(w.kas.deletes).toEqual([1]);
    expect(w.kas.stored).toBeNull();
    const [sent] = w.t.client.of(`DELETE ${base(w)}`);
    expect(sent!.target).toBe(`${base(w)}?record_id=${ORG_RECORD_ID}&version=1`);
    await deleteOrgKas(w.t.context, w.t.org, shown);
    expect(w.t.client.of(`DELETE ${base(w)}`)).toHaveLength(1); // nothing to delete: nothing sent
    expect(await loadOrgKas(w.t.context, w.t.org)).toEqual({ status: 'none', org: w.t.org });
  });

  it('never deletes a record stored after the one it shows', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    const shown = await loadOrgKas(w.t.context, w.t.org);
    if (shown.status !== 'stored') throw new Error('not stored');
    // another admin stored version 2 meanwhile, then another deleted it and stored a new record of version 1
    await seedOrgKas(w, OTHER_KAS, { version: 2 });
    expect(requestErrorCode(await failure(deleteOrgKas(w.t.context, w.t.org, shown)))).toBe('version_conflict');
    await seedOrgKas(w, OTHER_KAS, { id: '0190f000-0000-7000-8000-0000000000d9' });
    expect(requestErrorCode(await failure(deleteOrgKas(w.t.context, w.t.org, shown)))).toBe('version_conflict');
    // refused before anything was sent; the hub compares both once more (`409` of its own)
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
    expect(w.kas.stored).not.toBeNull();
    const stale = new URLSearchParams({ record_id: ORG_RECORD_ID, version: '1' });
    const refused = await failure(w.t.client.request('DELETE', `${base(w)}?${stale.toString()}`));
    expect(refused).toMatchObject({ code: 'version_conflict', detail: { expected: 1 } });
  });

  it('never deletes a record a takeover of the agent tool holds, and deletes one that does not open here', async () => {
    const w = await kasWorld();
    const now = w.t.context.now();
    const until = new Date(now + 600_000).toISOString();
    const live = { by: w.cara.id, run: '0190f000-0000-7000-8000-0000000000e1', until };
    await seedOrgKas(w, { ...KAS, takeover: live });
    const shown = { recordId: ORG_RECORD_ID, version: 1 };
    const error = await failure(deleteOrgKas(w.t.context, w.t.org, shown));
    expect(error).toBeInstanceOf(KasTakeoverRunning);
    expect([requestErrorCode(error), (error as KasTakeoverRunning).until]).toEqual(['kas_takeover_running', until]);
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
    // one that ran out holds nothing
    await seedOrgKas(w, { ...KAS, takeover: { ...live, until: new Date(now - 1000).toISOString() } }, { version: 2 });
    await deleteOrgKas(w.t.context, w.t.org, { ...shown, version: 2 });
    // a record that does not open here: by the ID and version its header names (its reservation cannot be read)
    await seedOrgKas(w, KAS, { key: Secret.random(), version: 3 });
    const unverifiable = await loadOrgKas(w.t.context, w.t.org);
    expect(unverifiable).toMatchObject({ status: 'unverifiable', recordId: ORG_RECORD_ID, version: 3 });
    await deleteOrgKas(w.t.context, w.t.org, { ...shown, version: 3 });
    expect(w.kas.deletes).toEqual([2, 3]);
  });

  it('stops at a failure of the key read instead of deleting a record whose reservation it cannot see', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    w.t.client.on('GET /v1/wraps', () => {
      throw new HubError('unavailable', 503);
    });
    const error = await failure(deleteOrgKas(w.t.context, w.t.org, { recordId: ORG_RECORD_ID, version: 1 }));
    expect(requestErrorCode(error)).toBe('unavailable');
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
  });
});

/** The `agent_add` fields of `agent` for `user` (generation `gen`), certified by the user. */
async function agentAdd(user: Actor, agent: Actor, gen: number): Promise<LogFields> {
  const pub = agent.identity.public();
  const cert = await signCert(
    user.identity.sig.privateKey,
    { agent: agent.id, pub, user: user.id, gen },
    CERT_VERSION_REPLACING,
  );
  return { type: 'agent_add', subject: agent.id, user: user.id, pub, gen, cert };
}

describe('the author of the organization’s KAS login (ADR-418 as amended: a former reader)', () => {
  it('lets the remaining admin open and reveal it after its author was demoted by a log entry', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS, { author: w.cara });
    await w.t.world.batch(w.t.ada, [{ type: 'role', subject: w.cara.id, role: 'member' }]);
    setLog(w.t.store, w.t.org, w.t.world.log!);
    expect(w.t.world.state.isAdmin(w.cara.id)).toBe(false);
    expect(orgAuthorKey(w.t.store, w.t.org, w.cara.id)).toBeNull();
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login });
    expect(await revealOrgKas(w.t.context, w.t.org)).toMatchObject({ login: KAS.login, password: KAS.password });
    // and it is replaced under its record ID
    expect(await putOrgKas(w.t.context, w.t.org, OTHER_KAS)).toBe(2);
    expect((w.kas.stored!.record.header as Record<string, unknown>).id).toBe(ORG_RECORD_ID);
  });

  it("refuses a former admin's record under an older epoch after the rotation that followed its removal", async () => {
    const w = await kasWorld();
    await w.t.world.batch(w.t.ada, [{ type: 'role', subject: w.cara.id, role: 'member' }]);
    setLog(w.t.store, w.t.org, w.t.world.log!);
    // the remaining admin rotates the organization key to epoch 2 (cara gets no wrap of it) and keeps epoch 1
    const second = Secret.random();
    w.t.hub.wraps.push(await orgWrap(w.t.org, w.t.me, second, w.t.me, 2));
    // the former admin signs a record under epoch 1, which it still holds, and a hub serves it
    await seedOrgKas(w, OTHER_KAS, { author: w.cara, epoch: 1 });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: 'author_not_writer' });
    expect(requestErrorCode(await failure(revealOrgKas(w.t.context, w.t.org)))).toBe('author_not_writer');
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/kas/reveal`)).toEqual([]);
    // a current admin's record under epoch 2 opens as before
    await seedOrgKas(w, KAS, { author: w.t.me, epoch: 2, key: second });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login });
  });

  it("opens a former admin's record under the newest epoch the admin holds (no rotation since)", async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS, { author: w.cara, epoch: 1 });
    await w.t.world.batch(w.t.ada, [{ type: 'remove', subject: w.cara.id }]);
    setLog(w.t.store, w.t.org, w.t.world.log!);
    expect(w.t.world.state.member(w.cara.id)).toBeNull();
    expect(await revealOrgKas(w.t.context, w.t.org)).toMatchObject({ login: KAS.login, password: KAS.password });
  });

  it('refuses a device that was a reader as the author', async () => {
    const w = await kasWorld();
    expect(orgAuthorKey(w.t.store, w.t.org, w.t.device.id)).not.toBeNull();
    await w.t.world.batch(w.t.ada, [{ type: 'remove', subject: w.t.device.id }]);
    setLog(w.t.store, w.t.org, w.t.world.log!);
    await seedOrgKas(w, KAS, { author: w.t.device });
    expect(orgKasAuthorKey(w.t.store, w.t.org, w.t.device.id)).toBeNull();
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: 'author_not_writer' });
  });

  it('refuses an author who never was a reader of the organization key', async () => {
    const w = await kasWorld();
    const stranger = await actor('stranger');
    await seedOrgKas(w, KAS, { author: stranger });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: 'author_not_writer' });
    expect(requestErrorCode(await failure(revealOrgKas(w.t.context, w.t.org)))).toBe('author_not_writer');
    expect(w.kas.reveals).toEqual([]);
  });

  it('refuses a revoked agent, although it was a reader before', async () => {
    const w = await kasWorld();
    const [first, second] = await actors('ada-agent-1', 'ada-agent-2');
    await w.t.world.batch(w.t.ada, [await agentAdd(w.t.ada, first, 1)]);
    setLog(w.t.store, w.t.org, w.t.world.log!);
    expect(orgAuthorKey(w.t.store, w.t.org, first.id)).not.toBeNull();
    await seedOrgKas(w, KAS, { author: first });
    // a new generation revokes the first agent
    await w.t.world.batch(w.t.ada, [await agentAdd(w.t.ada, second, 2)]);
    setLog(w.t.store, w.t.org, w.t.world.log!);
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: 'author_not_writer' });
  });

  it('keeps the current-reader rule for every other record of the organization', async () => {
    const w = await kasWorld();
    const record = await sealed(w.t, {
      id: A,
      owner: w.t.org,
      kind: 'claude_subscription',
      body: body({ name: 'Tessa' }),
      key: w.key,
      author: w.cara,
    });
    const keys = [{ epoch: 1, key: w.key }];
    const answer = { owner_id: w.t.org, primary: false, record };
    await openSubscription(w.t.context, A, answer, keys, w.t.org);
    await w.t.world.batch(w.t.ada, [{ type: 'role', subject: w.cara.id, role: 'member' }]);
    setLog(w.t.store, w.t.org, w.t.world.log!);
    expect(orgKasAuthorKey(w.t.store, w.t.org, w.cara.id)).not.toBeNull();
    expect(requestErrorCode(await failure(openSubscription(w.t.context, A, answer, keys, w.t.org)))).toBe(
      'author_not_writer',
    );
  });
});

describe('an organization without a credential key yet', () => {
  /** The key of the first epoch the user's browser made, opened from its wrap for `reader`. */
  async function firstKey(w: KasWorld, reader: Actor): Promise<Secret> {
    const wrap = w.kas.rotations[0]!.wraps.find((item) => item.recipient_id === reader.id)!;
    const slot = { scope: 'cred', scope_id: w.t.org, epoch: 1, recipient: reader.id };
    return unwrapKey(reader.identity.kem, slot, wrap.wrap as string);
  }

  it('gets its first epoch from the first store, wrapped for every reader of the log, and nothing is lost', async () => {
    const w = await kasWorld({ noKey: true });
    expect(await putOrgKas(w.t.context, w.t.org, KAS)).toBe(1);
    expect(w.kas.rotations).toHaveLength(1);
    const rotation = w.kas.rotations[0]!;
    expect(rotation).toMatchObject({ epoch: 1, records: [] });
    expect(rotation.wraps.map((wrap) => wrap.recipient_id).sort()).toEqual(
      [w.t.me.id, w.cara.id, w.t.device.id].sort(),
    );
    // every wrap is signed by the user for its slot of epoch 1
    for (const wrap of rotation.wraps) {
      const slot = { scope: 'cred', scope_id: w.t.org, epoch: 1, recipient: wrap.recipient_id as string };
      await verifyWrap(b64uDecode(w.t.me.identity.public().sig), slot, wrap.wrap as string, wrap.sig);
    }
    // the second admin opens the stored login with its own wrap
    expect(await bodyOf(await firstKey(w, w.cara), w.kas.stored!.record, w.t.me)).toEqual(KAS);
    expect((w.kas.stored!.record.header as Record<string, unknown>).epoch).toBe(1);
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login });
  });

  it('gets its first epoch from the first move, and the moved login opens for the second admin', async () => {
    const w = await kasWorld({ noKey: true });
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    expect(await moveKasToOrg(w.t.context, w.t.org)).toBe(2);
    expect(w.kas.rotations).toHaveLength(1);
    expect(w.t.hub.records.has('kas')).toBe(false);
    const header = w.kas.stored!.record.header as Record<string, unknown>;
    expect(header).toMatchObject({ id: OWN_RECORD_ID, owner: w.t.org, epoch: 1, version: 2 });
    expect(await bodyOf(await firstKey(w, w.cara), w.kas.stored!.record, w.t.me)).toEqual(KAS);
  });

  it('takes the first epoch another admin made meanwhile instead of its own', async () => {
    const w = await kasWorld({ noKey: true });
    const theirs = Secret.random();
    // the second admin's rotation lands between the user's read of the wraps and its own rotation
    w.kas.orgEpoch = 1;
    let first = true;
    w.t.client.on('GET /v1/wraps', () => {
      const listed = first ? w.t.hub.wraps.filter((wrap) => wrap.scope_id !== w.t.org) : w.t.hub.wraps;
      first = false;
      return { wraps: listed };
    });
    w.t.hub.wraps.push(await orgWrap(w.t.org, w.t.me, theirs, w.cara));
    expect(await putOrgKas(w.t.context, w.t.org, KAS)).toBe(1);
    expect(w.kas.rotations).toEqual([]);
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/credentials/rotate`)).toHaveLength(1);
    expect(await bodyOf(theirs, w.kas.stored!.record, w.t.me)).toEqual(KAS);
  });

  it('names the catch-up gap when a key exists that has not reached the user, and stores nothing', async () => {
    const w = await kasWorld({ noKey: true });
    w.kas.orgEpoch = 1; // another admin's epoch, without a wrap for the user yet
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    expect(requestErrorCode(await failure(putOrgKas(w.t.context, w.t.org, KAS)))).toBe(ORG_KEY_MISSING);
    expect(requestErrorCode(await failure(moveKasToOrg(w.t.context, w.t.org)))).toBe(ORG_KEY_MISSING);
    expect(w.kas.stored).toBeNull();
    expect(w.t.hub.records.has('kas')).toBe(true);
    expect(w.t.client.of(`PUT /v1/orgs/${w.t.org}/kas`)).toEqual([]);
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/kas/move`)).toEqual([]);
  });

  it('makes no key for a member who is no admin', async () => {
    const w = await kasWorld({ member: true, noKey: true });
    expect(requestErrorCode(await failure(putOrgKas(w.t.context, w.t.org, KAS)))).toBe(ORG_READERS_UNKNOWN);
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/credentials/rotate`)).toEqual([]);
  });
});

describe('an admin who lacks the current epoch because the admin who made it left (ADR-1892, open questions)', () => {
  it('opens it while the admin who made epoch 2 is an admin', async () => {
    const w = await kasWorld();
    const second = Secret.random();
    w.t.hub.wraps.push(await orgWrap(w.t.org, w.t.me, second, w.cara, 2));
    w.kas.orgEpoch = 2;
    await seedOrgKas(w, KAS, { author: w.cara, epoch: 2, key: second });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login });
  });

  it('names the missing key for the load and the reveal, and reveals nothing', async () => {
    const w = await kasWorld();
    await mixedEpochs(w);
    expect((await orgKeys(w.t.context, w.t.org)).map((item) => item.epoch)).toEqual([1]);
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: ORG_KEY_MISSING });
    expect(requestErrorCode(await failure(revealOrgKas(w.t.context, w.t.org)))).toBe(ORG_KEY_MISSING);
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/kas/reveal`)).toEqual([]);
  });

  it('names the missing key for a store and a move, after one write each, and changes nothing', async () => {
    const w = await kasWorld();
    await mixedEpochs(w);
    const before = w.kas.stored;
    expect(requestErrorCode(await failure(putOrgKas(w.t.context, w.t.org, OTHER_KAS)))).toBe(ORG_KEY_MISSING);
    expect(w.t.client.of(`PUT /v1/orgs/${w.t.org}/kas`)).toHaveLength(1);
    expect(w.kas.stored).toBe(before);
    w.kas.stored = null;
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    expect(requestErrorCode(await failure(moveKasToOrg(w.t.context, w.t.org)))).toBe(ORG_KEY_MISSING);
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/kas/move`)).toHaveLength(1);
    expect(w.t.hub.records.has('kas')).toBe(true);
    expect(w.kas.stored).toBeNull();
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

describe('the reservation of a running takeover of the agent tool (contracts/credentials/kas.json `takeover`)', () => {
  it('is kept by a store while it lasts, dropped once it ran out, and never part of the password', async () => {
    const w = await kasWorld();
    const now = w.t.context.now();
    const run = '0190f000-0000-7000-8000-0000000000e1';
    const live = { by: w.cara.id, run, until: new Date(now + 600_000).toISOString() };
    await seedOrgKas(w, { ...KAS, takeover: live }, { author: w.cara });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login, version: 1 });
    expect((await revealOrgKas(w.t.context, w.t.org)).password).toBe(KAS.password);
    // a new login while the run holds the old one: the run keeps its reservation
    await putOrgKas(w.t.context, w.t.org, OTHER_KAS);
    expect(await bodyOf(w.key, w.kas.stored!.record, w.t.me)).toEqual({ ...OTHER_KAS, takeover: live });
    // one that ran out is dropped
    const ended = { ...live, until: new Date(now - 1000).toISOString() };
    await seedOrgKas(w, { ...KAS, takeover: ended }, { author: w.cara, version: 3 });
    await putOrgKas(w.t.context, w.t.org, OTHER_KAS);
    expect(await bodyOf(w.key, w.kas.stored!.record, w.t.me)).toEqual(OTHER_KAS);
    // a body whose reservation is malformed is no KAS login
    await seedOrgKas(w, { ...KAS, takeover: { by: w.cara.id, until: live.until } }, { author: w.cara, version: 5 });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', code: 'params_invalid' });
  });

  it('is never dropped by a store whose first read of the keys fails: nothing is sent, and the next store keeps it', async () => {
    const w = await kasWorld();
    const live = {
      by: w.cara.id,
      run: '0190f000-0000-7000-8000-0000000000e1',
      until: new Date(w.t.context.now() + 600_000).toISOString(),
    };
    await seedOrgKas(w, { ...KAS, takeover: live }, { author: w.cara });
    // only the read of the organization's keys fails, once; every other read is the double's own
    const wraps = w.t.client.routes.get('GET /v1/wraps')!;
    let failures = 1;
    w.t.client.on('GET /v1/wraps', (body, target) => {
      if (failures > 0 && target.includes(`scope_id=${w.t.org}`)) {
        failures -= 1;
        throw new HubError('unavailable', 503);
      }
      return wraps(body, target);
    });
    const error = await failure(putOrgKas(w.t.context, w.t.org, OTHER_KAS));
    expect(error).toBeInstanceOf(HubError);
    expect(requestErrorCode(error)).toBe('unavailable');
    expect(w.t.client.of(`PUT ${base(w)}`)).toEqual([]); // no replacement without the reservation
    expect(await bodyOf(w.key, w.kas.stored!.record, w.cara)).toEqual({ ...KAS, takeover: live });
    expect(await putOrgKas(w.t.context, w.t.org, OTHER_KAS)).toBe(2);
    expect(await bodyOf(w.key, w.kas.stored!.record, w.t.me)).toEqual({ ...OTHER_KAS, takeover: live });
  });
});

describe('a failed read of the hub is no unreadable record', () => {
  it('throws the failure of the key read after a successful read of the record, never unverifiable', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    // only the read of the organization's keys fails, once; every other read is the double's own
    const wraps = w.t.client.routes.get('GET /v1/wraps')!;
    let failures = 1;
    w.t.client.on('GET /v1/wraps', (body, target) => {
      if (failures > 0 && target.includes(`scope_id=${w.t.org}`)) {
        failures -= 1;
        throw new HubError('unavailable', 503);
      }
      return wraps(body, target);
    });
    const error = await failure(loadOrgKas(w.t.context, w.t.org));
    expect(error).toBeInstanceOf(HubError);
    expect(requestErrorCode(error)).toBe('unavailable');
    expect(w.t.client.of(`GET ${base(w)}`)).toHaveLength(1); // the record was read; only the keys were not
    // the next read, whose key read is answered, shows the login
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login, version: 1 });
    // a record that does not open here stays unverifiable with its code
    await seedOrgKas(w, KAS, { key: Secret.random(), version: 2 });
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'unverifiable', version: 2 });
  });
});

describe('a verification context that cannot be had is a failed read, never a refusal of the record', () => {
  /** An organization whose log holds a certified platform device, and its KAS login reserved by a running takeover. */
  async function withPlatformDevice() {
    const w = await kasWorld();
    const [dev1] = w.t.devices;
    const keys = w.t.world.held.get(w.t.me.id)!;
    const built = await buildBatch({
      log: w.t.world.log!,
      author: { id: w.t.me.id, identity: w.t.me.identity },
      entries: [
        { type: 'device_assign', device: dev1!.id, wg: w.t.wg, platform_seq: w.t.platform.seqs.get(dev1!.id)! },
      ],
      keys: (scope, scopeId, epoch) => keys.get(epochKey(scope, scopeId, epoch)) ?? null,
      platform: w.t.platform.state,
      ts: formatTime(T0),
    });
    setLog(w.t.store, w.t.org, built.log);
    const live = {
      by: w.cara.id,
      run: '0190f000-0000-7000-8000-0000000000e1',
      until: new Date(w.t.context.now() + 600_000).toISOString(),
    };
    await seedOrgKas(w, { ...KAS, takeover: live }, { author: w.cara });
    return { w, live };
  }

  function unavailable(error: unknown) {
    expect(error).toBeInstanceOf(HubError);
    expect(requestErrorCode(error)).toBe('unavailable');
  }

  it('keeps a live reservation while the platform log is unavailable, and opens it once the log is back', async () => {
    const { w, live } = await withPlatformDevice();
    const shown = { recordId: ORG_RECORD_ID, version: 1 };
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', version: 1 });
    const platform = w.t.store.getState().orgs.platform;
    // the platform log is not verified (not loaded, or its refresh failed): a decertified device could count as a reader
    w.t.store.update('orgs', (orgs) => ({ ...orgs, platform: null }));
    unavailable(await failure(loadOrgKas(w.t.context, w.t.org)));
    unavailable(await failure(deleteOrgKas(w.t.context, w.t.org, shown)));
    unavailable(await failure(putOrgKas(w.t.context, w.t.org, OTHER_KAS)));
    unavailable(await failure(revealOrgKas(w.t.context, w.t.org, shown)));
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
    expect(w.t.client.of(`PUT ${base(w)}`)).toEqual([]);
    expect(w.t.client.of(`POST ${base(w)}/reveal`)).toEqual([]);
    expect(await bodyOf(w.key, w.kas.stored!.record, w.cara)).toEqual({ ...KAS, takeover: live });
    // restored: the record opens, the delete sees the reservation, and a store keeps it
    w.t.store.update('orgs', (orgs) => ({ ...orgs, platform }));
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login, version: 1 });
    expect(await failure(deleteOrgKas(w.t.context, w.t.org, shown))).toBeInstanceOf(KasTakeoverRunning);
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
    expect(await putOrgKas(w.t.context, w.t.org, OTHER_KAS)).toBe(2);
    expect(await bodyOf(w.key, w.kas.stored!.record, w.t.me)).toEqual({ ...OTHER_KAS, takeover: live });
  });

  it('fails every opening while the log is behind the hub, keeps a live reservation, and opens once it caught up', async () => {
    const w = await kasWorld();
    // another admin is promoted after the page verified its log, stores the login and starts a takeover; the page's log
    // predates the promotion (no `setLog`), so the author is no reader there
    const dan = await actor('dan');
    await w.t.world.admitUser(w.t.ada, dan, 'admin');
    const live = {
      by: dan.id,
      run: '0190f000-0000-7000-8000-0000000000e2',
      until: new Date(w.t.context.now() + 600_000).toISOString(),
    };
    await seedOrgKas(w, { ...KAS, takeover: live }, { author: dan });
    const head = w.t.world.log!.head;
    expect(head.seq).toBeGreaterThan(w.t.store.getState().orgs.byId[w.t.org]!.log!.head.seq);
    w.kas.heads.set(w.t.org, head);
    const shown = { recordId: ORG_RECORD_ID, version: 1 };
    // the page's profile still names the old head: the hub's head, read now, decides
    unavailable(await failure(loadOrgKas(w.t.context, w.t.org)));
    unavailable(await failure(deleteOrgKas(w.t.context, w.t.org, shown)));
    unavailable(await failure(putOrgKas(w.t.context, w.t.org, OTHER_KAS)));
    unavailable(await failure(revealOrgKas(w.t.context, w.t.org, shown)));
    // the profile names the newer head as well: refused before the hub is asked again
    const profile = w.t.store.getState().me.profile!;
    setProfile(w.t.store, {
      ...profile,
      orgs: [{ ...(profile.orgs as Record<string, unknown>[])[0], log_head: { seq: head.seq, hash: head.hash } }],
    });
    const asked = w.t.client.of('GET /v1/me').length;
    unavailable(await failure(deleteOrgKas(w.t.context, w.t.org, shown)));
    expect(w.t.client.of('GET /v1/me')).toHaveLength(asked);
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
    expect(w.t.client.of(`PUT ${base(w)}`)).toEqual([]);
    expect(w.t.client.of(`POST ${base(w)}/reveal`)).toEqual([]);
    expect(w.kas.deletes).toEqual([]);
    expect(w.kas.reveals).toEqual([]);
    expect(await bodyOf(w.key, w.kas.stored!.record, dan)).toEqual({ ...KAS, takeover: live });
    // the log caught up: the record opens, the delete sees the reservation, and a store keeps it
    setLog(w.t.store, w.t.org, w.t.world.log!);
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login, version: 1 });
    expect(await failure(deleteOrgKas(w.t.context, w.t.org, shown))).toBeInstanceOf(KasTakeoverRunning);
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
    expect(await putOrgKas(w.t.context, w.t.org, OTHER_KAS)).toBe(2);
    expect(await bodyOf(w.key, w.kas.stored!.record, w.t.me)).toEqual({ ...OTHER_KAS, takeover: live });
  });

  it('fails an opening whose answer of the hub names no head of the organization', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    for (const answer of [
      null,
      {},
      { orgs: [] },
      { orgs: [{ org_id: w.t.org }] },
      { orgs: [{ org_id: w.t.org, log_head: { seq: '1' } }] },
    ]) {
      w.t.client.on('GET /v1/me', () => answer);
      unavailable(await failure(loadOrgKas(w.t.context, w.t.org)));
      unavailable(await failure(deleteOrgKas(w.t.context, w.t.org, { recordId: ORG_RECORD_ID, version: 1 })));
    }
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
  });

  it('fails a read whose context changed while it waited for the hub, and the next read decides', async () => {
    const { w } = await withPlatformDevice();
    const shown = { recordId: ORG_RECORD_ID, version: 1 };
    const wraps = w.t.client.routes.get('GET /v1/wraps')!;
    let changes = 2;
    w.t.client.on('GET /v1/wraps', (body, target) => {
      if (changes > 0 && target.includes(`scope_id=${w.t.org}`)) {
        changes -= 1;
        // a refresh of the platform log lands while the keys are read: a new verified log of the same entries
        w.t.store.update('orgs', (orgs) => ({
          ...orgs,
          platform: new VerifiedPlatformLog(orgs.platform!.entries, orgs.platform!.states),
        }));
      }
      return wraps(body, target);
    });
    unavailable(await failure(loadOrgKas(w.t.context, w.t.org)));
    unavailable(await failure(deleteOrgKas(w.t.context, w.t.org, shown)));
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
    expect(await failure(deleteOrgKas(w.t.context, w.t.org, shown))).toBeInstanceOf(KasTakeoverRunning);
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
  });

  it('fails a read without a signed-in identity or a verified log, before any request of the keys', async () => {
    const { w } = await withPlatformDevice();
    const keyReads = () => w.t.client.of('GET /v1/wraps').length;
    const before = keyReads();
    w.t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [w.t.org]: { ...orgs.byId[w.t.org]!, log: null } },
    }));
    unavailable(await failure(loadOrgKas(w.t.context, w.t.org)));
    setIdentity(w.t.store, null);
    expect(requestErrorCode(await failure(loadOrgKas(w.t.context, w.t.org)))).toBe('unauthorized');
    expect(keyReads()).toBe(before);
  });
});

describe('a malformed answer of the key read is an error, never a missing key', () => {
  // the signed client answers `null` for a body that is no JSON; `wraps` that is no list is malformed as well
  // an element that is no object is malformed too, as the agent tool's `Account.wraps` requires (`response_invalid`)
  const MALFORMED: [string, unknown][] = [
    ['no JSON body', null],
    ['wraps that are no list', { wraps: 'no' }],
    ['a wrap that is null', { wraps: [null] }],
    ['a wrap that is a text', { wraps: ['wrap'] }],
    ['a wrap that is a number', { wraps: [1] }],
    ['a wrap that is a list', { wraps: [[]] }],
  ];

  /** The hub's real answer with one malformed element beside its valid wraps. */
  const BESIDE: [string, (real: unknown) => unknown][] = [
    ['null after the valid wraps', (real) => ({ wraps: [...(real as { wraps: unknown[] }).wraps, null] })],
    ['a text before the valid wraps', (real) => ({ wraps: ['wrap', ...(real as { wraps: unknown[] }).wraps] })],
  ];

  /** Every malformed answer, made from the hub's real one. */
  const ANSWERS: [string, (real: unknown) => unknown][] = [
    ...MALFORMED.map(([name, answer]): [string, (real: unknown) => unknown] => [name, () => answer]),
    ...BESIDE,
  ];

  async function reserved(make: (real: unknown) => unknown) {
    const w = await kasWorld();
    const live = {
      by: w.cara.id,
      run: '0190f000-0000-7000-8000-0000000000e1',
      until: new Date(w.t.context.now() + 600_000).toISOString(),
    };
    await seedOrgKas(w, { ...KAS, takeover: live }, { author: w.cara });
    // only the next read of the organization's keys is malformed, once; every other read is the double's own
    const wraps = w.t.client.routes.get('GET /v1/wraps')!;
    let malformed = 1;
    w.t.client.on('GET /v1/wraps', (body, target) => {
      if (malformed > 0 && target.includes(`scope_id=${w.t.org}`)) {
        malformed -= 1;
        return make(wraps(body, target));
      }
      return wraps(body, target);
    });
    return { w, live };
  }

  function unavailable(error: unknown) {
    expect(error).toBeInstanceOf(HubError);
    expect(requestErrorCode(error)).toBe('unavailable');
  }

  it.each(MALFORMED)(
    'the strict reader throws for %s, and the reader of the other callers gives none',
    async (_, answer) => {
      const w = await kasWorld();
      const wraps = w.t.client.routes.get('GET /v1/wraps')!;
      expect((await orgKeysStrict(w.t.context, w.t.org)).map((item) => item.epoch)).toEqual([1]);
      w.t.client.on('GET /v1/wraps', () => answer);
      unavailable(await failure(orgKeysStrict(w.t.context, w.t.org)));
      unavailable(await failure(ensureOrgKey(w.t.context, w.t.org)));
      // `orgKeys` keeps its answer of before for `loadOrgSubscriptions` and `changeKeys`: no key, no error
      expect(await orgKeys(w.t.context, w.t.org)).toEqual([]);
      w.t.client.on('GET /v1/wraps', wraps);
      expect((await orgKeys(w.t.context, w.t.org)).map((item) => item.epoch)).toEqual([1]);
      expect((await orgKeysStrict(w.t.context, w.t.org)).map((item) => item.epoch)).toEqual([1]);
    },
  );

  it.each(BESIDE)(
    'the strict reader throws for %s, and the reader of the other callers keeps the valid ones',
    async (_, make) => {
      const w = await kasWorld();
      const wraps = w.t.client.routes.get('GET /v1/wraps')!;
      w.t.client.on('GET /v1/wraps', (body, target) => make(wraps(body, target)));
      unavailable(await failure(orgKeysStrict(w.t.context, w.t.org)));
      unavailable(await failure(ensureOrgKey(w.t.context, w.t.org)));
      expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/credentials/rotate`)).toEqual([]);
      // `orgKeys` filters as on develop: the valid wrap still opens
      expect((await orgKeys(w.t.context, w.t.org)).map((item) => item.epoch)).toEqual([1]);
    },
  );

  it.each(ANSWERS)('load: %s throws instead of showing an unreadable record', async (_, make) => {
    const { w, live } = await reserved(make);
    unavailable(await failure(loadOrgKas(w.t.context, w.t.org)));
    // the next read shows the same reserved record, which nothing changed
    expect(await loadOrgKas(w.t.context, w.t.org)).toMatchObject({ status: 'stored', login: KAS.login, version: 1 });
    expect(w.t.client.of(`PUT ${base(w)}`)).toEqual([]);
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
    expect(await bodyOf(w.key, w.kas.stored!.record, w.cara)).toEqual({ ...KAS, takeover: live });
  });

  it.each(ANSWERS)('store: %s sends nothing and keeps the reservation', async (_, answer) => {
    const { w, live } = await reserved(answer);
    unavailable(await failure(putOrgKas(w.t.context, w.t.org, OTHER_KAS)));
    expect(w.t.client.of(`PUT ${base(w)}`)).toEqual([]);
    expect(await bodyOf(w.key, w.kas.stored!.record, w.cara)).toEqual({ ...KAS, takeover: live });
    // the next store, whose key read is answered, keeps the reservation
    expect(await putOrgKas(w.t.context, w.t.org, OTHER_KAS)).toBe(2);
    expect(await bodyOf(w.key, w.kas.stored!.record, w.t.me)).toEqual({ ...OTHER_KAS, takeover: live });
  });

  it.each(ANSWERS)('delete: %s sends nothing, and the next delete sees the reservation', async (_, answer) => {
    const { w } = await reserved(answer);
    const shown = { recordId: ORG_RECORD_ID, version: 1 };
    unavailable(await failure(deleteOrgKas(w.t.context, w.t.org, shown)));
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
    expect(w.kas.stored).not.toBeNull();
    expect(await failure(deleteOrgKas(w.t.context, w.t.org, shown))).toBeInstanceOf(KasTakeoverRunning);
    expect(w.t.client.of(`DELETE ${base(w)}`)).toEqual([]);
  });
});
