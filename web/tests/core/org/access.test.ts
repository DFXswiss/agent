// U-WEB-core-org-access (ADR-1811): the answer of `GET /v1/orgs/{org}/access` read as the hub sends it - every figure
// the hub's, a withheld time null with its reason, a malformed answer `unavailable` - and every page read in turn.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { ACCESS_PAGE, ACCESS_PAGES, accessPage, loadAccess } from '../../../src/core/org/access';
import { HubError } from '../../../src/core/net/signedFetch';
import { FakeClient } from '../tasks/world';

/** The contract's own example of the answer (`contracts/fixtures/api/org-access.response/valid/basic.json`). */
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- a JSON document, read field by field below
const basic: any = JSON.parse(
  readFileSync(resolve(process.cwd(), '../contracts/fixtures/api/org-access.response/valid/basic.json'), 'utf8'),
);

const ORG = basic.org_id;

function context(client: FakeClient) {
  return { client } as never;
}

describe('the accounts and access of the members', () => {
  it('reads the fixture of the contract as the hub sends it', () => {
    const page = accessPage(basic)!;
    expect(page.totals!.access).toEqual({ permanent: 4, passkeys: 2, agents: 2, sessions: 2 });
    expect(page.totals!.devices).toEqual({ org: 1, platform: 3 });
    expect([page.totals!.asOf, page.counting]).toEqual([basic.totals.as_of, false]);
    const [mine, theirs, disabled] = page.members;
    expect(mine!.sessionsUnlisted).toBe(0);
    expect(mine!.passkeys[0]!.sessionList[0]!.expiresAt).toBe('2026-02-04T09:00:00.000Z');
    expect(theirs!.restricted).toEqual(['registered_at', 'times']);
    expect(theirs!.agents[0]).toEqual({
      number: 1,
      kind: 'hosted',
      createdAt: null,
      activatedAt: null,
      lastUsedAt: null,
    });
    expect([disabled!.enabled, disabled!.counts, disabled!.inactive]).toEqual([false, null, null]);
    expect(page.nextAfter).toBeNull();
  });

  it('reads a first page before the first count: no totals, counting', () => {
    const page = accessPage({ ...basic, totals: null, counting: true })!;
    expect([page.totals, page.counting]).toEqual([null, true]);
  });

  it.each([
    ['totals without their figures', { ...basic, totals: { ...basic.totals, access: null } }],
    ['totals without their time', { ...basic, totals: { ...basic.totals, as_of: '' } }],
    ['a negative count', { ...basic, totals: { ...basic.totals, devices: { org: -1, platform: 0 } } }],
    ['no state of the count', { ...basic, counting: 'yes' }],
    ['no count of the unlisted sessions', { ...basic, members: [{ ...basic.members[0], sessions_unlisted: -1 }] }],
    ['a cursor that is no text', { ...basic, next_after: 5 }],
    [
      'an unknown agent kind',
      { ...basic, members: [{ ...basic.members[1], agents: [{ ...basic.members[1]!.agents[0], kind: 'x' }] }] },
    ],
    ['an unknown restriction', { ...basic, members: [{ ...basic.members[1], restricted: ['all'] }] }],
    ['counts that are no object', { ...basic, members: [{ ...basic.members[0], counts: 3 }] }],
    [
      'a session that is no object',
      {
        ...basic,
        members: [{ ...basic.members[0], passkeys: [{ ...basic.members[0]!.passkeys[0], session_list: [1] }] }],
      },
    ],
    ['a role that is unknown', { ...basic, members: [{ ...basic.members[0], role: 'owner' }] }],
    ['an own mark that is no truth value', { ...basic, members: [{ ...basic.members[0], own: 'yes' }] }],
    ['an enabled mark that is no truth value', { ...basic, members: [{ ...basic.members[0], enabled: 1 }] }],
    [
      'a passkey with a count that is no count',
      { ...basic, members: [{ ...basic.members[0], passkeys: [{ ...basic.members[0]!.passkeys[0], sessions: -1 }] }] },
    ],
    ['passkeys that are no list', { ...basic, members: [{ ...basic.members[0], passkeys: {} }] }],
    ['agent pairings that are no list', { ...basic, members: [{ ...basic.members[0], agents: null }] }],
    [
      'a passkey with a time that is no text',
      {
        ...basic,
        members: [{ ...basic.members[0], passkeys: [{ ...basic.members[0]!.passkeys[0], last_used_at: 5 }] }],
      },
    ],
    [
      'an agent pairing of a known kind with a time that is no text',
      { ...basic, members: [{ ...basic.members[0], agents: [{ ...basic.members[0]!.agents[0], activated_at: '' }] }] },
    ],
    ['a time that is empty', { ...basic, members: [{ ...basic.members[0], joined_at: '' }] }],
    ['no time of joining', { ...basic, members: [{ ...basic.members[0], joined_at: null }] }],
  ])('refuses an answer with %s', (_name, body) => {
    expect(accessPage(body)).toBeNull();
  });

  it('reads every page in turn and keeps the totals of the first', async () => {
    const client = new FakeClient();
    const [mine, theirs] = basic.members;
    client.on(`GET /v1/orgs/${ORG}/access`, (_body, target) =>
      String(target).includes('after=')
        ? { ...basic, members: [theirs], next_after: null, totals: null, counting: false }
        : { ...basic, members: [mine], next_after: mine!.user_id, counting: true },
    );
    const found = await loadAccess(context(client), ORG);
    expect([...found.members.keys()]).toEqual([mine!.user_id, theirs!.user_id]);
    expect([found.totals!.access.permanent, found.counting, found.truncated]).toEqual([4, true, false]);
    expect(client.calls.map((call) => call.target)).toEqual([
      `/v1/orgs/${ORG}/access?limit=${ACCESS_PAGE}`,
      `/v1/orgs/${ORG}/access?limit=${ACCESS_PAGE}&after=${mine!.user_id}`,
    ]);
  });

  it('stops after the most pages and says the list is cut', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/orgs/${ORG}/access`, () => ({ ...basic, next_after: basic.members[0]!.user_id }));
    const found = await loadAccess(context(client), ORG);
    expect(found.truncated).toBe(true);
    expect(client.calls).toHaveLength(ACCESS_PAGES);
  });

  it('answers a malformed page with unavailable and passes the refusal of the hub on', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/orgs/${ORG}/access`, () => ({ members: null }));
    await expect(loadAccess(context(client), ORG)).rejects.toEqual(new HubError('unavailable', 200));
    await expect(loadAccess(context(new FakeClient()), ORG)).rejects.toMatchObject({ code: 'not_found' });
  });
});
