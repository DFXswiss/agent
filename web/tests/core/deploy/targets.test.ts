// The deploy targets of a workgroup (ADR-849 section 4, 03-api.md section 4.21 and 04-crypto.md section 4.4b of
// DFXswiss/agent#1827; `core/deploy/targets.ts`) against the task world's verified log and keys: a target is prepared
// with its reader key and fingerprints, sealed once under the workgroup key, stored (a retry sends the same request),
// read, listed page by page, opened, its people to ask changed and retired; every refusal of a draft, of the writer's
// keys and of a row or record the hub answers.
import { describe, expect, it } from 'vitest';
import { Secret } from '../../../src/core/crypto/secret';
import * as signed from '../../../src/core/crypto/signed';
import { x25519KeyPair } from '../../../src/core/crypto/keys';
import {
  changeAsk,
  findTarget,
  FORMAT,
  loadTarget,
  MAX_PAGES,
  openTarget,
  prepareTarget,
  readerLine,
  retireTarget,
  sealTarget,
  storeTarget,
  type TargetDraft,
  targetsPage,
  TARGETS_COUNTED,
} from '../../../src/core/deploy/targets';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { bodyJson } from '../../../src/core/encoding/json';
import { HubError } from '../../../src/core/net/signedFetch';
import { epochKey, WG } from '../../../src/core/log/state';
import { createStore } from '../../../src/core/store';
import { setIdentity, setSession } from '../../../src/core/store/slices/me';
import { addKeys, blockOrg, ensureOrg, orgEntry, setLog } from '../../../src/core/store/slices/orgs';
import { actors, T0 } from '../log/world';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { type TargetRow, TargetsHub } from './targets-hub';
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

async function create(t: TaskWorld, changes: Partial<TargetDraft> = {}) {
  const prepared = await prepareTarget(await draft(changes), T0);
  return storeTarget(t.context, t.org, t.wg, await sealTarget(t.context, t.org, t.wg, prepared));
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
    epoch,
    author: t.me.id,
    ts: '2026-12-19T09:00:00.000Z',
    ...changes,
  };
  return signed.seal(FORMAT, key, fields, bodyJson(body), t.me.identity.sig.privateKey);
}

