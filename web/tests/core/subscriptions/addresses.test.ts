// U-WEB-subscription-addresses (owner order of 2026-12-23, ADR-1892 section 6c as amended on 2026-12-23): the e-mail
// address of a subscription travels sealed in its record, one sealed address per organization whose members may see a
// row of it, sealed with that organization's member key. The client that opened the record writes it - the owner's for
// a person's record (`own_addresses` of the list), an admin's for an organization's (`addresses` of the organization's
// list with `records=sealed`, from the same answer, no read per record) - for every organization the hub names due or
// whose stored address opens to another one, one request per record, only while the load is still the newest. Every
// request names the record version of the load; a stale one is refused and the page loads again. A verified record that
// names no address ends the stored ones; a record that did not open is never written. Every address is invented
// (example.com).
// Every record ends with an outcome the page shows, and a record due in more organizations is written in requests of at
// most `MAX_WRITE` addresses.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { isSubscriptionRecord, isUse } from '../../../src/core/credentials/subscriptions';
import type { Secret } from '../../../src/core/crypto/secret';
import { openAddress } from '../../../src/core/crypto/subaddress';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  addressEntries,
  type AddressOutcome,
  addressWrites,
  isAddress,
  joinOutcomes,
  MAX_WRITE,
  openAddressOf,
  ownProgramAddress,
  PROFILE_CLAIM,
  programAddress,
  programEmail,
  reloadAfter,
  tokenAddress,
  writeAddresses,
} from '../../../src/core/subscriptions/addresses';
import { loadOrgSubscriptions, syncOrgAddresses } from '../../../src/core/subscriptions/orgs';
import {
  listSubscriptions,
  openSubscriptions,
  syncOwnAddresses,
  type SubscriptionRow,
} from '../../../src/core/subscriptions/subscriptions';
import { orgEntry } from '../../../src/core/store/slices/orgs';
import { sealed } from '../github/identity-hub';
import { actor } from '../log/world';
import { memberKey, sealedAddress } from '../../ui/addresses-world';
import { D, GONE, orgWorld } from '../credentials/org-hub';
import { A, B, C, SubHub } from '../credentials/sub-hub';
import { credWorld, type CredWorld, seed, storedRecord } from '../credentials/world';

const OTHER_ORG = '0190f000-0000-7000-8000-0000000000e9';
const PERSON_REC = '0190f000-0000-7000-8000-0000000000a1';
const PROGRAM_REC = '0190f000-0000-7000-8000-0000000000a7';
/** The signature of an opened record a write is bound to (any text of its form; the hub compares it). */
const SIG = 'A'.repeat(86);

/** How a record of the organization's second program differs from one whose address its admin writes. */
interface ProgramCase {
  readonly owner?: string;
  readonly kind?: string;
  readonly outsider?: boolean;
  readonly epoch?: number;
  readonly body?: unknown;
}

/** Every branch of `programAddress` and of `sealedOf` that leaves a record of the second program out: its stored
 *  address stays, even where the body would name one (Review 2 of #2355, finding 3: only a body that passes
 *  `contracts/credentials/openai_subscription.json` under the signed kind enters the writer's records). */
const PROGRAM_CASES: [string, ProgramCase][] = [
  ['another organization owns it', { owner: OTHER_ORG }],
  ['its signed kind is another', { kind: 'claude_subscription' }],
  ['its author is no reader of the key', { outsider: true }],
  ['the admin holds no key of its epoch', { epoch: 2 }],
  ['its body is no object', { body: 'no object' }],
  ['its body is empty', { body: {} }],
  ['its token is no text', { body: { token: 7 } }],
  [
    'its body has a field the contract does not know',
    { body: { token: jwt({ [PROFILE_CLAIM]: { email: 'org-gpt@example.com' } }), extra: 'x' } },
  ],
];

const PROGRAM_KIND = 'openai_subscription';
const FIXTURES = join(import.meta.dirname, '../../../../contracts/fixtures/credentials');

/** A body of a credential contract's fixtures (`contracts/fixtures/credentials/<kind>/<validity>/<stem>.json`). */
interface Fixture {
  readonly kind: string;
  readonly validity: 'valid' | 'invalid';
  readonly content: unknown;
}

/** Every fixture of both subscription contracts - one invalid fixture per constraint of each (their names list the
 *  constraints; tests/platform/tool/test_subscriptions.py fails while one has none) and every valid one - on the
 *  owner's path and on the organization's. */
const CONTRACT_CASES: [string, 'own' | 'org', Fixture][] = ['own' as const, 'org' as const].flatMap((where) =>
  ['claude_subscription', PROGRAM_KIND].flatMap((kind) =>
    (['invalid', 'valid'] as const).flatMap((validity) =>
      readdirSync(join(FIXTURES, kind, validity))
        .filter((name) => name.endsWith('.json'))
        .sort()
        .map((name): [string, 'own' | 'org', Fixture] => [
          `${where} ${kind} ${validity} ${name.slice(0, -'.json'.length)}`,
          where,
          { kind, validity, content: JSON.parse(readFileSync(join(FIXTURES, kind, validity, name), 'utf8')) },
        ]),
    ),
  ),
);

/** The fixtures of the first program's contract, once each (the owner's path names every one). */
const FIRST_PROGRAM_CASES = CONTRACT_CASES.filter(
  ([, where, fixture]) => where === 'own' && fixture.kind === 'claude_subscription',
).map(([name, where, fixture]): [string, 'own' | 'org', Fixture] => [name.slice('own '.length), where, fixture]);

