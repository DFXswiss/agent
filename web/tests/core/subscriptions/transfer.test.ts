// U-WEB-credentials (ADR-1892 section 4, ADR-1882 as amended on 2026-12-27): an active admin moves a subscription of
// either provider between the own ones and an organization in the browser, without a new login: the record is
// opened first, the job recorded, the record sealed for its new owner with the same ID and the next version, with the
// mirror of its use. A login
// that is renewed within the next minutes, one whose account the organization already holds and one the hub refuses do
// not move and say why; a move that ended half-way goes on with its job. The write of the record stores the account's
// address with it, and a record whose address nobody can name does not move (ADR-1892 section 6e). Every address and
// token is invented.
import { describe, expect, it } from 'vitest';
import { storeCredential } from '../../../src/core/credentials/records';
import { setSubscriptionUse } from '../../../src/core/credentials/subscriptions';
import { Secret } from '../../../src/core/crypto/secret';
import type { Sealed } from '../../../src/core/crypto/signed';
import { openAddress, openOwnerAddress } from '../../../src/core/crypto/subaddress';
import { HubError } from '../../../src/core/net/signedFetch';
import { setIdentity } from '../../../src/core/store/slices/me';
import { MOVE_MARGIN_MS, moveBack, moveToOrg, RENEW_BEFORE_MS } from '../../../src/core/subscriptions/transfer';
import { memberKey, ownedEntry } from '../../ui/addresses-world';
import type { AddressedWrite } from '../credentials/address-rule';
import {
  fill,
  manageDevices,
  type ManageWorld,
  manageWorld,
  MINE,
  P1,
  P2,
  P3,
  pastedToken,
  programBody,
  SEAT,
} from '../credentials/manage-hub';
import { LATER_FIELDS, MAILBOX_FORMS } from '../credentials/mailbox-forms';
import { A, body } from '../credentials/sub-hub';
import { idOf } from '../log/world';

/** The user's primary login of the second provider, and an own further one of either provider. */
const PROGRAM = { id: MINE, provider: 'openai' } as const;
const FURTHER = '0190f000-0000-7000-8000-0000000000fb';
const ELSEWHERE = '0190f000-0000-7000-8000-0000000000fc';
const starts = (w: ManageWorld) => w.t.client.of(`POST /v1/orgs/${w.t.org}/subscription-transfers`);
const writes = (w: ManageWorld) => w.t.client.calls.filter((call) => call.method === 'PUT');
/** Moves it to the organization; what it was not compared with. */
const compared = async (...move: Parameters<typeof moveToOrg>) => (await moveToOrg(...move)).notCompared;

async function filled(options: Parameters<typeof manageWorld>[0] = {}) {
  const w = await manageWorld(options);
  await fill(w);
  manageDevices(w);
  return w;
}

