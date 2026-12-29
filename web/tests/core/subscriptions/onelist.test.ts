// U-WEB-subscriptions (PR-3381): the one list of subscriptions of both providers as the browser reads it. The hub is
// asked with `list=one`; a hub before that form refuses the parameter, is asked once more without it and its answer of
// before is mapped to the new shape - the organization's records of the second provider, the user's own login of it,
// the source of its figures, a read and a removal by its ID. A hub that serves the one list is never asked twice, and
// every other refusal is passed on.
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putKnown } from '../../../src/core/subscriptions/newer';
import {
  asked,
  asOne,
  LOGOUT,
  NEED_LOADING,
  needIn,
  type Only,
  orgList,
  OWN_LIST,
  ownList,
  ownSources,
  readById,
  removeById,
  SAME_LOGIN,
  sealedRecords,
  writeById,
  writePrimary,
} from '../../../src/core/subscriptions/onelist';
import type { RequestsContext } from '../../../src/core/requests/client';
import { FakeClient } from '../tasks/world';

const OWN = 'GET /v1/me/subscriptions';
const ORG = 'GET /v1/orgs/o/subscriptions';
const BY_KIND = '/v1/me/credentials/openai_subscription';
const CREDENTIALS = 'GET /v1/me/credentials';
const FIRST = { id: 'a', primary: true, version: 1, reading: null };
const TS = '2026-12-27T08:00:00.000Z';
const record = (id: string) => ({ header: { id, owner: 'u', version: 3, ts: TS }, ct: 'x', sig: 'y' });

/** `GET /v1/me/credentials` with the time the hub stored the user's own login of the second provider. */
const stored = (updated_at: unknown, kind = 'openai_subscription') => ({
  credentials: [{ kind, version: 3, epoch: 1, updated_at }],
});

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
    expect(await asked(now.context, '/v1/x')).toEqual({ body: 1, one: true });
    expect(now.targets()).toEqual(['/v1/x?list=one']);
    const older = hub({ 'GET /v1/x': 1 });
    expect(await asked(older.context, '/v1/x')).toEqual({ body: 1, one: false });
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
    const own = { [`GET ${BY_KIND}`]: { record: record('p') }, [CREDENTIALS]: stored('2026-12-27T09:00:00.000Z') };
    const found = await ownList(hub({ ...routes, ...own }).context);
    expect(found).toEqual({
      subscriptions: [
        {
          id: 'p',
          kind: 'openai_subscription',
          provider: 'openai',
          primary: true,
          version: 3,
          updated_at: '2026-12-27T09:00:00.000Z',
          // what the older hub does not say of it
          reading: null,
          need: null,
          // what is still to be read is never "nothing needed", and its limits have no route by its ID
          need_code: NEED_LOADING,
          by_kind: true,
        },
        FIRST,
      ],
      own_addresses: [],
      older: true,
    });
    expect(await ownList(hub(routes).context)).toEqual({ ...routes[OWN], older: true });
    // a malformed answer is passed on as it is, for its reader to refuse
    for (const wrong of [null, { subscriptions: 'x' }]) {
      const { context, targets } = hub({ [OWN]: wrong });
      expect(await ownList(context)).toBe(wrong);
      expect(targets()).toHaveLength(2);
    }
  });
});

/** Four records in the order of the one list: the newest change first, then the ID descending. */
const TIMES: Readonly<Record<string, string>> = { d: '12', c: '11', b: '11', a: '10' };
const changed = (id: string) => ({ id, updated_at: `2026-12-27T${TIMES[id]!}:00:00.000Z` });
const ids = (body: unknown) => (body as { subscriptions: { id: string }[] }).subscriptions.map((row) => row.id);

