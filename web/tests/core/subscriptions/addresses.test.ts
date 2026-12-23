// U-WEB-subscription-addresses (owner order of 2026-12-23, ADR-1892 section 6c as amended on 2026-12-23): the e-mail
// address of a subscription travels sealed in its record, one sealed address per organization whose members may see a
// row of it, sealed with that organization's member key. The client that opened the record writes it - the owner's for
// a person's record (`own_addresses` of the list), an admin's for an organization's (`addresses` of the organization's
// list with `records=sealed`, from the same answer, no read per record) - for every organization the hub names due or
// whose stored address opens to another one, one request per record, only while the load is still the newest. Every
// address is invented (example.com).
import { describe, expect, it } from 'vitest';
import { openAddress } from '../../../src/core/crypto/subaddress';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  addressEntries,
  type AddressOutcome,
  addressWrites,
  isAddress,
  MAX_WRITE,
  ownProgramAddress,
  PROFILE_CLAIM,
  programAddress,
  reloadAfter,
  tokenAddress,
  writeAddresses,
} from '../../../src/core/subscriptions/addresses';
import { loadOrgSubscriptions, syncOrgAddresses } from '../../../src/core/subscriptions/orgs';
import {
  listSubscriptions,
  syncOwnAddresses,
  type SubscriptionRow,
} from '../../../src/core/subscriptions/subscriptions';
import { orgEntry } from '../../../src/core/store/slices/orgs';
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
  /** The record verifies and opens but names no address: its stored address ends (`sealed` null). */
  readonly ends?: boolean;
}

/** Every branch of `programAddress` and of `sealedOf` that writes no address of a record of the second program. */
const PROGRAM_CASES: [string, ProgramCase][] = [
  ['another organization owns it', { owner: OTHER_ORG }],
  ['it is of another kind', { kind: 'claude_subscription' }],
  ['its author is no reader of the key', { outsider: true }],
  ['the admin holds no key of its epoch', { epoch: 2 }],
  ['its body is no object', { body: 'no object' }],
  ['its token names no address', { body: { token: 'sk-not-a-jwt' }, ends: true }],
];

