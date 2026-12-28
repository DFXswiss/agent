// U-WEB-credentials (ADR-1892 section 4, ADR-1882 as amended on 2026-12-27): an active admin moves a subscription of
// either provider between the own ones and an organization in the browser, without a new login: the record is
// opened first, the job recorded, the record sealed for its new owner with the same ID and the next version. A login
// that is renewed within the next minutes, one whose account the organization already holds and one the hub refuses do
// not move and say why; a move that ended half-way goes on with its job. The write of the record stores the account's
// address with it, and a record whose address nobody can name does not move (ADR-1892 section 6e). Every address and
// token is invented.
import { describe, expect, it } from 'vitest';
import type { Sealed } from '../../../src/core/crypto/signed';
import { openAddress, openOwnerAddress } from '../../../src/core/crypto/subaddress';
import { HubError } from '../../../src/core/net/signedFetch';
import { setIdentity } from '../../../src/core/store/slices/me';
import { MOVE_MARGIN_MS, moveBack, moveToOrg, RENEW_BEFORE_MS } from '../../../src/core/subscriptions/transfer';
import { memberKey, ownedEntry } from '../../ui/addresses-world';
import type { AddressedWrite } from '../credentials/address-rule';
import { fill, type ManageWorld, manageWorld, MINE, P1, P2, P3, programBody, SEAT } from '../credentials/manage-hub';
import { A, body } from '../credentials/sub-hub';
import { idOf } from '../log/world';

const PROGRAM = { id: MINE, provider: 'openai' } as const;
const starts = (w: ManageWorld) => w.t.client.of(`POST /v1/orgs/${w.t.org}/subscription-transfers`);
const writes = (w: ManageWorld) => w.t.client.calls.filter((call) => call.method === 'PUT');

async function filled(options: Parameters<typeof manageWorld>[0] = {}) {
  const w = await manageWorld(options);
  await fill(w);
  return w;
}

