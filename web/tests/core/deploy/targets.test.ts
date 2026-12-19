// The deploy targets of a workgroup (ADR-849 section 4, `core/deploy/targets.ts`) against the task world's verified log
// and keys: a target is prepared with its reader key and fingerprints, sealed under the workgroup key, stored, listed,
// opened and retired; every refusal of a draft, of the writer's keys and of a row or record the hub answers.
import { describe, expect, it } from 'vitest';
import { Secret } from '../../../src/core/crypto/secret';
import * as signed from '../../../src/core/crypto/signed';
import { x25519KeyPair } from '../../../src/core/crypto/keys';
import {
  createTarget,
  FORMAT,
  listTargets,
  openTarget,
  prepareTarget,
  readerLine,
  retireTarget,
  type TargetDraft,
} from '../../../src/core/deploy/targets';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { bodyJson } from '../../../src/core/encoding/json';
import { epochKey, WG } from '../../../src/core/log/state';
import { createStore } from '../../../src/core/store';
import { setIdentity, setSession } from '../../../src/core/store/slices/me';
import { addKeys, blockOrg, ensureOrg, orgEntry, setLog } from '../../../src/core/store/slices/orgs';
import { actors, T0 } from '../log/world';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { TargetsHub } from './targets-hub';
import { device, failure } from './world';

const OTHER = '0193d5c4-8f00-7000-8000-0000000000ff';

async function draft(changes: Partial<TargetDraft> = {}): Promise<TargetDraft> {
  const one = await device();
  return {
    label: 'Agent hub PRD',
    repository: 'DFXswiss/agent',
    target: 'agent-core/agent-hub',
    deviceSig: ` ${one.line} `,
    deviceKem: b64uEncode(one.kem.publicKey),
    ask: [],
    ...changes,
  };
}

async function world() {
  const t = await taskWorld();
  const hub = new TargetsHub(t.client, t.wg, t.me.id);
  return { t, hub };
}

function wgKey(t: TaskWorld): { epoch: number; key: Secret } {
  const { log, keys } = orgEntry(t.store.getState().orgs, t.org);
  const epoch = log!.state.epoch(WG, t.wg);
  return { epoch, key: keys.get(epochKey(WG, t.wg, epoch))! };
}

/** A record sealed by the world's user with `body` and header `changes`. */
async function record(t: TaskWorld, id: string, body: Record<string, unknown>, changes: Record<string, unknown> = {}) {
  const { epoch, key } = wgKey(t);
  const fields = {
    v: 1,
    alg: 'A256GCM-HKDF',
    id,
    wg: t.wg,
    label: 'deploy-target',
    epoch,
    author: t.me.id,
    ts: '2026-12-19T09:00:00.000Z',
    ...changes,
  };
  return signed.seal(FORMAT, key, fields, bodyJson(body), t.me.identity.sig.privateKey);
}

describe('a deploy target from draft to retirement', () => {
  it('prepares, stores, lists, opens and retires a target', async () => {
    const { t, hub } = await world();
    const prepared = await prepareTarget(await draft({ ask: [t.me.id] }), T0);
    expect(prepared.fingerprints.deviceSig).toMatch(/^SHA256:[A-Za-z0-9+/]{43}$/);
    expect(prepared.fingerprints.reader).not.toBe(prepared.fingerprints.deviceKem);
    const created = await createTarget(t.context, t.org, t.wg, prepared);
    expect(created.secret).toEqual({
      label: 'Agent hub PRD',
      repository: 'DFXswiss/agent',
      environment: 'prd',
      branch: 'main',
      target: 'agent-core/agent-hub',
    });
    expect(created.fingerprints).toEqual(prepared.fingerprints);
    expect(readerLine(created)).toBe(b64uEncode(prepared.readerKem));
    expect(created.reader!.publicKey).toEqual(prepared.readerKem);
    // the hub sees no label, repository, target string or private key
    const sent = JSON.stringify(t.client.of(`POST /v1/workgroups/${t.wg}/deploy-targets`)[0]!.body);
    for (const secret of ['Agent hub PRD', 'agent-core/agent-hub', b64uEncode(prepared.readerSk)]) {
      expect(sent).not.toContain(secret);
    }
    const listed = await listTargets(t.context, t.org, t.wg);
    expect(listed.map((item) => [item.id, item.code, item.ask])).toEqual([[prepared.id, null, [t.me.id]]]);
    const retired = await retireTarget(t.context, t.org, created);
    expect(retired.retiredAt).toBe('2026-12-19T10:00:00.000Z');
    // a hub that answers a target still active
    hub.rows[0]!.retired_at = null;
    hub.client.on(`POST /v1/deploy-targets/${prepared.id}/retire`, () => ({ target: hub.rows[0] }));
    expect(await failure(() => retireTarget(t.context, t.org, created))).toBe('unavailable');
    hub.client.on(`POST /v1/deploy-targets/${prepared.id}/retire`, () => ({
      target: { ...hub.rows[0], id: OTHER, retired_at: '2026-12-19T10:00:00.000Z' },
    }));
    expect(await failure(() => retireTarget(t.context, t.org, created))).toBe('unavailable');
    hub.client.on(`POST /v1/deploy-targets/${prepared.id}/retire`, () => null);
    expect(await failure(() => retireTarget(t.context, t.org, created))).toBe('unavailable');
  });

  it('refuses a hub answer of another target or of a record that does not open', async () => {
    const { t } = await world();
    const prepared = await prepareTarget(await draft(), T0);
    const route = `POST /v1/workgroups/${t.wg}/deploy-targets`;
    const stored = (body: unknown) => {
      const data = body as Record<string, unknown>;
      return {
        id: data.id,
        wg: t.wg,
        device_sig: data.device_sig,
        device_kem: data.device_kem,
        reader_kem: data.reader_kem,
        ask: data.ask,
        created_by: t.me.id,
        created_at: '2026-12-19T09:00:00.000Z',
        record: data.record,
      };
    };
    t.client.on(route, (body) => ({ target: { ...stored(body), id: OTHER } }));
    expect(await failure(() => createTarget(t.context, t.org, t.wg, prepared))).toBe('unavailable');
    t.client.on(route, (body) => ({ target: { ...stored(body), record: null } }));
    expect(await failure(() => createTarget(t.context, t.org, t.wg, prepared))).toBe('unavailable');
    t.client.on(route, () => null);
    expect(await failure(() => createTarget(t.context, t.org, t.wg, prepared))).toBe('unavailable');
  });
});

