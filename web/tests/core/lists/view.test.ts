// U-WEB-list-views: the view a list page asks the hub for (contracts/changes/LISTS-VIEWS.md): its parameters, the
// search text as the hub takes it and only in the body of a request, and an older hub that knows no view.
import { describe, expect, it } from 'vitest';
import { loadConfirmations } from '../../../src/core/account/stepConfirmations';
import { loadPasskeys } from '../../../src/core/account/passkeys';
import { loadAccountAudit } from '../../../src/core/agents/activity';
import { type HubView, isNarrowed, readViewed, searchText, TEXT_MAX } from '../../../src/core/lists/view';
import { HubError } from '../../../src/core/net/signedFetch';
import { lacksListPaging } from '../../../src/core/org/pages';
import { readEntries } from '../../../src/core/org/access';
import { listPlatformInvites } from '../../../src/core/platform/invites';
import { listDevices } from '../../../src/core/push/api';
import { loadLogs } from '../../../src/core/wg-settings/productionLogs';

const NEWEST: HubView = { sort: 'newest', text: '', filters: {} };
const OLDEST: HubView = { sort: 'oldest', text: '', filters: {} };

type Hub = (target: string, method: string) => unknown;

/** A client whose hub answers `hub.answer`; `targets` are the addresses asked for, `bodies` those of the searches. */
function clientOf(answer: Hub) {
  const hub = { answer };
  const targets: string[] = [];
  const bodies: unknown[] = [];
  return {
    hub,
    targets,
    bodies,
    request: (method: string, target: string, options?: { body?: unknown }) => {
      targets.push(method === 'GET' ? target : `${method} ${target}`);
      if (method !== 'GET') bodies.push(options?.body);
      try {
        return Promise.resolve(hub.answer(target, method));
      } catch (error) {
        return Promise.reject(error as Error);
      }
    },
  };
}

/** The older hub: it refuses a parameter it does not know, without saying which, and has no search. */
const old =
  (body: unknown, known = ['limit', 'before']): Hub =>
  (target, method) => {
    if (method !== 'GET') throw new HubError('not_found', 404);
    const names = [...new URL(target, 'https://hub.example').searchParams.keys()];
    if (names.some((name) => !known.includes(name))) throw new HubError('request_invalid', 400);
    return body;
  };

const LOGS = { configured: true, released: true, set_by: null, set_at: null, queries: [], next_before: null, total: 0 };

describe('the search text', () => {
  it.each([
    ['  error ', 'error'],
    ['   ', ''],
    ['a\u0000b\n', 'a b'],
    ['x'.repeat(TEXT_MAX + 5), 'x'.repeat(TEXT_MAX)],
    ['😀'.repeat(TEXT_MAX + 1), '😀'.repeat(TEXT_MAX)],
  ])('%j is asked for as %j', (typed, asked) => {
    expect(searchText(typed)).toBe(asked);
  });
});

describe('a view', () => {
  it('narrows the list with a search or a filter, never with the order', () => {
    expect(isNarrowed(OLDEST)).toBe(false);
    expect(isNarrowed({ ...NEWEST, text: 'a' })).toBe(true);
    expect(isNarrowed({ ...NEWEST, filters: { outcome: 'ok' } })).toBe(true);
  });

  it('goes with every read of the four lists, and a read without one names nothing', async () => {
    const filtered: HubView = { sort: 'oldest', text: '', filters: { outcome: 'ok' } };
    const logs = clientOf(() => LOGS);
    expect(await loadLogs({ client: logs } as never, 'w')).not.toHaveProperty('viewed');
    await loadLogs({ client: logs } as never, 'w', null, 50, NEWEST);
    expect(await loadLogs({ client: logs } as never, 'w', 'c', 50, filtered)).toMatchObject({ viewed: true, total: 0 });
    expect(logs.targets).toEqual([
      '/v1/workgroups/w/logs?limit=50',
      '/v1/workgroups/w/logs?sort=newest&limit=50',
      '/v1/workgroups/w/logs?outcome=ok&sort=oldest&before=c&limit=50',
    ]);
    const lists = clientOf(() => ({ invites: [], confirmations: [], rows: [], next_before: null }));
    expect(await listPlatformInvites(lists, null, 100, OLDEST)).toMatchObject({ viewed: true });
    expect(await loadConfirmations(lists, null, 100, NEWEST)).toMatchObject({ viewed: true });
    expect(await loadAccountAudit(lists, 'c', 100, OLDEST)).toMatchObject({ viewed: true });
    expect(lists.targets).toEqual([
      '/v1/platform/invites?sort=oldest&limit=100',
      '/v1/me/step-confirmations?sort=newest&limit=100',
      '/v1/me/audit?limit=100&sort=oldest&before=c',
    ]);
  });
});

