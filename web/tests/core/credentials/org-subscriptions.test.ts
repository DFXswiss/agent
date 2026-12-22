// U-WEB-credentials (ADR-1892): an active admin manages the organization's subscriptions in the browser like its own.
// The page lists the organization's subscriptions that wait for an admin (`owner_requests`), opened with the
// organization's key from the admin's own wrap; the login goes to a device of that key and names the organization in
// its sealed body (`owner`) and at the hub (`org_id`), and so do the code, the click into a check for humans and the
// relay; the admin sets the own mailbox under the organization's key. A plain member and a hub with the switch off show
// nothing of it.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { parseJson } from '../../../src/core/encoding/json';
import { openCredential } from '../../../src/core/crypto/credential';
import { openRequest } from '../../../src/core/crypto/request';
import type { Sealed } from '../../../src/core/crypto/signed';
import { sendClick, sendCode, sendRelay, startCheck } from '../../../src/core/credentials/login';
import { orgKeys } from '../../../src/core/credentials/orgkeys';
import {
  orgLoginDevices,
  setSubscriptionMailbox,
  startSubscriptionLogin,
} from '../../../src/core/credentials/subscriptions';
import { validRequestBody } from '../../../src/core/requests/bodies';
import { prepareRequest } from '../../../src/core/requests/client';
import { adminOrgIds, loadOrgSubscriptions, orgWaiting } from '../../../src/core/subscriptions/orgs';
import { ORG_MAILBOX as MAILBOX, orgDevices, orgWorld } from './org-hub';
import { A, B } from './sub-hub';
import type { CredWorld } from './world';

function devices(t: CredWorld, device: string) {
  orgDevices(t, device);
  t.client.on('POST /v1/device-requests', (sent) => ({
    request_id: (sent as { envelope: { header: { id: string } } }).envelope.header.id,
    state: 'pending',
  }));
}

async function sent(t: CredWorld) {
  const found = [];
  for (const call of t.client.of('POST /v1/device-requests')) {
    const { envelope, ...plain } = call.body as { envelope: never };
    const opened = await openRequest(t.device.identity.kem, envelope, b64uDecode(t.me.identity.public().sig));
    found.push({ plain, body: JSON.parse(fromUtf8(opened)) as Record<string, unknown> });
  }
  return found;
}