describe('a move to an organization', () => {
  it('moves a subscription of the first provider with everything its record holds', async () => {
    const w = await filled();
    const before = await w.opened(SEAT);
    expect(await moveToOrg(w.t.context, w.t.org, { provider: 'claude', id: SEAT })).toEqual([]);
    expect(w.owner(SEAT)).toBe('org');
    expect(await w.opened(SEAT)).toEqual(before);
    const { header } = w.hub.rows.get(SEAT)!.record as Sealed;
    expect(header).toMatchObject({ id: SEAT, owner: w.t.org, kind: 'claude_subscription', version: 2, epoch: 1 });
    expect(starts(w)[0]!.body).toMatchObject({ direction: 'to_org', filter: 'web', subscriptions: [SEAT] });
    // the same write stores the account's address for the organization and for its members, sealed for each of them
    const { address, addresses } = writes(w)[0]!.body as AddressedWrite;
    const { epoch, key } = memberKey(w.t.store, w.t.org);
    const binding = { ownerId: w.t.org, epoch: 1, recordId: SEAT };
    expect(await openOwnerAddress(w.key, binding, address!.sealed)).toBe('seat@example.com');
    expect(addresses!.map((item) => [item.org_id, item.epoch])).toEqual([[w.t.org, epoch]]);
    const read = { orgId: w.t.org, epoch, recordId: SEAT };
    expect(await openAddress(key, read, addresses![0]!.sealed)).toBe('seat@example.com');
    // nothing readable leaves the browser
    expect(JSON.stringify(w.t.client.calls.map((call) => call.body))).not.toContain('seat@example.com');
  });

  it('ends the use for the own sessions: the sealed word goes, and a body without any words says no', async () => {
    const w = await manageWorld();
    const content = body({ name: 'Seat' });
    for (const [before, after] of [
      [{ ...content, own_sessions: true }, content],
      // without a name, a note and a use a body from before the field would say yes
      [body(), body({ own_sessions: false })],
      [body({ own_sessions: true }), body({ own_sessions: false })],
    ]) {
      await w.put(SEAT, before, { own: true });
      await moveToOrg(w.t.context, w.t.org, { provider: 'claude', id: SEAT });
      expect([w.owner(SEAT), await w.opened(SEAT)]).toEqual(['org', after]);
      w.hub.rows.delete(SEAT);
    }
  });

  it.each([false, true])('moves the own login of the second provider, from an older hub too (%s)', async (older) => {
    const w = await filled({ older });
    const content = programBody({ email: 'mine@example.com', expires_at: w.at(RENEW_BEFORE_MS + MOVE_MARGIN_MS + 1) });
    await w.put(MINE, content, { program: true, own: true, primary: true });
    // one of the organization's records does not open here: it was not compared, and the answer names it
    await w.put(P3, programBody(), { program: true, key: w.t.credKey });
    expect(await moveToOrg(w.t.context, w.t.org, PROGRAM)).toEqual([{ id: P3, code: 'decrypt_failed' }]);
    // beside the organization's others, of which the forms without an ID mean another one
    expect([w.owner(MINE), w.hub.rows.get(MINE)!.primary]).toEqual(['org', false]);
    expect(await w.opened(MINE)).toEqual(content);
    expect(starts(w)[0]!.body).toMatchObject({ filter: 'program=openai_subscription', subscriptions: [MINE] });
  });

  it('moves one from before by the stored address, and none whose address nobody can name', async () => {
    const w = await manageWorld();
    await w.put(MINE, programBody(), { program: true, own: true, primary: true });
    // the body names no address and the hub holds none: nothing starts, its owner logs it in again
    w.stored.own = [await ownedEntry(w.t.me.id, w.t.credKey, MINE, null)];
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'address_required' });
    expect(starts(w)).toEqual([]);
    // with the one the hub holds for its owner it moves, and its record names it from then on
    w.stored.own = [await ownedEntry(w.t.me.id, w.t.credKey, MINE, 'stored@example.com')];
    expect(await moveToOrg(w.t.context, w.t.org, PROGRAM)).toEqual([]);
    expect(w.hub.rows.get(MINE)!.primary).toBe(true);
    expect(await w.opened(MINE)).toEqual(programBody({ email: 'stored@example.com' }));
  });

  it('compares the account by the stored address as well, and with no record that holds no login', async () => {
    const w = await manageWorld();
    await w.put(MINE, programBody(), { program: true, own: true, primary: true });
    w.stored.own = [await ownedEntry(w.t.me.id, w.t.credKey, MINE, 'First@example.com')];
    await w.put(P1, programBody({ email: 'first@example.com' }), { program: true, primary: true });
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'same_account' });
    // logged out it names its last account and shares no quota
    await w.put(P1, { relogin: 'logged_out', email: 'first@example.com' }, { program: true, primary: true });
    expect(await moveToOrg(w.t.context, w.t.org, PROGRAM)).toEqual([]);
    expect(w.owner(MINE)).toBe('org');
  });

  it('starts nothing the members of the organization could not read the address of', async () => {
    const w = await filled();
    w.t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [w.t.org]: { ...orgs.byId[w.t.org]!, keys: new Map() } },
    }));
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'address_key_missing' });
    expect([starts(w), writes(w), w.owner(MINE)]).toEqual([[], [], 'me']);
  });

  it('moves to an organization without one of the provider', async () => {
    const other = await manageWorld();
    await other.put(MINE, programBody({ email: 'mine@example.com' }), { program: true, own: true, primary: true });
    for (const answer of [{}, null]) {
      other.t.client.on(`GET /v1/orgs/${other.t.org}/subscriptions`, () => answer);
      await moveToOrg(other.t.context, other.t.org, PROGRAM);
      expect(other.owner(MINE)).toBe('org');
      await moveBack(other.t.context, other.t.org, 'openai', MINE);
    }
  });

  it('starts nothing for a login of an account the organization has, or one renewed in the next minutes', async () => {
    const w = await filled();
    const mine = (extra: Record<string, unknown>) =>
      w.put(MINE, programBody(extra), { program: true, own: true, primary: true });
    await mine({ email: 'FIRST@example.com' });
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'same_account' });
    for (const ms of [RENEW_BEFORE_MS + MOVE_MARGIN_MS, 0, -1000]) {
      await mine({ email: 'mine@example.com', expires_at: w.at(ms) });
      await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'renewal_due' });
    }
    expect([starts(w), w.owner(MINE)]).toEqual([[], 'me']);
  });

  it('starts nothing for a record that is gone, does not open or is not the asked one', async () => {
    const w = await manageWorld();
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'not_found' });
    const seat = { provider: 'claude', id: SEAT } as const;
    await expect(moveToOrg(w.t.context, w.t.org, seat)).rejects.toMatchObject({ code: 'not_found' });
    await w.put(SEAT, body(), { own: true, key: w.key });
    await expect(moveToOrg(w.t.context, w.t.org, seat)).rejects.toMatchObject({ code: 'decrypt_failed' });
    setIdentity(w.t.store, null);
    await expect(moveToOrg(w.t.context, w.t.org, seat)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(starts(w)).toEqual([]);
  });

  it('says why the hub refuses it', async () => {
    const cases: [HubError, string][] = [
      [new HubError('conflict', 409, { reason: 'exists' }), 'program_further_off'],
      [new HubError('conflict', 409, { reason: 'in_use' }), 'in_use'],
      [new HubError('conflict', 409, { reason: 'duplicate' }), 'transfer_pending'],
      [new HubError('size_exceeded', 413, { reason: 'second_program_full' }), 'second_program_full'],
      [new HubError('rights_denied', 403), 'rights_denied'],
      // nobody moved it here yet, so the words of the way back would be wrong
      [new HubError('request_invalid', 400, { pointers: ['/subscriptions'] }), 'request_invalid'],
    ];
    const w = await filled();
    for (const [error, code] of cases) {
      w.fail.start = [error];
      await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code });
    }
    w.fail.item = [new HubError('conflict', 409, { reason: 'exists' })];
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'program_further_off' });
    expect(w.owner(MINE)).toBe('me');
  });
});