describe('the order of the lists of an account and of the access of a member', () => {
  const RESTRICTED = { restricted: ['times'], entries: [], next_before: null, total: 0 };
  const answer = { ...RESTRICTED, kind: 'agent', passkeys: [], subscriptions: [], own: null };
  const list = { org: 'o', user: 'u', kind: 'agent' } as const;

  it('goes with every read of their pages, and a read without one names nothing', async () => {
    const client = clientOf(() => answer);
    const context = { client } as never;
    expect(await loadPasskeys(client, null, 10)).not.toHaveProperty('viewed');
    expect(await loadPasskeys(client, null, 100, NEWEST)).toMatchObject({ viewed: true, total: 0 });
    expect(await loadPasskeys(client, 'c', 100, OLDEST)).toMatchObject({ viewed: true, total: 0 });
    expect(await listDevices(client, 10, null)).not.toHaveProperty('viewed');
    expect(await listDevices(client, 20, 'ab', OLDEST)).toMatchObject({ viewed: true, total: 0 });
    expect(await readEntries(context, list, 'c', 10)).not.toHaveProperty('viewed');
    expect(await readEntries(context, list, 'c', 100, NEWEST)).toMatchObject({ viewed: true, total: 0 });
    const entries = '/v1/orgs/o/access/u/entries?kind=agent';
    expect(client.targets).toEqual([
      '/v1/me/passkeys?limit=10',
      '/v1/me/passkeys?sort=newest&limit=100',
      '/v1/me/passkeys?sort=oldest&before=c&limit=100',
      '/v1/me/push-subscriptions?limit=10',
      '/v1/me/push-subscriptions?limit=20&endpoint_sha256=ab&sort=oldest',
      `${entries}&limit=10&before=c`,
      `${entries}&limit=100&sort=newest&before=c`,
    ]);
  });

  it('is asked of an older hub once: the list then comes as before', async () => {
    const client = clientOf(old(answer, ['limit', 'before', 'endpoint_sha256', 'kind']));
    expect(await loadPasskeys(client, null, 100, OLDEST)).toMatchObject({ viewed: false, total: 0 });
    expect(await listDevices(client, 20, null, OLDEST)).toMatchObject({ viewed: false, total: 0 });
    expect(await readEntries({ client } as never, list, null, 100, NEWEST)).toMatchObject({ viewed: false });
    client.targets.length = 0;
    await loadPasskeys(client, 'c', 100, OLDEST);
    expect(client.targets).toEqual(['/v1/me/passkeys?before=c&limit=100']);
  });
});

describe('a search text', () => {
  const SEARCH: HubView = { sort: 'oldest', text: 'Jane Doe', filters: {} };
  const SEARCHED = 'POST /v1/platform/invites/search';

  it('travels in the body of a request of its own, never in an address', async () => {
    const client = clientOf(() => ({ ...LOGS, invites: [], confirmations: [] }));
    const context = { client } as never;
    await loadLogs(context, 'w', 'c', 50, { ...SEARCH, filters: { outcome: 'ok' } });
    expect(await listPlatformInvites(client, null, 100, SEARCH)).toMatchObject({ viewed: true, nextBefore: null });
    await loadConfirmations(client, null, 100, SEARCH);
    expect(client.targets).toEqual([
      'POST /v1/workgroups/w/logs/search',
      SEARCHED,
      'POST /v1/me/step-confirmations/search',
    ]);
    expect(client.bodies).toEqual([
      { sort: 'oldest', outcome: 'ok', q: 'Jane Doe', before: 'c', limit: 50 },
      { sort: 'oldest', q: 'Jane Doe', limit: 100 },
      { sort: 'oldest', q: 'Jane Doe', limit: 100 },
    ]);
  });

  it('is refused by an older hub, whose whole list is never taken for its hits', async () => {
    const client = clientOf(old({ invites: [], next_before: null }));
    expect(await listPlatformInvites(client, null, 100, SEARCH)).toMatchObject({ viewed: false });
    await listPlatformInvites(client, null, 100, SEARCH);
    const whole = '/v1/platform/invites?limit=100';
    expect(client.targets).toEqual([SEARCHED, whole, whole]);
  });

  it('stands in no address either when the hub is rolled back while the page is open', async () => {
    const client = clientOf(() => ({ invites: [], next_before: 'c' }));
    expect(await listPlatformInvites(client, null, 100, SEARCH)).toMatchObject({ viewed: true });
    client.hub.answer = old({ invites: [], next_before: null });
    // a further page has a cursor of the search: refused, as often as the reader tries again
    for (let tries = 0; tries < 2; tries += 1) {
      await expect(listPlatformInvites(client, 'c', 100, SEARCH)).rejects.toThrow(HubError);
    }
    expect(await listPlatformInvites(client, null, 100, SEARCH)).toMatchObject({ viewed: false });
    expect(client.targets.filter((target) => /jane|doe|q=/i.test(target))).toEqual([]);
    // and the hub that is back again is asked for views by the next client of this page
    client.hub.answer = () => ({ invites: [], next_before: null });
    expect(await listPlatformInvites(clientOf(client.hub.answer), null, 100, SEARCH)).toMatchObject({ viewed: true });
  });

  it('of a list that is not there is passed on, and nothing is remembered of it', async () => {
    const client = clientOf(() => {
      throw new HubError('not_found', 404);
    });
    await expect(listPlatformInvites(client, null, 100, SEARCH)).rejects.toMatchObject({ code: 'not_found' });
    client.hub.answer = () => ({ invites: [], next_before: null });
    expect(await listPlatformInvites(client, null, 100, SEARCH)).toMatchObject({ viewed: true });
  });
});

