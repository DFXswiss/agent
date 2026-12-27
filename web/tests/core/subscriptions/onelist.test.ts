// U-WEB-subscriptions (PR-3381): the one list of subscriptions of both providers as the browser reads it. The hub is
// asked with `list=one`; a hub before that form refuses the parameter, is asked once more without it and its answer of
// before is mapped to the new shape - the organization's records of the second provider, the user's own login of it,
// the source of its figures, a read and a removal by its ID. A hub that serves the one list is never asked twice, and
// every other refusal is passed on.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  asked,
  asOne,
  orgList,
  OWN_LIST,
  ownList,
  ownSources,
  readById,
  removeById,
  sealedRecords,
} from '../../../src/core/subscriptions/onelist';
import type { RequestsContext } from '../../../src/core/requests/client';
import { FakeClient } from '../tasks/world';

const OWN = 'GET /v1/me/subscriptions';
const ORG = 'GET /v1/orgs/o/subscriptions';
const BY_KIND = '/v1/me/credentials/openai_subscription';
const FIRST = { id: 'a', primary: true, version: 1, reading: null };
const TS = '2026-12-27T08:00:00.000Z';
const record = (id: string) => ({ header: { id, owner: 'u', version: 3, ts: TS }, ct: 'x', sig: 'y' });

/** A hub that answers `routes`; `older`: it refuses the parameter of the one list as the hub does an unknown one. */
function hub(routes: Record<string, unknown>, older = true) {
  const client = new FakeClient();
  for (const [route, answer] of Object.entries(routes))
    client.on(route, (_body, target) => {
      if (older && target.includes('list=one')) throw new HubError('request_invalid', 400);
      if (answer instanceof Error) throw answer;
      return answer;
    });
  const targets = () => client.calls.map((call) => call.target);
  return { client, context: { client } as unknown as RequestsContext, targets };
}

describe('the question for the one list', () => {
  it('adds its parameter to a path with and without a query', () => {
    expect([asOne('/v1/x'), asOne('/v1/x?a=1')]).toEqual(['/v1/x?list=one', '/v1/x?a=1&list=one']);
  });

  it('is asked once at a hub that knows it, and a second time only after the refusal of an older one', async () => {
    const now = hub({ 'GET /v1/x': 1 }, false);
    expect(await asked(now.context, '/v1/x')).toEqual({ body: 1, path: '/v1/x?list=one', one: true });
    expect(now.targets()).toEqual(['/v1/x?list=one']);
    const older = hub({ 'GET /v1/x': 1 });
    expect(await asked(older.context, '/v1/x')).toEqual({ body: 1, path: '/v1/x', one: false });
    expect(older.targets()).toEqual(['/v1/x?list=one', '/v1/x']);
  });

  it('passes every other refusal on', async () => {
    for (const error of [
      new HubError('rate_limited', 429),
      new HubError('request_invalid', 400, { pointers: ['/shared'] }),
      new TypeError('offline'),
    ]) {
      const { context, targets } = hub({ 'GET /v1/x': error }, false);
      await expect(asked(context, '/v1/x')).rejects.toBe(error);
      expect(targets()).toHaveLength(1);
    }
  });
});

describe("the user's own list", () => {
  it('is the answer of a hub that knows the one list', async () => {
    const body = { subscriptions: [FIRST] };
    const { context, targets } = hub({ [OWN]: body }, false);
    expect(await ownList(context)).toBe(body);
    expect(targets()).toEqual([`${OWN_LIST}&list=one`]);
  });

  it('of an older hub holds the login of the second provider as a row, and only when there is one', async () => {
    const routes = { [OWN]: { subscriptions: [FIRST], own_addresses: [] } };
    const found = await ownList(hub({ ...routes, [`GET ${BY_KIND}`]: { record: record('p') } }).context);
    expect(found).toEqual({
      subscriptions: [
        FIRST,
        {
          id: 'p',
          kind: 'openai_subscription',
          provider: 'openai',
          primary: true,
          version: 3,
          updated_at: TS,
          // what the older hub does not say of it
          reading: null,
          need: null,
        },
      ],
      own_addresses: [],
    });
    expect(await ownList(hub(routes).context)).toEqual(routes[OWN]);
    // a malformed answer is passed on as it is, for its reader to refuse
    for (const wrong of [null, { subscriptions: 'x' }]) {
      const { context, targets } = hub({ [OWN]: wrong });
      expect(await ownList(context)).toBe(wrong);
      expect(targets()).toHaveLength(2);
    }
  });
});

