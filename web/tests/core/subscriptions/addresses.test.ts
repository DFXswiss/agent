// U-WEB-subscription-addresses (owner order of 2026-12-23, ADR-1892 section 6c as amended on 2026-12-23): the e-mail
// address of a subscription travels sealed in its record, one sealed address per organization whose members may see a
// row of it, sealed with that organization's member key. The client that opened the record writes it - the owner's for
// a person's record (`own_addresses` of the list), an admin's for an organization's (`addresses` of the organization's
// list with `records=sealed`, from the same answer, no read per record) - for every organization the hub names due or
// whose stored address opens to another one, one request per record, only while the load is still the newest. Every
// request names the record version of the load; a stale one is refused and the page loads again. A verified record that
// names no address ends the stored ones; a record that did not open is never written. Every address is invented
// (example.com).
import { describe, expect, it } from 'vitest';
import { openAddress } from '../../../src/core/crypto/subaddress';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  addressEntries,
  addressWrites,
  isAddress,
  ownProgramAddress,
  PROFILE_CLAIM,
  programAddress,
  tokenAddress,
  writeAddresses,
} from '../../../src/core/subscriptions/addresses';
import { loadOrgSubscriptions, syncOrgAddresses } from '../../../src/core/subscriptions/orgs';
import {
  listSubscriptions,
  syncOwnAddresses,
  type SubscriptionRow,
} from '../../../src/core/subscriptions/subscriptions';
import { sealed } from '../github/identity-hub';
import { actor } from '../log/world';
import { memberKey, sealedAddress } from '../../ui/addresses-world';
import { D, GONE, orgWorld } from '../credentials/org-hub';
import { A, B, C } from '../credentials/sub-hub';
import { credWorld, type CredWorld, seed } from '../credentials/world';

const OTHER_ORG = '0190f000-0000-7000-8000-0000000000e9';
const PERSON_REC = '0190f000-0000-7000-8000-0000000000a1';
const PROGRAM_REC = '0190f000-0000-7000-8000-0000000000a7';

/** How a record of the organization's second program differs from one whose address its admin writes. */
interface ProgramCase {
  readonly owner?: string;
  readonly kind?: string;
  readonly outsider?: boolean;
  readonly epoch?: number;
  readonly body?: unknown;
}

/** Every branch of `programAddress` and of `sealedOf` that leaves a record of the second program out. */
const PROGRAM_CASES: [string, ProgramCase][] = [
  ['another organization owns it', { owner: OTHER_ORG }],
  ['it is of another kind', { kind: 'claude_subscription' }],
  ['its author is no reader of the key', { outsider: true }],
  ['the admin holds no key of its epoch', { epoch: 2 }],
  ['its body is no object', { body: 'no object' }],
  ['its token names no address', { body: { token: 'sk-not-a-jwt' } }],
];