describe('the order of both providers of an older hub', () => {
  it.each(['d', 'c', 'b', 'a'])("puts the user's login %s where its last change belongs", async (id) => {
    const first = Object.keys(TIMES).filter((other) => other !== id);
    const own = { [`GET ${BY_KIND}`]: { record: record(id) }, [CREDENTIALS]: stored(changed(id).updated_at) };
    const routes = { [OWN]: { subscriptions: first.map(changed) }, ...own };
    expect(ids(await ownList(hub(routes).context))).toEqual(['d', 'c', 'b', 'a']);
  });

  const signedAt = (id: string, hour: string) => {
    const sealed = record(id);
    return { ...sealed, header: { ...sealed.header, ts: `2026-12-27T${hour}:00:00.000Z` } };
  };

  // the record stored last was signed first, whichever provider's it is
  it.each([
    ['first', 'user'],
    ['second', 'user'],
    ['first', 'organization'],
    ['second', 'organization'],
  ])("puts a record of the %s provider stored late by the hub's time (%s)", async (late, owner) => {
    const [first, second] = late === 'first' ? ['d', 'b'] : ['b', 'd'];
    const sealed = signedAt(second!, late === 'first' ? '13' : '09');
    const subscriptions = [changed(first!), changed('a')];
    const item = { ...changed(second!), kind: 'openai_subscription', record: sealed };
    const own = { [`GET ${BY_KIND}`]: { record: sealed }, [CREDENTIALS]: stored(changed(second!).updated_at) };
    const found =
      owner === 'user'
        ? await ownList(hub({ [OWN]: { subscriptions }, ...own }).context)
        : await orgList(hub({ [ORG]: { subscriptions, program_records: [item] } }).context, 'o');
    expect(ids(found)).toEqual(['d', 'b', 'a']);
  });

  it('puts a row without a time, and then one that is no row, behind every other one', async () => {
    const subscriptions = ['x', { id: 'a' }, changed('d')];
    const own = { [`GET ${BY_KIND}`]: { record: record('c') }, [CREDENTIALS]: stored(changed('c').updated_at) };
    const found = await ownList(hub({ [OWN]: { subscriptions }, ...own }).context);
    expect(ids(found)).toEqual(['d', 'c', 'a', undefined]);
  });

  it('puts the own login by the time it was signed when the hub names no other, and never loses the list', async () => {
    const subscriptions = [changed('d'), changed('a')];
    const time = changed('d').updated_at;
    const unnamed = [new HubError('unavailable', 503), null, { credentials: [] }, stored(null), stored(time, 'github')];
    for (const named of unnamed) {
      const own = { [`GET ${BY_KIND}`]: { record: signedAt('p', '11') }, [CREDENTIALS]: named };
      expect(ids(await ownList(hub({ [OWN]: { subscriptions }, ...own }).context))).toEqual(['d', 'p', 'a']);
    }
  });

  it("mixes an organization's records, its primary one not before the others", async () => {
    const second = (id: string) => ({
      ...changed(id),
      kind: 'openai_subscription',
      primary: id === 'a',
      record: record(id),
    });
    const answer = { subscriptions: ['d', 'b'].map(changed), program_records: ['a', 'c'].map(second) };
    expect(ids(await orgList(hub({ [ORG]: answer }).context, 'o'))).toEqual(['d', 'c', 'b', 'a']);
  });

  it('loses none of 200 records of each provider, in either form of the hub', async () => {
    const at = (n: number, ms: number) => new Date(Date.parse(TS) + n * 1000 + ms).toISOString();
    const rows = (kind: string, ms: number) =>
      Array.from({ length: 200 }, (_, n) => ({ id: `${kind}-${n}`, kind, primary: false, updated_at: at(n, ms) }));
    const first = rows('claude_subscription', 0);
    const second = rows('openai_subscription', 500);
    const sealedOf = (found: readonly { id: string }[]) => found.map(({ id }) => ({ id, record: record(id) }));
    const every = [...first, ...second].sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1));
    const older = {
      subscriptions: first,
      records: sealedOf(first),
      program_records: second.map((row) => ({ ...row, record: record(row.id) })),
    };
    const now = { subscriptions: every, records: sealedOf(every) };
    for (const world of [hub({ [ORG]: now }, false), hub({ [ORG]: older })]) {
      const found = (await orgList(world.context, 'o')) as Record<string, unknown>;
      expect(ids(found)).toEqual(every.map((row) => row.id));
      expect(sealedRecords(found).size).toBe(400);
    }
  });
});

