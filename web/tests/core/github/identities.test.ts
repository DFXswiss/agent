// GitHub identities (ADR-078, KM-35): own records verified and opened in the browser (only the shown part leaves),
// company records by metadata only, the changes (primary, delete, defaults, the task's identity), the devices of a
// `peer_outdated`, storing a company account under a fresh epoch of the organization's credential key that only its
// devices can open, re-sealing own further records under the newest CK, and the views of the task choice.
import { describe, expect, it } from 'vitest';
import { parseJson } from '../../../src/core/encoding/json';
import { openCredential } from '../../../src/core/crypto/credential';
import { Secret } from '../../../src/core/crypto/secret';
import type { Sealed } from '../../../src/core/crypto/signed';
import {
  accountOf,
  automaticIdentity,
  botLogin,
  enabledWorkgroups,
  fetchIdentity,
  forgetIdentities,
  type GithubIdentity,
  identityName,
  listIdentities,
  loadIdentities,
  makePrimary,
  openIdentity,
  outdatedDevices,
  readIdentityPage,
  removeIdentity,
  rewrapOwnIdentities,
  setEnablement,
  setGithubDefault,
  setTaskIdentity,
  usableIdentities,
  usableIn,
} from '../../../src/core/github/identities';
import choicesFixture from '../../../../contracts/fixtures/api/github-identities-list.response/valid/choices.json';
import { HubError } from '../../../src/core/net/signedFetch';
import { setGithubNotMoved } from '../../../src/core/store/slices/githubIdentities';
import { putTasks } from '../../../src/core/store/slices/tasks';
import { setLog } from '../../../src/core/store/slices/orgs';
import { signCert } from '../../../src/core/crypto/agent';
import type { LogFields } from '../../../src/core/log/entries';
import { actor, type Actor, TS } from '../log/world';
import { taskRow } from '../tasks/world';
import { selfWrap } from '../credentials/world';
import { BODY, company, COMPANY, own, OWN, SECOND, sealed, world } from './identity-hub';

