// The world of the organization's KAS login (ADR-418 and ADR-1892 as amended on 2026-12-23): the credential world of
// an admin (`member`: a plain member) of a shared organization with a second admin (`cara`), the organization's key
// with the user's own wrap, the switches `org_subscriptions` and `org_kas` (`on`, default on), and an in-memory hub of
// the routes `/v1/orgs/{org}/kas` that answers like `agent_hub.credentials.orgkas` (version checks, `exists`, the move
// of the user's record with its ID) and records every reveal. The user's own `kas` record is served by
// `GET`/`DELETE /v1/me/credentials/kas`. No real login, password or address: the values are made up.
import type { PlatformConfig } from '../../../src/core/config/check';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { bodyJson } from '../../../src/core/encoding/json';
import { newHeader, sealCredential } from '../../../src/core/crypto/credential';
import { Secret } from '../../../src/core/crypto/secret';
import type { Sealed } from '../../../src/core/crypto/signed';
import { signWrap, wrapKey } from '../../../src/core/crypto/wrap';
import { HubError } from '../../../src/core/net/signedFetch';
import { setConfig } from '../../../src/core/store/slices/config';
import { setProfile } from '../../../src/core/store/slices/me';
import { setLog } from '../../../src/core/store/slices/orgs';
import { actor, type Actor, TS } from '../log/world';
import { credWorld, type CredWorld } from './world';

export const KAS = { login: 'w0000001', password: 'made-up-kas-password-1' };
export const OTHER_KAS = { login: 'w0000002', password: 'made-up-kas-password-2' };
export const ORG_RECORD_ID = '0190f000-0000-7000-8000-0000000000d1';
export const OWN_RECORD_ID = '0190f000-0000-7000-8000-0000000000d2';
const UPDATED = '2026-12-23T08:00:00.000Z';

interface Stored {
  record: Sealed;
  version: number;
}

/** The organization's part of the hub (`agent_hub.credentials.orgkas`), in memory. */
export class OrgKasHub {
  stored: Stored | null = null;
  readonly reveals: number[] = [];
  /** The version of every record a delete removed. */
  readonly deletes: number[] = [];
  /** The organization's current credential key epoch (0: none yet). */
  orgEpoch = 1;
  readonly rotations: { epoch: number; wraps: Record<string, unknown>[]; records: unknown[] }[] = [];
  /** The head of an organization's log as the hub holds it (`GET /v1/me`), where it differs from the page's. */
  readonly heads = new Map<string, { readonly seq: number; readonly hash: string }>();
  constructor(
    readonly t: CredWorld,
    readonly cara: Actor,
  ) {}

  private header(record: Sealed): Record<string, unknown> {
    return record.header as Record<string, unknown>;
  }

  get(): unknown {
    if (this.stored === null) throw new HubError('not_found', 404);
    return { record: this.stored.record, updated_at: UPDATED };
  }

  put(body: { record: Sealed; expected_version: number }): unknown {
    const header = this.header(body.record);
    if (header.owner !== this.t.org || header.kind !== 'kas') throw new HubError('request_invalid', 400);
    if (header.epoch !== this.orgEpoch) throw new HubError('epoch_stale', 409);
    const current = this.stored?.version ?? 0;
    if (body.expected_version !== current) throw new HubError('version_conflict', 409, { expected: current });
    if (header.version !== current + 1) throw new HubError('request_invalid', 400);
    if (this.stored !== null && this.header(this.stored.record).id !== header.id)
      throw new HubError('request_invalid', 400);
    this.stored = { record: body.record, version: current + 1 };
    return { version: current + 1 };
  }

  /** `DELETE /v1/orgs/{org}/kas?record_id=…&version=…`: the record the client showed, by ID and version
   *  (`orgkas.delete` of the hub; both required). */
  delete(target: string): unknown {
    const query = new URLSearchParams(target.split('?')[1] ?? '');
    const recordId = query.get('record_id');
    const version = query.get('version');
    if (recordId === null || version === null) throw new HubError('request_invalid', 400);
    if (this.stored === null) throw new HubError('not_found', 404);
    if (recordId !== this.header(this.stored.record).id || version !== String(this.stored.version))
      throw new HubError('version_conflict', 409, { expected: this.stored.version });
    this.deletes.push(this.stored.version);
    this.stored = null;
    return {};
  }

