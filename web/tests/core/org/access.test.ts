// U-WEB-core-org-access (ADR-1811): the answer of `GET /v1/orgs/{org}/access` read as the hub sends it - every figure
// the hub's, a withheld time null with its reason, a malformed answer `unavailable` - for the members a page shows and
// for every one, and the single lists of a member (`GET /v1/orgs/{org}/access/{user}/entries`) page by page.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { accessPage, type EntryKind, loadAccess, readEntries } from '../../../src/core/org/access';
import { ACCESS_PAGE, ACCESS_PAGES, loadEveryAccess } from '../../../src/core/org/access-all';
import { HubError } from '../../../src/core/net/signedFetch';
import { FakeClient } from '../tasks/world';

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- a JSON document, read field by field below
type Json = any;

/** An example of the contract (`contracts/fixtures/api/`). */
const fixture = (name: string): Json =>
  JSON.parse(readFileSync(resolve(process.cwd(), '../contracts/fixtures/api', name), 'utf8'));
const basic = fixture('org-access.response/valid/basic.json');
const figures = fixture('org-access.response/valid/figures-alone.json');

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
    expect(mine!.own).toBe(true);
    expect(theirs!.restricted).toEqual(['registered_at', 'times']);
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
    ['a cursor that is no text', { ...basic, next_after: 5 }],
    ['an unknown restriction', { ...basic, members: [{ ...basic.members[1], restricted: ['all'] }] }],
    ['counts that are no object', { ...basic, members: [{ ...basic.members[0], counts: 3 }] }],
    ['a role that is unknown', { ...basic, members: [{ ...basic.members[0], role: 'owner' }] }],
    ['an own mark that is no truth value', { ...basic, members: [{ ...basic.members[0], own: 'yes' }] }],
    ['an enabled mark that is no truth value', { ...basic, members: [{ ...basic.members[0], enabled: 1 }] }],
    ['a time that is empty', { ...basic, members: [{ ...basic.members[0], joined_at: '' }] }],
    ['no time of joining', { ...basic, members: [{ ...basic.members[0], joined_at: null }] }],
  ])('refuses an answer with %s', (_name, body) => {
    expect(accessPage(body)).toBeNull();
  });

  it('asks for the figures of the members a page shows, and for nothing else of them', async () => {
    const client = new FakeClient();
    const [mine, theirs] = figures.members;
    client.on(`GET /v1/orgs/${ORG}/access`, () => ({ ...figures, members: [mine], next_after: null }));
    const found = await loadAccess(context(client), ORG, [mine!.user_id, theirs!.user_id]);
    // a member the hub does not name is not known, never one without access
    expect([...found.members.keys()]).toEqual([mine!.user_id]);
    expect(found.truncated).toBe(false);
    expect(client.calls.map((call) => call.target)).toEqual([
      `/v1/orgs/${ORG}/access?detail=false&members=${mine!.user_id},${theirs!.user_id}`,
    ]);
  });

  it('reads the figures of every member in turn and keeps the totals of the first page', async () => {
    const client = new FakeClient();
    const [mine, theirs] = basic.members;
    client.on(`GET /v1/orgs/${ORG}/access`, (_body, target) =>
      String(target).includes('after=')
        ? { ...basic, members: [theirs], next_after: null, totals: null, counting: false }
        : { ...basic, members: [mine], next_after: mine!.user_id, counting: true },
    );
    const found = await loadEveryAccess(context(client), ORG);
    expect([...found.members.keys()]).toEqual([mine!.user_id, theirs!.user_id]);
    expect([found.totals!.access.permanent, found.counting, found.truncated]).toEqual([4, true, false]);
    expect(client.calls.map((call) => call.target)).toEqual([
      `/v1/orgs/${ORG}/access?detail=false&limit=${ACCESS_PAGE}`,
      `/v1/orgs/${ORG}/access?detail=false&limit=${ACCESS_PAGE}&after=${mine!.user_id}`,
    ]);
  });

  it('stops after the most pages and says the list is cut', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/orgs/${ORG}/access`, () => ({ ...basic, next_after: basic.members[0]!.user_id }));
    const found = await loadEveryAccess(context(client), ORG);
    expect(found.truncated).toBe(true);
    expect(client.calls).toHaveLength(ACCESS_PAGES);
  });

  it('answers a malformed page with unavailable and passes the refusal of the hub on', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/orgs/${ORG}/access`, () => ({ members: null }));
    await expect(loadAccess(context(client), ORG, ['m'])).rejects.toEqual(new HubError('unavailable', 200));
    await expect(loadAccess(context(new FakeClient()), ORG, ['m'])).rejects.toMatchObject({ code: 'not_found' });
  });
});

