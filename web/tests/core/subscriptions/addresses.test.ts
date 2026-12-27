// U-WEB-subscription-addresses (owner order of 2026-12-23, ADR-1892 section 6e): the e-mail address of a subscription is
// stored with its record, sealed for its owner under the owner's credential key and for the members of each organization
// that may see a row of it under that organization's member key. This module only reads them - no page visit stores one
// -: the hub's `address` of a row of another owner, the entry of the owner's list for a record whose body names none,
// and the account a login of the second program names. An address that does not open here is null, never a text. Every
// address is invented (example.com).
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { addressFields, bodyEmail, MAX_ADDRESSES, orgAddresses, ownOrgs } from '../../../src/core/credentials/address';
import { isProgramSubscriptionBody } from '../../../src/core/credentials/records';
import { isSubscriptionRecord, isUse } from '../../../src/core/credentials/subscriptions';
import { Secret } from '../../../src/core/crypto/secret';
import { openAddress, openOwnerAddress } from '../../../src/core/crypto/subaddress';
import { HubError } from '../../../src/core/net/signedFetch';
import { epochKey, ORG as ORG_SCOPE } from '../../../src/core/log/state';
import { orgEntry } from '../../../src/core/store/slices/orgs';
import type { StoreState } from '../../../src/core/store/store';
import {
  addressEntries,
  holdsNone,
  hubAddress,
  isAddress,
  openAddressOf,
  ownProgramAddress,
  PROFILE_CLAIM,
  programEmail,
  readStoredAddress,
  storedAddress,
  tokenAddress,
} from '../../../src/core/subscriptions/addresses';
import { memberKey, ownedEntry, sealedAddress, strangeAddress } from '../../ui/addresses-world';
import { A, B, C } from '../credentials/sub-hub';
import { credWorld, type CredWorld, seed } from '../credentials/world';

const OTHER_ORG = '0190f000-0000-7000-8000-0000000000e9';
const FIXTURES = join(import.meta.dirname, '../../../../contracts/fixtures/credentials');

/** Every fixture of both subscription contracts - one invalid fixture per constraint of each (their names list the
 *  constraints; tests/platform/tool/test_subscriptions.py fails while one has none) and every valid one. */
const CONTRACT_CASES = ['claude_subscription', 'openai_subscription'].flatMap((kind) =>
  (['invalid', 'valid'] as const).flatMap((validity) =>
    readdirSync(join(FIXTURES, kind, validity))
      .filter((name) => name.endsWith('.json'))
      .sort()
      .map((name): [string, string, boolean, unknown] => [
        `${kind} ${validity} ${name.slice(0, -'.json'.length)}`,
        kind,
        validity === 'valid',
        JSON.parse(readFileSync(join(FIXTURES, kind, validity, name), 'utf8')),
      ]),
  ),
);