describe('a deploy target from draft to retirement', () => {
  it('prepares, seals, stores, reads, lists, changes the people to ask and retires a target', async () => {
    const { t, hub } = await world();
    const prepared = await prepareTarget(await draft({ ask: [t.me.id] }), T0);
    expect(prepared.fingerprints.deviceSig).toMatch(/^SHA256:[A-Za-z0-9+/]{43}$/);
    // the device line as the hub keeps it: without the installer's comment
    expect(prepared.deviceLine).toMatch(/^ssh-ed25519 [A-Za-z0-9+/]{68}$/);
    const request = await sealTarget(t.context, t.org, t.wg, prepared);
    expect(Object.keys(request.body.record.header).sort()).toEqual(
      ['alg', 'author', 'epoch', 'id', 'nonce', 'salt', 'ts', 'v', 'wg'].sort(),
    );
    const created = await storeTarget(t.context, t.org, t.wg, request);
    expect(created.secret).toEqual({
      label: 'Agent hub PRD',
      repository: 'DFXswiss/agent',
      environment: 'prd',
      branch: 'main',
      target: 'agent-core/agent-hub',
      release: true,
    });
    expect(created.fingerprints).toEqual(prepared.fingerprints);
    expect(readerLine(created)).toBe(b64uEncode(prepared.readerKem));
    expect(created.version).toBe(1);
    // the hub sees no label, repository, target string or private key
    const sent = JSON.stringify(t.client.of(`POST /v1/workgroups/${t.wg}/deploy-targets`)[0]!.body);
    for (const secret of ['Agent hub PRD', 'agent-core/agent-hub', b64uEncode(prepared.readerSk)]) {
      expect(sent).not.toContain(secret);
    }
    const { targets } = await targetsPage(t.context, t.org, t.wg, {});
    expect(targets.map((item) => [item.id, item.code, item.ask])).toEqual([[prepared.id, null, [t.me.id]]]);
    const changed = await changeAsk(t.context, t.org, created, []);
    expect([changed.ask, changed.version]).toEqual([[], 2]);
    // a change at a version read before is refused by the hub
    expect(await failure(() => changeAsk(t.context, t.org, created, [t.me.id]))).toBe('version_conflict');
    expect(await failure(() => changeAsk(t.context, t.org, changed, ['x']))).toBe('params_invalid');
    hub.client.on(`PUT /v1/deploy-targets/${prepared.id}/ask`, () => ({ version: 2 }));
    expect(await failure(() => changeAsk(t.context, t.org, changed, []))).toBe('unavailable');
    hub.client.on(`PUT /v1/deploy-targets/${prepared.id}/ask`, () => null);
    expect(await failure(() => changeAsk(t.context, t.org, changed, []))).toBe('unavailable');
    const retired = await retireTarget(t.context, t.org, created);
    expect(retired.retiredAt).toBe('2026-12-19T10:00:00.000Z');
    // a hub that still names the target active after the retirement
    hub.row(prepared.id).retired_at = null;
    hub.client.on(`POST /v1/deploy-targets/${prepared.id}/retire`, () => ({}));
    expect(await failure(() => retireTarget(t.context, t.org, created))).toBe('unavailable');
  });

  it('stores a target of another repository without the release mark', async () => {
    const { t } = await world();
    const created = await create(t, { repository: 'example-org/service', target: 'example-device/service' });
    expect(created.secret!.release).toBe(false);
  });

  it('sends the same sealed request again after a lost reply, and the hub answers the same ID', async () => {
    const { t } = await world();
    const prepared = await prepareTarget(await draft(), T0);
    const request = await sealTarget(t.context, t.org, t.wg, prepared);
    const route = `POST /v1/workgroups/${t.wg}/deploy-targets`;
    const stored = t.client.routes.get(route)!;
    t.client.on(route, (body, target) => {
      stored(body, target);
      throw new HubError('unavailable', 503);
    });
    expect(await failure(() => storeTarget(t.context, t.org, t.wg, request))).toBe('unavailable');
    t.client.on(route, stored);
    const created = await storeTarget(t.context, t.org, t.wg, request);
    expect(created.id).toBe(prepared.id);
    const bodies = t.client.of(route).map((call) => JSON.stringify(call.body));
    expect(bodies[1]).toBe(bodies[0]);
    // a new seal of the same target is other bytes: the hub refuses it
    const again = await sealTarget(t.context, t.org, t.wg, prepared);
    expect(await failure(() => storeTarget(t.context, t.org, t.wg, again))).toBe('event_conflict');
  });

  it('refuses a hub answer of another target or of a record that does not open', async () => {
    const { t, hub } = await world();
    const prepared = await prepareTarget(await draft(), T0);
    const request = await sealTarget(t.context, t.org, t.wg, prepared);
    const route = `POST /v1/workgroups/${t.wg}/deploy-targets`;
    const stored = t.client.routes.get(route)!;
    t.client.on(route, () => ({ id: OTHER }));
    expect(await failure(() => storeTarget(t.context, t.org, t.wg, request))).toBe('unavailable');
    t.client.on(route, () => null);
    expect(await failure(() => storeTarget(t.context, t.org, t.wg, request))).toBe('unavailable');
    t.client.on(route, stored);
    await storeTarget(t.context, t.org, t.wg, request);
    hub.row(prepared.id).record = null;
    expect(await failure(() => storeTarget(t.context, t.org, t.wg, request))).toBe('unavailable');
    // a read of one target that answers another one, or none
    hub.client.on(`GET /v1/deploy-targets/${prepared.id}`, () => ({ target: { ...hub.row(prepared.id), id: OTHER } }));
    expect(await failure(() => loadTarget(t.context, t.org, t.wg, prepared.id))).toBe('unavailable');
    hub.client.on(`GET /v1/deploy-targets/${prepared.id}`, () => null);
    expect(await failure(() => loadTarget(t.context, t.org, t.wg, prepared.id))).toBe('unavailable');
  });
});