describe('what the own login of the second provider needs at an older hub', () => {
  const FIGURES = 'GET /v1/me/subscriptions/summary';
  const NEED = { cause: 'provider_refused', blocker: 'manual', since: TS };
  const figures = (row: object) => ({ general: { subscriptions: ['x', { key: 'p', ...row }] }, fable: null });
  const own = async (answer: unknown) => {
    const { context, client } = hub({ [FIGURES]: answer });
    const found = (await needIn(context, 'p', () => true)) as { need?: unknown; need_code?: string };
    expect(client.of(FIGURES)).toHaveLength(1);
    return [found.need, found.need_code];
  };

  it('is what its figures name', async () => {
    expect(await own(figures({ source: 'program', program: { need: NEED } }))).toEqual([NEED, undefined]);
    expect(await own(figures({ source: 'program', program: { need: null } }))).toEqual([null, undefined]);
    // another record's need is not its
    expect(await own(figures({ key: 'q', source: 'program', program: { need: NEED } }))).toEqual([null, undefined]);
  });

  it('is not known while the figures cannot be read', async () => {
    expect(await own(new HubError('rate_limited', 429))).toEqual([undefined, 'rate_limited']);
    for (const wrong of [null, { general: null }, { general: { subscriptions: 'x' } }])
      expect(await own(wrong)).toEqual([undefined, 'unavailable']);
  });

  it('is not asked for again once nobody waits for it', async () => {
    const { context, client } = hub({ [FIGURES]: { order: { id: 'o' } } });
    let waits = true;
    const found = needIn(context, 'p', () => waits);
    await vi.waitFor(() => expect(client.of(FIGURES).length).toBeGreaterThan(1));
    waits = false;
    expect(await found).toEqual({ need_code: 'unavailable' });
    const asks = client.of(FIGURES).length;
    await new Promise((resolve) => setTimeout(resolve, 600));
    expect(client.of(FIGURES)).toHaveLength(asks);
  });

  it('is never asked for by the list itself', async () => {
    const routes = { [OWN]: { subscriptions: [FIRST] }, [`GET ${BY_KIND}`]: { record: record('p') } };
    for (const older of [true, false]) {
      const { context, client } = hub(routes, older);
      await ownList(context);
      expect(client.of(FIGURES)).toEqual([]);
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
    const found = (await orgList(context, 'o')) as Record<string, unknown> & { subscriptions: { id?: string }[] };
    const row = (id: string) => found.subscriptions.find((item) => item.id === id);
    const path = '/v1/orgs/o/subscriptions?records=sealed';
    expect(targets()).toEqual([`${path}&list=one`, path]);
    expect(found.subscriptions).toHaveLength(4);
    expect(row('p')).toMatchObject({ provider: 'openai', primary: false, reading: { r: 1 } });
    expect(row('p')).not.toHaveProperty('record');
    expect(row('q')).toMatchObject({ provider: 'openai', primary: true, reading: null });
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

describe('a write at a hub of any age', () => {
  const PATH = '/v1/x';
  const [ID, KIND] = ['/v1/subscriptions/p', '/v1/me/credentials/k'];
  const compared = { id: 'o', version: 2, sig: 'z' };
  const put = { record: 'r', expected_version: 1, expected_sig: 's', compared, same_login: true };
  /** A hub that knows the fields of a write but `unknown`. */
  const knowing = (unknown: readonly string[]) => {
    const client = new FakeClient();
    client.on(`PUT ${PATH}`, (body) => {
      if (unknown.some((field) => field in (body as object)))
        throw new HubError('request_invalid', 400, { pointers: [''] });
      return 'stored';
    });
    const sent = () => client.calls.map((call) => Object.keys(call.body as object));
    return { client, context: { client } as unknown as RequestsContext, sent };
  };

  it.each([
    [[], 1, []],
    [['compared'], 2, ['compared']],
    [['compared', 'same_login'], 3, ['compared', 'same_login']],
  ] as const)('leaves out only what the hub does not know (%j)', async (unknown, asks, left) => {
    const { context, sent } = knowing(unknown);
    expect(await putKnown(context, PATH, put)).toBe('stored');
    expect(sent()).toHaveLength(asks);
    expect(sent().at(-1)).toEqual(Object.keys(put).filter((field) => !(left as readonly string[]).includes(field)));
  });

  it.each([
    [SAME_LOGIN, [], 1, ['compared', 'expected_sig', 'same_login']],
    [SAME_LOGIN, ['same_login'], 2, ['compared', 'expected_sig']],
    [SAME_LOGIN, ['same_login', 'compared'], 3, ['expected_sig']],
    [LOGOUT, [], 1, ['compared', 'expected_sig', 'logout']],
    [LOGOUT, ['logout'], 2, ['compared', 'expected_sig']],
    [LOGOUT, ['logout', 'same_login', 'compared'], 3, ['expected_sig']],
  ] as const)('by the ID says %j and compares what the hub knows, without %j', async (said, unknown, asks, known) => {
    const client = new FakeClient();
    client.on('PUT /v1/subscriptions/p', (body) => {
      if ((unknown as readonly string[]).some((field) => field in (body as object)))
        throw new HubError('request_invalid', 400, { pointers: [''] });
      return {};
    });
    const context = { client } as unknown as RequestsContext;
    await writeById(context, 'p', { record: 'r' }, { version: 1, sig: 's', compared }, said);
    expect(client.calls).toHaveLength(asks);
    expect(Object.keys(client.calls.at(-1)!.body as object).sort()).toEqual([...known, 'record'].sort());
  });

  it.each([
    [[], 1, ['expected_sig', 'logout']],
    [['logout'], 2, ['expected_sig']],
  ] as const)('is told that the own login ended, where it knows the word (%j)', async (unknown, asks, known) => {
    const client = new FakeClient();
    client.on('PUT /v1/me/credentials/claude_subscription', (body) => {
      if (unknown.some((field) => field in (body as object)))
        throw new HubError('request_invalid', 400, { pointers: [''] });
      return {};
    });
    const context = { client } as unknown as RequestsContext;
    await writePrimary(context, 'claude_subscription', { record: 'r' }, 's', LOGOUT);
    expect(client.calls).toHaveLength(asks);
    expect(Object.keys(client.calls.at(-1)!.body as object).sort()).toEqual([...known, 'record'].sort());
  });

  const seen: Only = { version: 1, sig: 's' };
  const written = { record: 'r', expected_version: 1 };
  type Write = (context: RequestsContext) => Promise<void>;
  const guarded: [string, string, Write, number][] = [
    ['the ID with every field', ID, (at) => writeById(at, 'p', written, { ...seen, compared }, SAME_LOGIN), 3],
    ['the ID with the signature alone', ID, (at) => writeById(at, 'p', written, seen), 1],
    ['the ID for a logout', ID, (at) => writeById(at, 'p', written, seen, LOGOUT), 2],
    ['the kind for the words', KIND, (at) => writePrimary(at, 'k', written, 's', SAME_LOGIN), 2],
    ['the kind for a logout', KIND, (at) => writePrimary(at, 'k', written, 's', LOGOUT), 2],
  ];
  it.each(guarded)('never replaces a record created again meanwhile: by %s', async (_what, path, write, asks) => {
    // the hub knows none of the fields; after its first refusal the record is another login of the same version
    let held = { version: 1, record: 'opened' };
    const client = new FakeClient();
    client.on(`PUT ${path}`, (body) => {
      const sent = body as { record: string; expected_version: number };
      if (['expected_sig', 'compared', 'same_login', 'logout'].some((field) => field in sent)) {
        held = { version: 1, record: 'created again' };
        throw new HubError('request_invalid', 400, { pointers: [''] });
      }
      if (sent.expected_version === held.version) held = { version: 2, record: sent.record };
      return {};
    });
    const context = { client } as unknown as RequestsContext;
    await expect(write(context)).rejects.toMatchObject({ code: 'signature_hub_outdated' });
    expect(held).toEqual({ version: 1, record: 'created again' });
    expect(client.calls.map((call) => (call.body as { expected_sig?: string }).expected_sig)).toEqual(
      Array(asks).fill('s'),
    );
  });

  it('is asked once without such a field, and every other refusal stands', async () => {
    const plain = knowing(['compared', 'expected_sig']);
    await putKnown(plain.context, PATH, { record: 'r', expected_version: 1 });
    expect(plain.sent()).toHaveLength(1);
    // a write that names no signature replaces no stored record: its refusal is the hub's own
    const first = knowing(['record']);
    await expect(putKnown(first.context, PATH, { record: 'r', expected_version: 0 })).rejects.toMatchObject({
      code: 'request_invalid',
    });
    const errors = [
      new HubError('version_conflict', 409),
      new HubError('request_invalid', 400),
      new HubError('request_invalid', 400, { pointers: ['/record'] }),
      new HubError('request_invalid', 400, { pointers: ['', '/record'] }),
      new TypeError('offline'),
    ];
    for (const error of errors) {
      const { client, context, sent } = knowing([]);
      client.on(`PUT ${PATH}`, () => {
        throw error;
      });
      await expect(putKnown(context, PATH, put)).rejects.toBe(error);
      expect(sent()).toHaveLength(1);
    }
  });
});

describe('a subscription by its ID', () => {
  const gone = new HubError('not_found', 404);
  const path = '/v1/subscriptions/p';
  const stored = { [`GET ${path}`]: gone, [`DELETE ${path}`]: gone, [`DELETE ${BY_KIND}`]: {} };

  it("is read by its kind where an older hub does not serve the second provider's by its ID, and not removed", async () => {
    const { context, client } = hub({ ...stored, [`GET ${BY_KIND}`]: { record: record('p') } });
    expect(await readById(context, 'p', true)).toEqual({ owner_id: 'u', primary: true, record: record('p') });
    // that hub removes whatever login is there, also one that replaced this one meanwhile: it is never asked to
    await expect(removeById(context, 'p', true)).rejects.toMatchObject({ code: 'removal_hub_outdated' });
    expect(client.of(`DELETE ${BY_KIND}`)).toHaveLength(0);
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

  it('is removed once it is gone, also while it was compared with another record', async () => {
    const { context, targets } = hub(stored);
    await removeById(context, 'p', false, { version: 1, sig: 's', compared: { id: 'o', version: 2, sig: 'z' } });
    expect(targets()).toEqual([`${path}?version=1&sig=s&compared_id=o&compared_version=2&compared_sig=z`]);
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