describe('an older hub', () => {
  it('is read once more without the view, still page by page, and asked for none again', async () => {
    const client = clientOf(old({ invites: [], next_before: 'c' }));
    const page = await listPlatformInvites(client, null, 100, OLDEST);
    expect(page).toMatchObject({ viewed: false, nextBefore: 'c' });
    await listPlatformInvites(client, 'c', 100, OLDEST);
    expect(client.targets).toEqual([
      '/v1/platform/invites?sort=oldest&limit=100',
      '/v1/platform/invites?limit=100',
      '/v1/platform/invites?before=c&limit=100',
    ]);
    // the refusal of a view says nothing of the paging, nor of another list
    expect(lacksListPaging(client)).toBe(false);
    await loadAccountAudit(client, null, 100, OLDEST).catch(() => undefined);
    expect(client.targets.at(-2)).toBe('/v1/me/audit?limit=100&sort=oldest');
  });

  it('that does not page either answers its whole list', async () => {
    const client = clientOf(old({ confirmations: [] }, []));
    expect(await loadConfirmations(client, null, 100, NEWEST)).toMatchObject({ viewed: false, nextBefore: null });
    expect(client.targets.at(-1)).toBe('/v1/me/step-confirmations');
    expect(lacksListPaging(client)).toBe(true);
  });

  it('may name the order it does not know: the list is read once more without the view', async () => {
    const asked: (HubView | null)[] = [];
    const page = await readViewed(
      clientOf(() => ({})),
      '/v1/x',
      OLDEST,
      null,
      async (view) => {
        asked.push(view);
        if (view !== null) throw new HubError('request_invalid', 400, { pointers: ['/sort'] });
        return { rows: 1 };
      },
    );
    expect(page).toEqual({ rows: 1, viewed: false });
    expect(asked).toEqual([OLDEST, null]);
  });
});

describe('a refusal that is no older hub', () => {
  const read = (failure: Error) => () => Promise.reject(failure);

  it.each([
    ['of a value', new HubError('request_invalid', 400, { pointers: ['/before'] }), null],
    ['of the order and more', new HubError('request_invalid', 400, { pointers: ['/sort', '/state'] }), null],
    ['with another detail', new HubError('request_invalid', 400, { pointers: '/sort' }), null],
    ['of an order under another code', new HubError('unavailable', 503, { pointers: ['/sort'] }), null],
    ['of the order of a further page', new HubError('request_invalid', 400, { pointers: ['/sort'] }), 'c'],
    ['of another code', new HubError('unavailable', 503), null],
    ['of a list that is not there', new HubError('not_found', 404), null],
    ['of a further page, whose cursor belongs to its view', new HubError('request_invalid', 400), 'c'],
  ])('%s is passed on', async (_, failure, before) => {
    const client = clientOf(() => ({}));
    await expect(readViewed(client, '/v1/x', OLDEST, before, read(failure))).rejects.toBe(failure);
    // and the next read asks for the view again
    const asked: unknown[] = [];
    await readViewed(client, '/v1/x', OLDEST, null, async (view) => {
      asked.push(view);
      return {};
    });
    expect(asked).toEqual([OLDEST]);
  });
});