describe('the list', () => {
  it('reads one page with its total, from the place of the page before', async () => {
    const { t, hub } = await world();
    const ids: string[] = [];
    for (let index = 0; index < 3; index += 1) ids.push((await create(t, { label: `T${index}` })).id);
    const first = await targetsPage(t.context, t.org, t.wg, { limit: 2, total: true });
    expect([first.targets.map((item) => item.id), first.next, first.total]).toEqual([[ids[2], ids[1]], ids[1], 3]);
    const last = await targetsPage(t.context, t.org, t.wg, { limit: 2, before: first.next });
    expect([last.targets.map((item) => item.id), last.next, last.total]).toEqual([[ids[0]], null, null]);
    const route = `GET /v1/workgroups/${t.wg}/deploy-targets`;
    expect(t.client.of(route).map((call) => call.target.split('?')[1])).toEqual([
      'limit=2&total=true',
      `limit=2&before=${ids[1]}`,
    ]);
    // an empty page that says more has no next one
    hub.client.on(route, () => ({ targets: [], more: true }));
    expect((await targetsPage(t.context, t.org, t.wg, {})).next).toBeNull();
    const total = { targets: [hub.rows[0]], more: false };
    // one past the bound of its count: the list says "more than" that bound
    hub.client.on(route, () => ({ ...total, more: true, total: TARGETS_COUNTED + 1 }));
    const beyond = await targetsPage(t.context, t.org, t.wg, { total: true });
    expect([beyond.total, beyond.next]).toEqual([201, hub.rows[0]!.id]);
    const none = [null, { targets: {}, more: false }, { targets: [], more: 'no' }, total, { ...total, total: 0 }];
    for (const answer of none) {
      hub.client.on(route, () => answer);
      expect(await failure(() => targetsPage(t.context, t.org, t.wg, { total: true }))).toBe('unavailable');
    }
  });

  it('finds the newest target that fits and reads no page after it', async () => {
    const { t, hub } = await world();
    const ids: string[] = [];
    for (let index = 0; index < 3; index += 1) ids.push((await create(t, { label: `T${index}` })).id);
    const route = `GET /v1/workgroups/${t.wg}/deploy-targets`;
    // pages of one target each
    const list = hub.client.routes.get(route)!;
    hub.client.on(route, (body, target) => list(body, target.replace('limit=20', 'limit=1')));
    const labelled = (label: string) => findTarget(t.context, t.org, t.wg, (item) => item.secret?.label === label);
    expect((await labelled('T1'))?.id).toBe(ids[1]);
    expect(t.client.of(route)).toHaveLength(2);
    expect(await labelled('none')).toBeNull();
    expect(t.client.of(route)).toHaveLength(5);
    // a hub that always says more: the search stops after its bound, and never says that there is none
    hub.client.on(route, () => ({ targets: [hub.rows[0]], more: true }));
    expect(await failure(() => labelled('none'))).toBe('unavailable');
    expect(t.client.of(route)).toHaveLength(5 + MAX_PAGES);
  });
});

describe('a draft', () => {
  it.each([
    ['an empty label', { label: '' }],
    ['a label too long', { label: 'x'.repeat(101) }],
    ['a label with a control character', { label: 'a\tb' }],
    ['a repository without owner', { repository: 'agent' }],
    ['a target outside the gate form', { target: 'Agent/Hub' }],
    ['an ask that is no user ID', { ask: ['x'] }],
    ['an ask named twice', { ask: [OTHER, OTHER] }],
    [
      'too many people to ask',
      { ask: Array.from({ length: 21 }, (_v, i) => `0193d5c4-8f00-7000-8000-${String(i).padStart(12, '0')}`) },
    ],
    ['a device line of another type', { deviceSig: 'ssh-rsa AAAA' }],
    ['a receive key of another length', { deviceKem: b64uEncode(new Uint8Array(31)) }],
  ])('refuses %s', async (_name, changes) => {
    expect(await failure(async () => prepareTarget(await draft(changes), T0))).toBe('params_invalid');
  });

  it('takes a label with letters beyond ASCII', async () => {
    expect((await prepareTarget(await draft({ label: 'Zürich Hub' }), T0)).draft.label).toBe('Zürich Hub');
  });
});

