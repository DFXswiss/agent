// The agent vault of the web client (ADR-904 S1e, ADR-101; `core/vault/items.ts`): the bodies as the agent tool checks
// them, the collections of the user, opening and verifying items of every collection, the writes of S1a-S1d through
// their hub routes, the reveal of one field of an own item, and the re-seal of personal items after a `CK` rotation -
// and that no value leaves the module except through the reveal.
import { describe, expect, it } from 'vitest';
import { parseJson } from '../../../src/core/encoding/json';
import { CERT_VERSION_REPLACING, signCert } from '../../../src/core/crypto/agent';
import { Secret } from '../../../src/core/crypto/secret';
import type { Sealed } from '../../../src/core/crypto/signed';
import { openItem as openRecord } from '../../../src/core/crypto/vault';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { setProfile } from '../../../src/core/store/slices/me';
import { blockOrg, setLog } from '../../../src/core/store/slices/orgs';
import {
  addItem,
  collectionKey,
  collections,
  confirmSession,
  CRED,
  expiryOf,
  fetchItem,
  fieldValue,
  listCollection,
  listItems,
  loadVault,
  metaOf,
  openers,
  openItem,
  readVault,
  resealPersonalVault,
  revealField,
  revokeItem,
  setPolicy,
  setVmRelease,
  updateItem,
  validBody,
  validFields,
  FORM_KINDS,
  writerKey,
} from '../../../src/core/vault/items';
import { selfWrap } from '../credentials/world';
import { actor } from '../log/world';
import { ITEM, ITEM2, ITEM3, LOGIN, SECRET, SESSION, TASK, vaultWorld } from './vault-hub';

const NEW = { kind: 'login' as const, ...LOGIN, expiresAt: null };
const ITEM4 = '0190f000-0000-7000-8000-0000000000c4';

describe('bodies', () => {
  it('accepts exactly the bodies the agent tool accepts', () => {
    expect(validBody('login', LOGIN)).toBe(true);
    expect(validBody('login', { name: 'x', fields: { password: 'p' } })).toBe(true);
    expect(validBody('login', null)).toBe(false);
    expect(validBody('login', { fields: { password: 'p' } })).toBe(false);
    expect(validBody('login', { ...LOGIN, owner: 'x' })).toBe(false);
    expect(validBody('login', { ...LOGIN, name: '   ' })).toBe(false);
    expect(validBody('login', { ...LOGIN, name: 'Nämlich' })).toBe(false);
    expect(validBody('login', { ...LOGIN, purpose: '' })).toBe(false);
    expect(validBody('login', { ...LOGIN, purpose: 'ä'.repeat(500) })).toBe(true);
    expect(validBody('login', { ...LOGIN, tags: ['a', 'a'] })).toBe(false);
    expect(validBody('login', { ...LOGIN, tags: ['Upper'] })).toBe(false);
    expect(validBody('login', { ...LOGIN, tags: 'a' })).toBe(false);
    expect(validFields('login', { username: 'a' })).toBe(false);
    expect(validFields('login', { password: 'p', host: 'x' })).toBe(false);
    expect(validFields('login', { password: '' })).toBe(false);
    expect(validFields('login', 'p')).toBe(false);
    expect(validFields('totp', { seed: 's', digits: 6, period: 30 })).toBe(true);
    expect(validFields('totp', { seed: 's', digits: 9 })).toBe(false);
    expect(validFields('totp', { seed: 's', digits: '6' })).toBe(false);
    expect(validFields('secure_note', { text: 'x'.repeat(16385) })).toBe(false);
    // a Telegram account: the patterns of its contract (ADR-904 stage S2b), as the agent tool checks them
    const account = { api_id: '123456', api_hash: '0123456789abcdef0123456789abcdef', session: `1${'A'.repeat(351)}=` };
    expect(validFields('telegram_account', account)).toBe(true);
    expect(validFields('telegram_account', { ...account, api_hash: '0123456789ABCDEF0123456789ABCDEF' })).toBe(false);
    expect(validFields('telegram_account', { ...account, api_id: '0' })).toBe(false);
    expect(validFields('telegram_account', { ...account, session: 'x' })).toBe(false);
    expect(validFields('telegram_account', { ...account, session: 1 })).toBe(false);
    expect(FORM_KINDS).not.toContain('telegram_account');
  });

  it('takes number fields as numbers and keeps every other text as typed', () => {
    expect(fieldValue('imap_port', ' 993 ')).toBe(993);
    expect(fieldValue('imap_port', '9x')).toBe('9x');
    expect(fieldValue('password', ' 12 ')).toBe(' 12 ');
  });

  it('reads expiries in header time and refuses another text', () => {
    expect(expiryOf(null)).toBeNull();
    expect(expiryOf('  ')).toBeNull();
    expect(expiryOf(' 2026-12-31T00:00:00.000Z ')).toBe('2026-12-31T00:00:00.000Z');
    expect(() => expiryOf('tomorrow')).toThrow('params_invalid');
  });
});