  reveal(body: { record_id: string; version: number }): unknown {
    if (this.stored === null) throw new HubError('not_found', 404);
    // the record the client opened, by ID and version (`orgkas.reveal` of the hub)
    if (body.record_id !== this.header(this.stored.record).id || body.version !== this.stored.version)
      throw new HubError('version_conflict', 409, { expected: this.stored.version });
    this.reveals.push(body.version);
    return {};
  }

  /** `POST /v1/orgs/{org}/credentials/rotate` (`orgowned.rotate_org`): the next epoch only, with a wrap for every
   *  reader of the hub's log (here: the user, the second admin and the org device). */
  rotate(body: { epoch: number; wraps: Record<string, unknown>[]; records: unknown[] }): unknown {
    if (body.epoch !== this.orgEpoch + 1) throw new HubError('version_conflict', 409, { expected: this.orgEpoch + 1 });
    const readers = [this.t.me.id, this.cara.id, this.t.device.id];
    const named = new Set(body.wraps.map((wrap) => wrap.recipient_id));
    if (!readers.every((reader) => named.has(reader))) throw new HubError('request_invalid', 400);
    this.orgEpoch = body.epoch;
    for (const wrap of body.wraps) this.t.hub.wraps.push({ ...wrap, wrapped_by: this.t.me.id });
    this.rotations.push(body);
    return { epoch: body.epoch, records: body.records.length };
  }

  move(body: { record: Sealed; expected_version: number }): unknown {
    const own = this.t.hub.records.get('kas');
    if (own === undefined) throw new HubError('not_found', 404);
    if (body.expected_version !== own.version) throw new HubError('version_conflict', 409, { expected: own.version });
    if (this.stored !== null) throw new HubError('conflict', 409, { reason: 'exists' });
    const header = this.header(body.record);
    if (header.epoch !== this.orgEpoch) throw new HubError('epoch_stale', 409);
    if (header.id !== this.header(own.record).id || header.version !== own.version + 1 || header.owner !== this.t.org)
      throw new HubError('request_invalid', 400);
    this.t.hub.records.delete('kas');
    this.stored = { record: body.record, version: own.version + 1 };
    return { version: own.version + 1 };
  }
}

export interface KasWorld {
  readonly t: CredWorld;
  readonly kas: OrgKasHub;
  /** The organization's credential key (epoch 1). */
  readonly key: Secret;
  /** A second active admin of the organization. */
  readonly cara: Actor;
}