/** An access token as the provider issues it: a JWT whose payload carries `claims` (its signature is not read). */
function jwt(claims: Record<string, unknown>): string {
  const part = (value: unknown) =>
    btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${part({ alg: 'RS256', typ: 'JWT' })}.${part({ exp: 1_900_000_000, ...claims })}.c2lnbmF0dXJl`;
}

/** The writes the fake hub took (`PUT /v1/subscriptions/{id}/addresses`), by record. */
function addressesHub(t: CredWorld) {
  type Item = { org_id: string; epoch: number; sealed: string | null };
  const puts: { id: string; version: number; addresses: Item[] }[] = [];
  const route = (id: string) => `PUT /v1/subscriptions/${id}/addresses`;
  const take = (id: string) =>
    t.client.on(route(id), (body) => {
      const sent = body as { version: number; addresses: Item[] };
      puts.push({ id, version: sent.version, addresses: sent.addresses });
      return { written: sent.addresses.length };
    });
  return { puts, take };
}

/** The outcome of `writeAddresses` that wrote `written` records and met no stale version. */
const wrote = (written: number) => ({ written, stale: false });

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
    const id = (record.header as { id: string }).id;
    t.client.on('GET /v1/me/credentials/openai_subscription', () => ({ record }));
    const found = await ownProgramAddress(t.context);
    expect(found).toEqual({ id, email: 'own-gpt@example.com' });
    expect(programAddress(found, id)).toEqual({ status: 'found', email: 'own-gpt@example.com' });
    // read again at the next call: nothing is kept
    await ownProgramAddress(t.context);
    expect(t.client.of('GET /v1/me/credentials/openai_subscription')).toHaveLength(2);
    // a token that names no address, a read that fails, no record
    expect(programAddress({ id, email: null }, id)).toEqual({ status: 'missing', reason: 'program' });
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('unavailable', 503);
    });
    expect(await ownProgramAddress(t.context)).toBe('unopened');
    expect(programAddress('unopened', id)).toEqual({ status: 'missing', reason: 'unopened' });
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('not_found', 404);
    });
    expect(await ownProgramAddress(t.context)).toBeNull();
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
      // a record that names no address and holds none stored: nothing to end
      { id: D, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org] },
    ]);
    const opened = new Map<string, string | null>([
      [A, 'same@example.com'],
      [B, 'new@example.com'],
      [C, 'seat@example.com'],
      [D, null],
    ]);
    expect(await addressWrites(t.store.getState(), entries, opened)).toEqual([
      { id: B, version: 4, email: 'new@example.com', orgs: [t.org] },
      { id: C, version: 2, email: 'seat@example.com', orgs: [t.org] },
    ]);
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
    const writes = await addressWrites(t.store.getState(), entries, new Map([[A, null]]));
    expect(writes).toEqual([{ id: A, version: 5, email: null, orgs: [t.org] }]);
    const hub = addressesHub(t);
    hub.take(A);
    expect(await writeAddresses(t.context, writes, () => true)).toEqual(wrote(1));
    expect(hub.puts).toEqual([{ id: A, version: 5, addresses: [{ org_id: t.org, epoch, sealed: null }] }]);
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
      { id: A, version: 1, email: 'a-seat@example.com', orgs: [t.org] },
      { id: B, version: 7, email: 'b-seat@example.com', orgs: [t.org] },
    ];
    expect(await writeAddresses(t.context, writes, () => true)).toEqual({ written: 1, stale: true });
    expect(hub.puts.map((put) => [put.id, put.version])).toEqual([[B, 7]]);
  });

  it('seals each write with the current member key, one request per record, only while the load is live', async () => {
    const t = await credWorld();
    const { epoch, key } = memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(A);
    hub.take(B);
    const writes = [
      { id: A, version: 1, email: 'a-seat@example.com', orgs: [t.org] },
      { id: B, version: 1, email: 'b-seat@example.com', orgs: [t.org] },
    ];
    expect(await writeAddresses(t.context, writes, () => true)).toEqual(wrote(2));
    expect(hub.puts.map((put) => put.id)).toEqual([A, B]);
    for (const [index, put] of hub.puts.entries()) {
      expect(put.addresses.map((item) => [item.org_id, item.epoch])).toEqual([[t.org, epoch]]);
      // the address only inside the ciphertext, bound to its organization, epoch and record
      expect(JSON.stringify(put.addresses)).not.toContain('example.com');
      expect(await openAddress(key, { orgId: t.org, epoch, recordId: put.id }, put.addresses[0]!.sealed)).toBe(
        writes[index]!.email,
      );
    }
    // a load that is no longer the newest writes nothing more
    let live = true;
    const stopping = () => {
      const now = live;
      live = false;
      return now;
    };
    expect(await writeAddresses(t.context, writes, stopping)).toEqual(wrote(1));
    expect(hub.puts).toHaveLength(3);
    // a refused write leaves the rows saying why; the next one goes on
    t.client.on(`PUT /v1/subscriptions/${A}/addresses`, () => {
      throw new HubError('forbidden', 403);
    });
    expect(await writeAddresses(t.context, writes, () => true)).toEqual(wrote(1));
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
    expect(await syncOwnAddresses(t.context, list, [own(PERSON_REC, 'mine@example.com')], () => true)).toEqual(
      wrote(2),
    );
    expect(hub.puts.map((put) => put.id)).toEqual([PERSON_REC, programId]);
    // a list without entries writes nothing and reads no record
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
    const reads = t.client.of('GET /v1/me/credentials/openai_subscription').length;
    expect(await syncOwnAddresses(t.context, await listSubscriptions(t.context), [], () => true)).toEqual(wrote(0));
    expect(t.client.of('GET /v1/me/credentials/openai_subscription')).toHaveLength(reads);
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
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual(wrote(4));
    // ONE read of the list with every record sealed as stored, no read per record (finding 18 of pull request 2260)
    expect(t.client.of(`GET /v1/orgs/${t.org}/subscriptions`).map((call) => call.target)).toEqual([
      `/v1/orgs/${t.org}/subscriptions?records=sealed`,
    ]);
    expect(reads).toEqual([]);
    // C does not open with the organization's key and GONE has no record: nothing written for them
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
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual(wrote(1));
    // A's record names another address than the stored one; B's names the stored one
    expect(hub.puts.map((put) => put.id)).toEqual([A]);
    const put = hub.puts[0]!;
    expect(await openAddress(member, { orgId: t.org, epoch, recordId: A }, put.addresses[0]!.sealed)).toBe(
      'tessa@example.com',
    );
  });

  it.each(PROGRAM_CASES)("writes no address of the organization's program record when %s", async (_, change) => {
    const { t, key, answer } = await orgWorld();
    const program = await sealed(t, {
      id: PROGRAM_REC,
      owner: change.owner ?? t.org,
      kind: change.kind ?? 'openai_subscription',
      epoch: change.epoch ?? 1,
      body: 'body' in change ? change.body : { token: jwt({ [PROFILE_CLAIM]: { email: 'org-gpt@example.com' } }) },
      ...(change.outsider === true && { author: await actor('program-outsider') }),
      key,
    });
    t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({
      ...answer,
      program_records: [{ kind: 'openai_subscription', record: program }],
      addresses: [{ id: PROGRAM_REC, kind: 'openai_subscription', version: 1, sealed: [], due: [t.org] }],
    }));
    const hub = addressesHub(t);
    hub.take(PROGRAM_REC);
    // the member key is held: only the record decides that nothing is written
    memberKey(t.store, t.org);
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual(wrote(0));
    expect(hub.puts).toEqual([]);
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
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual(wrote(0));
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
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual(wrote(0));
    expect(hub.puts).toEqual([]);
  });
});