/** An access token as the provider issues it: a JWT whose payload carries `claims` (its signature is not read). */
function jwt(claims: Record<string, unknown>): string {
  const part = (value: unknown) =>
    btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${part({ alg: 'RS256', typ: 'JWT' })}.${part({ exp: 1_900_000_000, ...claims })}.c2lnbmF0dXJl`;
}

/** The state of the world whose user is a member of `orgs` as well, each with a verified log and a member key. */
function member(t: CredWorld, orgs: readonly string[]): StoreState {
  const state = t.store.getState();
  const byId = { ...state.orgs.byId };
  for (const org of orgs) {
    const keys = new Map([[epochKey(ORG_SCOPE, org, 3), Secret.of(new Uint8Array(32).fill(5))]]);
    byId[org] = { ...orgEntry(state.orgs, org), log: { state: { epoch: () => 3 } }, keys } as never;
  }
  return { ...state, orgs: { ...state.orgs, byId } };
}

describe('the address a record names', () => {
  it('takes the address of the second program from the claims of its access token', () => {
    expect(tokenAddress(jwt({ [PROFILE_CLAIM]: { email: 'gpt@example.com' } }))).toBe('gpt@example.com');
    expect(tokenAddress(jwt({ email: 'plain@example.com' }))).toBe('plain@example.com');
    // the profile claim first; a claim out of the form of an address is none
    expect(tokenAddress(jwt({ [PROFILE_CLAIM]: { email: 'p@example.com' }, email: 'e@example.com' }))).toBe(
      'p@example.com',
    );
    expect(tokenAddress(jwt({ email: 'no address' }))).toBeNull();
    expect(tokenAddress(jwt({ sub: 'user-1' }))).toBeNull();
    // a token that is no JWT (pasted by hand), and no token at all
    expect(tokenAddress('sk-not-a-jwt')).toBeNull();
    expect(tokenAddress('a.!!!.c')).toBeNull();
    // a payload that is JSON but no object
    expect(tokenAddress(`a.${btoa('1')}.c`)).toBeNull();
    expect(tokenAddress(undefined)).toBeNull();
  });

  it('takes the address kept in the record of the second program where its token names none', () => {
    const token = jwt({ email: 'token@example.com' });
    expect(programEmail({ token, email: 'kept@example.com' })).toBe('token@example.com');
    expect(programEmail({ token: 'sk-not-a-jwt', email: 'kept@example.com' })).toBe('kept@example.com');
    expect(programEmail({ relogin: 'logged_out', email: 'kept@example.com' })).toBe('kept@example.com');
    expect(programEmail({ relogin: 'logged_out' })).toBeNull();
    expect(programEmail(null)).toBeNull();
  });

  it('takes only an address in the form of the record', () => {
    expect(isAddress('team-one@example.com')).toBe(true);
    expect(isAddress('a.long+tag@mail.team.example.com')).toBe(true);
    expect(isAddress('team-one.example.com')).toBe(false);
    expect(isAddress('team@example.com\nx@example.com')).toBe(false);
    expect(isAddress(`${'x'.repeat(65)}@example.com`)).toBe(false);
    expect(isAddress(null)).toBe(false);
  });

  it('is taken by the kind of the record', () => {
    const token = jwt({ email: 'token@example.com' });
    expect(bodyEmail('openai_subscription', { token })).toBe('token@example.com');
    expect(bodyEmail('claude_subscription', { token, email: 'own@example.com' })).toBe('own@example.com');
    expect(bodyEmail('claude_subscription', { token, email: null })).toBeNull();
    expect(bodyEmail('claude_subscription', 'x')).toBeNull();
  });

  it.each(CONTRACT_CASES)('is read of a body its contract allows alone: %s', (_, kind, valid, content) => {
    const allowed = kind === 'claude_subscription' ? isSubscriptionRecord(content) : isProgramSubscriptionBody(content);
    expect(allowed).toBe(valid);
  });

  it('refuses a use that repeats an organization, as the contract does and the reading of the page', () => {
    // Review 2 of #2355 at dcc0ee5: `orgs` names each organization at most once (`uniqueItems`)
    const body = { email: null, kind: 'setup_token', use: { pool: false, orgs: [OTHER_ORG, OTHER_ORG] } };
    expect([isSubscriptionRecord(body), isUse(body.use)]).toEqual([false, false]);
  });
});

describe('the address of a row of another owner', () => {
  it('opens with the member key of its organization, and is null when it does not open here', async () => {
    const t = await credWorld();
    const address = hubAddress(await sealedAddress(t.store, t.org, A, 'team@example.com'));
    const { epoch } = memberKey(t.store, t.org);
    expect(address).toMatchObject({ orgId: t.org, epoch });
    const open = (id: string, found: typeof address) => openAddressOf(t.store.getState(), id, found);
    expect(await open(A, address)).toBe('team@example.com');
    // bound to its record, its organization and its epoch
    expect(await open(B, address)).toBeNull();
    expect(await open(A, { ...address!, orgId: OTHER_ORG })).toBeNull();
    expect(await open(A, { ...address!, epoch: epoch + 1 })).toBeNull();
    expect(await open(A, hubAddress(await strangeAddress(t.store, t.org)))).toBeNull();
    expect(await open(A, null)).toBeNull();
  });

  it('takes nothing for an address but the sealed form', () => {
    const sealed = { org_id: OTHER_ORG, epoch: 2, sealed: 'x' };
    expect(hubAddress({ sealed })).toEqual({ orgId: OTHER_ORG, epoch: 2, sealed: 'x' });
    const { sealed: _none, ...without } = sealed;
    for (const wrong of [undefined, null, 'x', {}, { sealed: null }, { sealed: 'x' }, { sealed: without }])
      expect(hubAddress(wrong)).toBeNull();
    for (const change of [{ org_id: 7 }, { epoch: 'x' }, { epoch: 1.5 }])
      expect(hubAddress({ sealed: { ...sealed, ...change } })).toBeNull();
  });
});

describe('the address stored for the owner', () => {
  it('is read from the entries as the hub names them, leaving out a malformed one', () => {
    const address = { epoch: 2, sealed: 'x' };
    const entries = addressEntries([
      { id: A, kind: 'claude_subscription', version: 3, sealed: [], due: [], address, owner_due: false },
      // a record from before has none
      { id: B, kind: 'claude_subscription', version: 1, sealed: [], due: [], address: null, owner_due: true },
      { id: C, version: 1, address: { epoch: 'x', sealed: 'x' } },
      { id: C, address },
      { version: 1, address },
      'x',
    ]);
    expect([...entries.entries()]).toEqual([
      [A, { id: A, version: 3, address }],
      [B, { id: B, version: 1, address: null }],
      [C, { id: C, version: 1, address: null }],
    ]);
    expect(addressEntries(undefined).size).toBe(0);
  });

  it('opens for the opened version alone, with the credential key of its epoch', async () => {
    const t = await credWorld();
    const keys = [{ epoch: 1, key: t.credKey }];
    const entry = async (email: string | null, options = {}) =>
      addressEntries([await ownedEntry(t.me.id, t.credKey, A, email, options)]).get(A);
    const held = await entry('stored@example.com', { version: 3 });
    expect(await storedAddress(t.me.id, keys, held, 3)).toBe('stored@example.com');
    // of another version it may name the account a login replaced
    expect(await storedAddress(t.me.id, keys, held, 2)).toBeNull();
    // of another owner, without the key of its epoch, of a record from before, and without an entry
    expect(await storedAddress(OTHER_ORG, keys, held, 3)).toBeNull();
    expect(await storedAddress(t.me.id, [], held, 3)).toBeNull();
    expect(await storedAddress(t.me.id, keys, await entry(null), 1)).toBeNull();
    expect(await storedAddress(t.me.id, keys, undefined, 1)).toBeNull();
  });

  it("is read from the owner's list, of a person and of an organization", async () => {
    const t = await credWorld();
    const keys = [{ epoch: 1, key: t.credKey }];
    const own = await ownedEntry(t.me.id, t.credKey, A, 'own@example.com');
    const org = await ownedEntry(t.org, t.credKey, A, 'org@example.com');
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [], own_addresses: [own] }));
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({ subscriptions: [], addresses: [org] }));
    const record = { id: A, version: 1 };
    expect(await readStoredAddress(t.context, { ...record, owner: t.me.id }, keys)).toBe('own@example.com');
    expect(await readStoredAddress(t.context, { ...record, owner: t.org, org: t.org }, keys)).toBe('org@example.com');
    t.client.on('GET /v1/me/subscriptions', () => null);
    expect(await readStoredAddress(t.context, { ...record, owner: t.me.id }, keys)).toBeNull();
  });

  it("names the owner's own login of the second program at every call", async () => {
    const t = await credWorld();
    const login = { account_id: 'acct-2', kind: 'oauth_login', refresh_token: 'refresh-not-real' };
    const serve = async (token: string) => {
      const record = await seed(t, 'openai_subscription', { ...login, token });
      t.client.on('GET /v1/me/credentials/openai_subscription', () => ({ record }));
      return (record.header as { id: string }).id;
    };
    const id = await serve(jwt({ [PROFILE_CLAIM]: { email: 'own-gpt@example.com' } }));
    expect(await ownProgramAddress(t.context)).toEqual({ id, email: 'own-gpt@example.com', missing: false });
    // read again at the next call: nothing is kept
    await ownProgramAddress(t.context);
    expect(t.client.of('GET /v1/me/credentials/openai_subscription')).toHaveLength(2);
    // a token that names none: the one the hub holds for its owner
    await serve('sk-not-a-jwt');
    const entry = await ownedEntry(t.me.id, t.credKey, id, 'stored@example.com', { kind: 'openai_subscription' });
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [], own_addresses: [entry] }));
    expect(await ownProgramAddress(t.context)).toEqual({ id, email: 'stored@example.com', missing: false });
    // the hub holds none: missing; one that does not open here, or an answer that does not say, is not
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [], own_addresses: [] }));
    expect(await ownProgramAddress(t.context)).toEqual({ id, email: null, missing: true });
    const unopened = { ...entry, address: { ...entry.address, epoch: 9 } };
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [], own_addresses: [unopened] }));
    expect(await ownProgramAddress(t.context)).toEqual({ id, email: null, missing: false });
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
    expect(await ownProgramAddress(t.context)).toEqual({ id, email: null, missing: false });
    // the stored address could not be read: the login is known, its address is not
    t.client.on('GET /v1/me/subscriptions', () => {
      throw new HubError('unavailable', 503);
    });
    expect(await ownProgramAddress(t.context)).toEqual({ id, email: null, missing: false });
    // a login that could not be read, and none without a session: nobody can say which one it is
    const unread = { id: null, email: null, missing: false };
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('unavailable', 503);
    });
    expect(await ownProgramAddress(t.context)).toEqual(unread);
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('not_found', 404);
    });
    expect(await ownProgramAddress(t.context)).toBeNull();
    t.store.update('me', (me) => ({ ...me, identity: null }));
    expect(await ownProgramAddress(t.context)).toEqual(unread);
  });

  it('is none only where the hub says so', async () => {
    const t = await credWorld();
    const held = await ownedEntry(t.me.id, t.credKey, A, 'own@example.com', { epoch: 9 });
    const none = await ownedEntry(t.me.id, t.credKey, B, null);
    expect([A, B, C].map((id) => holdsNone([held, none], id))).toEqual([false, true, true]);
    // an answer without the list says nothing about any record
    expect([undefined, null, 'x', {}].some((value) => holdsNone(value, A))).toBe(false);
  });
});

describe('the address in the write of its record', () => {
  it('is sealed for the owner and for every organization that may read it', async () => {
    const t = await credWorld();
    const state = member(t, [OTHER_ORG]);
    const record = { id: A, owner: t.me.id, epoch: 4, key: t.credKey };
    const found = await addressFields(state, record, 'a@example.com', [t.org], [OTHER_ORG, t.org]);
    const binding = { ownerId: t.me.id, epoch: 4, recordId: A };
    expect(found.address.epoch).toBe(4);
    expect(await openOwnerAddress(t.credKey, binding, found.address.sealed)).toBe('a@example.com');
    // each organization once, under the member key of its current epoch
    expect(found.addresses!.map((item) => item.org_id)).toEqual([t.org, OTHER_ORG]);
    for (const { org_id: orgId, epoch, sealed } of found.addresses!) {
      const key = orgEntry(state.orgs, orgId).keys.get(epochKey(ORG_SCOPE, orgId, epoch))!;
      expect(await openAddress(key, { orgId, epoch, recordId: A }, sealed)).toBe('a@example.com');
    }
    expect(JSON.stringify(found)).not.toContain('example.com');
    expect(ownOrgs(t.store.getState())).toEqual([t.org]);
  });

  it('is refused without an address and without the key of an organization that must read it', async () => {
    const t = await credWorld();
    const state = t.store.getState();
    const record = { id: A, owner: t.me.id, epoch: 1, key: t.credKey };
    for (const email of [null, '', 'no address'])
      await expect(addressFields(state, record, email)).rejects.toMatchObject({ code: 'address_required' });
    await expect(orgAddresses(state, A, null, [])).rejects.toMatchObject({ code: 'address_required' });
    const missing = { code: 'address_key_missing' };
    await expect(orgAddresses(state, A, 'a@example.com', [OTHER_ORG])).rejects.toMatchObject(missing);
    // one that may see it as well is left to the next measurement; without any the field is not sent
    expect(await orgAddresses(state, A, 'a@example.com', [], [OTHER_ORG])).toEqual({});
  });

  it('names at most as many organizations as the hub takes, the required ones first', async () => {
    const t = await credWorld();
    const orgs = Array.from(
      { length: MAX_ADDRESSES + 1 },
      (_, index) => `0190f000-0000-7000-8000-${(0xb00 + index).toString(16).padStart(12, '0')}`,
    );
    const last = orgs.at(-1)!;
    const found = await orgAddresses(member(t, orgs), A, 'a@example.com', [last], orgs);
    expect(found.addresses).toHaveLength(MAX_ADDRESSES);
    expect(found.addresses![0]!.org_id).toBe(last);
  });
});