/** The world of an admin of a shared organization (module comment). */
export async function kasWorld(options: { member?: boolean; on?: boolean; noKey?: boolean } = {}): Promise<KasWorld> {
  const t = await credWorld({ private: false, ...(options.member === true && { member: true }) });
  const cara = await actor('cara');
  await t.world.admitUser(t.ada, cara, 'admin');
  setLog(t.store, t.org, t.world.log!);
  setProfile(t.store, {
    orgs: [{ org_id: t.org, role: options.member === true ? 'member' : 'admin', private: false, default_wg: t.wg }],
    settings: { model_access: 'auto', model_id: null, locale: 'en' },
  });
  setConfig(t.store, {
    features: { org_subscriptions: true, org_kas: options.on ?? true },
  } as unknown as PlatformConfig);
  const key = Secret.random();
  if (options.noKey !== true) t.hub.wraps.push(await orgWrap(t.org, t.me, key, t.me));
  const kas = new OrgKasHub(t, cara);
  kas.orgEpoch = options.noKey === true ? 0 : 1;
  t.client.on(`POST /v1/orgs/${t.org}/credentials/rotate`, (body) => kas.rotate(body as never));
  const base = `/v1/orgs/${t.org}/kas`;
  t.client.on(`GET ${base}`, () => kas.get());
  t.client.on(`PUT ${base}`, (body) => kas.put(body as never));
  t.client.on(`DELETE ${base}`, (_body, target) => kas.delete(target));
  t.client.on(`POST ${base}/reveal`, (body) => kas.reveal(body as never));
  t.client.on(`POST ${base}/move`, (body) => kas.move(body as never));
  t.client.on('GET /v1/me/credentials/kas', () => {
    const found = t.hub.records.get('kas');
    if (found === undefined) throw new HubError('not_found', 404);
    return { record: found.record };
  });
  t.client.on('DELETE /v1/me/credentials/kas', () => {
    if (!t.hub.records.delete('kas')) throw new HubError('not_found', 404);
    return {};
  });
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
  // `GET /v1/me` as the hub answers it now: the profile's organizations, each with the head of its log - the hub's
  // (`kas.heads`) where a test set one, else the head of the log the page verified (not behind)
  t.client.on('GET /v1/me', () => {
    const { me, orgs } = t.store.getState();
    const listed = Array.isArray(me.profile?.orgs) ? (me.profile.orgs as Record<string, unknown>[]) : [];
    return {
      user_id: t.me.id,
      orgs: listed.map((item) => {
        const org = item.org_id as string;
        const head = kas.heads.get(org) ?? orgs.byId[org]?.log?.head;
        return head === undefined ? item : { ...item, log_head: { seq: head.seq, hash: head.hash } };
      }),
    };
  });
  return { t, kas, key, cara };
}

/** A wrap of the organization's key of epoch 1 for `recipient`, signed by `by`, as `GET /v1/wraps` lists it. */
export async function orgWrap(
  org: string,
  recipient: Actor,
  key: Secret,
  by: Actor,
  epoch = 1,
): Promise<Record<string, unknown>> {
  const slot = { scope: 'cred', scope_id: org, epoch, recipient: recipient.id };
  const wrap = await wrapKey(b64uDecode(recipient.identity.public().kem), slot, key);
  return {
    scope: 'cred',
    scope_id: org,
    epoch,
    recipient_id: recipient.id,
    wrap,
    sig: await signWrap(by.identity.sig.privateKey, slot, wrap),
    wrapped_by: by.id,
  };
}

/** The mixed case of the key limit (ADR-1892, open questions): the user made epoch 1 (its own wrap); the second admin
 *  made epoch 2, wrapped it for the user and sealed the login under it; then the second admin is demoted, so the user
 *  holds epoch 1 only while the login and the hub's current epoch are 2. Returns the key of epoch 2. */
export async function mixedEpochs(w: KasWorld): Promise<Secret> {
  const second = Secret.random();
  w.t.hub.wraps.push(await orgWrap(w.t.org, w.t.me, second, w.cara, 2));
  w.kas.orgEpoch = 2;
  await seedOrgKas(w, KAS, { author: w.cara, epoch: 2, key: second });
  await w.t.world.batch(w.t.ada, [{ type: 'role', subject: w.cara.id, role: 'member' }]);
  setLog(w.t.store, w.t.org, w.t.world.log!);
  return second;
}

/** The organization's record sealed under its key by `author` (default the second admin), stored in the hub. */
export async function seedOrgKas(
  w: KasWorld,
  body: unknown = KAS,
  options: { author?: Actor; version?: number; key?: Secret; epoch?: number; id?: string } = {},
): Promise<Sealed> {
  const author = options.author ?? w.cara;
  const header = newHeader({
    id: options.id ?? ORG_RECORD_ID,
    owner: w.t.org,
    kind: 'kas',
    version: options.version ?? 1,
    epoch: options.epoch ?? 1,
    author: author.id,
    ts: TS,
  });
  const record = await sealCredential(options.key ?? w.key, header, bodyJson(body), author.identity.sig.privateKey);
  w.kas.stored = { record, version: options.version ?? 1 };
  return record;
}