describe('collections', () => {
  it('lists the personal collection, the organization and its workgroups with the right to write', async () => {
    const { t } = await vaultWorld();
    const found = collections(t.store.getState());
    expect(found).toEqual([
      { scope: CRED, scopeId: t.me.id, org: null, writable: true },
      { scope: 'org', scopeId: t.org, org: t.org, writable: true },
      { scope: 'wg', scopeId: t.wg, org: t.org, writable: true },
    ]);
    expect(collectionKey(found[2]!)).toBe(`wg:${t.wg}`);
  });

  it('marks what a plain member cannot write and leaves out organizations without a verified log', async () => {
    const { t } = await vaultWorld({ member: true });
    const other = '0190f000-0000-7000-8000-0000000000f9';
    setProfile(t.store, {
      orgs: [
        { org_id: t.org, role: 'member', private: false, default_wg: t.wg },
        { org_id: other, role: 'member', private: false, default_wg: other },
      ],
      settings: { model_access: 'auto', model_id: null, locale: 'en' },
    });
    expect(collections(t.store.getState()).map((item) => [item.scope, item.writable])).toEqual([
      [CRED, true],
      ['org', false],
      ['wg', true],
    ]);
    blockOrg(t.store, t.org, { code: 'log_fork', evidence: {} } as never);
    expect(collections(t.store.getState()).map((item) => item.scope)).toEqual([CRED]);
    expect(collections(createStore().getState())).toEqual([]);
  });

  it('leaves out workgroups the user does not read and an organization it is no member of any more', async () => {
    const { t } = await vaultWorld({ member: true });
    const other = '0190f000-0000-7000-8000-0000000000f8';
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: other, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    expect(collections(t.store.getState()).map((item) => item.scopeId)).toEqual([t.me.id, t.org, t.wg]);
    await t.world.batch(t.ada, [{ type: 'remove', subject: t.me.id }]);
    setLog(t.store, t.org, t.world.log!);
    expect(collections(t.store.getState()).map((item) => item.scopeId)).toEqual([t.me.id]);
  });
});

