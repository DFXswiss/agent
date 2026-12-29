// U-WEB-credentials (ADR-1892): an active admin manages the organization's subscriptions in the browser like its own.
// The page lists the organization's subscriptions that wait for an admin (`owner_requests`), opened with the
// organization's key from the admin's own wrap; the login goes to a device of that key and names the organization in
// its sealed body (`owner`) and at the hub (`org_id`), and so do the code, the click into a check for humans and the
// relay; the admin sets the own mailbox under the organization's key. A plain member and a hub with the switch off show
// nothing of it.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { uuid7 } from '../../../src/core/encoding/ids';
import { parseJson } from '../../../src/core/encoding/json';
import { openCredential } from '../../../src/core/crypto/credential';
import { openRequest } from '../../../src/core/crypto/request';
import type { Sealed } from '../../../src/core/crypto/signed';
import { offerLoginScreen } from '../../../src/core/browser/takeover';
import { sendClick, sendCode, sendRelay, startCheck } from '../../../src/core/credentials/login';
import { adminLog, orgAuthorKey, orgDeviceKeys, orgKeys } from '../../../src/core/credentials/orgkeys';
import { Secret } from '../../../src/core/crypto/secret';
import { signWrap, wrapKey } from '../../../src/core/crypto/wrap';
import { formatTime } from '../../../src/core/encoding/time';
import { buildBatch } from '../../../src/core/log/rotation';
import { epochKey } from '../../../src/core/log/state';
import { setLog } from '../../../src/core/store/slices/orgs';
import { actor, T0 } from '../log/world';
import {
  orgLoginDevices,
  setSubscriptionMailbox,
  startSubscriptionLogin,
} from '../../../src/core/credentials/subscriptions';
import { validRequestBody } from '../../../src/core/requests/bodies';
import { prepareRequest } from '../../../src/core/requests/client';
import { adminOrgIds, loadOrgSubscriptions, orgWaiting } from '../../../src/core/subscriptions/orgs';
import { sealed } from '../github/identity-hub';
import { FORMS_ADDRESS, FORMS_SECRETS, MAILBOX_FORMS } from './mailbox-forms';
import { D, ORG_MAILBOX as MAILBOX, orgDevices, orgPrograms, orgWorld } from './org-hub';
import { A, B, C } from './sub-hub';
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
    const { t, hub } = await orgWorld();
    expect(adminOrgIds(t.store.getState())).toEqual([t.org]);
    expect((await orgKeys(t.context, t.org)).map((item) => item.epoch)).toEqual([1]);
    const read: string[] = [];
    const handle = hub.handle.bind(hub);
    hub.handle = (method, id, body) => {
      read.push(id);
      return handle(method, id, body);
    };
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(found.rotationDue).toBe(true);
    // ONE request brings every record sealed as stored: none is read one by one (finding 18 of pull request 2260);
    // only the waiting ones are opened, the measured one is not; the one that is gone is left out; the one that does
    // not open names its code and nothing of it
    expect(read).toEqual([]);
    expect(t.client.of(`GET /v1/orgs/${t.org}/subscriptions`).map((call) => call.target)).toEqual([
      `/v1/orgs/${t.org}/subscriptions?records=sealed&list=one`,
    ]);
    expect(found.rows.map((row) => [row.key, row.name, row.email, row.mailbox, row.token, row.code])).toEqual([
      [A, 'Tessa', MAILBOX.email, MAILBOX.email, true, null],
      [B, null, 'team@example.com', null, true, null],
      [C, null, null, null, false, 'decrypt_failed'],
    ]);
    // the hub's set, the longest waiting first (no need stored yet counts as the oldest), then by key
    expect(orgWaiting(found).map((row) => [row.key, row.need?.blocker ?? null])).toEqual([
      [B, null],
      [A, 'human_check'],
      [C, 'manual'],
    ]);
    expect(JSON.stringify(found)).not.toContain(MAILBOX.imap_password);
  });

  it.each([false, true])('lists the waiting ones of both providers, from an older hub too (%s)', async (older) => {
    const world = await orgWorld();
    const { plain, named, shut } = await orgPrograms(world, older);
    const found = await loadOrgSubscriptions(world.t.context, world.t.org);
    const rows = found.rows.map((row) => [row.key, row.provider, row.byId, row.name, row.email, row.token, row.code]);
    expect(rows.sort(([a], [b]) => String(a).localeCompare(String(b)))).toEqual([
      [A, 'claude', true, 'Tessa', MAILBOX.email, true, null],
      // the primary one without words of its own is logged in plainly, every other one by its ID
      [plain, 'openai', false, null, 'first@example.com', true, null],
      [named, 'openai', true, 'Second', 'second@example.com', false, null],
      [shut, 'openai', true, null, null, false, 'decrypt_failed'],
    ]);
    const blockers = found.rows.map((row) => row.need?.blocker).sort();
    expect(blockers).toEqual(['human_check', 'manual', 'manual', 'manual']);
    expect(JSON.stringify(found.rows)).not.toContain('org-program-token-not-real');
  });

  it.each(['claude_subscription', 'openai_subscription'])('opens a waiting %s with any own mailbox', async (kind) => {
    const { t, hub, key } = await orgWorld();
    const login = kind === 'claude_subscription' ? { kind: 'setup_token' } : {};
    for (const { mailbox, signsIn } of MAILBOX_FORMS) {
      const body = { token: 'org-token-not-real', email: 'team@example.com', ...login, mailbox };
      hub.rows.set(A, { ...hub.rows.get(A)!, record: await sealed(t, { id: A, owner: t.org, kind, body, key }) });
      const { rows } = await loadOrgSubscriptions(t.context, t.org);
      const row = rows.find((item) => item.key === A);
      expect(row).toMatchObject({ mailbox: FORMS_ADDRESS, token: true, code: null });
      expect('mailboxShut' in row!).toBe(!signsIn);
      expect(JSON.stringify(row)).not.toMatch(FORMS_SECRETS);
    }
  });

  it('reads an older answer, an empty list and refuses a malformed one', async () => {
    const { t, answer } = await orgWorld();
    const older = { subscriptions: answer.subscriptions, rotation_due: answer.rotation_due, records: answer.records };
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => older);
    // from a hub that names no `owner_requests`: the rows whose need names a blocker
    const fromOlder = await loadOrgSubscriptions(t.context, t.org);
    expect([fromOlder.asking, fromOlder.rows.map((row) => row.key)]).toEqual([null, [A, C]]);
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({ ...answer, owner_requests: { count: 0 } }));
    expect((await loadOrgSubscriptions(t.context, t.org)).asking).toBeNull();
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({ subscriptions: [], rotation_due: false }));
    const wraps = t.client.of('GET /v1/wraps').length;
    expect((await loadOrgSubscriptions(t.context, t.org)).rows).toEqual([]);
    expect(t.client.of('GET /v1/wraps')).toHaveLength(wraps);
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({ subscriptions: [] }));
    await expect(loadOrgSubscriptions(t.context, t.org)).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => null);
    await expect(loadOrgSubscriptions(t.context, t.org)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('counts the signature checks the hub has not made yet, none from an older answer, and refuses a malformed one', async () => {
    const { t, answer } = await orgWorld();
    const counted = async (unchecked: unknown) => {
      t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({ ...answer, unchecked }));
      return (await loadOrgSubscriptions(t.context, t.org)).unchecked;
    };
    expect(await counted({ count: 2, subscriptions: [A, B] })).toBe(2);
    expect(await counted({ count: 0, subscriptions: [] })).toBe(0);
    expect(await counted(undefined)).toBe(0);
    const ids = (count: number) => Array.from({ length: count }, () => uuid7());
    expect(await counted({ count: 401, subscriptions: ids(401) })).toBe(401);
    for (const malformed of [
      { count: false, subscriptions: [] },
      { count: 1, subscriptions: ['one'] },
      { count: 402, subscriptions: ids(402) },
      { count: 1, subscriptions: [A], more: true },
      null,
      'none',
      {},
      { count: 'two' },
      { subscriptions: [A] },
      { count: 2, subscriptions: [A] },
      { count: 1, subscriptions: [7] },
      { count: 1, subscriptions: A },
    ])
      await expect(counted(malformed)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('never lists a subscription whose signature check is open as waiting, whatever else the answer names', async () => {
    const world = await orgWorld();
    const { t, answer } = world;
    const listed = async (body: Record<string, unknown>) => {
      t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => body);
      const found = await loadOrgSubscriptions(t.context, t.org);
      expect(orgWaiting(found)).toHaveLength(found.rows.length);
      return [found.asking, found.rows.map((row) => row.key), found.unchecked];
    };
    const silent = { ...answer, owner_requests: undefined };
    // without `owner_requests` the need alone names A and C as waiting
    expect(await listed(silent)).toEqual([null, [A, C], 0]);
    // no hub names open checks without `owner_requests`: such an answer is refused, never guessed from the needs
    const alone = listed({ ...silent, unchecked: { count: 1, subscriptions: [A] } });
    await expect(alone).rejects.toMatchObject({ code: 'unavailable' });
    // named in both fields
    const both = { owner_requests: { count: 2, subscriptions: [A, C] }, unchecked: { count: 1, subscriptions: [A] } };
    expect(await listed({ ...silent, ...both })).toEqual([[C], [C], 1]);
    // the second provider's records alike
    const { plain, named, shut } = await orgPrograms(world);
    const current = (await t.client.request(
      'GET',
      `/v1/orgs/${t.org}/subscriptions?records=sealed&list=one`,
    )) as object;
    const asking = { count: 3, subscriptions: [plain, named, shut] };
    const open = { count: 2, subscriptions: [plain, shut] };
    expect(await listed({ ...current, owner_requests: asking, unchecked: open })).toEqual([[named], [named], 2]);
  });

  it("takes only the organization's wraps to the user that verify, newest epoch first", async () => {
    const { t } = await orgWorld();
    const own = t.hub.wraps.at(-1)!;
    const second = Secret.random();
    const slot = { scope: 'cred', scope_id: t.org, epoch: 2, recipient: t.me.id };
    const wrap = await wrapKey(b64uDecode(t.me.identity.public().kem), slot, second);
    t.hub.wraps.push(
      { ...own, scope_id: B }, // another scope
      { ...own, recipient_id: t.device.id }, // to another reader
      { ...own, epoch: 0 }, // no epoch
      { ...own, sig: own.sig === 'x' ? 'y' : 'x' }, // a second one of epoch 1 is not read again
      { ...own, epoch: 3, sig: 'x' }, // does not verify
      {
        ...own,
        epoch: 2,
        wrap,
        sig: await signWrap(t.me.identity.sig.privateKey, slot, wrap),
      },
    );
    expect((await orgKeys(t.context, t.org)).map((item) => item.epoch)).toEqual([2, 1]);
    t.client.on('GET /v1/wraps', () => ({ wraps: 'none' }));
    expect(await orgKeys(t.context, t.org)).toEqual([]);
    t.client.on('GET /v1/wraps', () => null);
    expect(await orgKeys(t.context, t.org)).toEqual([]);
  });

  it('names no reader of the organization key while its platform device cannot be checked', async () => {
    const { t } = await orgWorld();
    const [dev1] = t.devices;
    const keys = t.world.held.get(t.me.id)!;
    const built = await buildBatch({
      log: t.world.log!,
      author: { id: t.me.id, identity: t.me.identity },
      entries: [{ type: 'device_assign', device: dev1!.id, wg: t.wg, platform_seq: t.platform.seqs.get(dev1!.id)! }],
      keys: (scope, scopeId, epoch) => keys.get(epochKey(scope, scopeId, epoch)) ?? null,
      platform: t.platform.state,
      ts: formatTime(T0),
    });
    setLog(t.store, t.org, built.log);
    // with the verified platform log the certified platform device reads the key like the others
    expect(orgDeviceKeys(t.store, t.org, dev1!.id)).toMatchObject({ device: dev1!.id });
    expect((await orgKeys(t.context, t.org)).map((item) => item.epoch)).toEqual([1]);
    // without it (a decertified device would count as a reader): no device, no author, no key - closed
    t.store.update('orgs', (orgs) => ({ ...orgs, platform: null }));
    expect(orgDeviceKeys(t.store, t.org, dev1!.id)).toBeNull();
    expect(orgDeviceKeys(t.store, t.org, t.device.id)).toBeNull();
    expect(orgAuthorKey(t.store, t.org, t.me.id)).toBeNull();
    expect(await orgKeys(t.context, t.org)).toEqual([]);
    await expect(
      prepareRequest(t.context, {
        device: t.device.id,
        kind: 'claude.login',
        body: { mode: 'manual', subscription_id: A },
        org: t.org,
      }),
    ).rejects.toMatchObject({ code: 'device_not_assigned' });
  });

  it('opens the key without a platform log while the organization log holds no platform device', async () => {
    const { t } = await orgWorld({ noPlatform: true });
    expect((await orgKeys(t.context, t.org)).map((item) => item.epoch)).toEqual([1]);
    expect(orgDeviceKeys(t.store, t.org, t.device.id)).toMatchObject({ device: t.device.id });
    expect(orgDeviceKeys(t.store, t.org, t.me.id)).toBeNull(); // no device
    expect(orgDeviceKeys(t.store, t.org, D)).toBeNull(); // unknown
    expect(orgDeviceKeys(t.store, D, t.device.id)).toBeNull(); // no organization of the user
    expect(orgAuthorKey(t.store, t.org, t.me.id)).not.toBeNull();
    expect(orgAuthorKey(t.store, t.org, 42)).toBeNull();
    expect(orgAuthorKey(t.store, t.org, D)).toBeNull();
    expect(orgAuthorKey(t.store, D, t.me.id)).toBeNull();
    // a member that is no admin reads no organization key, and writes nothing the admin accepts
    const member = await actor('org-member');
    await t.world.admitUser(t.me, member, 'member');
    setLog(t.store, t.org, t.world.log!);
    expect(orgAuthorKey(t.store, t.org, member.id)).toBeNull();
    // no session, a blocked log, a log not loaded: no organization to administer
    const state = t.store.getState();
    const entry = state.orgs.byId[t.org]!;
    expect(adminLog({ ...state, me: { ...state.me, userId: null } }, t.org)).toBeNull();
    for (const changed of [
      { ...entry, blocked: 'log_chain' },
      { ...entry, log: null },
    ])
      expect(adminLog({ ...state, orgs: { ...state.orgs, byId: { [t.org]: changed } } } as never, t.org)).toBeNull();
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
    const found = await orgLoginDevices(t.context, t.org, true, 'claude');
    expect([found.preselected, found.parallel, found.screen]).toEqual([t.device.id, true, false]);
    orgDevices(t, t.device.id, ['subscription_screen']);
    expect((await orgLoginDevices(t.context, t.org, true, 'claude')).screen).toBe(true);
    const prepared = await startSubscriptionLogin(
      t.context,
      t.device.id,
      { program: 'claude', subscriptionId: A, mode: 'automatic', ownMailbox: true },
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
    // the screen of its check for humans too, asked for by the login's request (ADR-106 section 3a)
    await offerLoginScreen(t.context, prepared);
    expect((await sent(t)).at(-1)).toEqual({
      plain: { slot: prepared.id, org_id: t.org },
      body: { kind: 'login', id: prepared.id, owner: t.org },
    });
    // an account is never registered for the organization, and a follow-up never names another organization
    await expect(
      startSubscriptionLogin(
        t.context,
        t.device.id,
        { program: 'claude', subscriptionId: A, mode: 'manual', account: { name: 'x' } },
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
    const found = await orgLoginDevices(t.context, t.org, false, 'claude');
    expect([found.devices, found.preselected, found.cause]).toEqual([[], null, null]);
  });

  it('lists a device once, and names why none of the key can run the login', async () => {
    const { t } = await orgWorld();
    const row = (can: string[], features?: string[]) => ({
      device_id: t.device.id,
      kind: 'platform',
      org_id: t.org,
      wg_ids: [t.wg],
      online: true,
      last_seen_at: null,
      can,
      ...(features !== undefined && { features }),
    });
    const answer = (rows: unknown[], preferred: string | null) => () => ({ devices: rows, preferred });
    t.client.on('GET /v1/me/devices', answer([row(['subscription_login']), row(['subscription_login'])], t.device.id));
    const once = await orgLoginDevices(t.context, t.org, false, 'claude');
    expect([once.devices.length, once.preselected, once.parallel, once.cause]).toEqual([1, t.device.id, false, null]);
    t.client.on('GET /v1/me/devices', answer([row([], ['login.cli_missing'])], null));
    expect((await orgLoginDevices(t.context, t.org, true, 'claude')).cause).toBe('login_cli_missing');
    t.client.on('GET /v1/me/devices', answer([row(['subscription_login'])], null));
    expect((await orgLoginDevices(t.context, t.org, true, 'claude')).cause).toBe('device_outdated');
    t.client.on('GET /v1/me/devices', answer([], null));
    expect((await orgLoginDevices(t.context, t.org, true, 'claude')).cause).toBeNull();
  });

  it("chooses for the second program's login a device that runs it, and names the missing login program alike", async () => {
    const { t } = await orgWorld();
    const row = (can: string[], features: string[] = []) => ({
      device_id: t.device.id,
      kind: 'platform',
      org_id: t.org,
      wg_ids: [t.wg],
      online: true,
      last_seen_at: null,
      can,
      features,
    });
    const answer = (rows: unknown[], preferred: string | null) => () => ({ devices: rows, preferred });
    t.client.on('GET /v1/me/devices', answer([row(['program_login'])], t.device.id));
    const found = await orgLoginDevices(t.context, t.org, false, 'openai');
    expect([found.preselected, found.cause]).toEqual([t.device.id, null]);
    expect(t.client.of('GET /v1/me/devices').at(-1)!.target).toContain('purpose=program_login');
    t.client.on('GET /v1/me/devices', answer([row(['subscription_login'], ['login.cli_missing'])], null));
    expect((await orgLoginDevices(t.context, t.org, false, 'openai')).cause).toBe('login_cli_missing');
    // it knows this login and lacks its program alone: no cause for the first program's login
    t.client.on('GET /v1/me/devices', answer([row([], ['login.program_options'])], null));
    expect((await orgLoginDevices(t.context, t.org, false, 'openai')).cause).toBe('login_cli_missing');
    expect((await orgLoginDevices(t.context, t.org, false, 'claude')).cause).toBe('device_outdated');
    t.client.on('GET /v1/me/devices', answer([row(['subscription_login'])], null));
    expect((await orgLoginDevices(t.context, t.org, false, 'openai')).cause).toBe('device_outdated');
    // with its own mailbox a device that takes the options, as for the first program
    expect(found.parallel).toBe(false);
    t.client.on('GET /v1/me/devices', answer([row(['program_login', 'program_parallel'])], t.device.id));
    expect(await orgLoginDevices(t.context, t.org, true, 'openai')).toMatchObject({ parallel: true, cause: null });
    expect(t.client.of('GET /v1/me/devices').at(-1)!.target).toContain('purpose=program_parallel');
  });

  it('changes nothing of an organization whose key has not reached the user', async () => {
    const { t } = await orgWorld({ member: true });
    await expect(setSubscriptionMailbox(t.context, B, MAILBOX, t.org)).rejects.toMatchObject({
      code: 'org_key_missing',
    });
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