/** An access token as the provider issues it: a JWT whose payload carries `claims` (its signature is not read). */
function jwt(claims: Record<string, unknown>): string {
  const part = (value: unknown) =>
    btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${part({ alg: 'RS256', typ: 'JWT' })}.${part({ exp: 1_900_000_000, ...claims })}.c2lnbmF0dXJl`;
}

/** The writes the fake hub took (`PUT /v1/subscriptions/{id}/addresses`), by record. */
function addressesHub(t: CredWorld) {
  type Item = { org_id: string; epoch: number; sealed: string | null };
  const puts: { id: string; version: number; sig: string; addresses: Item[] }[] = [];
  const route = (id: string) => `PUT /v1/subscriptions/${id}/addresses`;
  const take = (id: string) =>
    t.client.on(route(id), (body) => {
      const sent = body as { version: number; sig: string; addresses: Item[] };
      puts.push({ id, version: sent.version, sig: sent.sig, addresses: sent.addresses });
      return { written: sent.addresses.length, unchanged: 0 };
    });
  return { puts, take };
}

/** The status of each record's outcome, by record. */
const statuses = (outcomes: readonly AddressOutcome[]) =>
  Object.fromEntries(outcomes.map((outcome) => [outcome.id, outcome.status]));

/** An own record of the page as `openSubscriptions` gives it. */
const own = (key: string, email: string | null): SubscriptionRow => ({
  key,
  provider: 'claude',
  source: 'record',
  primary: false,
  name: 'Mine',
  note: null,
  email,
  status: 'measured',
  code: null,
  use: 'own',
  state: null,
  reading: null,
  changedAt: null,
  need: null,
  mailbox: false,
});

describe('the address of a subscription sealed in its record', () => {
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

  it("opens the owner's own login of the second program at every call, and says why when it cannot", async () => {
    const t = await credWorld();
    const record = await seed(t, 'openai_subscription', {
      token: jwt({ [PROFILE_CLAIM]: { email: 'own-gpt@example.com' } }),
      account_id: 'acct-2',
      kind: 'oauth_login',
      refresh_token: 'refresh-not-real',
      expires_at: '2026-12-30T00:00:00.000Z',
    });
    const { id, version } = record.header as { id: string; version: number };
    t.client.on('GET /v1/me/credentials/openai_subscription', () => ({ record }));
    const found = await ownProgramAddress(t.context);
    // the version of the opened record's verified header and its signature: the record a write of its address names
    expect(found).toEqual({ id, version, sig: record.sig, email: 'own-gpt@example.com' });
    expect(programAddress(found, id)).toEqual({ status: 'found', email: 'own-gpt@example.com' });
    // read again at the next call: nothing is kept
    await ownProgramAddress(t.context);
    expect(t.client.of('GET /v1/me/credentials/openai_subscription')).toHaveLength(2);
    // a token that names no address, a read that fails, no record
    const addressless = { id, version, sig: SIG, email: null };
    expect(programAddress(addressless, id)).toEqual({ status: 'missing', reason: 'program' });
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('unavailable', 503);
    });
    expect(await ownProgramAddress(t.context)).toBe('unopened');
    expect(programAddress('unopened', id)).toEqual({ status: 'missing', reason: 'unopened' });
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('not_found', 404);
    });
    expect(await ownProgramAddress(t.context)).toBeNull();
    // nobody is signed in: nothing is read
    const reads = t.client.of('GET /v1/me/credentials/openai_subscription').length;
    t.store.reset();
    expect(await ownProgramAddress(t.context)).toBe('unopened');
    expect(t.client.of('GET /v1/me/credentials/openai_subscription')).toHaveLength(reads);
  });

  it('reads the entries of the writer as the hub names them, leaving out a malformed one', () => {
    const sealedOne = { org_id: OTHER_ORG, epoch: 2, sealed: 'x' };
    expect(
      addressEntries([
        { id: A, kind: 'claude_subscription', version: 3, sealed: [sealedOne, { org_id: 7 }], due: [OTHER_ORG, 3] },
        { id: B, kind: 'claude_subscription', version: 1, sealed: 'none', due: [] },
        // without the version the writes name (an older hub), or with one out of range: left out
        { id: C, kind: 'claude_subscription', sealed: [], due: [OTHER_ORG] },
        { id: D, kind: 'claude_subscription', version: 0, sealed: [], due: [OTHER_ORG] },
        'x',
      ]),
    ).toEqual([
      {
        id: A,
        kind: 'claude_subscription',
        version: 3,
        sealed: [{ orgId: OTHER_ORG, epoch: 2, sealed: 'x' }],
        due: [OTHER_ORG],
      },
    ]);
    // an older hub sends none
    expect(addressEntries(undefined)).toEqual([]);
  });

  it('writes the due organizations and those whose stored address opens to another one, with a held key', async () => {
    const t = await credWorld();
    const current = await sealedAddress(t.store, t.org, A, 'same@example.com');
    const stale = await sealedAddress(t.store, t.org, B, 'old@example.com');
    const entries = addressEntries([
      // stored and the same: nothing to write
      { id: A, kind: 'claude_subscription', version: 1, sealed: [current.sealed], due: [] },
      // stored, but the record names another address now
      { id: B, kind: 'claude_subscription', version: 4, sealed: [stale.sealed], due: [] },
      // missing (or cleared by a login, or of an older epoch): due; one organization whose key the browser lacks
      { id: C, kind: 'claude_subscription', version: 2, sealed: [], due: [t.org, OTHER_ORG] },
      // a record that names no address and holds none stored: the due organization is written with `sealed` null
      // (reason `absent`), so it is no longer due
      { id: D, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org] },
      // a record that did not open: nothing written, its outcome says so
      { id: GONE, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org] },
    ]);
    const opened = new Map([
      [A, { version: 1, sig: SIG, email: 'same@example.com' }],
      [B, { version: 4, sig: SIG, email: 'new@example.com' }],
      [C, { version: 2, sig: SIG, email: 'seat@example.com' }],
      [D, { version: 1, sig: SIG, email: null }],
    ]);
    const { writes, outcomes } = await addressWrites(t.store.getState(), entries, opened);
    expect(writes).toEqual([
      { id: B, version: 4, sig: SIG, email: 'new@example.com', orgs: [t.org] },
      { id: C, version: 2, sig: SIG, email: 'seat@example.com', orgs: [t.org] },
      { id: D, version: 1, sig: SIG, email: null, orgs: [t.org] },
    ]);
    expect(outcomes).toEqual([
      { id: C, status: 'unwritable' },
      { id: GONE, status: 'unreadable' },
    ]);
  });

  it('names the version of the record the writer opened, never the newer one of the list', async () => {
    // Review 1 of #2355, finding 1: the list and the records are read apart, so a login may store version 4 in between;
    // the answer then names version 4 next to the record of version 3 the writer opened. The write names 3, and the hub
    // refuses it (`409 version_conflict`) instead of storing the former account's address under version 4
    const t = await credWorld();
    memberKey(t.store, t.org);
    const entries = addressEntries([{ id: A, kind: 'claude_subscription', version: 4, sealed: [], due: [t.org] }]);
    const { writes } = await addressWrites(
      t.store.getState(),
      entries,
      new Map([[A, { version: 3, sig: SIG, email: 'former@example.com' }]]),
    );
    expect(writes).toEqual([{ id: A, version: 3, sig: SIG, email: 'former@example.com', orgs: [t.org] }]);
    const sent: [number, string][] = [];
    t.client.on(`PUT /v1/subscriptions/${A}/addresses`, (body) => {
      const { version, sig } = body as { version: number; sig: string };
      sent.push([version, sig]);
      throw new HubError('version_conflict', 409);
    });
    expect(await writeAddresses(t.context, writes, () => true)).toEqual([{ id: A, status: 'stale' }]);
    // the write is bound to the exact record opened: its version and its signature
    expect(sent).toEqual([[3, SIG]]);
  });

  it('leaves out an organization whose verified log or key the browser no longer holds when it writes', async () => {
    // `writeAddresses` reads the epochs and keys again: an organization whose log is gone since `addressWrites` (here
    // one whose log the browser never held) is left out, and a write left without an organization sends nothing.
    // Review 2 of #2372 at 3cc55cd, finding 4: such a record is named `unwritable`, never passed over in silence
    const t = await credWorld();
    const hub = addressesHub(t);
    hub.take(A);
    hub.take(B);
    const writes = [
      { id: A, version: 1, sig: SIG, email: null, orgs: [OTHER_ORG] },
      { id: B, version: 1, sig: SIG, email: 'seat@example.com', orgs: [OTHER_ORG] },
    ];
    expect(await writeAddresses(t.context, writes, () => true)).toEqual([
      { id: A, status: 'unwritable' },
      { id: B, status: 'unwritable' },
    ]);
    expect(hub.puts).toEqual([]);
  });

  it('names a record unwritable whose key of one organization went before sending, and writes the others', async () => {
    // Review 2 of #2372 at 3cc55cd, finding 4: a partial loss between planning and sending stores the organizations
    // the browser still holds a key of and names the record `unwritable` for the one it lost
    const t = await credWorld();
    const { epoch } = memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(A);
    const writes = [{ id: A, version: 1, sig: SIG, email: null, orgs: [t.org, OTHER_ORG] }];
    expect(await writeAddresses(t.context, writes, () => true)).toEqual([
      { id: A, status: 'unwritable' },
      { id: A, status: 'written' },
    ]);
    expect(hub.puts).toEqual([{ id: A, version: 1, sig: SIG, addresses: [{ org_id: t.org, epoch, sealed: null }] }]);
  });

  it('joins the outcomes of planning and sending, one record with one status named once', () => {
    // a record `unwritable` in planning and again in sending (a second key went in between) is one item, so the keys
    // of the page's list stay unique; its other statuses stay, in their order
    expect(
      joinOutcomes(
        [
          { id: A, status: 'unwritable' },
          { id: B, status: 'unreadable' },
        ],
        [
          { id: A, status: 'unwritable' },
          { id: A, status: 'failed', code: 'forbidden' },
          { id: C, status: 'written' },
        ],
      ),
    ).toEqual([
      { id: A, status: 'unwritable' },
      { id: B, status: 'unreadable' },
      { id: A, status: 'failed', code: 'forbidden' },
      { id: C, status: 'written' },
    ]);
  });

  it('writes no address of an organization whose member key the browser does not hold', async () => {
    const t = await credWorld();
    const hub = addressesHub(t);
    hub.take(A);
    // its log is there and names an epoch, the key of that epoch is not
    const state = t.store.getState();
    const keyless = { ...orgEntry(state.orgs, OTHER_ORG), log: { state: { epoch: () => 1 } } };
    const store = {
      getState: () => ({ ...state, orgs: { ...state.orgs, byId: { ...state.orgs.byId, [OTHER_ORG]: keyless } } }),
    };
    const context = { client: t.context.client, store } as unknown as Parameters<typeof writeAddresses>[0];
    const write = { id: A, version: 1, sig: SIG, email: 'seat@example.com', orgs: [OTHER_ORG] };
    expect(await writeAddresses(context, [write], () => true)).toEqual([{ id: A, status: 'unwritable' }]);
    expect(hub.puts).toEqual([]);
  });

  it('sends nothing of a record sealed while the load ended', async () => {
    const t = await credWorld();
    memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(A);
    const write = { id: A, version: 1, sig: SIG, email: 'seat@example.com', orgs: [t.org] };
    // the load is the newest when the record is started and no longer when its address is sealed
    let asked = 0;
    expect(await writeAddresses(t.context, [write], () => (asked += 1) === 1)).toEqual([]);
    expect(asked).toBe(2);
    expect(hub.puts).toEqual([]);
  });

  it('names no outcome for a record that did not open and has nothing to write', async () => {
    const t = await credWorld();
    const entries = addressEntries([{ id: A, kind: 'claude_subscription', version: 1, sealed: [], due: [] }]);
    expect(entries).toHaveLength(1);
    expect(await addressWrites(t.store.getState(), entries, new Map())).toEqual({ writes: [], outcomes: [] });
  });

  it('shows a row without an address of the hub as not loaded', async () => {
    const t = await credWorld();
    expect(await openAddressOf(t.store.getState(), A, null)).toEqual({ status: 'missing', reason: 'unloaded' });
  });

  it('ends a stored address only for a verified record that names none, never for one that did not open', async () => {
    // The second review of #2312, finding 3: a record whose login replaced the account by one without an address (a
    // setup token) ends the stored address with `sealed` null; a record whose read failed is never taken for one
    // without an address, so its stored address stays
    const t = await credWorld();
    const { epoch } = memberKey(t.store, t.org);
    const former = await sealedAddress(t.store, t.org, A, 'former@example.com');
    const kept = await sealedAddress(t.store, t.org, B, 'kept@example.com');
    const entries = addressEntries([
      { id: A, kind: 'claude_subscription', version: 5, sealed: [former.sealed], due: [] },
      { id: B, kind: 'claude_subscription', version: 2, sealed: [kept.sealed], due: [] },
    ]);
    // A opened and names no address; B did not open (not in the map)
    const { writes, outcomes } = await addressWrites(
      t.store.getState(),
      entries,
      new Map([[A, { version: 5, sig: SIG, email: null }]]),
    );
    expect(writes).toEqual([{ id: A, version: 5, sig: SIG, email: null, orgs: [t.org] }]);
    expect(outcomes).toEqual([{ id: B, status: 'unreadable' }]);
    const hub = addressesHub(t);
    hub.take(A);
    expect(await writeAddresses(t.context, writes, () => true)).toEqual([{ id: A, status: 'written' }]);
    expect(hub.puts).toEqual([{ id: A, version: 5, sig: SIG, addresses: [{ org_id: t.org, epoch, sealed: null }] }]);
  });

  it('names the version of the load in every write, and reports a stale one so the page loads again', async () => {
    // The second review of #2312, finding 1: a login stored a newer version since the load; the hub refuses the write
    // (`409 version_conflict`), the other records are written all the same, and the caller loads again
    const t = await credWorld();
    memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(B);
    t.client.on(`PUT /v1/subscriptions/${A}/addresses`, () => {
      throw new HubError('version_conflict', 409);
    });
    const writes = [
      { id: A, version: 1, sig: SIG, email: 'a-seat@example.com', orgs: [t.org] },
      { id: B, version: 7, sig: SIG, email: 'b-seat@example.com', orgs: [t.org] },
    ];
    const outcomes = await writeAddresses(t.context, writes, () => true);
    expect(outcomes).toEqual([
      { id: A, status: 'stale' },
      { id: B, status: 'written' },
    ]);
    expect(reloadAfter(outcomes)).toBe(true);
    expect(reloadAfter(outcomes.slice(1))).toBe(false);
    expect(hub.puts.map((put) => [put.id, put.version])).toEqual([[B, 7]]);
  });

  it('names a refusal with its code and writes the next record all the same', async () => {
    // Review 2 of #2312, finding 5: a failed record never stops the others, and its outcome names the hub's code
    const t = await credWorld();
    memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(C);
    t.client.on(`PUT /v1/subscriptions/${B}/addresses`, () => {
      throw new HubError('forbidden', 403);
    });
    const writes = [B, C].map((id) => ({ id, version: 1, sig: SIG, email: 'seat@example.com', orgs: [t.org] }));
    expect(await writeAddresses(t.context, writes, () => true)).toEqual([
      { id: B, status: 'failed', code: 'forbidden' },
      { id: C, status: 'written' },
    ]);
    expect(hub.puts.map((put) => put.id)).toEqual([C]);
  });

  it('names a record whose address cannot be sealed with the code and writes the next record all the same', async () => {
    // the sibling of finding 3 of Review 2 of #2372 at 4ca9ea6: sealing runs inside the error handling, so one record
    // that cannot be sealed (here an ID that is no record's) never ends the write of the others
    const t = await credWorld();
    memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(C);
    const writes = ['no-record', C].map((id) => ({
      id,
      version: 1,
      sig: SIG,
      email: 'seat@example.com',
      orgs: [t.org],
    }));
    expect(await writeAddresses(t.context, writes, () => true)).toEqual([
      { id: 'no-record', status: 'failed', code: 'header_invalid' },
      { id: C, status: 'written' },
    ]);
    expect(hub.puts.map((put) => put.id)).toEqual([C]);
  });

  it('names a record unwritable in one organization and refused by the hub for the others, both', async () => {
    // Review 1 of #2372 at d9b0e76: the outcomes of `addressWrites` and `writeAddresses` are joined, so one record may
    // carry two; both are kept, each with its own status
    const { t, answer } = await orgWorld();
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({
      ...answer,
      addresses: [{ id: A, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org, OTHER_ORG] }],
    }));
    memberKey(t.store, t.org);
    t.client.on(`PUT /v1/subscriptions/${A}/addresses`, () => {
      throw new HubError('forbidden', 403);
    });
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual([
      { id: A, status: 'unwritable' },
      { id: A, status: 'failed', code: 'forbidden' },
    ]);
    // only the organization whose key the browser holds was sent
    expect(t.client.of(`PUT /v1/subscriptions/${A}/addresses`)).toHaveLength(1);
  });

  it.each([null, 'seat@example.com'])(
    'leaves out an organization whose verified log names no epoch, with email %s, and writes the other',
    async (email) => {
      // the sibling of finding 2 of Review 2 of #2372 at 1ac394b: the log state answers epoch 0 for a scope it does not
      // know; neither form of item is prepared for such an organization, so only the writable one is sent and the
      // record is named `unwritable` for the other
      const t = await credWorld();
      const { epoch } = memberKey(t.store, t.org);
      const state = t.store.getState();
      const unknown = { ...orgEntry(state.orgs, OTHER_ORG), log: { state: { epoch: () => 0 } } };
      const store = {
        getState: () => ({ ...state, orgs: { ...state.orgs, byId: { ...state.orgs.byId, [OTHER_ORG]: unknown } } }),
      };
      const hub = addressesHub(t);
      hub.take(A);
      const context = { client: t.context.client, store } as unknown as Parameters<typeof writeAddresses>[0];
      const writes = [{ id: A, version: 1, sig: SIG, email, orgs: [t.org, OTHER_ORG] }];
      expect(await writeAddresses(context, writes, () => true)).toEqual([
        { id: A, status: 'unwritable' },
        { id: A, status: 'written' },
      ]);
      expect(hub.puts.map((put) => put.addresses.map((item) => [item.org_id, item.epoch]))).toEqual([[[t.org, epoch]]]);
    },
  );

  it.each([MAX_WRITE, MAX_WRITE + 1, 2 * MAX_WRITE + 1])(
    'writes a record due in %i organizations in requests of at most MAX_WRITE addresses',
    async (count) => {
      // Review 2 of #2312, finding 6: the hub takes at most MAX_WRITE addresses per request
      const t = await credWorld();
      const orgs = Array.from(
        { length: count },
        (_, index) => `0190f000-0000-7000-8000-${(0xb00 + index).toString(16).padStart(12, '0')}`,
      );
      // a verified log of every organization that names its current epoch (the writer's only need for an ended one)
      const state = t.store.getState();
      const logs = Object.fromEntries(
        orgs.map((org) => [org, { ...orgEntry(state.orgs, org), log: { state: { epoch: () => 3 } } }]),
      );
      const store = { getState: () => ({ ...state, orgs: { ...state.orgs, byId: { ...state.orgs.byId, ...logs } } }) };
      const hub = addressesHub(t);
      hub.take(A);
      const context = { client: t.context.client, store } as unknown as Parameters<typeof writeAddresses>[0];
      const outcomes = await writeAddresses(context, [{ id: A, version: 2, sig: SIG, email: null, orgs }], () => true);
      expect(outcomes).toEqual([{ id: A, status: 'written' }]);
      const sizes = Array.from({ length: Math.ceil(count / MAX_WRITE) }, (_, index) =>
        Math.min(MAX_WRITE, count - index * MAX_WRITE),
      );
      expect(hub.puts.map((put) => put.addresses.length)).toEqual(sizes);
      expect(hub.puts.flatMap((put) => put.addresses)).toEqual(
        orgs.map((org) => ({ org_id: org, epoch: 3, sealed: null })),
      );
      // every request is bound to the same opened record
      expect(new Set(hub.puts.map((put) => `${put.version} ${put.sig}`))).toEqual(new Set([`2 ${SIG}`]));
    },
  );

  it('seals each write with the current member key, one request per record, only while the load is live', async () => {
    const t = await credWorld();
    const { epoch, key } = memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(A);
    hub.take(B);
    const writes = [
      { id: A, version: 1, sig: SIG, email: 'a-seat@example.com', orgs: [t.org] },
      { id: B, version: 1, sig: SIG, email: 'b-seat@example.com', orgs: [t.org] },
    ];
    expect(statuses(await writeAddresses(t.context, writes, () => true))).toEqual({ [A]: 'written', [B]: 'written' });
    expect(hub.puts.map((put) => put.id)).toEqual([A, B]);
    for (const [index, put] of hub.puts.entries()) {
      expect(put.addresses.map((item) => [item.org_id, item.epoch])).toEqual([[t.org, epoch]]);
      // the address only inside the ciphertext, bound to its organization, epoch and record
      expect(JSON.stringify(put.addresses)).not.toContain('example.com');
      expect(await openAddress(key, { orgId: t.org, epoch, recordId: put.id }, put.addresses[0]!.sealed)).toBe(
        writes[index]!.email,
      );
    }
    // a load that is no longer the newest writes nothing more: here it ends with the first write the hub took
    // (`writeAddresses` asks before sealing a record and again before sending it)
    const before = hub.puts.length;
    const stopping = () => hub.puts.length === before;
    expect(statuses(await writeAddresses(t.context, writes, stopping))).toEqual({ [A]: 'written' });
    expect(hub.puts).toHaveLength(3);
    // a refused write leaves the rows saying why; the next one goes on
    t.client.on(`PUT /v1/subscriptions/${A}/addresses`, () => {
      throw new HubError('forbidden', 403);
    });
    expect(await writeAddresses(t.context, writes, () => true)).toEqual([
      { id: A, status: 'failed', code: 'forbidden' },
      { id: B, status: 'written' },
    ]);
  });

  it("writes the owner's addresses from the list's own_addresses, the second program's from its record", async () => {
    const t = await credWorld();
    const record = await seed(t, 'openai_subscription', {
      token: jwt({ [PROFILE_CLAIM]: { email: 'own-gpt@example.com' } }),
      account_id: 'acct-2',
      kind: 'oauth_login',
      refresh_token: 'refresh-not-real',
      expires_at: '2026-12-30T00:00:00.000Z',
    });
    const programId = (record.header as { id: string }).id;
    t.client.on('GET /v1/me/credentials/openai_subscription', () => ({ record }));
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [],
      own_addresses: [
        { id: PERSON_REC, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org] },
        { id: programId, kind: 'openai_subscription', version: 1, sealed: [], due: [t.org] },
      ],
    }));
    // the member key of the organization the owner is a member of
    memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(PERSON_REC);
    hub.take(programId);
    const list = await listSubscriptions(t.context);
    const rows = [own(PERSON_REC, 'mine@example.com')];
    // the records the load opened (`openSubscriptions`): each write names its record's version and signature
    const opened = new Map([[PERSON_REC, { version: 2, sig: SIG }]]);
    expect(statuses(await syncOwnAddresses(t.context, list, rows, opened, () => true))).toEqual({
      [PERSON_REC]: 'written',
      [programId]: 'written',
    });
    expect(hub.puts.map((put) => [put.id, put.version, put.sig])).toEqual([
      [PERSON_REC, 2, SIG],
      [programId, (record.header as { version: number }).version, record.sig],
    ]);
    // a row without the version of an opened record is never written; its outcome says so
    hub.puts.length = 0;
    expect(statuses(await syncOwnAddresses(t.context, list, rows, new Map(), () => true))).toEqual({
      [PERSON_REC]: 'unreadable',
      [programId]: 'written',
    });
    expect(hub.puts.map((put) => put.id)).toEqual([programId]);
    // nor is a row whose record does not verify or did not open, also when the load names a version for it
    for (const refused of [{ status: 'unverifiable' }, { code: 'decrypt_failed' }] as const) {
      hub.puts.length = 0;
      const unread = [{ ...rows[0]!, ...refused }];
      expect(statuses(await syncOwnAddresses(t.context, list, unread, opened, () => true))).toEqual({
        [PERSON_REC]: 'unreadable',
        [programId]: 'written',
      });
      expect(hub.puts.map((put) => put.id)).toEqual([programId]);
    }
    // a list without entries writes nothing and reads no record
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
    const reads = t.client.of('GET /v1/me/credentials/openai_subscription').length;
    const none = await listSubscriptions(t.context);
    expect(await syncOwnAddresses(t.context, none, [], new Map(), () => true)).toEqual([]);
    // and so does an answer that is no list
    expect(await syncOwnAddresses(t.context, { ...none, body: 'no' }, [], new Map(), () => true)).toEqual([]);
    expect(t.client.of('GET /v1/me/credentials/openai_subscription')).toHaveLength(reads);
  });

  it("opens every further login of the second program with work by its ID for the owner's addresses", async () => {
    const t = await credWorld();
    const good = '0190f000-0000-7000-8000-0000000000b1';
    const gone = '0190f000-0000-7000-8000-0000000000b2';
    const malformed = '0190f000-0000-7000-8000-0000000000b3';
    const idle = '0190f000-0000-7000-8000-0000000000b4';
    const stored = async (id: string, body: unknown) => {
      const record = await storedRecord(t, 'openai_subscription', body, { id, version: 4 });
      t.client.on(`GET /v1/subscriptions/${id}`, () => ({ owner_id: t.me.id, primary: false, record }));
      return record;
    };
    const kept = await stored(good, { relogin: 'logged_out', email: 'second-gpt@example.com' });
    await stored(malformed, { relogin: 'gone' });
    await stored(idle, { relogin: 'logged_out', email: 'idle@example.com' });
    t.client.on(`GET /v1/subscriptions/${gone}`, () => {
      throw new HubError('not_found', 404);
    });
    // the user holds no primary login: every one of them is a further record
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('not_found', 404);
    });
    const due = [good, gone, malformed].map((id) => ({ id, due: [t.org] }));
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [],
      own_addresses: [...due, { id: idle, due: [] }].map((entry) => ({
        ...entry,
        kind: 'openai_subscription',
        version: 4,
        sealed: [],
      })),
    }));
    const { key, epoch } = memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(good);
    const list = await listSubscriptions(t.context);
    expect(statuses(await syncOwnAddresses(t.context, list, [], new Map(), () => true))).toEqual({
      [good]: 'written',
      [gone]: 'unreadable',
      [malformed]: 'unreadable',
    });
    expect(hub.puts.map((put) => [put.id, put.version, put.sig])).toEqual([[good, 4, kept.sig]]);
    const { sealed: text } = hub.puts[0]!.addresses[0]!;
    expect(await openAddress(key, { orgId: t.org, epoch, recordId: good }, text)).toBe('second-gpt@example.com');
    expect(t.client.of(`GET /v1/subscriptions/${idle}`)).toHaveLength(0);
    // a load that is no longer the newest reads none of them
    const reads = t.client.of(`GET /v1/subscriptions/${good}`).length;
    await syncOwnAddresses(t.context, list, [], new Map(), () => false);
    expect(t.client.of(`GET /v1/subscriptions/${good}`)).toHaveLength(reads);
  });

  it("is written by an admin from the organization's one answer, never by reading a record one by one", async () => {
    const { t, hub: subs, key, answer } = await orgWorld();
    // the organization's login of the second program, sealed under its key: its access token names the account
    const program = await sealed(t, {
      id: PROGRAM_REC,
      owner: t.org,
      kind: 'openai_subscription',
      body: { token: jwt({ [PROFILE_CLAIM]: { email: 'org-gpt@example.com' } }), account_id: 'acct-1' },
      key,
    });
    const due = (id: string) => ({ id, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org] });
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({
      ...answer,
      program_records: [{ kind: 'openai_subscription', record: program }],
      addresses: [due(A), due(B), due(C), due(D), due(GONE), { ...due(PROGRAM_REC), kind: 'openai_subscription' }],
    }));
    const hub = addressesHub(t);
    for (const id of [A, B, C, D, GONE, PROGRAM_REC]) hub.take(id);
    const reads: string[] = [];
    const handle = subs.handle.bind(subs);
    subs.handle = (method, id, body) => {
      reads.push(id);
      return handle(method, id, body);
    };
    const { epoch, key: member } = memberKey(t.store, t.org);
    const found = await loadOrgSubscriptions(t.context, t.org);
    // C does not open with the organization's key and GONE has no record: never written, never taken for a record
    // that names no address
    expect(statuses(await syncOrgAddresses(t.context, found, () => true))).toEqual({
      [A]: 'written',
      [B]: 'written',
      [C]: 'unreadable',
      [D]: 'written',
      [GONE]: 'unreadable',
      [PROGRAM_REC]: 'written',
    });
    // ONE read of the list with every record sealed as stored, no read per record (finding 18 of pull request 2260)
    expect(t.client.of(`GET /v1/orgs/${t.org}/subscriptions`).map((call) => call.target)).toEqual([
      `/v1/orgs/${t.org}/subscriptions?records=sealed`,
    ]);
    expect(reads).toEqual([]);
    expect(hub.puts.map((put) => put.id).sort()).toEqual([A, B, D, PROGRAM_REC].sort());
    const opened = await Promise.all(
      hub.puts.map(async (put) => [
        put.id,
        await openAddress(member, { orgId: t.org, epoch, recordId: put.id }, put.addresses[0]!.sealed),
      ]),
    );
    expect(Object.fromEntries(opened)).toEqual({
      [A]: 'tessa@example.com',
      [B]: 'team@example.com',
      [D]: 'team@example.com',
      [PROGRAM_REC]: 'org-gpt@example.com',
    });
  });

  it("writes an organization's address under its opened record's version, not the answer's newer one", async () => {
    // Review 1 of #2355, finding 1: the hub reads `addresses` and `records` of one answer in separate statements, so a
    // login between them gives the records of version 1 next to `version` 2. Both writes - of a row the load opened (B)
    // and of a record opened only for its address (D) - name version 1, and the hub refuses them
    const { t, answer } = await orgWorld();
    const newer = (id: string) => ({ id, kind: 'claude_subscription', version: 2, sealed: [], due: [t.org] });
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({ ...answer, addresses: [newer(B), newer(D)] }));
    memberKey(t.store, t.org);
    const sent: [string, number][] = [];
    for (const id of [B, D]) {
      t.client.on(`PUT /v1/subscriptions/${id}/addresses`, (body) => {
        sent.push([id, (body as { version: number }).version]);
        throw new HubError('version_conflict', 409);
      });
    }
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual([
      { id: B, status: 'stale' },
      { id: D, status: 'stale' },
    ]);
    expect(sent).toEqual([
      [B, 1],
      [D, 1],
    ]);
  });

  it("rewrites an organization's address that opens to another one than its record, none due", async () => {
    const { t, answer } = await orgWorld();
    const stale = await sealedAddress(t.store, t.org, A, 'old@example.com');
    const same = await sealedAddress(t.store, t.org, B, 'team@example.com');
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({
      ...answer,
      addresses: [
        { id: A, kind: 'claude_subscription', version: 1, sealed: [stale.sealed], due: [] },
        { id: B, kind: 'claude_subscription', version: 1, sealed: [same.sealed], due: [] },
      ],
    }));
    const hub = addressesHub(t);
    hub.take(A);
    hub.take(B);
    const { epoch, key: member } = memberKey(t.store, t.org);
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual([{ id: A, status: 'written' }]);
    // A's record names another address than the stored one; B's names the stored one
    expect(hub.puts.map((put) => put.id)).toEqual([A]);
    const put = hub.puts[0]!;
    expect(await openAddress(member, { orgId: t.org, epoch, recordId: A }, put.addresses[0]!.sealed)).toBe(
      'tessa@example.com',
    );
  });

  it.each(CONTRACT_CASES)('admits to the writer only a body its contract allows: %s', async (_, where, fixture) => {
    // Second Review 2 of #2355 at 6daec3d: every fixture of both credential contracts (one invalid fixture per
    // constraint, the list tests/platform/tool/test_subscriptions.py checks), really sealed as the owner's record and
    // as an organization's, each with a stored address the hub names. An invalid body never reaches the writer
    // (`isSubscriptionRecord`, `isProgramSubscriptionBody`): nothing is written, the stored address stays. A valid one
    // does: its address is written, or, naming none, the stored one ends - bound to its version and signature
    const { kind, validity, content } = fixture;
    const t = where === 'own' ? await credWorld() : null;
    const world = t === null ? await orgWorld() : null;
    const w = t ?? world!.t;
    const program = kind === PROGRAM_KIND;
    const { epoch, key: member } = memberKey(w.store, w.org);
    let record: { readonly header: unknown; readonly sig: string };
    // the owner's records of "My subscriptions" (`GET /v1/subscriptions/{id}`, read by `openSubscriptions`)
    const subs = world === null && !program ? new SubHub(w) : null;
    if (world !== null) {
      const options = { id: program ? PROGRAM_REC : B, owner: w.org, kind, body: content, key: world.key };
      record = await sealed(w, options);
      if (!program) world.hub.rows.set(B, { ...world.hub.rows.get(B)!, record });
    } else if (subs !== null) {
      await subs.add(PERSON_REC, content);
      record = subs.rows.get(PERSON_REC)!.record as typeof record;
    } else record = await seed(w, kind, content);
    const id = (record.header as { id: string }).id;
    const stored = await sealedAddress(w.store, w.org, id, 'stored@example.com');
    const entry = { id, kind, version: 1, sealed: [stored.sealed], due: [] };
    if (program) w.client.on(`GET /v1/me/credentials/${PROGRAM_KIND}`, () => ({ record }));
    const hub = addressesHub(w);
    hub.take(id);
    let written;
    if (world === null) {
      const listed = subs === null ? { subscriptions: [] } : subs.list();
      w.client.on('GET /v1/me/subscriptions', () => ({ ...listed, own_addresses: [entry] }));
      const list = await listSubscriptions(w.context);
      const opened = new Map<string, { version: number; sig: string }>();
      const rows = program ? [] : await openSubscriptions(w.context, list, opened);
      written = await syncOwnAddresses(w.context, list, rows, opened, () => true);
    } else {
      w.client.on(`GET /v1/orgs/${w.org}/subscriptions`, () => ({
        ...world.answer,
        program_records: program ? [{ kind, record }] : [],
        addresses: [entry],
      }));
      written = await syncOrgAddresses(w.context, await loadOrgSubscriptions(w.context, w.org), () => true);
    }
    if (validity === 'invalid') {
      expect(written).toEqual([{ id, status: 'unreadable' }]);
      expect(hub.puts).toEqual([]);
      return;
    }
    expect(written).toEqual([{ id, status: 'written' }]);
    const body = content as { email?: unknown; token?: unknown };
    // the second program's token names the address first, else the record's own `email` (`programEmail`)
    const address = (program ? tokenAddress(body.token) : null) ?? body.email;
    const put = hub.puts[0]!;
    expect([hub.puts.length, put.id, put.version, put.sig, put.addresses.length]).toEqual([1, id, 1, record.sig, 1]);
    expect([put.addresses[0]!.org_id, put.addresses[0]!.epoch]).toEqual([w.org, epoch]);
    const sent = put.addresses[0]!.sealed;
    const shown = sent === null ? null : await openAddress(member, { orgId: w.org, epoch, recordId: id }, sent);
    expect(shown).toBe(address ?? null);
  });

  /** The organization's world whose record of the second program is `program` (sealed by the test) and whose address
   *  the hub holds sealed for the organization (`stored-gpt@example.com`), the organization due as well. */
  async function programWorld(program: (t: CredWorld, key: Secret) => Promise<{ readonly sig: string }>) {
    const { t, key, answer } = await orgWorld();
    const record = await program(t, key);
    const stored = await sealedAddress(t.store, t.org, PROGRAM_REC, 'stored-gpt@example.com');
    const entry = { id: PROGRAM_REC, kind: 'openai_subscription', version: 1, sealed: [stored.sealed], due: [t.org] };
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({
      ...answer,
      program_records: [{ kind: 'openai_subscription', record }],
      addresses: [entry],
    }));
    const hub = addressesHub(t);
    hub.take(PROGRAM_REC);
    // the member key is held: only the record decides what is written
    const { epoch } = memberKey(t.store, t.org);
    return { t, hub, epoch, record };
  }

  it.each(FIRST_PROGRAM_CASES)('decides by the contract check alone: %s', (_, __, fixture) => {
    // Review 2 of #2355 at bc58158: the writers above reach `isSubscriptionRecord` only through the opener, so its
    // decision is checked directly on every fixture of the first program's contract: each valid one passes, each
    // invalid one (one per constraint) fails
    expect(isSubscriptionRecord(fixture.content)).toBe(fixture.validity === 'valid');
  });

  it('refuses a use that repeats an organization, as the contract does and the reading of the page', () => {
    // Review 2 of #2355 at dcc0ee5: `orgs` names each organization at most once (`uniqueItems`); admitted with `email`
    // null, such a body would end a stored address
    const body = { email: null, kind: 'setup_token', use: { pool: false, orgs: [OTHER_ORG, OTHER_ORG] } };
    expect([isSubscriptionRecord(body), isUse(body.use)]).toEqual([false, false]);
  });

  it.each(PROGRAM_CASES)("writes no address of the organization's program record when %s", async (_, change) => {
    const { t, hub } = await programWorld(async (world, key) =>
      sealed(world, {
        id: PROGRAM_REC,
        owner: change.owner ?? world.org,
        kind: change.kind ?? 'openai_subscription',
        epoch: change.epoch ?? 1,
        body: 'body' in change ? change.body : { token: jwt({ [PROFILE_CLAIM]: { email: 'org-gpt@example.com' } }) },
        ...(change.outsider === true && { author: await actor('program-outsider') }),
        key,
      }),
    );
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual([{ id: PROGRAM_REC, status: 'unreadable' }]);
    expect(hub.puts).toEqual([]);
  });

  it("ends the stored address of the organization's valid program login whose token names none", async () => {
    // a pasted token (no JWT) passes the contract and names no address: the stored one ends, bound to its record
    const { t, hub, epoch, record } = await programWorld(async (world, key) =>
      sealed(world, {
        id: PROGRAM_REC,
        owner: world.org,
        kind: 'openai_subscription',
        body: { token: 'sk-not-a-jwt' },
        key,
      }),
    );
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual([{ id: PROGRAM_REC, status: 'written' }]);
    expect(hub.puts).toEqual([
      { id: PROGRAM_REC, version: 1, sig: record.sig, addresses: [{ org_id: t.org, epoch, sealed: null }] },
    ]);
  });

  it("leaves out an organization's program record without an ID, and an item that is no record", async () => {
    const { t, key, answer } = await orgWorld();
    const program = await sealed(t, {
      id: PROGRAM_REC,
      owner: t.org,
      kind: 'openai_subscription',
      body: { token: jwt({ [PROFILE_CLAIM]: { email: 'org-gpt@example.com' } }) },
      key,
    });
    const header = { ...(program.header as Record<string, unknown>) };
    delete header.id;
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({
      ...answer,
      program_records: [
        { kind: 'openai_subscription', record: { ...program, header } },
        { kind: 'openai_subscription', record: null },
        'no record',
      ],
      addresses: [{ id: PROGRAM_REC, kind: 'openai_subscription', version: 1, sealed: [], due: [t.org] }],
    }));
    const hub = addressesHub(t);
    hub.take(PROGRAM_REC);
    memberKey(t.store, t.org);
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(found.addresses.sealed.program.size).toBe(0);
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual([{ id: PROGRAM_REC, status: 'unreadable' }]);
    expect(hub.puts).toEqual([]);
  });

  it('writes nothing for a plain member, who cannot open the records', async () => {
    const { t, answer } = await orgWorld({ member: true });
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({
      ...answer,
      addresses: [{ id: A, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org] }],
    }));
    const hub = addressesHub(t);
    hub.take(A);
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual([]);
    expect(hub.puts).toEqual([]);
  });
});
