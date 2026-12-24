// The organization part of the credential world (ADR-1892): the organization's key with the user's own wrap, its
// subscriptions as the hub lists them - `A` waits for a check for humans and holds its own mailbox, `B` waits for its
// mailbox (no name, no mailbox, no need stored yet), `C` waits for a login but does not open here (sealed under
// another key), `D` is measured and waits for nothing, `GONE` waits but its record is gone -, `owner_requests`
// naming `A`, `B`, `C` and `GONE`, and the devices of its key (`orgDevices`).
import type { PlatformConfig } from '../../../src/core/config/check';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { Secret } from '../../../src/core/crypto/secret';
import { signWrap, wrapKey } from '../../../src/core/crypto/wrap';
import { setConfig } from '../../../src/core/store/slices/config';
import { sealed } from '../github/identity-hub';
import { TS } from '../log/world';
import { A, B, body, C, SubHub } from './sub-hub';
import { credWorld, type CredWorld } from './world';

export const D = '0190f000-0000-7000-8000-0000000000c4';
export const GONE = '0190f000-0000-7000-8000-0000000000c5';

export const ORG_MAILBOX = {
  imap_host: 'imap.example.com',
  imap_port: 993,
  imap_user: 'tessa@example.com',
  imap_password: 'org-mailbox-password-of-a-test',
  email: 'tessa@example.com',
};

/** The world of an admin (`member`: a plain member) of the organization; `on` the hub's switch (default on);
 *  `noPlatform`: without the platform log. */
export async function orgWorld(options: { member?: boolean; on?: boolean; noPlatform?: boolean } = {}) {
  const t = await credWorld({
    ...(options.member === true && { member: true }),
    ...(options.noPlatform === true && { noPlatform: true }),
  });
  const hub = new SubHub(t);
  setConfig(t.store, { features: { org_subscriptions: options.on ?? true } } as unknown as PlatformConfig);
  const key = Secret.random();
  const slot = { scope: 'cred', scope_id: t.org, epoch: 1, recipient: t.me.id };
  const wrap = await wrapKey(b64uDecode(t.me.identity.public().kem), slot, key);
  t.hub.wraps.push({
    scope: 'cred',
    scope_id: t.org,
    epoch: 1,
    recipient_id: t.me.id,
    wrap,
    sig: await signWrap(t.me.identity.sig.privateKey, slot, wrap),
    wrapped_by: t.me.id,
  });
  for (const [id, content, sealer] of [
    [A, body({ name: 'Tessa', email: ORG_MAILBOX.email, mailbox: ORG_MAILBOX }), key],
    [B, body(), key],
    [C, body({ name: 'Kuno' }), Secret.random()],
    [D, body({ name: 'Hugo' }), key],
  ] as const) {
    const record = await sealed(t, { id, owner: t.org, kind: 'claude_subscription', body: content, key: sealer });
    hub.rows.set(id, { primary: false, record, version: 1, reading: null, owner: t.org });
  }
  const row = (id: string, need: unknown) => ({
    id,
    owner_id: t.org,
    primary: false,
    version: 1,
    epoch: 1,
    created_at: TS,
    updated_at: TS,
    reading: null,
    need,
  });
  const answer = {
    subscriptions: [
      row(A, { cause: 'token_expired', blocker: 'human_check', since: TS }),
      row(B, null),
      row(C, { cause: 'token_refused', blocker: 'manual', since: TS }),
      row(D, null),
      row(GONE, null),
    ],
    rotation_due: true,
    owner_requests: { count: 4, subscriptions: [A, B, C, GONE] },
    // `records=sealed`: every record of the organization sealed as the hub stores it now (`GONE` has none), read at
    // every answer (a spread of `answer` reads them as well); the members' addresses are none stored yet
    get records() {
      return [...hub.rows.entries()].map(([id, stored]) => ({ id, record: stored.record }));
    },
    addresses: [] as unknown[],
  };
  t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({ ...answer }));
  return { t, hub, key, answer };
}

/** `GET /v1/me/devices` for a login of the organization's subscription: `device`, preferred, that runs logins side by
 *  side. */
export function orgDevices(t: CredWorld, device: string) {
  t.client.on('GET /v1/me/devices', () => ({
    devices: [
      {
        device_id: device,
        kind: 'platform',
        org_id: t.org,
        wg_ids: [t.wg],
        online: true,
        last_seen_at: null,
        can: ['subscription_login', 'subscription_parallel'],
      },
    ],
    preferred: device,
  }));
}
