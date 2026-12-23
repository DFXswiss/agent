// U-WEB-subscription-addresses (ADR-1892 section 6b): the e-mail address of a subscription sealed for the
// organization's members (`subscription.address`), as a reader takes it: only from an author who may open the record
// (an admin for the organization's, the owner for a person's, the operator for the pool's), the newest one first; a
// member of another organization holds none of it; the address of the second program from the claims of its access
// token. No client writes the kind (ADR-1892 section 6b, the stop of the writes; `subscriptions-overview.test.tsx`).
// Every address is invented (example.com).
import { describe, expect, it } from 'vitest';
import { AGENT, type OrgState } from '../../../src/core/log/state';
import type { PlatformState } from '../../../src/core/log/platform';
import type { Store } from '../../../src/core/store';
import type { EventEntry } from '../../../src/core/store/slices/events';
import {
  ADDRESS_KIND,
  addressIn,
  findAddress,
  isAddress,
  knownOrgs,
  loadAddresses,
  PROFILE_CLAIM,
  tokenAddress,
  trustedAuthor,
  writerOf,
} from '../../../src/core/subscriptions/addresses';
import { HubError } from '../../../src/core/net/signedFetch';
import { orgWorld } from '../credentials/org-hub';
import { A } from '../credentials/sub-hub';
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

/** An access token as the provider issues it: a JWT whose payload carries `claims` (its signature is not read). */
function jwt(claims: Record<string, unknown>): string {
  const part = (value: unknown) =>
    btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${part({ alg: 'RS256', typ: 'JWT' })}.${part({ exp: 1_900_000_000, ...claims })}.c2lnbmF0dXJl`;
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
});