describe('a draft', () => {
  it.each([
    ['an empty label', { label: '' }],
    ['a repository without owner', { repository: 'agent' }],
    ['a target outside the gate form', { target: 'Agent/Hub' }],
    ['an ask that is no user ID', { ask: ['x'] }],
    ['an ask named twice', { ask: [OTHER, OTHER] }],
    [
      'too many people to ask',
      { ask: Array.from({ length: 51 }, (_v, i) => `0193d5c4-8f00-7000-8000-${String(i).padStart(12, '0')}`) },
    ],
    ['a device line of another type', { deviceSig: 'ssh-rsa AAAA' }],
    ['a receive key of another length', { deviceKem: b64uEncode(new Uint8Array(31)) }],
  ])('refuses %s', async (_name, changes) => {
    expect(await failure(async () => prepareTarget(await draft(changes), T0))).toBe('params_invalid');
  });
});

describe('the writer and the workgroup key', () => {
  it('refuses without a person, a log, the right to write, a key, and while a rotation is owed', async () => {
    const { t } = await world();
    const prepared = await prepareTarget(await draft(), T0);
    const create = (context = t.context, org = t.org, wg = t.wg) =>
      failure(() => createTarget(context, org, wg, prepared));
    expect(await create({ ...t.context, store: createStore() })).toBe('unauthorized');
    expect(await create(t.context, OTHER)).toBe('log_empty');
    expect(await create(t.context, t.org, OTHER)).toBe('forbidden');
    // the log but none of its keys
    const store = createStore();
    setSession(store, t.me.id, { keyId: 'session.x', expiresAt: T0 + 3600_000 });
    setIdentity(store, t.me.identity);
    ensureOrg(store, t.org);
    setLog(store, t.org, t.world.log!);
    expect(await create({ ...t.context, store })).toBe('epoch_stale');
    // a member left: the workgroup key must be rotated first
    const [leaver] = await actors('deploy leaver');
    await t.world.admitUser(t.me, leaver!, 'member');
    await t.world.batch(leaver!, [{ type: 'remove', subject: leaver!.id }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    expect(await create()).toBe('rotation_pending');
    blockOrg(t.store, t.org, { code: 'log_fork', evidence: {} } as never);
    expect(await create()).toBe('log_fork');
  });

  it('derives the key only from a 32-byte scope key and salt', async () => {
    expect(await failure(() => FORMAT.deriveKey(Secret.of(new Uint8Array(31)), new Uint8Array(32)))).toBe(
      'header_invalid',
    );
    expect(await failure(() => FORMAT.deriveKey(Secret.of(new Uint8Array(32)), new Uint8Array(31)))).toBe(
      'header_invalid',
    );
  });
});

describe('a row and its record', () => {
  async function row(t: TaskWorld, changes: Record<string, unknown> = {}, body: Record<string, unknown> = {}) {
    const one = await device();
    const reader = await x25519KeyPair(new Uint8Array(32).fill(5));
    const id = '0193d5c4-8f00-7000-8000-000000000011';
    return {
      id,
      wg: t.wg,
      device_sig: one.line,
      device_kem: b64uEncode(one.kem.publicKey),
      reader_kem: b64uEncode(reader.publicKey),
      ask: [],
      created_by: t.me.id,
      created_at: '2026-12-19T09:00:00.000Z',
      retired_at: null,
      record: await record(t, id, {
        branch: 'main',
        environment: 'prd',
        label: 'Hub',
        reader_sk: b64uEncode(new Uint8Array(32).fill(5)),
        repository: 'DFXswiss/agent',
        target: 'agent-core/agent-hub',
        v: 1,
        ...body,
      }),
      ...changes,
    };
  }

  it('opens a record and names the reason of one that does not', async () => {
    const { t } = await world();
    const opened = async (value: unknown) => openTarget(t.context, t.org, t.wg, value);
    expect((await opened(await row(t))).code).toBeNull();
    const good = await row(t);
    const header = (good.record as signed.Sealed).header;
    const cases: [unknown, string][] = [
      [{ ...good, record: null }, 'header_invalid'],
      [{ ...good, id: OTHER }, 'header_invalid'],
      [await row(t, {}, { environment: 'stg' }), 'header_invalid'],
      [await row(t, {}, { label: '' }), 'header_invalid'],
      [await row(t, {}, { repository: 'x' }), 'header_invalid'],
      [await row(t, {}, { target: 'X' }), 'header_invalid'],
      [await row(t, {}, { reader_sk: b64uEncode(new Uint8Array(32).fill(6)) }), 'header_invalid'],
      [{ ...good, record: { ...(good.record as object), header: { ...header, author: OTHER } } }, 'author_not_writer'],
      [{ ...good, record: { ...(good.record as object), sig: b64uEncode(new Uint8Array(64)) } }, 'signature_invalid'],
    ];
    for (const [value, code] of cases) expect((await opened(value)).code).toBe(code);
    // a record of an epoch the reader holds no key for
    const stale = await row(t);
    const { epoch } = wgKey(t);
    const sealed = await record(t, stale.id, { v: 1 }, { epoch: epoch + 1 });
    expect((await opened({ ...stale, record: sealed })).code).toBe('author_not_writer');
    // a principal of the organization that does not write to the workgroup (a device assigned to none)
    const [reader] = await actors('deploy reader');
    await t.world.admitDevice(t.me, reader!, []);
    setLog(t.store, t.org, t.world.log!);
    const foreign = { ...good, record: { ...(good.record as object), header: { ...header, author: reader!.id } } };
    expect((await opened(foreign)).code).toBe('author_not_writer');
    // a record whose author wrote at its epoch, opened by a browser that holds the log but not the key
    const store = createStore();
    ensureOrg(store, t.org);
    setLog(store, t.org, t.world.log!);
    expect((await openTarget({ store }, t.org, t.wg, good)).code).toBe('epoch_stale');
  });

  it.each([
    ['no object', () => null],
    ['an ID that is no UUIDv7', () => ({ id: 'x' })],
    ['another workgroup', () => ({ wg: OTHER })],
    ['a device line that is no text', () => ({ device_sig: 7 })],
    ['a creator that is no user', () => ({ created_by: 'x' })],
    ['an ask that is no list', () => ({ ask: {} })],
    ['an ask that is no user', () => ({ ask: ['x'] })],
    ['a creation time that is no text', () => ({ created_at: 7 })],
    ['a retirement that is no text', () => ({ retired_at: 7 })],
    ['a creation time out of form', () => ({ created_at: 'x' })],
    ['a retirement out of form', () => ({ retired_at: 'x' })],
    ['a device line of another type', () => ({ device_sig: 'ssh-rsa AAAA' })],
    ['a receive key of another length', () => ({ device_kem: 'AAAA' })],
  ])('refuses a row with %s', async (_name, change) => {
    const { t } = await world();
    const base = await row(t);
    const changed = change();
    const value = changed === null ? null : { ...base, ...changed };
    expect(await failure(() => openTarget(t.context, t.org, t.wg, value))).toBe('unavailable');
  });

  it('reads a retired row, too many people to ask and a list that is no list', async () => {
    const { t } = await world();
    const retired = await openTarget(t.context, t.org, t.wg, await row(t, { retired_at: '2026-12-19T10:00:00.000Z' }));
    expect(retired.retiredAt).toBe('2026-12-19T10:00:00.000Z');
    const many = Array.from({ length: 51 }, () => t.me.id);
    expect(await failure(async () => openTarget(t.context, t.org, t.wg, await row(t, { ask: many })))).toBe(
      'unavailable',
    );
    t.client.on(`GET /v1/workgroups/${t.wg}/deploy-targets`, () => ({ targets: {} }));
    expect(await failure(() => listTargets(t.context, t.org, t.wg))).toBe('unavailable');
  });
});