describe('the passkeys, agents and sessions of one member', () => {
  const list = (kind: EntryKind) => ({ org: ORG, user: 'u-1', kind });
  const ROUTE = `GET /v1/orgs/${ORG}/access/u-1/entries`;

  it('reads one list at a time with the total of the hub', async () => {
    const client = new FakeClient();
    let answer: unknown = fixture('org-access-entries.response/valid/basic.json');
    client.on(ROUTE, () => answer);
    const passkeys = await readEntries(context(client), list('passkey'), null, 10);
    expect(passkeys).toEqual({
      rows: [
        { kind: 'passkey', number: 11, createdAt: null, lastUsedAt: null, sessions: 3, withheld: true, place: ':0' },
      ],
      nextBefore: 'WzExXQ',
      truncated: false,
      total: 21,
    });
    answer = fixture('org-access-entries.response/valid/agents.json');
    const agents = await readEntries(context(client), list('agent'), 'WzExXQ', 100);
    expect(agents.rows[0]).toMatchObject({ kind: 'agent', agent: 'remote', withheld: false, place: 'WzExXQ:0' });
    answer = fixture('org-access-entries.response/valid/sessions.json');
    const sessions = await readEntries(context(client), list('session'), null, 10);
    expect(sessions.rows[0]).toMatchObject({ kind: 'session', passkey: 2, startedAt: '2026-11-21T12:00:00.000Z' });
    expect(client.calls.map((call) => call.target.split('?')[1])).toEqual([
      'kind=passkey&limit=10',
      'kind=agent&limit=100&before=WzExXQ',
      'kind=session&limit=10',
    ]);
  });

  const withEntry = (body: Json, change: object) => ({ ...body, entries: [{ ...body.entries[0], ...change }] });

  it.each([
    ['no object', 'passkey', () => null],
    ['another list than the one asked for', 'agent', (body: Json) => body],
    ['an unknown restriction', 'passkey', (body: Json) => ({ ...body, restricted: ['all'] })],
    ['entries that are no list', 'passkey', (body: Json) => ({ ...body, entries: {} })],
    ['an entry that is no object', 'passkey', (body: Json) => ({ ...body, entries: [1] })],
    ['a passkey without its sessions', 'passkey', (body: Json) => withEntry(body, { sessions: -1 })],
    ['a time that is no text', 'passkey', (body: Json) => withEntry(body, { last_used_at: 5 })],
    ['an unknown agent kind', 'agent', (body: Json) => ({ ...withEntry(body, { kind: 'x' }), kind: 'agent' })],
    ['a session without its passkey', 'session', (body: Json) => ({ ...body, kind: 'session' })],
    ['a cursor that is no text', 'passkey', (body: Json) => ({ ...body, next_before: 5 })],
  ] as const)('refuses an answer with %s', async (_name, kind, change) => {
    const client = new FakeClient();
    client.on(ROUTE, () => change(fixture('org-access-entries.response/valid/basic.json')));
    await expect(readEntries(context(client), list(kind), null, 10)).rejects.toEqual(new HubError('unavailable', 200));
  });
});