describe("an organization's subscriptions in an admin's browser", () => {
  it('lists the waiting ones to an active admin, opened with the organization key', async () => {
    const { t } = await orgWorld();
    expect(adminOrgIds(t.store.getState())).toEqual([t.org]);
    expect((await orgKeys(t.context, t.org)).map((item) => item.epoch)).toEqual([1]);
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(found.rotationDue).toBe(true);
    expect(found.rows.map((row) => [row.key, row.name, row.mailbox, row.token, row.code])).toEqual([
      [A, 'Tessa', MAILBOX.email, true, null],
      [B, 'Hugo', null, true, null],
    ]);
    expect(orgWaiting(found).map((row) => [row.key, row.need?.blocker])).toEqual([[A, 'human_check']]);
    expect(JSON.stringify(found)).not.toContain(MAILBOX.imap_password);
    // from a hub that names no `owner_requests`: the rows whose need names a blocker
    expect(orgWaiting({ ...found, asking: null }).map((row) => row.key)).toEqual([A]);
  });

  it('shows nothing to a plain member or while the switch is off', async () => {
    const member = await orgWorld({ member: true });
    expect(adminOrgIds(member.t.store.getState())).toEqual([]);
    expect(await orgKeys(member.t.context, member.t.org)).toEqual([]);
    const off = await orgWorld({ on: false });
    expect(adminOrgIds(off.t.store.getState())).toEqual([]);
  });

  it('logs in on a device of the organization key, and the code, the click and the relay name the organization', async () => {
    const { t } = await orgWorld();
    devices(t, t.device.id);
    const found = await orgLoginDevices(t.context, t.org, true);
    expect([found.preselected, found.parallel]).toEqual([t.device.id, true]);
    const prepared = await startSubscriptionLogin(
      t.context,
      t.device.id,
      { subscriptionId: A, mode: 'automatic', ownMailbox: true },
      true,
      t.org,
    );
    expect(prepared.org).toBe(t.org);
    await sendClick(t.context, prepared, 0.25, 0.5);
    await sendCode(t.context, prepared, ' the-code ');
    await sendRelay(t.context, prepared);
    expect(await sent(t)).toEqual([
      {
        plain: { slot: A, org_id: t.org },
        body: { mode: 'automatic', subscription_id: A, extended: true, owner: t.org },
      },
      { plain: { org_id: t.org }, body: { click: { x: 0.25, y: 0.5 }, owner: t.org } },
      { plain: { org_id: t.org }, body: { code: 'the-code', owner: t.org } },
      { plain: { org_id: t.org }, body: { relay: true, owner: t.org } },
    ]);
    // a record of the organization is never written from here, and a follow-up never names another organization
    await expect(
      startSubscriptionLogin(
        t.context,
        t.device.id,
        { subscriptionId: A, mode: 'manual', create: { name: 'x' } },
        true,
        t.org,
      ),
    ).rejects.toMatchObject({ code: 'invalid_argument' });
    await expect(
      prepareRequest(t.context, {
        device: t.device.id,
        kind: 'claude.login',
        body: { relay: true },
        follows: prepared,
        org: B,
      }),
    ).rejects.toMatchObject({ code: 'request_invalid' });
    await expect(
      prepareRequest(t.context, {
        device: t.device.id,
        kind: 'credential.check',
        body: { kind: 'mailbox' },
        org: t.org,
      }),
    ).rejects.toMatchObject({ code: 'request_invalid' });
  });

  it('checks the own mailbox on the device of the organization key', async () => {
    const { t } = await orgWorld();
    devices(t, t.device.id);
    await startCheck(t.context, t.device.id, 'mailbox', A, t.org);
    expect(await sent(t)).toEqual([{ plain: { org_id: t.org }, body: { subscription_id: A, owner: t.org } }]);
  });

  it('finds no device that the organization log does not name a reader of its key', async () => {
    const { t } = await orgWorld();
    devices(t, '0190f000-0000-7000-8000-0000000000ee');
    const found = await orgLoginDevices(t.context, t.org, false);
    expect([found.devices, found.preselected, found.cause]).toEqual([[], null, null]);
  });

  it('sets the own mailbox under the organization key, the admin its author', async () => {
    const { t, hub, key } = await orgWorld();
    await setSubscriptionMailbox(t.context, B, MAILBOX, t.org);
    const put = hub.puts.at(-1)!;
    const header = (put.body.record as Sealed).header as Record<string, unknown>;
    expect([header.owner, header.author, header.epoch, header.version, put.body.expected_version]).toEqual([
      t.org,
      t.me.id,
      1,
      2,
      1,
    ]);
    const opened = parseJson(
      await openCredential(key, put.body.record, b64uDecode(t.me.identity.public().sig)),
    ) as Record<string, unknown>;
    expect(opened.mailbox).toEqual(MAILBOX);
  });

  it('allows the organization in a login and a mailbox check only as an ID, and with the subscription', () => {
    const org = '0190f000-0000-7000-8000-0000000000d1';
    expect(validRequestBody('claude.login', { mode: 'manual', subscription_id: A, owner: org }, false)).toBe(true);
    expect(validRequestBody('claude.login', { mode: 'manual', owner: org }, false)).toBe(false);
    expect(validRequestBody('claude.login', { mode: 'manual', subscription_id: A, owner: 'x' }, false)).toBe(false);
    expect(validRequestBody('claude.login', { click: { x: 0, y: 1 }, owner: org }, true)).toBe(true);
    expect(validRequestBody('claude.login', { code: 'abc', owner: 'x' }, true)).toBe(false);
    expect(validRequestBody('mailbox.check', { subscription_id: A, owner: org }, false)).toBe(true);
    expect(validRequestBody('mailbox.check', { owner: org }, false)).toBe(false);
  });
});