/** An access token as the provider issues it: a JWT whose payload carries `claims` (its signature is not read). */
function jwt(claims: Record<string, unknown>): string {
  const part = (value: unknown) =>
    btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${part({ alg: 'RS256', typ: 'JWT' })}.${part({ exp: 1_900_000_000, ...claims })}.c2lnbmF0dXJl`;
}

/** One address of a write as the browser sends it. */
interface SentAddress {
  readonly org_id: string;
  readonly epoch: number;
  readonly sealed: string | null;
}

/** The writes the fake hub took (`PUT /v1/subscriptions/{id}/addresses`), by record, with the version each named. */
function addressesHub(t: CredWorld) {
  const puts: { id: string; version: number; addresses: SentAddress[] }[] = [];
  const route = (id: string) => `PUT /v1/subscriptions/${id}/addresses`;
  const take = (id: string) =>
    t.client.on(route(id), (body) => {
      const { version, addresses: sent } = body as { version: number; addresses: SentAddress[] };
      puts.push({ id, version, addresses: sent });
      return { written: sent.length, unchanged: 0 };
    });
  return { puts, take };
}

/** The status of each record's outcome, by record. */
const statuses = (outcomes: readonly AddressOutcome[]) =>
  Object.fromEntries(outcomes.map((outcome) => [outcome.id, outcome.status]));

/** An entry of the writer as the hub names it, at version 1 unless named. */
const entry = (id: string, sealed: unknown[], due: unknown[], version = 1, kind = 'claude_subscription') => ({
  id,
  kind,
  version,
  sealed,
  due,
});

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
        entry(A, [sealedOne, { org_id: 7 }], [OTHER_ORG, 3], 4),
        { ...entry(B, [], []), sealed: 'none' },
        // an entry without the record's version cannot be written: it is left out
        { id: C, kind: 'claude_subscription', sealed: [], due: [OTHER_ORG] },
        entry(D, [], [OTHER_ORG], 0),
        'x',
      ]),
    ).toEqual([
      {
        id: A,
        kind: 'claude_subscription',
        version: 4,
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
    const ended = await sealedAddress(t.store, t.org, D, 'former@example.com');
    const entries = addressEntries([
      // stored and the same: nothing to write
      entry(A, [current.sealed], []),
      // stored, but the record names another address now
      entry(B, [stale.sealed], [], 3),
      // missing (or cleared by a login, or of an older epoch): due; one organization whose key the browser lacks
      entry(C, [], [t.org, OTHER_ORG]),
      // a verified record that names no address ends the stored one (finding 3 of the second review of pull request
      // 2312): written `absent`, never left standing
      entry(D, [ended.sealed], []),
      // a record that did not open (a failed read, a record that does not verify) is written nothing
      entry(GONE, [], [t.org]),
    ]);
    const opened = new Map<string, string | null>([
      [A, 'same@example.com'],
      [B, 'new@example.com'],
      [C, 'seat@example.com'],
      [D, null],
    ]);
    const { writes, outcomes } = await addressWrites(t.store.getState(), entries, opened);
    expect(writes).toEqual([
      { id: B, version: 3, email: 'new@example.com', orgs: [t.org] },
      { id: C, version: 1, email: 'seat@example.com', orgs: [t.org] },
      { id: D, version: 1, email: null, orgs: [t.org] },
    ]);
    expect(outcomes).toEqual([
      { id: C, status: 'unwritable' },
      { id: GONE, status: 'unreadable' },
    ]);
  });

  it('ends the stored address of a record that names none with `sealed` null under the current epoch', async () => {
    const t = await credWorld();
    const { epoch } = memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(D);
    const outcomes = await writeAddresses(t.context, [{ id: D, version: 5, email: null, orgs: [t.org] }], () => true);
    expect(outcomes).toEqual([{ id: D, status: 'written' }]);
    expect(hub.puts).toEqual([{ id: D, version: 5, addresses: [{ org_id: t.org, epoch, sealed: null }] }]);
  });

  it('names a newer version stale, which loads the page again, and a refusal with its code', async () => {
    const t = await credWorld();
    memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(C);
    // two clients: another one's login stored a newer version between this load and its write (either order of the
    // write and the login is refused by the hub; the tests of the hub prove both)
    t.client.on(`PUT /v1/subscriptions/${A}/addresses`, () => {
      throw new HubError('version_conflict', 409);
    });
    t.client.on(`PUT /v1/subscriptions/${B}/addresses`, () => {
      throw new HubError('forbidden', 403);
    });
    const writes = [A, B, C].map((id) => ({ id, version: 1, email: 'seat@example.com', orgs: [t.org] }));
    const outcomes = await writeAddresses(t.context, writes, () => true);
    expect(outcomes).toEqual([
      { id: A, status: 'stale' },
      { id: B, status: 'failed', code: 'forbidden' },
      { id: C, status: 'written' },
    ]);
    expect(reloadAfter(outcomes)).toBe(true);
    expect(reloadAfter(outcomes.slice(1))).toBe(false);
    // the record after the refused ones is written all the same
    expect(hub.puts.map((put) => put.id)).toEqual([C]);
  });

  it.each([MAX_WRITE, MAX_WRITE + 1, 2 * MAX_WRITE + 1])(
    'writes a record due in %i organizations in requests of at most MAX_WRITE addresses',
    async (count) => {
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
      const outcomes = await writeAddresses(context, [{ id: A, version: 2, email: null, orgs }], () => true);
      expect(outcomes).toEqual([{ id: A, status: 'written' }]);
      const sizes = Array.from({ length: Math.ceil(count / MAX_WRITE) }, (_, index) =>
        Math.min(MAX_WRITE, count - index * MAX_WRITE),
      );
      expect(hub.puts.map((put) => put.addresses.length)).toEqual(sizes);
      expect(hub.puts.flatMap((put) => put.addresses)).toEqual(
        orgs.map((org) => ({ org_id: org, epoch: 3, sealed: null })),
      );
      expect(new Set(hub.puts.map((put) => put.version))).toEqual(new Set([2]));
    },
  );

  it('seals each write with the current member key, one request per record, only while the load is live', async () => {
    const t = await credWorld();
    const { epoch, key } = memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(A);
    hub.take(B);
    const writes = [
      { id: A, version: 2, email: 'a-seat@example.com', orgs: [t.org] },
      { id: B, version: 7, email: 'b-seat@example.com', orgs: [t.org] },
    ];
    expect(statuses(await writeAddresses(t.context, writes, () => true))).toEqual({ [A]: 'written', [B]: 'written' });
    expect(hub.puts.map((put) => [put.id, put.version])).toEqual([
      [A, 2],
      [B, 7],
    ]);
    for (const [index, put] of hub.puts.entries()) {
      expect(put.addresses.map((item) => [item.org_id, item.epoch])).toEqual([[t.org, epoch]]);
      // the address only inside the ciphertext, bound to its organization, epoch and record
      expect(JSON.stringify(put.addresses)).not.toContain('example.com');
      expect(await openAddress(key, { orgId: t.org, epoch, recordId: put.id }, put.addresses[0]!.sealed!)).toBe(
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
        entry(PERSON_REC, [], [t.org], 4),
        entry(programId, [], [t.org], 2, 'openai_subscription'),
        // an own record that did not verify on this page: nothing of it is written
        entry(C, [], [t.org]),
      ],
    }));
    // the member key of the organization the owner is a member of
    memberKey(t.store, t.org);
    const hub = addressesHub(t);
    hub.take(PERSON_REC);
    hub.take(programId);
    hub.take(C);
    const list = await listSubscriptions(t.context);
    const rows = [own(PERSON_REC, 'mine@example.com'), { ...own(C, null), status: 'unverifiable' as const }];
    expect(statuses(await syncOwnAddresses(t.context, list, rows, () => true))).toEqual({
      [PERSON_REC]: 'written',
      [programId]: 'written',
      [C]: 'unreadable',
    });
    expect(hub.puts.map((put) => [put.id, put.version])).toEqual([
      [PERSON_REC, 4],
      [programId, 2],
    ]);
    // a read of the second program's record that fails is never taken for a record that names no address
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('unavailable', 503);
    });
    expect(statuses(await syncOwnAddresses(t.context, list, rows, () => true))).toEqual({
      [PERSON_REC]: 'written',
      [programId]: 'unreadable',
      [C]: 'unreadable',
    });
    expect(hub.puts.filter((put) => put.id === programId)).toHaveLength(1);
    // a list without entries writes nothing and reads no record
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
    const reads = t.client.of('GET /v1/me/credentials/openai_subscription').length;
    expect(await syncOwnAddresses(t.context, await listSubscriptions(t.context), [], () => true)).toEqual([]);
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
    const due = (id: string) => entry(id, [], [t.org], 3);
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
    const outcomes = await syncOrgAddresses(t.context, found, () => true);
    // C does not open with the organization's key and GONE has no record: never written, never taken for a record
    // that names no address
    expect(statuses(outcomes)).toEqual({
      [A]: 'written',
      [B]: 'written',
      [C]: 'unreadable',
      [D]: 'written',
      [GONE]: 'unreadable',
      [PROGRAM_REC]: 'written',
    });
    expect(new Set(hub.puts.map((put) => put.version))).toEqual(new Set([3]));
    // ONE read of the list with every record sealed as stored, no read per record (finding 18 of pull request 2260)
    expect(t.client.of(`GET /v1/orgs/${t.org}/subscriptions`).map((call) => call.target)).toEqual([
      `/v1/orgs/${t.org}/subscriptions?records=sealed`,
    ]);
    expect(reads).toEqual([]);
    expect(hub.puts.map((put) => put.id).sort()).toEqual([A, B, D, PROGRAM_REC].sort());
    const opened = await Promise.all(
      hub.puts.map(async (put) => [
        put.id,
        await openAddress(member, { orgId: t.org, epoch, recordId: put.id }, put.addresses[0]!.sealed!),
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
      addresses: [entry(A, [stale.sealed], []), entry(B, [same.sealed], [])],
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
    expect(await openAddress(member, { orgId: t.org, epoch, recordId: A }, put.addresses[0]!.sealed!)).toBe(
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
      addresses: [entry(PROGRAM_REC, [], [t.org], 1, 'openai_subscription')],
    }));
    const hub = addressesHub(t);
    hub.take(PROGRAM_REC);
    // the member key is held: only the record decides that no address is written
    const { epoch } = memberKey(t.store, t.org);
    const found = await loadOrgSubscriptions(t.context, t.org);
    const outcomes = await syncOrgAddresses(t.context, found, () => true);
    if (change.ends === true) {
      // a verified record that names no address ends the stored one; one that does not verify is never written
      expect(outcomes).toEqual([{ id: PROGRAM_REC, status: 'written' }]);
      expect(hub.puts.map((put) => put.addresses)).toEqual([[{ org_id: t.org, epoch, sealed: null }]]);
    } else {
      expect(outcomes).toEqual([{ id: PROGRAM_REC, status: 'unreadable' }]);
      expect(hub.puts).toEqual([]);
    }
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
      addresses: [entry(PROGRAM_REC, [], [t.org], 1, 'openai_subscription')],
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
      addresses: [entry(A, [], [t.org])],
    }));
    const hub = addressesHub(t);
    hub.take(A);
    const found = await loadOrgSubscriptions(t.context, t.org);
    expect(await syncOrgAddresses(t.context, found, () => true)).toEqual([]);
    expect(hub.puts).toEqual([]);
  });
});