describe('listIdentities and fetchIdentity', () => {
  it('reads the metadata and the defaults', async () => {
    const { t, hub } = await world();
    company(hub, COMPANY);
    hub.defaults = [{ scope: 'org', scope_id: t.org, identity_id: COMPANY, set_by: t.me.id, set_at: TS }];
    expect(await listIdentities(t.context)).toEqual({
      identities: [
        {
          id: COMPANY,
          ownerId: t.org,
          ownerKind: 'org',
          primary: false,
          version: 1,
          epoch: 1,
          createdAt: TS,
          updatedAt: TS,
          app: null,
        },
      ],
      defaults: [{ scope: 'org', scopeId: t.org, identityId: COMPANY, setBy: t.me.id, setAt: TS }],
      enablement: null,
      // what the hub computes for the workgroup (E-58)
      choices: [{ wgId: t.wg, usable: [COMPANY], usableOthers: [COMPANY], automatic: COMPANY }],
    });
    // a company record that holds a GitHub App (ADR-681); a hub before it sends no `app`
    company(hub, COMPANY, { app: { app_id: 4242, slug: 'acme-agent' } });
    expect((await listIdentities(t.context)).identities[0]!.app).toEqual({ appId: 4242, slug: 'acme-agent' });
    t.client.on('GET /v1/me/github-identities', () => {
      const listed = hub.list();
      return { ...listed, identities: listed.identities.map(({ app: _app, ...item }) => item) };
    });
    expect((await listIdentities(t.context)).identities[0]!.app).toBeNull();
    // a hub of ADR-113 names the workgroups each company record is enabled for
    t.client.on('GET /v1/me/github-identities', () => ({
      ...hub.list(),
      enablement: [{ identity_id: COMPANY, wg_id: t.wg }],
    }));
    expect((await listIdentities(t.context)).enablement).toEqual([{ identityId: COMPANY, wgId: t.wg }]);
    // a hub before ADR-628 sends no `usable_others`: a task of another owner is offered nothing
    t.client.on('GET /v1/me/github-identities', () => ({
      ...hub.list(),
      choices: [{ wg_id: t.wg, usable: [COMPANY], automatic: null }],
    }));
    expect((await listIdentities(t.context)).choices).toEqual([
      { wgId: t.wg, usable: [COMPANY], usableOthers: [], automatic: null },
    ]);
  });

  it('refuses a malformed list', async () => {
    const { t } = await world();
    const meta = { id: 'a', owner_id: 'b', owner_kind: 'user', primary: true, version: 1, epoch: 1, created_at: TS };
    const cases: unknown[] = [
      null,
      { identities: null, defaults: [] },
      { identities: [{ ...meta }], defaults: [] },
      { identities: [{ ...meta, updated_at: TS, owner_kind: 'team' }], defaults: [] },
      { identities: [{ ...meta, updated_at: TS, version: 0 }], defaults: [] },
      { identities: [], defaults: null },
      { identities: [], defaults: [{ scope: 'task', scope_id: 'x', identity_id: 'y', set_by: 'z', set_at: TS }] },
      { identities: [], defaults: [{ scope: 'wg', scope_id: 'x', identity_id: 'y', set_by: 'z' }] },
      { identities: [null], defaults: [] },
      { identities: [], defaults: [], enablement: null, choices: [] },
      { identities: [], defaults: [], enablement: [{ identity_id: 'x' }], choices: [] },
      // the form before E-58: no choices; malformed choices
      { identities: [], defaults: [] },
      { identities: [], defaults: [], choices: null },
      { identities: [], defaults: [], choices: [null] },
      { identities: [], defaults: [], choices: [{ wg_id: 1, usable: [], automatic: null }] },
      { identities: [], defaults: [], choices: [{ wg_id: 'w', usable: 'x', automatic: null }] },
      { identities: [], defaults: [], choices: [{ wg_id: 'w', usable: [1], automatic: null }] },
      { identities: [], defaults: [], choices: [{ wg_id: 'w', usable: [] }] },
      { identities: [], defaults: [], choices: [{ wg_id: 'w', usable: [], usable_others: 'x', automatic: null }] },
      { identities: [], defaults: [], choices: [{ wg_id: 'w', usable: [], usable_others: [1], automatic: null }] },
      // `app` (ADR-681): an object of App ID and slug only
      { identities: [{ ...meta, updated_at: TS, app: 'acme-agent' }], defaults: [], choices: [] },
      { identities: [{ ...meta, updated_at: TS, app: { app_id: 0, slug: 'acme' } }], defaults: [], choices: [] },
      { identities: [{ ...meta, updated_at: TS, app: { app_id: 1, slug: 'Acme Agent' } }], defaults: [], choices: [] },
      { identities: [{ ...meta, updated_at: TS, app: { app_id: 1, slug: 5 } }], defaults: [], choices: [] },
      {
        identities: [{ ...meta, updated_at: TS, app: { app_id: 1, slug: 'acme', name: 'x' } }],
        defaults: [],
        choices: [],
      },
    ];
    for (const body of cases) {
      t.client.on('GET /v1/me/github-identities', () => body);
      await expect(listIdentities(t.context)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it('treats a vanished record as none and passes other errors on', async () => {
    const { t } = await world();
    expect(await fetchIdentity(t.context, OWN)).toBeNull();
    t.client.request = async () => {
      throw new HubError('unavailable', 503);
    };
    await expect(fetchIdentity(t.context, OWN)).rejects.toMatchObject({ code: 'unavailable' });
  });
});

describe('openIdentity and accountOf', () => {
  it('opens an own record written by the user or an entitled device', async () => {
    const { t } = await world();
    const keys = [{ epoch: 1, key: t.credKey, createdAt: null }];
    for (const author of [t.me, t.device]) {
      const record = await sealed(t, { author });
      const opened = await openIdentity(t.context, OWN, { owner_id: t.me.id, owner_kind: 'user', record }, keys);
      expect(opened.body).toEqual(BODY);
      expect(opened.header.version).toBe(1);
    }
  });

  it('refuses foreign, mismatching and forged records', async () => {
    const { t } = await world();
    const stranger = await actor('stranger');
    const keys = [{ epoch: 1, key: t.credKey, createdAt: null }];
    const answer = (record: unknown, extra: Record<string, unknown> = {}) => ({
      owner_id: t.me.id,
      owner_kind: 'user',
      record,
      ...extra,
    });
    const good = await sealed(t);
    const cases: [unknown, string][] = [
      [null, 'header_invalid'],
      [answer(good, { owner_id: t.org }), 'header_invalid'],
      [answer(good, { owner_kind: 'org' }), 'header_invalid'],
      [answer(await sealed(t, { id: SECOND })), 'header_invalid'],
      [answer(await sealed(t, { owner: t.org })), 'header_invalid'],
      [answer(await sealed(t, { kind: 'mailbox' })), 'header_invalid'],
      [answer({ header: 'x' }), 'header_invalid'],
      [answer(await sealed(t, { author: stranger })), 'author_not_writer'],
      [answer(await sealed(t, { epoch: 2 })), 'epoch_stale'],
      [answer(await sealed(t, { body: { ...BODY, token: '' } })), 'params_invalid'],
      [answer(await sealed(t, { body: { ...BODY, created_at: 'yesterday' } })), 'header_invalid'],
    ];
    for (const [value, code] of cases) {
      await expect(openIdentity(t.context, OWN, value, keys)).rejects.toMatchObject({ code });
    }
  });

  it('needs a signed-in user', async () => {
    const { t } = await world();
    t.store.reset();
    await expect(openIdentity(t.context, OWN, null, [])).rejects.toMatchObject({ code: 'unauthorized' });
  });

  it('shows only the login, name, origin, scopes, key presence and times', () => {
    expect(accountOf(BODY)).toEqual({
      login: 'octo-cat',
      name: null,
      source: 'device_flow',
      scopes: ['repo'],
      githubUserId: 42,
      signingKey: false,
      connectedAt: BODY.created_at,
      revocable: true,
    });
    const key = { alg: 'ssh-ed25519' as const, seed: 'A'.repeat(43), public: `ssh-ed25519 ${'A'.repeat(68)}` };
    expect(
      accountOf({ ...BODY, token: 'ghu_x', name: 'Octo Cat', source: 'operator', signing_key: key }),
    ).toMatchObject({ name: 'Octo Cat', source: 'operator', signingKey: true, revocable: false });
  });
});

describe('loadIdentities', () => {
  it('opens own records, keeps company records as metadata and stores the result', async () => {
    const { t, hub } = await world();
    own(hub, OWN, await sealed(t), { primary: true });
    own(hub, SECOND, await sealed(t, { id: SECOND, epoch: 2 }));
    company(hub, COMPANY);
    hub.defaults = [{ scope: 'wg', scope_id: t.wg, identity_id: COMPANY, set_by: t.me.id, set_at: TS }];
    const loaded = await loadIdentities(t.context);
    expect(loaded.map((item) => [item.id, item.status])).toEqual([
      [OWN, 'verified'],
      [SECOND, 'unverifiable'],
      [COMPANY, 'company'],
    ]);
    expect(loaded[1]).toMatchObject({ code: 'epoch_stale' });
    const state = t.store.getState().githubIdentities;
    expect(state).toMatchObject({ status: 'loaded', identities: loaded });
    expect(state.defaults).toEqual([{ scope: 'wg', scopeId: t.wg, identityId: COMPANY, setBy: t.me.id, setAt: TS }]);
    expect(JSON.stringify(state)).not.toContain('gho_');
  });

  it('marks a company record a revoked agent wrote as not verifiable (ADR-082 section 9.14)', async () => {
    const { t, hub } = await world();
    const [bot, newer] = [await actor('gh company bot'), await actor('gh company bot 2')];
    const add = async (agent: Actor, gen: number): Promise<LogFields> => {
      const pub = agent.identity.public();
      const cert = await signCert(t.me.identity.sig.privateKey, { agent: agent.id, pub, user: t.me.id, gen });
      return { type: 'agent_add', subject: agent.id, user: t.me.id, pub, gen, cert, alongside: true };
    };
    t.world.add(bot, newer);
    await t.world.batch(t.me, [await add(bot, 1)]);
    await t.world.batch(t.me, [await add(newer, 2)]);
    // the user revokes bot explicitly; a new pairing supersedes nobody (ADR-432 section 4)
    await t.world.batch(t.me, [{ type: 'remove', subject: bot.id }]);
    setLog(t.store, t.org, t.world.log!);
    const third = '0190f000-0000-7000-8000-0000000000c9';
    company(hub, COMPANY, { record: { header: { author: bot.id } } });
    company(hub, SECOND, { record: { header: { author: newer.id } } });
    company(hub, third, { record: { header: { author: bot.id } } });
    const gone = '0190f000-0000-7000-8000-0000000000ca';
    company(hub, gone, { record: { header: { author: bot.id } } });
    const fallback = t.client.request;
    t.client.request = async (method: string, target: string, options: { body?: unknown } = {}) => {
      // a record this member may not read, or one gone meanwhile, stays as it is listed
      if (method === 'GET' && target === `/v1/github-identities/${third}`) throw new HubError('forbidden', 403);
      if (method === 'GET' && target === `/v1/github-identities/${gone}`) throw new HubError('not_found', 404);
      return fallback(method, target, options);
    };
    const loaded = await loadIdentities(t.context);
    // every one stays listed as a company account; the one a revoked agent wrote is marked
    expect(loaded.map((item) => [item.id, item.status, 'revokedAuthor' in item])).toEqual([
      [COMPANY, 'company', true],
      [SECOND, 'company', false],
      [third, 'company', false],
      [gone, 'company', false],
    ]);
    expect(loaded[0]).toMatchObject({ revokedAuthor: true });
    // offered to no task (`usableIdentities`), whatever the hub lists
    const listed = [{ wgId: t.wg, usable: [COMPANY, SECOND, third, gone], usableOthers: [], automatic: null }];
    const scope = { wg: t.wg, private: false };
    expect(usableIdentities(loaded, listed, scope).map((item) => item.id)).toEqual([SECOND, third, gone]);
  });

  it('keeps a record of any active agent added alongside usable (ADR-432 section 5)', async () => {
    const { t, hub } = await world();
    const [bot, second] = [await actor('company bot'), await actor('company bot 2')];
    const add = async (agent: Actor, gen: number): Promise<LogFields> => {
      const pub = agent.identity.public();
      const cert = await signCert(t.me.identity.sig.privateKey, { agent: agent.id, pub, user: t.me.id, gen });
      return { type: 'agent_add', subject: agent.id, user: t.me.id, pub, gen, cert, alongside: true };
    };
    t.world.add(bot, second);
    await t.world.batch(t.me, [await add(bot, 1)]);
    await t.world.batch(t.me, [await add(second, 2)]); // a further orchestrator supersedes nobody
    setLog(t.store, t.org, t.world.log!);
    company(hub, COMPANY, { record: { header: { author: bot.id } } });
    company(hub, SECOND, { record: { header: { author: second.id } } });
    const loaded = await loadIdentities(t.context);
    expect(loaded.map((item) => [item.id, item.status, 'revokedAuthor' in item])).toEqual([
      [COMPANY, 'company', false],
      [SECOND, 'company', false],
    ]);
    const listed = [{ wgId: t.wg, usable: [COMPANY, SECOND], usableOthers: [COMPANY, SECOND], automatic: null }];
    const scope = { wg: t.wg, private: false };
    expect(usableIdentities(loaded, listed, scope).map((item) => item.id)).toEqual([COMPANY, SECOND]);
  });

  it('reads no keys without own records and skips records that vanished', async () => {
    const { t, hub } = await world();
    company(hub, COMPANY);
    expect(await loadIdentities(t.context)).toHaveLength(1);
    expect(t.client.of('GET /v1/wraps')).toHaveLength(0);
    own(hub, OWN, null);
    t.client.on('GET /v1/me/github-identities', () => {
      const list = hub.list();
      hub.records.delete(OWN);
      return list;
    });
    expect((await loadIdentities(t.context)).map((item) => item.id)).toEqual([COMPANY]);
  });

  it('keeps the code of anything else that fails', async () => {
    const { t, hub } = await world();
    const broken = {};
    Object.defineProperty(broken, 'header', {
      get() {
        throw new Error('broken');
      },
      enumerable: true,
    });
    own(hub, OWN, broken);
    expect(await loadIdentities(t.context)).toEqual([expect.objectContaining({ code: 'unavailable' })]);
  });

  it('writes nothing after a sign-out and needs a signed-in user', async () => {
    const { t, hub } = await world();
    company(hub, COMPANY);
    t.client.on('GET /v1/me/github-identities', () => {
      t.store.reset();
      return hub.list();
    });
    await loadIdentities(t.context);
    expect(t.store.getState().githubIdentities.status).toBe('unknown');
    await expect(loadIdentities(t.context)).rejects.toMatchObject({ code: 'unauthorized' });
  });

  it('never replaces the answer of a later load with one of an earlier load that lands after it', async () => {
    const { t, hub } = await world();
    company(hub, COMPANY);
    let entered!: () => void;
    const asked = new Promise<void>((resolve) => {
      entered = resolve;
    });
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let calls = 0;
    t.client.on('GET /v1/me/github-identities', async () => {
      calls += 1;
      const listed = structuredClone(hub.list()); // the hub's answer when it was asked
      if (calls === 1) {
        entered();
        await held;
      }
      return listed;
    });
    const earlier = loadIdentities(t.context);
    await asked;
    // the App is registered meanwhile; a later load reads it and lands first
    company(hub, COMPANY, { app: { app_id: 4242, slug: 'acme-agent' } });
    expect((await loadIdentities(t.context))[0]!.app).toEqual({ appId: 4242, slug: 'acme-agent' });
    release();
    expect((await earlier)[0]!.app).toBeNull();
    expect(t.store.getState().githubIdentities.identities[0]!.app).toEqual({ appId: 4242, slug: 'acme-agent' });
    // the next load is stored again
    company(hub, COMPANY);
    await loadIdentities(t.context);
    expect(t.store.getState().githubIdentities.identities[0]!.app).toBeNull();
  });

  it('is forgotten after a change without a request, together with the answer of a load that began before it', async () => {
    const { t, hub } = await world();
    company(hub, COMPANY);
    await loadIdentities(t.context);
    const notMoved = { wgs: [t.wg], promoted: true };
    setGithubNotMoved(t.store, notMoved);
    const earlier = loadIdentities(t.context);
    forgetIdentities(t.context);
    const asked = t.client.of('GET /v1/me/github-identities').length;
    await earlier;
    expect(t.store.getState().githubIdentities).toMatchObject({
      status: 'unknown',
      identities: [],
      changes: 1,
      notMoved,
    });
    expect(t.client.of('GET /v1/me/github-identities')).toHaveLength(asked);
    await loadIdentities(t.context);
    expect(t.store.getState().githubIdentities).toMatchObject({ status: 'loaded', changes: 1 });
    // before any load there is nothing in flight
    const fresh = await world();
    forgetIdentities(fresh.t.context);
    expect(fresh.t.store.getState().githubIdentities).toMatchObject({ status: 'unknown', changes: 1 });
  });
});

describe('readIdentityPage', () => {
  it('reads a page of the own accounts, opens only those and stores nothing', async () => {
    const { t, hub } = await world();
    own(hub, SECOND, await sealed(t, { id: SECOND, epoch: 2 }));
    own(hub, OWN, await sealed(t), { primary: true });
    company(hub, COMPANY);
    const page = await readIdentityPage(t.context, t.me.id, null, 1);
    expect(page).toMatchObject({ nextBefore: '1', total: 2, truncated: false });
    expect(page.rows).toEqual([
      { identity: expect.objectContaining({ id: OWN, status: 'verified' }), isDefault: false, wgs: null },
    ]);
    expect(t.client.calls.filter(({ target }) => target.startsWith('/v1/github-identities/'))).toHaveLength(1);
    const next = await readIdentityPage(t.context, t.me.id, page.nextBefore, 1);
    expect(next).toMatchObject({ nextBefore: null, total: 2 });
    expect(next.rows[0]!.identity).toMatchObject({ id: SECOND, status: 'unverifiable', code: 'epoch_stale' });
    expect(t.store.getState().githubIdentities.status).toBe('unknown');
  });

  it('names the default of the organization and the workgroups of each company account', async () => {
    const { t, hub } = await world();
    own(hub, OWN, await sealed(t), { primary: true });
    company(hub, SECOND);
    company(hub, COMPANY);
    hub.defaults = [
      { scope: 'org', scope_id: t.org, identity_id: COMPANY, set_by: t.me.id, set_at: TS },
      { scope: 'wg', scope_id: t.wg, identity_id: SECOND, set_by: t.me.id, set_at: TS },
    ];
    hub.enablement = [{ identity_id: COMPANY, wg_id: t.wg }];
    const page = await readIdentityPage(t.context, t.org, null, 10);
    expect(page.rows.map(({ identity, isDefault, wgs }) => [identity.id, isDefault, wgs])).toEqual([
      [COMPANY, true, [t.wg]],
      [SECOND, false, []],
    ]);
    expect(t.client.of('GET /v1/wraps')).toHaveLength(0);
  });

  it('keeps to the owner with a hub that does not page, and refuses a malformed page', async () => {
    const { t, hub } = await world();
    company(hub, COMPANY);
    own(hub, OWN, await sealed(t));
    t.client.on('GET /v1/me/github-identities', () => hub.list());
    const page = await readIdentityPage(t.context, t.org, null, 10);
    expect(page.rows.map(({ identity }) => identity.id)).toEqual([COMPANY]);
    expect(page.total).toBeUndefined();
    t.client.on('GET /v1/me/github-identities', () => ({ identities: [{ id: COMPANY }], defaults: [] }));
    await expect(readIdentityPage(t.context, t.org, null, 10)).rejects.toMatchObject({ code: 'unavailable' });
    t.store.reset();
    await expect(readIdentityPage(t.context, t.org, null, 10)).rejects.toMatchObject({ code: 'unauthorized' });
  });
});

describe('changes', () => {
  it('makes a record primary and removes records', async () => {
    const { t } = await world();
    t.client.request = async (method: string, target: string, options: { body?: unknown } = {}) => {
      t.client.calls.push({ method, target, body: options.body });
      if (target.endsWith('/gone')) throw new HubError('not_found', 404);
      if (target.endsWith('/broken')) throw new HubError('unavailable', 503);
      return {};
    };
    await makePrimary(t.context, OWN);
    await removeIdentity(t.context, OWN);
    await removeIdentity(t.context, 'gone');
    await expect(removeIdentity(t.context, 'broken')).rejects.toMatchObject({ code: 'unavailable' });
    // the primary record's release is read first (`moveGithubRelease`); none opens here, so nothing moves
    expect(t.client.calls.filter((call) => call.method !== 'GET').slice(0, 2)).toEqual([
      { method: 'PUT', target: `/v1/github-identities/${OWN}/primary`, body: {} },
      { method: 'DELETE', target: `/v1/github-identities/${OWN}`, body: undefined },
    ]);
  });

  it('sets and clears defaults', async () => {
    const { t } = await world();
    t.client.on(`PUT /v1/github-defaults/org/${t.org}`, () => ({}));
    t.client.on(`PUT /v1/github-defaults/wg/${t.wg}`, () => ({}));
    await setGithubDefault(t.context, 'org', t.org, COMPANY);
    await setGithubDefault(t.context, 'wg', t.wg, null);
    expect(t.client.calls.map((call) => call.body)).toEqual([{ identity_id: COMPANY }, { identity_id: null }]);
  });

  it('enables a company account for a sorted list of workgroups without duplicates', async () => {
    const { t } = await world();
    t.client.on(`PUT /v1/github-identities/${COMPANY}/workgroups`, () => ({}));
    await setEnablement(t.context, COMPANY, ['wg-b', 'wg-a', 'wg-b']);
    await setEnablement(t.context, COMPANY, []);
    expect(t.client.calls.map((call) => call.body)).toEqual([{ wg_ids: ['wg-a', 'wg-b'] }, { wg_ids: [] }]);
  });

  it("sets the task's identity and updates a known row", async () => {
    const { t } = await world();
    const row = taskRow(t);
    const task = row.task_id;
    t.client.on(`PUT /v1/tasks/${task}/github-identity`, () => ({}));
    await setTaskIdentity(t.context, task, COMPANY);
    expect(t.store.getState().tasks.tasks[task]).toBeUndefined();
    putTasks(t.store, [row]);
    await setTaskIdentity(t.context, task, COMPANY);
    expect(t.store.getState().tasks.tasks[task]?.github_identity).toBe(COMPANY);
    await setTaskIdentity(t.context, task, null);
    expect(t.store.getState().tasks.tasks[task]?.github_identity).toBeNull();
    t.client.on(`PUT /v1/tasks/${task}/github-identity`, () => {
      t.store.reset();
      return {};
    });
    putTasks(t.store, [row]);
    await setTaskIdentity(t.context, task, COMPANY);
    expect(t.store.getState().tasks.tasks[task]).toBeUndefined();
  });

  it('names the devices of a peer_outdated', () => {
    expect(outdatedDevices(new Error('x'))).toBeNull();
    expect(outdatedDevices(new HubError('forbidden', 403, { devices: ['d'] }))).toBeNull();
    expect(outdatedDevices(new HubError('peer_outdated', 409))).toBeNull();
    expect(outdatedDevices(new HubError('peer_outdated', 409, { devices: 'd' }))).toBeNull();
    expect(outdatedDevices(new HubError('peer_outdated', 409, { devices: [] }))).toBeNull();
    expect(outdatedDevices(new HubError('peer_outdated', 409, { devices: [1] }))).toBeNull();
    expect(outdatedDevices(new HubError('peer_outdated', 409, { devices: ['d1', 'd2'] }))).toEqual(['d1', 'd2']);
  });
});

describe('rewrapOwnIdentities', () => {
  async function rotated() {
    const { t, hub } = await world();
    const key2 = Secret.of(new Uint8Array(32).fill(8));
    t.hub.wraps.push(await selfWrap(t, 2, key2, null));
    return { t, hub, key2 };
  }

  it('re-seals own further records of an older epoch under the newest key', async () => {
    const { t, hub, key2 } = await rotated();
    own(hub, OWN, await sealed(t), { primary: true });
    own(hub, SECOND, await sealed(t, { id: SECOND, author: t.device, version: 3 }), { version: 3 });
    own(hub, COMPANY, await sealed(t, { id: COMPANY, epoch: 2, key: key2 }), { epoch: 2 });
    expect(await rewrapOwnIdentities(t.context)).toBe(1);
    const put = hub.puts.at(-1)!;
    expect(put.id).toBe(SECOND);
    expect(put.body).toMatchObject({ owner_id: t.me.id, expected_version: 3 });
    expect((put.body.record as Sealed).header).toMatchObject({ epoch: 2, version: 4, author: t.me.id });
    expect(parseJson(await openCredential(key2, put.body.record, t.me.identity.sigPublic()))).toEqual(BODY);
    expect(put.body).not.toHaveProperty('key');
  });

  it('leaves records it cannot open, vanished ones and concurrent writes alone', async () => {
    const { t, hub } = await rotated();
    const stranger = await actor('stranger');
    own(hub, OWN, await sealed(t, { author: stranger }));
    own(hub, SECOND, await sealed(t, { id: SECOND }));
    hub.failPut = [new HubError('version_conflict', 409)];
    expect(await rewrapOwnIdentities(t.context)).toBe(0);
    const fallback = t.client.request;
    t.client.request = async (method: string, target: string, options: { body?: unknown } = {}) => {
      if (method === 'GET' && target.endsWith(SECOND)) throw new HubError('not_found', 404);
      return fallback(method, target, options);
    };
    expect(await rewrapOwnIdentities(t.context)).toBe(0);
    t.client.request = fallback;
    hub.failPut = [new HubError('unavailable', 503)];
    await expect(rewrapOwnIdentities(t.context)).rejects.toMatchObject({ code: 'unavailable' });
    hub.answerVersion = 99; // an answer that names another version than the one written
    await expect(rewrapOwnIdentities(t.context)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('does nothing without further records, without keys or signed out', async () => {
    const { t, hub } = await world();
    own(hub, OWN, await sealed(t), { primary: true });
    company(hub, COMPANY);
    expect(await rewrapOwnIdentities(t.context)).toBe(0);
    expect(t.client.of('GET /v1/wraps')).toHaveLength(0);
    own(hub, SECOND, await sealed(t, { id: SECOND }));
    t.hub.wraps.length = 0;
    expect(await rewrapOwnIdentities(t.context)).toBe(0);
    t.store.reset();
    expect(await rewrapOwnIdentities(t.context)).toBe(0);
  });
});

describe('views', () => {
  const meta = {
    ownerKind: 'user' as const,
    primary: false,
    version: 1,
    epoch: 1,
    createdAt: TS,
    updatedAt: TS,
    app: null,
  };
  const account = accountOf(BODY);
  const identities: GithubIdentity[] = [
    { ...meta, id: 'c1', ownerId: 'org-1', ownerKind: 'org', status: 'company' },
    { ...meta, id: 'u1', ownerId: 'me', status: 'verified', account },
    { ...meta, id: 'u2', ownerId: 'me', status: 'unverifiable', code: 'epoch_stale' },
    { ...meta, id: 'x1', ownerId: 'someone', status: 'verified', account },
    { ...meta, id: 'c2', ownerId: 'org-2', ownerKind: 'org', status: 'company' },
  ];

  const team = { wg: 'wg-1', private: false };
  const revoked: GithubIdentity = {
    ...meta,
    id: 'c3',
    ownerId: 'org-1',
    ownerKind: 'org',
    status: 'company',
    revokedAuthor: true,
  };
  const choices = [
    { wgId: 'wg-1', usable: ['u1', 'u2', 'c2', 'c1', 'c3', 'gone'], usableOthers: ['c2', 'c1', 'c3'], automatic: 'c2' },
    { wgId: 'wg-2', usable: ['u1'], usableOthers: [], automatic: null },
  ];

  it('offers what the hub lists for the workgroup, in its order, as far as the browser verified it (E-58)', () => {
    const all = [...identities, revoked];
    // an unverifiable own record, a company account a revoked agent wrote and an unknown ID are dropped
    expect(usableIdentities(all, choices, team).map((item) => item.id)).toEqual(['u1', 'c2', 'c1']);
    // a private organization (or one whose log is not verified yet) offers the own accounts only
    expect(usableIdentities(all, choices, { ...team, private: true }).map((item) => item.id)).toEqual(['u1']);
    expect(usableIdentities(all, choices, { wg: 'wg-2', private: false }).map((item) => item.id)).toEqual(['u1']);
    expect(usableIdentities(all, choices, { wg: 'wg-9', private: false })).toEqual([]);
    expect(usableIn(choices, 'wg-1')).toEqual(choices[0]!.usable);
    expect(usableIn(choices, 'wg-9')).toEqual([]);
    // a task of another owner: the hub's list for such tasks, never an own account of the viewer (ADR-628)
    expect(usableIn(choices, 'wg-1', true)).toEqual(choices[0]!.usableOthers);
    expect(usableIdentities(all, choices, { ...team, others: true }).map((item) => item.id)).toEqual(['c2', 'c1']);
    expect(usableIdentities(all, choices, { wg: 'wg-2', private: false, others: true })).toEqual([]);
    const enabled = [{ identityId: 'c1', wgId: 'wg-1' }];
    expect(enabledWorkgroups(null, 'c1')).toBeNull();
    expect(
      enabledWorkgroups([...enabled, { identityId: 'c1', wgId: 'wg-2' }, { identityId: 'c2', wgId: 'wg-1' }], 'c1'),
    ).toEqual(['wg-1', 'wg-2']);
  });

  it('names the company account "Automatic" acts with as the hub names it', () => {
    expect(automaticIdentity(choices, team)).toBe('c2');
    expect(automaticIdentity(choices, { ...team, private: true })).toBeNull();
    expect(automaticIdentity(choices, { wg: 'wg-2', private: false })).toBeNull();
    expect(automaticIdentity(choices, { wg: 'wg-9', private: false })).toBeNull();
  });

  it('shows the choices that the test of the hub produced (the shared fixture)', async () => {
    const { t } = await world();
    t.client.on('GET /v1/me/github-identities', () => choicesFixture);
    const listed = await listIdentities(t.context);
    const [company, mine] = listed.identities;
    const loaded: GithubIdentity[] = [
      { ...company!, status: 'company' },
      { ...mine!, status: 'verified', account },
    ];
    const [other, wg] = listed.choices;
    expect(usableIdentities(loaded, listed.choices, { wg: wg!.wgId, private: false }).map((item) => item.id)).toEqual([
      mine!.id,
      company!.id,
    ]);
    expect(automaticIdentity(listed.choices, { wg: wg!.wgId, private: false })).toBe(company!.id);
    expect(
      usableIdentities(loaded, listed.choices, { wg: other!.wgId, private: false }).map((item) => item.id),
    ).toEqual([mine!.id]);
    expect(automaticIdentity(listed.choices, { wg: other!.wgId, private: false })).toBeNull();
  });

  it('names an identity by login, as a company account or as another account', () => {
    expect(identityName(identities, 'u1')).toEqual({ kind: 'login', login: 'octo-cat' });
    expect(identityName(identities, 'c1')).toEqual({ kind: 'company', org: 'org-1', login: null });
    expect(identityName(identities, 'u2')).toEqual({ kind: 'other' });
    expect(identityName(identities, 'nope')).toEqual({ kind: 'other' });
  });

  it('names a GitHub App by its bot login (ADR-681)', () => {
    const app = { appId: 4242, slug: 'acme-agent' };
    expect(botLogin(app)).toBe('acme-agent[bot]');
    const withApp: GithubIdentity[] = [
      { ...meta, id: 'c3', ownerId: 'org-1', ownerKind: 'org', status: 'company', app },
    ];
    expect(identityName(withApp, 'c3')).toEqual({
      kind: 'company',
      org: 'org-1',
      login: 'acme-agent[bot]',
    });
  });
});