describe('the hub metadata', () => {
  it('refuses a malformed item, page or cursor as unavailable', async () => {
    const { t, hub } = await vaultWorld();
    expect(() => metaOf(null)).toThrow('unavailable');
    expect(() => metaOf({ id: ITEM })).toThrow('unavailable');
    expect(() => metaOf({ id: ITEM, policy: { wgs: [], tasks: null, tools: null } })).toThrow('unavailable');
    expect(() => metaOf({ id: ITEM, policy: { wgs: 'x', tasks: null, tools: null } })).toThrow('unavailable');
    expect(() => metaOf({ id: ITEM, policy: { wgs: [], tasks: 'x', tools: null } })).toThrow('unavailable');
    expect(() => metaOf({ id: ITEM, policy: { wgs: [], tasks: null, tools: [1] } })).toThrow('unavailable');
    const row = await hub.add(ITEM);
    const meta = metaOf({ ...hub.meta(ITEM, row), vm: { task_id: TASK, until: 'x', set_by: t.me.id } });
    expect(meta.vm).toEqual({ taskId: TASK, until: 'x', setBy: t.me.id, confirm: false, sessions: [] });
    expect(metaOf({ ...hub.meta(ITEM, row), org_id: 1, vm: { task_id: TASK } }).vm).toBeNull();
    const collection = { scope: CRED, scopeId: t.me.id };
    t.client.request = async () => ({ items: 'x' });
    await expect(listItems(t.context, collection)).rejects.toThrow('unavailable');
    t.client.request = async () => null;
    await expect(listItems(t.context, collection)).rejects.toThrow('unavailable');
    t.client.request = async () => ({ items: [], next_before: 7, counts: { items: 0, revoked: 0 } });
    await expect(listItems(t.context, collection)).rejects.toThrow('unavailable');
    // the hub's figures are part of every page: a page without them, or with figures that are no count, is refused
    for (const counts of [undefined, null, { items: 1 }, { items: -1, revoked: 0 }, { items: 1, revoked: 0.5 }]) {
      t.client.request = async () => ({ items: [], next_before: null, counts });
      await expect(listItems(t.context, collection)).rejects.toThrow('unavailable');
    }
  });

  it("takes the collection's figures from the hub, never from the items it read", async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM);
    await hub.add(ITEM2);
    await hub.add(ITEM3);
    hub.pageSize = 2;
    const collection = { scope: CRED, scopeId: t.me.id };
    expect((await listCollection(t.context, collection)).counts).toEqual({ items: 3, revoked: 0 });
    // the figures the hub names win over the number of items the browser holds
    hub.counts = { items: 41, revoked: 7 };
    const read = await readVault(t.context, collections(t.store.getState())[0]!);
    expect(read.counts).toEqual({ items: 41, revoked: 7 });
    expect(read.entries.map((entry) => entry.meta.id)).toEqual([ITEM, ITEM2, ITEM3]);
  });

  it('reads only the first items when asked for them, with the figures of the whole collection', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM);
    await hub.add(ITEM2);
    await hub.add(ITEM3);
    const read = await readVault(t.context, collections(t.store.getState())[0]!, 2);
    expect(read.entries.map((entry) => entry.meta.id)).toEqual([ITEM, ITEM2]);
    expect(read.counts).toEqual({ items: 3, revoked: 0 });
  });

  it('reads a collection page by page and stops at a repeated cursor', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM);
    await hub.add(ITEM2);
    await hub.add(ITEM3);
    hub.pageSize = 2;
    const collection = { scope: CRED, scopeId: t.me.id };
    expect((await listItems(t.context, collection)).map((item) => item.id)).toEqual([ITEM, ITEM2, ITEM3]);
    hub.loopCursor = true;
    await expect(listItems(t.context, collection)).rejects.toThrow('unavailable');
  });
});