describe("an organization's list", () => {
  it('of an older hub joins the second provider and leaves the KAS login out', async () => {
    const second = { kind: 'openai_subscription', record: record('p'), id: 'p', primary: false, reading: { r: 1 } };
    const { context, targets } = hub({
      [ORG]: {
        subscriptions: [FIRST],
        records: [{ id: 'a', record: record('a') }],
        program_records: [
          second,
          // before the further ones the hub named the primary one alone, by its record
          { kind: 'openai_subscription', record: record('q') },
          { kind: 'kas', record: record('k') },
          { kind: 'openai_subscription', record: { header: 'x' } },
          'x',
        ],
      },
    });
    const found = (await orgList(context, 'o')) as Record<string, unknown> & { subscriptions: unknown[] };
    const path = '/v1/orgs/o/subscriptions?records=sealed';
    expect(targets()).toEqual([`${path}&list=one`, path]);
    expect(found.subscriptions).toHaveLength(4);
    expect(found.subscriptions[1]).toMatchObject({ id: 'p', provider: 'openai', primary: false, reading: { r: 1 } });
    expect(found.subscriptions[1]).not.toHaveProperty('record');
    expect(found.subscriptions[2]).toMatchObject({ id: 'q', provider: 'openai', primary: true, reading: null });
    // a record without its header has no ID, so nothing reads it
    expect([...sealedRecords(found)]).toEqual([
      ['a', record('a')],
      ['p', record('p')],
      ['q', record('q')],
    ]);
  });

  it('is taken as it is from a hub that knows the one list, and from an older one without further arrays', async () => {
    const body = { subscriptions: [FIRST] };
    expect(await orgList(hub({ [ORG]: body }, false).context, 'o')).toBe(body);
    expect(await orgList(hub({ [ORG]: body }).context, 'o')).toEqual({ ...body, records: [] });
    for (const wrong of [null, {}]) expect(await orgList(hub({ [ORG]: wrong }).context, 'o')).toBe(wrong);
    expect(sealedRecords({}).size).toBe(0);
  });
});

describe('the figures of an older hub', () => {
  it("name the user's own login of the second provider as the record it is", () => {
    const own = { key: 'p', source: 'program', provider: 'openai', program: { need: null }, state: 'usable' };
    const other = { key: 'a', source: 'record' };
    expect(ownSources({ at: TS, general: { subscriptions: [other, own, 'x'], total: 1 }, fable: null })).toEqual({
      at: TS,
      general: {
        subscriptions: [other, { key: 'p', source: 'record', provider: 'openai', state: 'usable' }, 'x'],
        total: 1,
      },
      fable: null,
    });
    // malformed parts stay as they are, for the parser to refuse
    expect(ownSources('x')).toBe('x');
    expect(ownSources({ general: { subscriptions: 'x' }, fable: 7 })).toEqual({
      general: { subscriptions: 'x' },
      fable: 7,
    });
  });
});

describe('a subscription by its ID', () => {
  const gone = new HubError('not_found', 404);
  const path = '/v1/subscriptions/p';
  const stored = { [`GET ${path}`]: gone, [`DELETE ${path}`]: gone, [`DELETE ${BY_KIND}`]: {} };

  it("is read and removed by its kind where an older hub does not serve the second provider's by its ID", async () => {
    const { context, client } = hub({ ...stored, [`GET ${BY_KIND}`]: { record: record('p') } });
    expect(await readById(context, 'p', true)).toEqual({ owner_id: 'u', primary: true, record: record('p') });
    await removeById(context, 'p', true);
    expect(client.of(`DELETE ${BY_KIND}`)).toHaveLength(1);
  });

  it('is gone when that login is another one or none, and of the first provider at once', async () => {
    const routes = [{ [`GET ${BY_KIND}`]: { record: record('other') } }, {}];
    for (const more of routes) {
      const { context, client } = hub({ ...stored, ...more });
      await expect(readById(context, 'p', true)).rejects.toBe(gone);
      await removeById(context, 'p', true);
      // the login of another ID is never removed instead
      expect(client.of(`DELETE ${BY_KIND}`)).toHaveLength(0);
    }
    const { context, targets } = hub(stored);
    await expect(readById(context, 'p', false)).rejects.toBe(gone);
    await removeById(context, 'p', false);
    expect(targets()).toEqual([path, path]);
  });

  it('is answered by a hub that serves it, and another refusal is passed on', async () => {
    const answer = { owner_id: 'u', primary: false, record: record('p') };
    const { context, targets } = hub({ [`GET ${path}`]: answer, [`DELETE ${path}`]: {} });
    expect(await readById(context, 'p', true)).toBe(answer);
    await removeById(context, 'p', true);
    expect(targets()).toEqual([path, path]);
    const refused = new HubError('forbidden', 403);
    const other = hub({ [`GET ${path}`]: refused, [`DELETE ${path}`]: refused });
    await expect(readById(other.context, 'p', true)).rejects.toBe(refused);
    await expect(removeById(other.context, 'p', true)).rejects.toBe(refused);
  });
});
