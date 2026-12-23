// U-WEB-subscription-addresses (owner order of 2026-12-23, ADR-1892 amendment of 2026-12-23): the e-mail address of a
// subscription sealed for the organization's members (`subscription.address`). An admin's browser opens the
// organization's records with its key and writes the address of each one that has none yet - one request, events the
// hub's own check takes, the address only inside the ciphertext -; the owner of a shared record writes it into the
// organizations its use names and, as the operator, those its pool reaches; a reader takes it only from an author who
// may open the record (an admin for the organization's, the owner for a person's, the operator for the pool's), the
// newest one first; a member of another organization holds none of it. Every address is invented (example.com).
import { describe, expect, it } from 'vitest';
import { parseJson } from '../../../src/core/encoding/json';
import { checkEventHub, openCheckedEvent } from '../../../src/core/log/events';
import { AGENT, ORG as ORG_SCOPE, type OrgState } from '../../../src/core/log/state';
import type { PlatformState } from '../../../src/core/log/platform';
import { keyRing } from '../../../src/core/org/batch';
import type { Store } from '../../../src/core/store';
import type { EventEntry } from '../../../src/core/store/slices/events';
import {
  ADDRESS_KIND,
  addressIn,
  addressWrites,
  findAddress,
  isAddress,
  knownOrgs,
  loadAddresses,
  orgAddressesMissing,
  ownProgramRecord,
  PROFILE_CLAIM,
  tokenAddress,
  trustedAuthor,
  writeAddresses,
  writerOf,
} from '../../../src/core/subscriptions/addresses';
import { HubError } from '../../../src/core/net/signedFetch';
import { syncOrgAddresses } from '../../../src/core/subscriptions/orgs';
import { syncAddresses } from '../../../src/ui/subscriptions/addressBook';
import { sealed } from '../github/identity-hub';
import { D, GONE, orgWorld } from '../credentials/org-hub';
import { A, B, C } from '../credentials/sub-hub';
import { credWorld, type CredWorld, seed } from '../credentials/world';
import { actor } from '../log/world';

const OTHER_ORG = '0190f000-0000-7000-8000-0000000000e9';
const PERSON_REC = '0190f000-0000-7000-8000-0000000000a1';

/** A verified address event of `org` as the reader stores it. */
function entry(org: string, seq: number, ref: string, author: string, body: unknown): EventEntry {
  return {
    org,
    scopeId: org,
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `a${seq}`, kind: ADDRESS_KIND } },
    status: 'verified',
    code: null,
    header: { id: `a${seq}`, kind: ADDRESS_KIND, ref, author },
    body,
  };
}

function put(store: Store, org: string, entries: readonly EventEntry[]): void {
  store.update('events', (state) => {
    const next = new Map(state[org]?.entries ?? new Map<number, EventEntry>());
    for (const item of entries) next.set(item.scopeSeq, item);
    return { ...state, [org]: { entries: next } };
  });
}

/** The world with a POST /v1/events that keeps every event, checked as the hub checks it, and reads them into the
 *  store as the reader does (`openCheckedEvent`). */
function eventsHub(t: CredWorld) {
  const posted: unknown[] = [];
  t.client.on('POST /v1/events', async (body) => {
    const events = (body as { events: { event: unknown }[] }).events.map((item) => item.event);
    const results = [];
    for (const event of events) {
      await checkEventHub(event, t.world.log!, t.clock.now, null, null);
      posted.push(event);
      results.push({ scope_id: t.org, scope_seq: posted.length });
    }
    return { results };
  });
  const read = async () => {
    const key = (epoch: number) => keyRing(t.store, t.org)(ORG_SCOPE, t.org, epoch)!;
    const entries = await Promise.all(
      posted.map(async (event, index) => {
        const header = (event as { header: { epoch: number } }).header;
        const { checked, plaintext } = await openCheckedEvent(event, t.world.log!, key(header.epoch));
        return { ...entry(t.org, index + 1, '', '', null), header: checked.header, body: parseJson(plaintext) };
      }),
    );
    put(t.store, t.org, entries);
    return entries;
  };
  return { posted, read };
}