describe('a move to an organization', () => {
  it('moves a further subscription of the first provider with everything its record holds', async () => {
    const w = await filled();
    const before = await w.opened(SEAT);
    expect(await compared(w.t.context, w.t.org, { provider: 'claude', id: SEAT })).toEqual([]);
    expect(w.owner(SEAT)).toBe('org');
    // with the organization named as the one it serves
    expect(await w.opened(SEAT)).toEqual({ ...before, use: { pool: false, orgs: [w.t.org] } });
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

  it.each([
    ['claude', body, false],
    ['openai', programBody, true],
  ] as const)('moves a further one of %s both ways with whom it serves', async (provider, login, second) => {
    const w = await filled();
    // beside a login of the own sessions, else the one that comes back becomes it
    await w.put(SEAT, body({ email: 'seat@example.com' }), { own: true, primary: true });
    const use = { pool: false, orgs: [w.t.org, ELSEWHERE] };
    const own = { pool: false, orgs: [w.t.org] };
    const nobody = { pool: false, orgs: [] };
    const uses = () => writes(w).map((call) => (call.body as { use?: unknown }).use);
    await w.put(FURTHER, login({ email: 'further@example.com', use }), { program: second, own: true });
    await moveToOrg(w.t.context, w.t.org, { provider, id: FURTHER });
    expect([w.owner(FURTHER), (await w.opened(FURTHER)).use]).toEqual(['org', use]);
    await moveBack(w.t.context, w.t.org, provider, FURTHER);
    expect([w.owner(FURTHER), w.hub.rows.get(FURTHER)!.primary]).toEqual(['me', false]);
    expect(uses()).toEqual([use, use]);
    // without a sealed use the first provider's record names the organization, since an older runner refuses one that
    // names none; the second provider's serves it by the hub's mirror. The person's serves nobody again
    const served = provider === 'claude' ? own : undefined;
    await w.put(FURTHER, login({ email: 'further@example.com' }), { program: second, own: true });
    await moveToOrg(w.t.context, w.t.org, { provider, id: FURTHER });
    expect((await w.opened(FURTHER)).use).toEqual(served);
    await moveBack(w.t.context, w.t.org, provider, FURTHER);
    expect((await w.opened(FURTHER)).use).toBeUndefined();
    expect(uses().slice(2)).toEqual([served, nobody]);
    // a use that names the organization alone is the organization's: it ends when the record comes back
    await w.put(FURTHER, login({ email: 'further@example.com', use: own }), { program: second, own: true });
    await moveToOrg(w.t.context, w.t.org, { provider, id: FURTHER });
    await moveBack(w.t.context, w.t.org, provider, FURTHER);
    expect((await w.opened(FURTHER)).use).toBeUndefined();
    expect(uses().slice(4)).toEqual([own, nobody]);
  });

  it.each([
    ['claude', body, false],
    ['openai', programBody, true],
  ] as const)('ends the use of one of %s for the own sessions', async (provider, login, second) => {
    const w = await filled();
    const me = w.t.me.id;
    const own = { pool: false, orgs: [w.t.org] };
    const nobody = { pool: false, orgs: [] };
    const moved = async (use: { pool: boolean; orgs: string[] }) => {
      await w.put(FURTHER, login({ email: 'further@example.com', use }), { program: second, own: true });
      await moveToOrg(w.t.context, w.t.org, { provider, id: FURTHER });
      const { use: sealedUse } = await w.opened(FURTHER);
      expect((writes(w).at(-1)!.body as { use?: unknown }).use).toEqual(sealedUse);
      await moveBack(w.t.context, w.t.org, provider, FURTHER);
      return [sealedUse, (writes(w).at(-1)!.body as { use?: unknown }).use];
    };
    // one of the own sessions alone serves the organization from then on, and nobody when it comes back
    expect(await moved({ pool: false, orgs: [me] })).toEqual([own, nobody]);
    // every other place stays
    const others = { pool: true, orgs: [ELSEWHERE] };
    expect(await moved({ pool: true, orgs: [ELSEWHERE, me] })).toEqual([others, others]);
  });

  it.each([
    ['claude', body, false],
    ['openai', programBody, true],
  ] as const)('keeps one of %s that is set to measure only from serving the organization', async (...one) => {
    const [provider, login, second] = one;
    const w = await filled();
    const nobody = { pool: false, orgs: [] };
    await w.put(FURTHER, login({ email: 'further@example.com' }), { program: second, own: true });
    await setSubscriptionUse(w.t.context, FURTHER, nobody, null);
    expect(w.hub.puts.map((put) => put.body.use)).toEqual([nobody]);
    await moveToOrg(w.t.context, w.t.org, { provider, id: FURTHER });
    expect([w.owner(FURTHER), (await w.opened(FURTHER)).use]).toEqual(['org', nobody]);
    // the user holds no login of the own sessions, which the one that comes back could become
    w.hub.rows.delete(MINE);
    await moveBack(w.t.context, w.t.org, provider, FURTHER);
    expect([w.owner(FURTHER), (await w.opened(FURTHER)).use]).toEqual(['me', nobody]);
    // the way back names none: the hub would make it the login of the own sessions, which its sealed use refuses
    expect(writes(w).map((call) => (call.body as { use?: unknown }).use)).toEqual([nobody, undefined]);
    expect(w.hub.rows.get(FURTHER)!.primary).toBe(false);
  });

  it.each([
    ['claude', body],
    ['openai', programBody],
  ] as const)('leaves one of %s that holds more than its contract where it is, both ways', async (provider, login) => {
    const w = await filled();
    const program = provider === 'openai';
    const wide = [...MAILBOX_FORMS.map(({ mailbox }) => ({ extra: { mailbox }, alone: true })), ...LATER_FIELDS];
    for (const { extra, alone } of wide)
      for (const own of [true, false]) {
        const content = login({ email: 'further@example.com', ...extra });
        await w.put(FURTHER, content, { program, own });
        const move = own
          ? moveToOrg(w.t.context, w.t.org, { provider, id: FURTHER })
          : moveBack(w.t.context, w.t.org, provider, FURTHER);
        await expect(move).rejects.toMatchObject({ code: alone ? 'not_written_whole' : 'newer_record' });
        expect([w.owner(FURTHER), await w.opened(FURTHER)]).toEqual([own ? 'me' : 'org', content]);
      }
    expect([w.jobs.size, writes(w)]).toEqual([0, []]);
  });

  it.each([
    ['claude', SEAT, body, { name: 'Mine' }],
    ['openai', MINE, programBody, { note: 'for reviews' }],
  ] as const)('gives a named login of %s back with the permission for the own sessions', async (...one) => {
    const [provider, id, login, words] = one;
    const w = await filled();
    const own = { pool: false, orgs: [w.t.me.id] };
    const theirs = { pool: false, orgs: [w.t.org] };
    // one sealed with the permission, and one that has none yet
    for (const use of [{ use: own }, {}]) {
      const content = login({ email: 'own@example.com', ...words, ...use });
      await w.put(id, content, { program: provider === 'openai', own: true, primary: true });
      await compared(w.t.context, w.t.org, { provider, id });
      // the permission becomes the organization's use, else the record would serve nobody there
      const served = provider === 'claude' || 'use' in use ? theirs : undefined;
      expect([w.owner(id), (await w.opened(id)).use]).toEqual(['org', served]);
      await moveBack(w.t.context, w.t.org, provider, id);
      expect(await w.opened(id)).toEqual({ ...content, use: own });
      // the item names the empty use, so the hub makes it the login of the own sessions again
      expect((writes(w).at(-1)!.body as { use?: unknown }).use).toEqual({ pool: false, orgs: [] });
      expect(w.hub.rows.get(id)!.primary).toBe(true);
    }
  });

  it.each([
    { provider: 'claude', login: body, beside: 'the login of the own sessions' },
    { provider: 'openai', login: programBody, beside: 'the login of the own sessions' },
    { provider: 'claude', login: body, beside: 'an older device' },
  ] as const)('seals no permission in a named one of $provider that comes back beside $beside', async (one) => {
    const { provider, login, beside } = one;
    const w = await filled();
    const own = { program: provider === 'openai', own: true };
    const content = { email: 'further@example.com', name: 'Further' };
    await w.put(FURTHER, login({ ...content, use: { pool: false, orgs: [w.t.me.id] } }), own);
    w.devices.older = beside === 'an older device';
    // the second provider's own login is there already
    if (provider === 'claude' && !w.devices.older)
      await w.put(SEAT, body({ email: 'seat@example.com' }), { own: true, primary: true });
    await compared(w.t.context, w.t.org, { provider, id: FURTHER });
    w.before.item = async () => {
      w.hub.rows.delete(provider === 'claude' ? SEAT : MINE);
      w.devices.older = false;
    };
    await moveBack(w.t.context, w.t.org, provider, FURTHER);
    // it stays a further one that names nobody: the next name of it releases nothing. Its item names no use, so the hub
    // keeps it one also when the reason went away between the question and the write (Review 2 of #4261)
    expect(await w.opened(FURTHER)).toEqual(login(content));
    expect(writes(w).at(-1)!.body).not.toHaveProperty('use');
    expect([w.owner(FURTHER), w.hub.rows.get(FURTHER)!.primary]).toEqual(['me', false]);
  });

  it.each([
    ['further', 'claude', FURTHER, body],
    ['further', 'openai', FURTHER, programBody],
    ['primary', 'claude', SEAT, body],
    ['primary', 'openai', MINE, programBody],
  ] as const)(
    'replaces no %s one of %s created again meanwhile at a hub that does not know the signature, both ways',
    async (place, provider, id, login) => {
      const w = await filled();
      const primary = place === 'primary';
      /** Stores a new record under the ID, in the same version as the one before. */
      const create = async (name: string, own: boolean) => {
        w.hub.rows.delete(id);
        const use = { pool: false, orgs: [ELSEWHERE] };
        await w.put(id, login({ email: 'one@example.com', name, use }), {
          program: provider === 'openai',
          own,
          primary,
        });
      };
      const moves = [
        ['me', () => moveToOrg(w.t.context, w.t.org, { provider, id })],
        ['org', () => moveBack(w.t.context, w.t.org, provider, id)],
      ] as const;
      for (const [owner, move] of moves) {
        const sent = writes(w).length;
        w.jobs.clear();
        await create('Opened', owner === 'me');
        w.before.item = () => create('Created again', owner === 'me');
        // its answer to a field it does not know: the pointer of the object that holds it, here the body
        // (`agent_hub.http.handlers.pointers`)
        const unknown = () => new HubError('request_invalid', 400, { pointers: [''] });
        w.fail.item = owner === 'me' ? [unknown()] : [unknown(), unknown()];
        await expect(move()).rejects.toMatchObject({ code: 'signature_hub_outdated' });
        // asked once, the way back once more without `own_words`, always with the signature; the new record stays
        const asked = writes(w).slice(sent);
        expect(asked.map((call) => typeof (call.body as { expected_sig?: unknown }).expected_sig)).toEqual(
          Array(owner === 'me' ? 1 : 2).fill('string'),
        );
        expect([w.owner(id), (await w.opened(id)).name]).toEqual([owner, 'Created again']);
      }
    },
  );

  it.each([
    { provider: 'claude', id: SEAT, login: body },
    { provider: 'openai', id: MINE, login: programBody },
  ] as const)('moves the $provider login of the own sessions, and back', async ({ provider, id, login }) => {
    const w = await filled();
    await w.put(id, login({ email: 'own@example.com' }), { program: id === MINE, own: true, primary: true });
    const before = await w.opened(id);
    expect(await compared(w.t.context, w.t.org, { provider, id })).toEqual([]);
    // a further one there: beside the primary one of the second provider, and always of the first
    expect([w.owner(id), w.hub.rows.get(id)!.primary]).toEqual(['org', false]);
    await moveBack(w.t.context, w.t.org, provider, id);
    expect([w.owner(id), w.hub.rows.get(id)!.primary]).toEqual(['me', true]);
    expect(await w.opened(id)).toEqual(before);
    // one that comes back beside a login of the own sessions is a further one
    await compared(w.t.context, w.t.org, { provider, id });
    await w.put(FURTHER, login({ email: 'newer@example.com' }), { program: id === MINE, own: true, primary: true });
    await moveBack(w.t.context, w.t.org, provider, id);
    expect([w.hub.rows.get(id)!.primary, w.hub.rows.get(FURTHER)!.primary]).toEqual([false, true]);
  });

  it.each([
    { provider: 'claude', id: SEAT, login: body, name: undefined, kept: true },
    { provider: 'claude', id: SEAT, login: body, name: 'Mine', kept: false },
    { provider: 'openai', id: MINE, login: programBody, name: undefined, kept: true },
    { provider: 'openai', id: MINE, login: programBody, name: 'Mine', kept: true },
  ] as const)(
    'brings the $provider login named $name back while a device of the user is older',
    async ({ provider, id, login, name, kept }) => {
      const w = await filled();
      const words = name === undefined ? {} : { name };
      const own = { program: id === MINE, own: true, primary: true };
      await w.put(id, login({ email: 'own@example.com', ...words }), own);
      w.devices.older = true;
      await compared(w.t.context, w.t.org, { provider, id });
      const back = await moveBack(w.t.context, w.t.org, provider, id);
      expect(back).toEqual({ notCompared: [], noOwnLogin: !kept });
      expect([w.owner(id), w.hub.rows.get(id)!.primary]).toEqual(['me', kept]);
      const said = writes(w).map((call) => (call.body as { own_words?: boolean }).own_words);
      expect(said).toEqual([undefined, name !== undefined]);
    },
  );

  it.each([
    ['claude', SEAT],
    ['openai', MINE],
  ] as const)('brings one of %s back without `own_words`, never without the signature', async (provider, id) => {
    const w = await filled();
    await compared(w.t.context, w.t.org, { provider, id });
    const sent = writes(w).length;
    w.fail.item = [new HubError('request_invalid', 400, { pointers: [''] })];
    await moveBack(w.t.context, w.t.org, provider, id);
    expect(w.owner(id)).toBe('me');
    const asked = writes(w).slice(sent);
    const fields = asked.map((call) => ['own_words', 'expected_sig'].filter((name) => name in (call.body as object)));
    expect(fields).toEqual([['own_words', 'expected_sig'], ['expected_sig']]);
  });

  it("leaves the first provider's login of the own sessions at the person when an older hub refuses it", async () => {
    const w = await filled({ older: true });
    await w.put(SEAT, body({ email: 'seat@example.com' }), { own: true, primary: true });
    const move = moveToOrg(w.t.context, w.t.org, { provider: 'claude', id: SEAT });
    await expect(move).rejects.toMatchObject({ code: 'request_invalid' });
    expect([w.owner(SEAT), w.jobs.size, writes(w)]).toEqual(['me', 0, []]);
  });

  it.each([
    ['claude', body],
    ['openai', programBody],
  ] as const)('repeats the write of one of %s after no refusal, and passes every other one on', async (...one) => {
    const [provider, login] = one;
    const w = await filled();
    for (const pointers of [['/record'], ['/use'], ['', '/record'], '']) {
      const count = writes(w).length;
      await w.put(FURTHER, login({ email: 'further@example.com', use: { pool: true, orgs: [] } }), {
        program: provider === 'openai',
        own: true,
      });
      w.jobs.clear();
      w.fail.item = [new HubError('request_invalid', 400, { pointers })];
      const move = moveToOrg(w.t.context, w.t.org, { provider, id: FURTHER });
      await expect(move).rejects.toMatchObject({ code: 'request_invalid' });
      expect(writes(w)).toHaveLength(count + 1);
    }
  });

  it.each([
    ['claude', body, false],
    ['openai', programBody, true],
  ] as const)('of %s replaces only the login it opened, both ways', async (provider, login, program) => {
    const moves = [
      ['me', (w: ManageWorld) => moveToOrg(w.t.context, w.t.org, { provider, id: FURTHER })],
      ['org', (w: ManageWorld) => moveBack(w.t.context, w.t.org, provider, FURTHER)],
    ] as const;
    // deleted and created again meanwhile, with the same ID and the same version; or a later version of another account
    const cases = [
      ['further@example.com', true],
      ['other@example.com', false],
    ] as const;
    for (const [owner, move] of moves)
      for (const [email, anew] of cases) {
        const w = await filled();
        const place = { program, own: owner === 'me' };
        await w.put(FURTHER, login({ email: 'further@example.com' }), place);
        w.before.item = async () => {
          if (anew) w.hub.rows.delete(FURTHER);
          await w.put(FURTHER, login({ email, name: 'Newer' }), place);
        };
        await expect(move(w)).rejects.toMatchObject({ code: 'subscription_replaced' });
        expect([w.owner(FURTHER), await w.opened(FURTHER)]).toEqual([owner, login({ email, name: 'Newer' })]);
        expect(writes(w)).toHaveLength(1);
      }
  });

  it.each([
    ['claude', body, false],
    ['openai', programBody, true],
  ] as const)('of %s is signed no earlier than the version it replaces', async (provider, login, program) => {
    const moves = [
      ['me', (w: ManageWorld) => moveToOrg(w.t.context, w.t.org, { provider, id: FURTHER })],
      ['org', (w: ManageWorld) => moveBack(w.t.context, w.t.org, provider, FURTHER)],
    ] as const;
    for (const [owner, move] of moves)
      for (const [signed, expected] of [
        [-60_000, 0],
        [3_600_000, 3_600_000],
      ] as const) {
        const w = await filled();
        const place = { program, own: owner === 'me', ts: w.at(signed) };
        await w.put(FURTHER, login({ email: 'further@example.com' }), place);
        await move(w);
        const { header } = w.hub.rows.get(FURTHER)!.record as Sealed;
        expect([w.owner(FURTHER), header]).toMatchObject([
          owner === 'me' ? 'org' : 'me',
          { version: 2, ts: w.at(expected) },
        ]);
      }
  });

  it.each([
    ['claude', body, false],
    ['openai', programBody, true],
  ] as const)('of %s compares the account again before its second write', async (provider, login, program) => {
    /** The login is renewed before the first write, while the organization gets the record `theirs`. */
    const renewed = async (theirs: Parameters<ManageWorld['put']>[2]) => {
      const w = await filled();
      const place = { program, own: true };
      await w.put(FURTHER, login({ email: 'further@example.com' }), place);
      w.before.item = async () => {
        await w.put(FURTHER, login({ email: 'further@example.com', name: 'Renewed' }), place);
        await w.put(ELSEWHERE, login({ email: 'Further@example.com' }), { program, ...theirs });
      };
      return w;
    };
    const target = { provider, id: FURTHER };
    const same = await renewed({});
    await expect(moveToOrg(same.t.context, same.t.org, target)).rejects.toMatchObject({ code: 'same_account' });
    expect([same.owner(FURTHER), (await same.opened(FURTHER)).name]).toEqual(['me', 'Renewed']);
    expect(writes(same)).toHaveLength(1);
    // one that does not open here was not compared, and the answer names it although it came after the first comparison
    const closed = await renewed({ key: Secret.random() });
    expect(await compared(closed.t.context, closed.t.org, target)).toEqual([
      { id: ELSEWHERE, provider, code: 'decrypt_failed' },
    ]);
    expect([closed.owner(FURTHER), (await closed.opened(FURTHER)).name]).toEqual(['org', 'Renewed']);
  });

  it.each([
    ['claude', body, false],
    ['openai', programBody, true],
  ] as const)('of %s back writes the login renewed meanwhile, and compares no account', async (...one) => {
    const [provider, login, program] = one;
    const w = await filled();
    await w.put(FURTHER, login({ email: 'further@example.com' }), { program });
    // on the way to the organization this one, which does not open here, would be named as not compared
    await w.put(ELSEWHERE, login({ email: 'closed@example.com' }), { program, key: Secret.random() });
    const renewed = login({ email: 'further@example.com', token: 'renewed-not-real' });
    w.before.item = () => w.put(FURTHER, renewed, { program });
    expect((await moveBack(w.t.context, w.t.org, provider, FURTHER)).notCompared).toEqual([]);
    expect([w.owner(FURTHER), await w.opened(FURTHER)]).toEqual(['me', renewed]);
    expect(writes(w)).toHaveLength(2);
  });

  it('moves no own login of the second provider at an older hub, which it read by its kind', async () => {
    const w = await filled({ older: true });
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'signature_hub_outdated' });
    expect([w.owner(MINE), w.hub.rows.get(MINE)!.version]).toEqual(['me', 1]);
  });

  it.each([
    ['claude', 'claude_subscription', SEAT, body, { kind: 'setup_token' }],
    ['openai', 'openai_subscription', MINE, programBody, {}],
  ] as const)(
    'serves the organization with one of %s whose name had no use when a token was entered by hand',
    async (provider, kind, id, login, form) => {
      const w = await filled();
      const email = 'named@example.com';
      await w.put(id, login({ email, name: 'Seat' }), { program: provider === 'openai', own: true, primary: true });
      const token = { token: 'test-entered-by-hand', email, ...form };
      // the list of the credentials names the record the token goes over
      const { version } = w.hub.rows.get(id)!;
      const listed = { kind, version, epoch: 1, updated_at: '2026-01-01T00:00:00.000Z' };
      w.t.client.on('GET /v1/me/credentials', () => ({ credentials: [listed] }));
      expect(await storeCredential(w.t.context, kind, token)).toMatchObject({ version: version + 1 });
      await moveToOrg(w.t.context, w.t.org, { provider, id });
      expect(w.owner(id)).toBe('org');
      expect(await w.opened(id)).toEqual({ ...token, name: 'Seat', use: { pool: false, orgs: [w.t.org] } });
    },
  );

  it('moves the own login of the second provider', async () => {
    const w = await filled();
    const content = programBody({ email: 'mine@example.com', expires_at: w.at(RENEW_BEFORE_MS + MOVE_MARGIN_MS + 1) });
    await w.put(MINE, content, { program: true, own: true, primary: true });
    // one of the organization's records does not open here: it was not compared, and the answer names it
    await w.put(P3, programBody(), { program: true, key: w.t.credKey });
    expect(await compared(w.t.context, w.t.org, PROGRAM)).toEqual([
      { id: P3, provider: 'openai', code: 'decrypt_failed' },
    ]);
    // a further one beside the organization's primary one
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
    expect(await compared(w.t.context, w.t.org, PROGRAM)).toEqual([]);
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
    expect(await compared(w.t.context, w.t.org, PROGRAM)).toEqual([]);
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

  it.each([
    ['claude', body, false, 'TESSA@example.com'],
    ['openai', programBody, true, 'FIRST@example.com'],
  ] as const)('compares the account of a further one of %s before any job', async (provider, login, program, same) => {
    const w = await filled();
    const target = { provider, id: FURTHER };
    await w.put(FURTHER, login({ email: same }), { program, own: true });
    await expect(moveToOrg(w.t.context, w.t.org, target)).rejects.toMatchObject({ code: 'same_account' });
    // the same address at the other provider is another account
    await w.put(FURTHER, provider === 'claude' ? programBody({ email: same }) : body({ email: same }), {
      program: !program,
      own: true,
    });
    expect(starts(w)).toEqual([]);
    expect(await compared(w.t.context, w.t.org, { provider: program ? 'claude' : 'openai', id: FURTHER })).toEqual([]);
    await moveBack(w.t.context, w.t.org, program ? 'claude' : 'openai', FURTHER);
    // one whose address nobody can name does not move (ADR-1892 section 6e)
    const nameless = program ? login() : login({ email: null });
    await w.put(FURTHER, nameless, { program, own: true });
    await expect(moveToOrg(w.t.context, w.t.org, target)).rejects.toMatchObject({ code: 'address_required' });
    // one of the organization's that names none is never a duplicate: it was not compared, and the answer names it
    await w.put(FURTHER, nameless, { program });
    const next = { provider, id: ELSEWHERE };
    await w.put(ELSEWHERE, login({ email: 'next@example.com' }), { program, own: true });
    expect(await compared(w.t.context, w.t.org, next)).toEqual([{ id: FURTHER, provider, code: 'no_address' }]);
    // nor with one that does not open here
    await moveBack(w.t.context, w.t.org, provider, ELSEWHERE);
    await w.put(FURTHER, login({ email: 'next@example.com' }), { program, key: w.t.credKey });
    expect(await compared(w.t.context, w.t.org, next)).toEqual([{ id: FURTHER, provider, code: 'decrypt_failed' }]);
  });

  it.each([
    ['claude', body, false],
    ['openai', programBody, true],
  ] as const)('compares a pasted token of %s by the account it names', async (provider, login, program) => {
    const w = await manageWorld();
    const pasted = (account: string) =>
      login({ email: 'seat@example.com', token: pastedToken('seat@example.com', account) });
    const move = () => moveToOrg(w.t.context, w.t.org, { provider, id: FURTHER });
    await w.put(ELSEWHERE, pasted('one'), { program });
    await w.put(FURTHER, pasted('one'), { program, own: true });
    await expect(move()).rejects.toMatchObject({ code: 'same_account' });
    // another account with the same address is no duplicate; the first provider's token names none: its address decides
    await w.put(FURTHER, pasted('two'), { program, own: true });
    if (program) expect((await move()).notCompared).toEqual([]);
    else await expect(move()).rejects.toMatchObject({ code: 'same_account' });
    expect(w.owner(FURTHER)).toBe(program ? 'org' : 'me');
  });

  it.each([
    ['claude', body, false, 'TESSA@example.com', { kind: 'setup_token', email: null }],
    ['openai', programBody, true, 'FIRST@example.com', { relogin: 'logged_out' }],
  ] as const)(
    'compares no record of %s without a login, on either side',
    async (provider, login, program, same, loggedOut) => {
      const w = await filled();
      // logged out, the own one keeps the address of a login the organization holds and still moves
      await w.put(FURTHER, { ...loggedOut, email: same }, { program, own: true });
      expect(await compared(w.t.context, w.t.org, { provider, id: FURTHER })).toEqual([]);
      // and a logged-out one of the organization, with the address or without any, keeps no login from moving
      await w.put(ELSEWHERE, login({ email: 'next@example.com' }), { program, own: true });
      for (const held of [{ ...loggedOut, email: 'next@example.com' }, loggedOut]) {
        await w.put(FURTHER, held, { program });
        expect(await compared(w.t.context, w.t.org, { provider, id: ELSEWHERE })).toEqual([]);
        await moveBack(w.t.context, w.t.org, provider, ELSEWHERE);
      }
    },
  );

  it.each([
    { provider: 'claude', id: SEAT, primary: true },
    { provider: 'claude', id: SEAT, primary: false },
    { provider: 'openai', id: MINE, primary: true },
    { provider: 'openai', id: MINE, primary: false },
  ] as const)(
    'starts nothing for a $provider login renewed in the next minutes (primary: $primary)',
    async ({ provider, id, primary }) => {
      const w = await filled();
      const login = { token: 'double-token-not-real', kind: 'oauth_login', email: 'mine@example.com' };
      const store = (extra: Record<string, unknown>) =>
        w.put(id, { ...login, ...extra }, { program: id === MINE, own: true, primary });
      const renewed = { refresh_token: 'double-refresh-not-real' };
      for (const ms of [RENEW_BEFORE_MS + MOVE_MARGIN_MS, 0, -1000]) {
        await store({ ...renewed, expires_at: w.at(ms) });
        const move = moveToOrg(w.t.context, w.t.org, { provider, id });
        await expect(move).rejects.toMatchObject({ code: 'renewal_due' });
      }
      expect([starts(w), w.owner(id)]).toEqual([[], 'me']);
      // without a refresh token no device renews it, so it moves whatever its expiry is
      await store({ expires_at: w.at(0) });
      await moveToOrg(w.t.context, w.t.org, { provider, id });
      expect(w.owner(id)).toBe('org');
    },
  );

  it('starts nothing for a record that is gone, does not open or is not the asked one', async () => {
    const w = await manageWorld();
    await expect(moveToOrg(w.t.context, w.t.org, PROGRAM)).rejects.toMatchObject({ code: 'not_found' });
    const seat = { provider: 'claude', id: SEAT } as const;
    await expect(moveToOrg(w.t.context, w.t.org, seat)).rejects.toMatchObject({ code: 'not_found' });
    // the asked provider is not the record's
    await w.put(FURTHER, programBody(), { program: true, own: true });
    const other = { provider: 'claude', id: FURTHER } as const;
    await expect(moveToOrg(w.t.context, w.t.org, other)).rejects.toMatchObject({ code: 'header_invalid' });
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
  it('moves either provider back', async () => {
    const w = await filled();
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

  it('says that only the person who moved it may, and what a hub from before 2026-12-27 refuses', async () => {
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

  it.each([
    ['claude', body, false],
    ['openai', programBody, true],
  ] as const)('leaves the own sessions a client from before moved with one of %s', async (provider, login, second) => {
    const w = await filled();
    const [me, org] = [w.t.me.id, w.t.org];
    // the organization's own use ends beside them as it does alone; one of further places is the user's choice. One of
    // the own sessions alone is sent with the empty use, as every record with that permission
    const more = [me, org, ELSEWHERE];
    for (const [orgs, left, mirror] of [
      [[me], [me], []],
      [[me, org], [me], []],
      [[org, me], [me], []],
      [more, more, more],
    ] as const) {
      const use = { pool: false, orgs };
      await w.put(FURTHER, login({ email: 'further@example.com', use }), { program: second });
      await moveBack(w.t.context, org, provider, FURTHER);
      const kept = { pool: false, orgs: left };
      expect([w.owner(FURTHER), (await w.opened(FURTHER)).use]).toEqual(['me', kept]);
      expect((writes(w).at(-1)!.body as { use?: unknown }).use).toEqual({ pool: false, orgs: mirror });
    }
  });
});