describe('the writer and the workgroup key', () => {
  it('refuses without a person, a log, the right to write, a key, and while a rotation is owed', async () => {
    const { t } = await world();
    const prepared = await prepareTarget(await draft(), T0);
    const seal = (context = t.context, org = t.org, wg = t.wg) => failure(() => sealTarget(context, org, wg, prepared));
    expect(await seal({ ...t.context, store: createStore() })).toBe('unauthorized');
    expect(await seal(t.context, OTHER)).toBe('log_empty');
    expect(await seal(t.context, t.org, OTHER)).toBe('forbidden');
    const store = createStore();
    setSession(store, t.me.id, { keyId: 'session.x', expiresAt: T0 + 3600_000 });
    setIdentity(store, t.me.identity);
    ensureOrg(store, t.org);
    setLog(store, t.org, t.world.log!);
    expect(await seal({ ...t.context, store })).toBe('epoch_stale');
    const [leaver] = await actors('deploy leaver');
    await t.world.admitUser(t.me, leaver!, 'member');
    await t.world.batch(leaver!, [{ type: 'remove', subject: leaver!.id }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    expect(await seal()).toBe('rotation_pending');
    blockOrg(t.store, t.org, { code: 'log_fork', evidence: {} } as never);
    expect(await seal()).toBe('log_fork');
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
  const ID = '0193d5c4-8f00-7000-8000-000000000011';
  const body = (changes: Record<string, unknown> = {}) => ({
    branch: 'main',
    environment: 'prd',
    label: 'Hub',
    reader_sk: b64uEncode(new Uint8Array(32).fill(5)),
    repository: 'DFXswiss/agent',
    target: 'agent-core/agent-hub',
    release: true,
    ...changes,
  });

  async function row(
    t: TaskWorld,
    changes: Partial<TargetRow> = {},
    content: Record<string, unknown> = body(),
  ): Promise<TargetRow> {
    const one = await device();
    const reader = await x25519KeyPair(new Uint8Array(32).fill(5));
    return {
      id: ID,
      wg: t.wg,
      device_sig: one.line.replace(/ root@device$/, ''),
      device_kem: b64uEncode(one.kem.publicKey),
      reader_kem: b64uEncode(reader.publicKey),
      ask: [],
      version: 1,
      record: await record(t, ID, content),
      created_by: t.me.id,
      created_at: '2026-12-19T09:00:00.000Z',
      updated_by: t.me.id,
      updated_at: '2026-12-19T09:00:00.000Z',
      retired_at: null,
      ...changes,
    };
  }

  it('opens a record and names the reason of one that does not', async () => {
    const { t } = await world();
    const opened = async (value: unknown) => openTarget(t.context, t.org, t.wg, value);
    expect((await opened(await row(t))).code).toBeNull();
    const { release: _release, ...plain } = body();
    expect((await opened(await row(t, {}, plain))).secret!.release).toBe(false);
    const good = await row(t);
    const header = (good.record as signed.Sealed).header;
    const cases: [unknown, string][] = [
      [{ ...good, record: null }, 'header_invalid'],
      [{ ...good, id: OTHER }, 'header_invalid'],
      [await row(t, {}, body({ environment: 'stg' })), 'header_invalid'],
      [await row(t, {}, body({ label: '' })), 'header_invalid'],
      [await row(t, {}, body({ repository: 'x' })), 'header_invalid'],
      [await row(t, {}, body({ target: 'X' })), 'header_invalid'],
      [await row(t, {}, body({ release: false })), 'header_invalid'],
      [await row(t, {}, body({ repository: 'DFXswiss/app' })), 'header_invalid'],
      [await row(t, {}, body({ extra: 1 })), 'header_invalid'],
      [await row(t, {}, body({ reader_sk: b64uEncode(new Uint8Array(32).fill(6)) })), 'header_invalid'],
      [{ ...good, record: { ...(good.record as object), header: { ...header, author: OTHER } } }, 'author_not_writer'],
      [{ ...good, record: { ...(good.record as object), sig: b64uEncode(new Uint8Array(64)) } }, 'signature_invalid'],
    ];
    for (const [value, code] of cases) expect((await opened(value)).code).toBe(code);
    // a body that is no object
    const sealed = await signed.seal(
      FORMAT,
      wgKey(t).key,
      {
        v: 1,
        alg: 'A256GCM-HKDF',
        id: ID,
        wg: t.wg,
        epoch: wgKey(t).epoch,
        author: t.me.id,
        ts: '2026-12-19T09:00:00.000Z',
      },
      bodyJson([1]),
      t.me.identity.sig.privateKey,
    );
    expect((await opened({ ...good, record: sealed })).code).toBe('header_invalid');
    // a record of an epoch the author did not write at
    const { epoch } = wgKey(t);
    expect((await opened({ ...good, record: await record(t, ID, body(), { epoch: epoch + 1 }) })).code).toBe(
      'author_not_writer',
    );
    // a principal of the organization that does not write to the workgroup (a device assigned to none)
    const [reader] = await actors('deploy reader');
    await t.world.admitDevice(t.me, reader!, []);
    setLog(t.store, t.org, t.world.log!);
    const foreign = { ...good, record: { ...(good.record as object), header: { ...header, author: reader!.id } } };
    expect((await opened(foreign)).code).toBe('author_not_writer');
    // a browser that holds the log but not the key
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
    ['a device line with a comment', () => ({ device_sig: 'ssh-ed25519 AAAA x' })],
    ['a creator that is no user', () => ({ created_by: 'x' })],
    ['a changer that is no user', () => ({ updated_by: 'x' })],
    ['an ask that is no list', () => ({ ask: {} })],
    ['an ask that is no user', () => ({ ask: ['x'] })],
    ['fewer people to ask in all than it names', () => ({ ask: [OTHER], ask_total: 0 })],
    ['a number of people to ask that is no whole number', () => ({ ask: [OTHER], ask_total: 1.5 })],
    ['a version below one', () => ({ version: 0 })],
    ['a version that is no number', () => ({ version: '1' })],
    ['a creation time out of form', () => ({ created_at: 'x' })],
    ['a change time out of form', () => ({ updated_at: 'x' })],
    ['a retirement out of form', () => ({ retired_at: 'x' })],
    ['a device key that does not parse', () => ({ device_sig: `ssh-ed25519 ${'A'.repeat(68)}` })],
    ['a receive key of another length', () => ({ device_kem: 'AAAA' })],
  ])('refuses a row with %s', async (_name, change) => {
    const { t } = await world();
    const base = await row(t);
    const changed = change();
    const value = changed === null ? null : { ...base, ...changed };
    expect(await failure(() => openTarget(t.context, t.org, t.wg, value))).toBe('unavailable');
  });

  it('reads a retired row and refuses too many people to ask', async () => {
    const { t } = await world();
    const retired = await openTarget(t.context, t.org, t.wg, await row(t, { retired_at: '2026-12-19T10:00:00.000Z' }));
    expect(retired.retiredAt).toBe('2026-12-19T10:00:00.000Z');
    const many = Array.from({ length: 21 }, (_v, i) => `0193d5c4-8f00-7000-8000-${String(i).padStart(12, '0')}`);
    expect(await failure(async () => openTarget(t.context, t.org, t.wg, await row(t, { ask: many })))).toBe(
      'unavailable',
    );
  });
});