describe('opening items', () => {
  it('opens an own personal item and shows its name, purpose, tags and field names - never a value', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM, { row: { expiresAt: '2026-12-31T00:00:00.000Z' } });
    const [entry] = await loadVault(t.context, collections(t.store.getState())[0]!);
    expect(entry).toMatchObject({
      status: 'verified',
      name: LOGIN.name,
      purpose: LOGIN.purpose,
      tags: ['tracker'],
      fields: ['password', 'url', 'username'],
      meta: { id: ITEM, kind: 'login', version: 1, expiresAt: '2026-12-31T00:00:00.000Z' },
    });
    expect(JSON.stringify(entry)).not.toContain(SECRET);
    expect(JSON.stringify(entry)).not.toContain('record');
  });

  it('opens items of a workgroup and of the organization by a writer at the epoch of the record', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM, {
      scope: 'wg',
      scopeId: t.wg,
      kind: 'secure_note',
      body: { name: 'n', fields: { text: 't' } },
    });
    await hub.add(ITEM2, { scope: 'org', scopeId: t.org, kind: 'api_key', body: { name: 'k', fields: { key: 'k' } } });
    const [, org, wg] = collections(t.store.getState());
    expect((await loadVault(t.context, wg!))[0]).toMatchObject({
      status: 'verified',
      name: 'n',
      purpose: null,
      tags: [],
    });
    expect((await loadVault(t.context, org!))[0]).toMatchObject({ status: 'verified', name: 'k' });
    expect(await loadVault(t.context, { scope: 'wg', scopeId: ITEM3, org: t.org, writable: false })).toEqual([]);
  });

  it('names every item that does not open with its code', async () => {
    const { t, hub } = await vaultWorld();
    const stranger = await actor('vault stranger');
    await hub.add(ITEM, { author: stranger });
    await hub.add(ITEM2, { epoch: 2 });
    await hub.add(ITEM3, { body: { name: 'x', fields: { password: 'p', host: 'h' } } });
    const codes = (await loadVault(t.context, collections(t.store.getState())[0]!)).map((entry) => [
      entry.meta.id,
      entry.code,
    ]);
    expect(codes).toEqual([
      [ITEM, 'author_not_writer'],
      [ITEM2, 'epoch_stale'],
      [ITEM3, 'params_invalid'],
    ]);
    // a header that names another item, collection or kind than the hub's metadata
    const row = hub.rows.get(ITEM2)!;
    for (const change of [{ id: ITEM }, { scope_id: ITEM }, { kind: 'api_key' }]) {
      const record = { ...(row.record as Sealed), header: { ...(row.record as Sealed).header, ...change } };
      const meta = metaOf(hub.meta(ITEM2, { ...row, record }));
      await expect(openItem(t.context, meta, { cred: [] })).rejects.toThrow('header_invalid');
    }
    const meta = metaOf(hub.meta(ITEM2, row));
    await expect(openItem(t.context, { ...meta, record: null }, { cred: [] })).rejects.toThrow('header_invalid');
    await expect(openItem(t.context, { ...meta, org: t.org }, { cred: [] })).rejects.toThrow('header_invalid');
    await expect(openItem(t.context, { ...meta, scopeId: ITEM }, { cred: [] })).rejects.toThrow('header_invalid');
    await expect(openItem({ ...t.context, store: createStore() }, meta, { cred: [] })).rejects.toThrow('unauthorized');
  });

  it('takes as author of a workgroup item only a writer and refuses a stale epoch or a blocked log', async () => {
    const { t, hub } = await vaultWorld();
    const bob = await actor('vault reader');
    await t.world.admitUser(t.me, bob, 'member');
    setLog(t.store, t.org, t.world.log!);
    const log = t.world.log!;
    const wg = { scope: 'wg' as const, scopeId: t.wg };
    expect(writerKey(log, wg, t.me.id, 1)).toEqual(t.me.identity.sigPublic());
    expect(writerKey(log, wg, t.me.id, 9)).toBeNull();
    expect(writerKey(log, { scope: 'org', scopeId: t.org }, bob.id, 1)).toBeNull();
    expect(writerKey(log, wg, 'unknown', 1)).toBeNull();
    await hub.add(ITEM, { scope: 'wg', scopeId: t.wg, epoch: 1, key: Secret.of(new Uint8Array(32)) });
    const [entry] = await loadVault(t.context, collections(t.store.getState())[2]!);
    expect(entry!.code).toBe('decrypt_failed');
    const meta = await fetchItem(t.context, ITEM);
    blockOrg(t.store, t.org, { code: 'log_fork', evidence: {} } as never);
    await expect(openItem(t.context, meta, { cred: [] })).rejects.toThrow('log_fork');
    const bare = createStore();
    await expect(openItem({ ...t.context, store: bare }, meta, { cred: [] })).rejects.toThrow('unauthorized');
  });
});