describe('a move that did not end', () => {
  it('goes on with its own job when it is started again', async () => {
    const w = await filled();
    w.fail.item = [new HubError('hub_unreachable', 0)];
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'hub_unreachable' });
    const [job] = [...w.jobs.keys()];
    await moveToOrg(w.t.context, w.t.org, PROGRAM);
    expect([w.owner(MINE), [...w.jobs.keys()]]).toEqual(['org', [job]]);
  });

  it('does not go on with the job of another person, direction, organization or record', async () => {
    const w = await filled();
    w.fail.item = [new HubError('hub_unreachable', 0)];
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'hub_unreachable' });
    const [[id, job]] = [...w.jobs.entries()] as [[string, NonNullable<ReturnType<typeof w.jobs.get>>]];
    const again = () => moveToOrg(w.t.context, w.t.org, PROGRAM);
    const pending = { code: 'transfer_pending' };
    w.jobs.set(id, { ...job, started_by: await idOf('another admin') });
    await expect(again()).rejects.toMatchObject(pending);
    w.jobs.set(id, { ...job, direction: 'to_user' });
    await expect(again()).rejects.toMatchObject(pending);
    // a job of another organization is not found below this one
    w.jobs.clear();
    const duplicate = () => new HubError('conflict', 409, { reason: 'duplicate', transfer_id: id });
    w.fail.start = [duplicate()];
    await expect(again()).rejects.toMatchObject(pending);
    w.jobs.set(id, { ...job, items: new Map([[A, 'pending']]) });
    w.fail.start = [duplicate()];
    await expect(again()).rejects.toMatchObject(pending);
    // a failed read of the job is that failure; a malformed one is no job of the user
    const request = w.t.client.request.bind(w.t.client);
    const answers: (() => unknown)[] = [
      () => {
        throw new HubError('rate_limited', 429);
      },
      () => ({ transfer: {}, items: 'x' }),
    ];
    w.t.client.request = async (method: string, target: string, sent: { body?: unknown } = {}) =>
      method === 'GET' && target.includes('/subscription-transfers/')
        ? answers.shift()!()
        : request(method, target, sent);
    w.fail.start = [duplicate(), duplicate()];
    await expect(again()).rejects.toMatchObject({ code: 'rate_limited' });
    await expect(again()).rejects.toMatchObject(pending);
    expect(w.owner(MINE)).toBe('me');
  });

  it('opens and seals the record again once after a newer version was stored', async () => {
    const w = await filled();
    const renewed = programBody({ token: 'renewed-token-not-real', email: 'mine@example.com' });
    const own = { program: true, own: true, primary: true };
    w.before.item = () => w.put(MINE, renewed, own);
    await moveToOrg(w.t.context, w.t.org, PROGRAM);
    expect(await w.opened(MINE)).toEqual(renewed);
    expect(writes(w)).toHaveLength(2);
    // a second newer version ends the move, and so does a login that is due now
    const again = await filled();
    again.fail.item = [new HubError('version_conflict', 409), new HubError('version_conflict', 409)];
    await expect(moveToOrg(again.t.context, again.t.org, PROGRAM)).rejects.toMatchObject({ code: 'version_conflict' });
    const due = await filled();
    due.before.item = () => due.put(MINE, programBody({ email: 'mine@example.com', expires_at: due.at(0) }), own);
    await expect(moveToOrg(due.t.context, due.t.org, PROGRAM)).rejects.toMatchObject({ code: 'renewal_due' });
    // the login was removed meanwhile
    const gone = await filled();
    gone.before.item = async () => void gone.hub.rows.delete(MINE);
    gone.fail.item = [new HubError('version_conflict', 409)];
    await expect(moveToOrg(gone.t.context, gone.t.org, PROGRAM)).rejects.toMatchObject({ code: 'not_found' });
  });

  it('takes no answer for a move but `done`', async () => {
    const w = await filled();
    const request = w.t.client.request.bind(w.t.client);
    w.t.client.request = async (method: string, target: string, sent: { body?: unknown } = {}) =>
      method === 'PUT' ? { state: 'failed' } : request(method, target, sent);
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'unavailable' });
    w.t.client.request = async (method: string, target: string, sent: { body?: unknown } = {}) => {
      if (method === 'PUT') throw new TypeError('offline');
      return request(method, target, sent);
    };
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toBeInstanceOf(TypeError);
  });
});