const PROGRAM_REC = '0190f000-0000-7000-8000-0000000000a7';
const KAS_REC = '0190f000-0000-7000-8000-0000000000a8';

/** An access token as the provider issues it: a JWT whose payload carries `claims` (its signature is not read). */
function jwt(claims: Record<string, unknown>): string {
  const part = (value: unknown) =>
    btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${part({ alg: 'RS256', typ: 'JWT' })}.${part({ exp: 1_900_000_000, ...claims })}.c2lnbmF0dXJl`;
}

/** `GET /v1/orgs/{org}/subscriptions` as the hub answers it, with `records` (every record sealed as stored) when the
 *  query asks `records=sealed`. */
function withSealed(t: CredWorld, subs: { rows: Map<string, { record: unknown }> }, answer: Record<string, unknown>) {
  t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, (_body, target) =>
    target.includes('records=sealed')
      ? {
          ...answer,
          records: [...subs.rows.entries()].map(([id, row]) => ({ id, record: row.record })),
        }
      : answer,
  );
}

describe('the address of a subscription sealed for the members', () => {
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
    expect(tokenAddress(undefined)).toBeNull();
  });

  it("publishes the owner's own login of the second program into every organization it opens", async () => {
    const t = await credWorld();
    eventsHub(t);
    const record = await seed(t, 'openai_subscription', {
      token: jwt({ [PROFILE_CLAIM]: { email: 'own-gpt@example.com' } }),
      account_id: 'acct-2',
      kind: 'oauth_login',
      refresh_token: 'refresh-not-real',
      expires_at: '2026-12-30T00:00:00.000Z',
    });
    t.client.on('GET /v1/me/credentials/openai_subscription', () => ({ record }));
    const own = await ownProgramRecord(t.context);
    expect(own).toEqual({
      key: (record.header as { id: string }).id,
      email: 'own-gpt@example.com',
      use: 'own',
    });
    // used by the owner's own sessions in every organization: published into each one the owner opens
    expect(addressWrites(t.store.getState(), [own!], [])).toEqual([
      { org: t.org, ref: own!.key, email: 'own-gpt@example.com' },
    ]);
    // none without a record
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      throw new HubError('not_found', 404);
    });
    expect(await ownProgramRecord(t.context)).toBeNull();
  });

  it('takes only an address in the form of the record', () => {
    expect(isAddress('team-one@example.com')).toBe(true);
    expect(isAddress('a.long+tag@mail.team.example.com')).toBe(true);
    expect(isAddress('team-one.example.com')).toBe(false);
    expect(isAddress('team@example.com\nx@example.com')).toBe(false);
    expect(isAddress(`${'x'.repeat(65)}@example.com`)).toBe(false);
    expect(isAddress(null)).toBe(false);
  });

  it("is written by an admin for every one of the organization's records that has none, once, in fixed requests", async () => {
    const { t, hub: subs, key, answer } = await orgWorld();
    // the organization's login of the second program, sealed under its key: its access token names the account
    const program = await sealed(t, {
      id: PROGRAM_REC,
      owner: t.org,
      kind: 'openai_subscription',
      body: { token: jwt({ [PROFILE_CLAIM]: { email: 'org-gpt@example.com' } }), account_id: 'acct-1' },
      key,
    });
    withSealed(t, subs, { ...answer, program_records: [{ kind: 'openai_subscription', record: program }] });
    const hub = eventsHub(t);
    expect(await syncOrgAddresses(t.context, t.org)).toBe(4);
    // a fixed number of requests whatever the number of records: one list with the sealed records, the key's wraps,
    // one write - never one read per record
    expect(t.client.of(`GET /v1/orgs/${t.org}/subscriptions`).map((call) => call.target)).toEqual([
      `/v1/orgs/${t.org}/subscriptions?records=sealed`,
    ]);
    expect(t.client.calls.filter((call) => call.target.startsWith('/v1/subscriptions/'))).toHaveLength(0);
    // C does not open with the organization's key and GONE is gone: no address of them
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    const entries = await hub.read();
    expect(entries.map((item) => [item.header!.ref, item.body])).toEqual([
      [PROGRAM_REC, { email: 'org-gpt@example.com' }],
      [A, { email: 'tessa@example.com' }],
      [B, { email: 'team@example.com' }],
      [D, { email: 'team@example.com' }],
    ]);
    // the address is only inside the ciphertext: the hub sees kind, ref and author
    expect(JSON.stringify(hub.posted)).not.toContain('example.com');
    expect(findAddress(t.store.getState(), A, t.org)).toBe('tessa@example.com');
    expect(findAddress(t.store.getState(), C, t.org)).toBeNull();
    // the next pass finds nothing missing but the two that never open
    expect(orgAddressesMissing(t.store.getState(), t.org, [A, B, C, D, GONE, PROGRAM_REC])).toEqual([C, GONE]);
    const reads = t.client.calls.length;
    expect(await syncOrgAddresses(t.context, t.org)).toBe(0);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    expect(t.client.calls.length).toBeGreaterThan(reads);
  });

  it("leaves the organization's KAS login in program_records out: no missing address, no read of the wraps", async () => {
    const { t, hub: subs, key, answer } = await orgWorld();
    // the organization's KAS login (ADR-418 as amended on 2026-12-23) beside its program login in `program_records`
    const kas = await sealed(t, {
      id: KAS_REC,
      owner: t.org,
      kind: 'kas',
      body: { login: 'w0000009', password: 'made-up-kas-password-9' },
      key,
    });
    withSealed(t, subs, { ...answer, subscriptions: [], program_records: [{ kind: 'kas', record: kas }] });
    eventsHub(t);
    expect(await syncOrgAddresses(t.context, t.org)).toBe(0);
    // its ID never counts as a missing address, so the key's wraps are not read for it and nothing is written
    expect(t.client.calls.filter((call) => call.target.startsWith('/v1/wraps'))).toEqual([]);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    expect(findAddress(t.store.getState(), KAS_REC, t.org)).toBeNull();
  });

  it('writes nothing for a plain member, who cannot open the records', async () => {
    const { t, hub: subs, answer } = await orgWorld({ member: true });
    withSealed(t, subs, answer);
    eventsHub(t);
    expect(await syncOrgAddresses(t.context, t.org)).toBe(0);
    expect(orgAddressesMissing(t.store.getState(), t.org, [A])).toEqual([]);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it("takes an organization's address only from an admin, the newest first", async () => {
    const { t } = await orgWorld();
    const bob = await actor('addr-bob');
    await t.world.admitUser(t.me, bob, 'member');
    const { setLog } = await import('../../../src/core/store/slices/orgs');
    setLog(t.store, t.org, t.world.log!);
    put(t.store, t.org, [
      entry(t.org, 1, A, t.me.id, { email: 'first@example.com' }),
      entry(t.org, 2, A, t.me.id, { email: 'second@example.com' }),
      // a member who is no admin cannot rename it; a body out of its contract is no address
      entry(t.org, 3, A, bob.id, { email: 'not-trusted@example.com' }),
      entry(t.org, 4, A, t.me.id, { email: 'second@example.com', name: 'x' }),
      entry(t.org, 5, A, t.me.id, { email: 'no address' }),
    ]);
    const state = t.store.getState();
    expect(addressIn(state, t.org, A, { kind: 'admins', org: t.org })).toBe('second@example.com');
    expect(findAddress(state, A, t.org)).toBe('second@example.com');
    // a person's share: only its owner - the admin's word is the NEWER one and still does not count
    put(t.store, t.org, [
      entry(t.org, 6, PERSON_REC, bob.id, { email: 'bobs@example.com' }),
      entry(t.org, 7, PERSON_REC, t.me.id, { email: 'by-admin@example.com' }),
    ]);
    expect(findAddress(t.store.getState(), PERSON_REC, bob.id)).toBe('bobs@example.com');
    expect(findAddress(t.store.getState(), PERSON_REC, 'someone-else')).toBeNull();
    // no event of an organization the reader is no member of: a member of another organization reads nothing of it
    expect(findAddress(t.store.getState(), A, OTHER_ORG)).toBeNull();
    put(t.store, OTHER_ORG, [entry(OTHER_ORG, 1, A, t.me.id, { email: 'elsewhere@example.com' })]);
    expect(findAddress(t.store.getState(), PERSON_REC, null)).toBeNull();
  });

  it("never takes an organization's address from the scope of another organization", async () => {
    const { t } = await orgWorld();
    // the reader opens t.org only: an event filed under OTHER_ORG names nothing of t.org's subscription, also when its
    // author is t.org's admin, and an organization's subscription is looked up in its own scope only
    put(t.store, OTHER_ORG, [entry(OTHER_ORG, 1, A, t.me.id, { email: 'elsewhere@example.com' })]);
    expect(findAddress(t.store.getState(), A, t.org)).toBeNull();
    expect(addressIn(t.store.getState(), OTHER_ORG, A, { kind: 'admins', org: t.org })).toBeNull();
    put(t.store, t.org, [entry(t.org, 1, A, t.me.id, { email: 'here@example.com' })]);
    expect(findAddress(t.store.getState(), A, t.org)).toBe('here@example.com');
  });

  it("takes a person's address from the owner's agent, never from another's agent", async () => {
    const { t } = await orgWorld();
    const owner = 'owner-user';
    const own = 'owner-agent';
    const foreign = 'foreign-agent';
    const log = {
      principals: new Map([
        [own, { kind: AGENT, parent: owner }],
        [foreign, { kind: AGENT, parent: 'someone-else' }],
      ]),
      acting: (principal: string) => (principal === own ? owner : principal === foreign ? 'someone-else' : principal),
      isAdmin: (principal: string) => principal === t.me.id,
    } as unknown as OrgState;
    expect(trustedAuthor(own, { kind: 'person', id: owner }, log, null)).toBe(true);
    expect(trustedAuthor(foreign, { kind: 'person', id: owner }, log, null)).toBe(false);
    expect(trustedAuthor(owner, { kind: 'person', id: owner }, log, null)).toBe(true);
    // the owner's agent is no admin of the organization: it never names an organization's subscription
    expect(trustedAuthor(own, { kind: 'admins', org: t.org }, log, null)).toBe(false);
  });

  it('keeps the trusted address through a flood of newer events of other authors', async () => {
    const { t } = await orgWorld();
    const bob = await actor('addr-flood');
    await t.world.admitUser(t.me, bob, 'member');
    const { setLog } = await import('../../../src/core/store/slices/orgs');
    setLog(t.store, t.org, t.world.log!);
    // the admin's address, then 2000 newer ones of a member who may not write it (an older hub took them): ignored
    const flood = Array.from({ length: 2000 }, (_, index) =>
      entry(t.org, index + 2, A, bob.id, { email: `flood-${index}@example.com` }),
    );
    put(t.store, t.org, [entry(t.org, 1, A, t.me.id, { email: 'admin-set@example.com' }), ...flood]);
    expect(findAddress(t.store.getState(), A, t.org)).toBe('admin-set@example.com');
  });

  it('tells an organization from a person by the organizations the reader knows', async () => {
    const { t } = await orgWorld();
    const known = knownOrgs(t.store.getState());
    expect(known).toContain(t.org);
    // an organization the reader knows (also one it cannot open) is an organization, never a person (D9)
    expect(writerOf(t.org, known)).toEqual({ kind: 'admins', org: t.org });
    expect(writerOf('0190f000-0000-7000-8000-0000000000b9', known)).toEqual({
      kind: 'person',
      id: '0190f000-0000-7000-8000-0000000000b9',
    });
  });

  it('keeps a failed read failed: the organization is named, not taken as read', async () => {
    const { t } = await orgWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await loadAddresses(t.context, [t.org])).toEqual([t.org]);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, next_before: null, head: 0 }));
    expect(await loadAddresses(t.context, [t.org])).toEqual([]);
  });

  it("takes a pool's address only from a holder of the platform role operator", async () => {
    const { t } = await orgWorld();
    const log = t.world.log!.state;
    const operator = { hasRole: (user: string, role: string) => user === t.me.id && role === 'operator' };
    const platform = operator as unknown as PlatformState;
    expect(writerOf(null, [t.org])).toEqual({ kind: 'operators' });
    expect(writerOf(t.org, [t.org])).toEqual({ kind: 'admins', org: t.org });
    expect(writerOf('person', [t.org])).toEqual({ kind: 'person', id: 'person' });
    expect(trustedAuthor(t.me.id, { kind: 'operators' }, log, platform)).toBe(true);
    expect(trustedAuthor(t.me.id, { kind: 'operators' }, log, null)).toBe(false);
    expect(trustedAuthor('nobody', { kind: 'operators' }, log, platform)).toBe(false);
    expect(trustedAuthor(t.me.id, { kind: 'admins', org: t.org }, null, platform)).toBe(false);
  });

  it('is written by the owner wherever a row of the record is visible to members, only when it changed', async () => {
    const { t } = await orgWorld();
    const records = [
      { key: A, email: 'mine@example.com', use: { pool: false, orgs: [t.org, OTHER_ORG] } },
      { key: B, email: 'pooled@example.com', use: { pool: true, orgs: [] } },
      // the own sessions' record serves the owner's sessions in every organization: visible in each one it opens
      { key: C, email: 'own@example.com', use: 'own' as const },
      // one without an address, and one only to look at (no use: only the owner sees it), are written nowhere
      { key: D, email: null, use: { pool: false, orgs: [t.org] } },
      { key: GONE, email: 'unknown@example.com', use: null },
      { key: PERSON_REC, email: 'look@example.com', use: { pool: false, orgs: [] } },
    ];
    // OTHER_ORG is no organization the owner opens
    expect(addressWrites(t.store.getState(), records, [t.org])).toEqual([
      { org: t.org, ref: A, email: 'mine@example.com' },
      { org: t.org, ref: B, email: 'pooled@example.com' },
      { org: t.org, ref: C, email: 'own@example.com' },
    ]);
    expect(addressWrites(t.store.getState(), records, [])).toEqual([
      { org: t.org, ref: A, email: 'mine@example.com' },
      { org: t.org, ref: C, email: 'own@example.com' },
    ]);
    const hub = eventsHub(t);
    expect(await writeAddresses(t.context, t.org, addressWrites(t.store.getState(), records, [t.org]))).toBe(3);
    await hub.read();
    expect(addressWrites(t.store.getState(), records, [t.org])).toEqual([]);
    // a new address of the record is written again
    const changed = [{ ...records[0]!, email: 'renamed@example.com' }];
    expect(addressWrites(t.store.getState(), changed, [])).toEqual([
      { org: t.org, ref: A, email: 'renamed@example.com' },
    ]);
  });

  it("writes after a load of the page: the owner's shared records always, the admin's organization once a sign-in", async () => {
    const { t, hub: subs, answer } = await orgWorld();
    withSealed(t, subs, answer);
    const hub = eventsHub(t);
    // the address read finds no event yet (the hub answers an empty page)
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const own = {
      key: PERSON_REC,
      provider: 'claude',
      source: 'record' as const,
      primary: false,
      name: 'Mine',
      note: null,
      email: 'mine@example.com',
      status: 'logged_in' as const,
      code: null,
      use: { pool: false, orgs: [t.org] },
      state: null,
      reading: null,
      changedAt: null,
      need: null,
      mailbox: false,
    };
    await syncAddresses(t.context, [own]);
    // one request for the own record, one for the organization's three records that open
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
    expect(hub.posted).toHaveLength(4);
    await syncAddresses(t.context, [own]);
    // the admin part ran this sign-in already; the own record is written only once it changed - the reader has not
    // read the writes into the store in this test, so the own one is written again, never the organization's
    expect(t.client.of('POST /v1/events')).toHaveLength(3);
  });

  it('sends at most fifty events a request and refuses an address out of form', async () => {
    const { t } = await orgWorld();
    eventsHub(t);
    const many = Array.from({ length: 101 }, (_, index) => ({
      org: t.org,
      ref: `0190f000-0000-7000-8000-${String(index).padStart(12, '0')}`,
      email: `n${index}@example.com`,
    }));
    expect(await writeAddresses(t.context, t.org, many)).toBe(101);
    expect(t.client.of('POST /v1/events').map((call) => (call.body as { events: unknown[] }).events.length)).toEqual([
      50, 50, 1,
    ]);
    await expect(writeAddresses(t.context, t.org, [{ org: t.org, ref: A, email: 'bad' }])).rejects.toThrow();
  });
});