describe('writes', () => {
  it('adds a personal item sealed under CK by the user, version 1, with its expiry', async () => {
    const { t, hub } = await vaultWorld();
    const id = await addItem(t.context, collections(t.store.getState())[0]!, {
      ...NEW,
      expiresAt: '2026-12-31T00:00:00.000Z',
    });
    const put = hub.puts[0]!;
    expect(put.body).toMatchObject({ expected_version: 0, expires_at: '2026-12-31T00:00:00.000Z' });
    const record = put.body.record as Sealed;
    expect(record.header).toMatchObject({
      id,
      scope: 'cred',
      scope_id: t.me.id,
      version: 1,
      epoch: 1,
      author: t.me.id,
    });
    const body = parseJson(await openRecord(t.credKey, record, t.me.identity.sigPublic()));
    expect(body).toEqual(LOGIN);
    await addItem(t.context, collections(t.store.getState())[0]!, { ...NEW, purpose: '', tags: [] });
    expect(Object.keys(hub.puts[1]!.body)).toEqual(['record', 'expected_version']);
  });

  it('adds items of a workgroup and the organization under their keys and refuses what cannot be sealed', async () => {
    const { t, hub } = await vaultWorld();
    const [personal, org, wg] = collections(t.store.getState());
    await addItem(t.context, wg!, NEW);
    await addItem(t.context, org!, NEW);
    expect(hub.puts.map((put) => (put.body.record as Sealed).header.scope)).toEqual(['wg', 'org']);
    await expect(addItem(t.context, personal!, { ...NEW, name: '' })).rejects.toThrow('params_invalid');
    hub.failPut = [new HubError('version_conflict', 409)];
    await expect(addItem(t.context, personal!, NEW)).rejects.toThrow('version_conflict');
    hub.failPut = [new HubError('forbidden', 403)];
    await expect(addItem(t.context, personal!, NEW)).rejects.toThrow('forbidden');
    const malformed = t.client.request;
    t.client.request = async (method, target, options) =>
      method === 'PUT' ? { version: 9 } : malformed(method, target, options);
    await expect(addItem(t.context, personal!, NEW)).rejects.toThrow('unavailable');
    t.client.request = malformed;
    await expect(addItem(t.context, { ...wg!, scopeId: ITEM3 }, NEW)).rejects.toThrow('epoch_stale');
    await expect(addItem(t.context, { ...wg!, org: ITEM3 }, NEW)).rejects.toThrow('log_empty');
    await expect(addItem(t.context, { ...wg!, org: null }, NEW)).rejects.toThrow('log_empty');
    t.client.on('GET /v1/wraps', () => ({ wraps: [] }));
    await expect(addItem(t.context, personal!, NEW)).rejects.toThrow('epoch_stale');
  });

  it('refuses to seal into a workgroup whose rotation is owed', async () => {
    const { t } = await vaultWorld();
    const bob = await actor('vault leaver');
    await t.world.admitUser(t.me, bob, 'member');
    await t.world.batch(bob, [{ type: 'remove', subject: bob.id }]);
    setLog(t.store, t.org, t.world.log!);
    const org = collections(t.store.getState())[1]!;
    await expect(addItem(t.context, org, NEW)).rejects.toThrow('rotation_pending');
  });

  it('rotates an item as a new version: given fields replaced, the rest, name, purpose, tags and expiry kept', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM, { row: { expiresAt: '2026-12-31T00:00:00.000Z' } });
    expect(await updateItem(t.context, ITEM, { fields: { password: 'rotated-not-real' } })).toBe(2);
    const opened = async () =>
      parseJson(await openRecord(t.credKey, hub.rows.get(ITEM)!.record, t.me.identity.sigPublic())) as typeof LOGIN;
    expect(await opened()).toEqual({ ...LOGIN, fields: { ...LOGIN.fields, password: 'rotated-not-real' } });
    expect(hub.puts[0]!.body).toMatchObject({ expected_version: 1, expires_at: '2026-12-31T00:00:00.000Z' });
    // without an expiry the stored one stays (a change never removes it, as the tool), a new one replaces it
    await updateItem(t.context, ITEM, { fields: {} });
    expect(await opened()).toMatchObject({ name: LOGIN.name, purpose: LOGIN.purpose, tags: LOGIN.tags });
    expect(hub.rows.get(ITEM)!.expiresAt).toBe('2026-12-31T00:00:00.000Z');
    await updateItem(t.context, ITEM, { fields: {}, expiresAt: '2027-01-31T23:59:59.000Z' });
    expect(hub.rows.get(ITEM)!.expiresAt).toBe('2027-01-31T23:59:59.000Z');
    await expect(updateItem(t.context, ITEM, { fields: { password: '' } })).rejects.toThrow('params_invalid');
  });

  it('retries an edit once after a concurrent write and refuses a revoked item', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM, { scope: 'wg', scopeId: t.wg, body: { name: 'n', tags: ['a'], fields: { password: 'p' } } });
    hub.failPut = [new HubError('epoch_stale', 400)];
    expect(await updateItem(t.context, ITEM, { fields: {} })).toBe(2);
    hub.failPut = [new HubError('version_conflict', 409), new HubError('version_conflict', 409)];
    await expect(updateItem(t.context, ITEM, { fields: {} })).rejects.toThrow('version_conflict');
    hub.rows.get(ITEM)!.revokedAt = '2026-11-21T12:00:00.000Z';
    await expect(updateItem(t.context, ITEM, { fields: {} })).rejects.toThrow('conflict');
  });

  it('reveals one field of an own personal item on request and nothing of another collection', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM);
    await hub.add(ITEM2, { scope: 'wg', scopeId: t.wg });
    await hub.add(ITEM3, { kind: 'totp', body: { name: 'otp', fields: { seed: 's', digits: 6 } } });
    expect(await revealField(t.context, ITEM, 'password')).toBe(SECRET);
    expect(await revealField(t.context, ITEM3, 'digits')).toBe('6');
    await expect(revealField(t.context, ITEM, 'seed')).rejects.toThrow('not_found');
    await expect(revealField(t.context, ITEM2, 'password')).rejects.toThrow('forbidden');
  });

  it('revokes, sets the policy, the VM release and confirms a session through the routes of S1a-S1d', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM);
    expect(await revokeItem(t.context, ITEM)).toBe('2026-11-21T12:00:00.000Z');
    const policy = await setPolicy(t.context, ITEM, { wgs: [t.wg, t.wg], tasks: [TASK], tools: ['ssh', 'mail'] });
    expect(policy).toEqual({ wgs: [t.wg], tasks: [TASK], tools: ['mail', 'ssh'] });
    expect(await setPolicy(t.context, ITEM, { wgs: [], tasks: null, tools: null })).toEqual({
      wgs: [],
      tasks: null,
      tools: null,
    });
    for (const bad of [
      { wgs: ['x'], tasks: null, tools: null },
      { wgs: [], tasks: ['x'], tools: null },
      { wgs: [], tasks: null, tools: ['shell'] },
      {
        wgs: Array.from({ length: 51 }, (_, i) => `0190f000-0000-7000-8000-0000000001${String(i).padStart(2, '0')}`),
        tasks: null,
        tools: null,
      },
    ]) {
      await expect(setPolicy(t.context, ITEM, bad as never)).rejects.toThrow('params_invalid');
    }
    const release = await setVmRelease(t.context, ITEM, { taskId: TASK, minutes: 60, confirm: true });
    expect(release).toMatchObject({ taskId: TASK, confirm: true, sessions: [] });
    expect(hub.writes.at(-1)!.body).toEqual({ task_id: TASK, minutes: 60, confirm: true });
    expect((await confirmSession(t.context, ITEM, SESSION))!.sessions).toEqual([SESSION]);
    expect(await setVmRelease(t.context, ITEM, null)).toBeNull();
    expect(hub.writes.at(-1)!.body).toEqual({ task_id: null });
    for (const bad of [
      { taskId: 'x', minutes: 60, confirm: false },
      { taskId: TASK, minutes: 0, confirm: false },
      { taskId: TASK, minutes: 481, confirm: false },
      { taskId: TASK, minutes: 1.5, confirm: false },
    ]) {
      await expect(setVmRelease(t.context, ITEM, bad)).rejects.toThrow('params_invalid');
    }
    await expect(confirmSession(t.context, ITEM, 'x')).rejects.toThrow('params_invalid');
    t.client.request = async () => null;
    expect(await revokeItem(t.context, ITEM)).toBeNull();
    expect(await setVmRelease(t.context, ITEM, null)).toBeNull();
    expect(await confirmSession(t.context, ITEM, SESSION)).toBeNull();
    await expect(setPolicy(t.context, ITEM, { wgs: [], tasks: null, tools: null })).rejects.toThrow('unavailable');
  });
});