describe('a move back to the user', () => {
  it.each([false, true])('moves either provider back, at an older hub too (%s)', async (older) => {
    const w = await filled({ older });
    await moveToOrg(w.t.context, w.t.org, { provider: 'claude', id: SEAT });
    await moveBack(w.t.context, w.t.org, 'claude', SEAT);
    expect([w.owner(SEAT), (await w.opened(SEAT)).name]).toEqual(['me', 'My seat']);
    await moveToOrg(w.t.context, w.t.org, PROGRAM);
    await moveBack(w.t.context, w.t.org, 'openai', MINE);
    expect([w.owner(MINE), w.hub.rows.get(MINE)!.primary]).toEqual(['me', true]);
    expect(await w.opened(MINE)).toEqual(programBody({ email: 'mine@example.com' }));
    // back at the user the address is stored for the user and for the members of the user's organizations
    const { address, addresses } = writes(w).at(-1)!.body as AddressedWrite;
    const binding = { ownerId: w.t.me.id, epoch: 1, recordId: MINE };
    expect(await openOwnerAddress(w.t.credKey, binding, address!.sealed)).toBe('mine@example.com');
    expect(addresses!.map((item) => item.org_id)).toEqual([w.t.org]);
    expect(starts(w).map((call) => (call.body as { direction: string }).direction)).toEqual([
      'to_org',
      'to_user',
      'to_org',
      'to_user',
    ]);
  });

  it('says that only the person who moved it may, and that a person holds one login of the provider', async () => {
    const w = await filled();
    for (const [provider, id] of [
      ['claude', A],
      ['openai', P2],
    ] as const) {
      w.fail.start = [new HubError('request_invalid', 400, { pointers: ['/subscriptions'] })];
      await expect(moveBack(w.t.context, w.t.org, provider, id)).rejects.toMatchObject({ code: 'not_moved_by_you' });
    }
    w.fail.start = [new HubError('conflict', 409, { reason: 'exists' })];
    await expect(moveBack(w.t.context, w.t.org, 'openai', P2)).rejects.toMatchObject({ code: 'program_exists' });
  });

  it('starts nothing for a record that is not the asked one or malformed', async () => {
    const w = await filled();
    w.hub.rows.set(P3, w.hub.rows.get(P2)!);
    await expect(moveBack(w.t.context, w.t.org, 'openai', P3)).rejects.toMatchObject({ code: 'header_invalid' });
    // a record of the other provider than the row said
    await expect(moveBack(w.t.context, w.t.org, 'claude', P2)).rejects.toMatchObject({ code: 'header_invalid' });
    w.hub.handle = () => 'nothing' as never;
    await expect(moveBack(w.t.context, w.t.org, 'openai', P2)).rejects.toMatchObject({ code: 'header_invalid' });
    expect(starts(w)).toEqual([]);
  });
});