describe('re-seal after a rotation of CK', () => {
  async function rotated() {
    const world = await vaultWorld();
    const key2 = Secret.of(new Uint8Array(32).fill(2));
    world.t.hub.wraps.push(await selfWrap(world.t, 2, key2, '2026-11-21T13:00:00.000Z'));
    return { ...world, key2 };
  }

  it('seals every personal item under an older epoch again under the newest CK as version + 1', async () => {
    const { t, hub, key2 } = await rotated();
    await hub.add(ITEM, { row: { expiresAt: '2026-12-31T00:00:00.000Z' } });
    await hub.add(ITEM2, { epoch: 2, key: key2 });
    await hub.add(ITEM3, { row: { revokedAt: '2026-11-21T12:00:00.000Z' } });
    expect(await resealPersonalVault(t.context)).toEqual({ resealed: 1, left: [] });
    const row = hub.rows.get(ITEM)!;
    expect(row).toMatchObject({ version: 2, epoch: 2, expiresAt: '2026-12-31T00:00:00.000Z' });
    expect(parseJson(await openRecord(key2, row.record, t.me.identity.sigPublic()))).toEqual(LOGIN);
    expect(await resealPersonalVault(t.context)).toEqual({ resealed: 0, left: [] });
  });

  /** An agent of the user, added to the log by the user with generation `gen` (a higher one replaces the older). */
  async function agentOf(t: Awaited<ReturnType<typeof vaultWorld>>['t'], name: string, gen: number) {
    const bot = await actor(name);
    const pub = bot.identity.public();
    const certified = { agent: bot.id, pub, user: t.me.id, gen };
    const cert = await signCert(t.me.identity.sig.privateKey, certified, CERT_VERSION_REPLACING);
    t.world.add(bot);
    await t.world.batch(t.me, [{ type: 'agent_add', subject: bot.id, user: t.me.id, pub, gen, cert }]);
    setLog(t.store, t.org, t.world.log!);
    return bot;
  }

  it('re-seals an item a current agent of the user wrote, as the user', async () => {
    const { t, hub, key2 } = await rotated();
    const bot = await agentOf(t, 'vault current bot', 1);
    await hub.add(ITEM, { author: bot });
    expect(await resealPersonalVault(t.context)).toEqual({ resealed: 1, left: [] });
    const row = hub.rows.get(ITEM)!;
    expect((row.record as Sealed).header).toMatchObject({ author: t.me.id, version: 2, epoch: 2 });
    expect(parseJson(await openRecord(key2, row.record, t.me.identity.sigPublic()))).toEqual(LOGIN);
  });

  it('never re-signs an item of a former agent: disconnected, replaced, written after the replacement', async () => {
    const { t, hub } = await rotated();
    const gone = await agentOf(t, 'vault disconnected bot', 1);
    await hub.add(ITEM, { author: gone });
    await t.world.batch(t.me, [{ type: 'remove', subject: gone.id }]);
    const old = await agentOf(t, 'vault replaced bot', 2);
    await hub.add(ITEM2, { author: old });
    await agentOf(t, 'vault newer bot', 3);
    // signed by the replaced agent after its replacement
    await hub.add(ITEM3, { author: old, ts: '2026-11-21T18:00:00.000Z' });
    expect(await resealPersonalVault(t.context)).toEqual({ resealed: 0, left: [ITEM, ITEM2, ITEM3] });
    expect(hub.puts).toEqual([]);
    const codes = (await loadVault(t.context, collections(t.store.getState())[0]!)).map((entry) => entry.code);
    expect(codes).toEqual(['author_not_writer', 'author_not_writer', 'author_not_writer']);
  });

  it('never re-signs an item a former agent sealed under an epoch only it wrapped', async () => {
    const { t, hub } = await rotated();
    const old = await agentOf(t, 'vault epoch bot', 1);
    await agentOf(t, 'vault successor bot', 2);
    await hub.add(ITEM, { author: old, epoch: 1, key: Secret.of(new Uint8Array(32).fill(9)) });
    await hub.add(ITEM2, { author: old, epoch: 3, key: Secret.of(new Uint8Array(32).fill(9)) });
    expect(await resealPersonalVault(t.context)).toEqual({ resealed: 0, left: [ITEM] });
    expect(hub.puts).toEqual([]);
  });

  it('leaves what does not open or changed meanwhile and raises another refusal after trying every item', async () => {
    const { t, hub } = await rotated();
    const stranger = await actor('vault stranger 2');
    await hub.add(ITEM, { author: stranger });
    await hub.add(ITEM2);
    await hub.add(ITEM3);
    await hub.add(ITEM4, { row: { record: {} } });
    hub.failPut = [new HubError('version_conflict', 409)];
    expect(await resealPersonalVault(t.context)).toEqual({ resealed: 1, left: [ITEM] });
    hub.rows.get(ITEM3)!.epoch = 1;
    hub.failPut = [new HubError('forbidden', 403)];
    await hub.add(ITEM2);
    await expect(resealPersonalVault(t.context)).rejects.toThrow('forbidden');
  });

  it('does nothing without a user, without items or without a CK it may seal under', async () => {
    const { t, hub } = await vaultWorld();
    const none = { resealed: 0, left: [] };
    expect(await resealPersonalVault({ ...t.context, store: createStore() })).toEqual(none);
    expect(await resealPersonalVault(t.context)).toEqual(none);
    await hub.add(ITEM);
    t.client.on('GET /v1/wraps', () => ({ wraps: [] }));
    expect(await resealPersonalVault(t.context)).toEqual(none);
    expect(hub.puts).toEqual([]);
  });
});

describe('openers', () => {
  it('reads the CKs only for the personal collection', async () => {
    const { t } = await vaultWorld();
    expect(await openers(t.context, { scope: 'wg' })).toEqual({ cred: [] });
    expect((await openers(t.context, { scope: CRED })).cred.map((key) => key.epoch)).toEqual([1]);
  });
});
