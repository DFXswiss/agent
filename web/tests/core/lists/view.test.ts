// U-WEB-list-views: the view a list page asks the hub for (contracts/changes/LISTS-VIEWS.md): its parameters, the
// search text as the hub takes it, and an older hub that knows no view.
import { describe, expect, it } from 'vitest';
import { loadConfirmations } from '../../../src/core/account/stepConfirmations';
import { loadAccountAudit } from '../../../src/core/agents/activity';
import { type HubView, isNarrowed, readViewed, searchText, TEXT_MAX } from '../../../src/core/lists/view';
import { HubError } from '../../../src/core/net/signedFetch';
import { lacksListPaging } from '../../../src/core/org/pages';
import { listPlatformInvites } from '../../../src/core/platform/invites';
import { loadLogs } from '../../../src/core/wg-settings/productionLogs';

const NEWEST: HubView = { sort: 'newest', text: '', filters: {} };
const OLDEST: HubView = { sort: 'oldest', text: '', filters: {} };

/** A client whose hub answers `answer(target)`. */
function clientOf(answer: (target: string) => unknown) {
  const targets: string[] = [];
  return {
    targets,
    request: (_method: string, target: string) => {
      targets.push(target);
      try {
        return Promise.resolve(answer(target));
      } catch (error) {
        return Promise.reject(error as Error);
      }
    },
  };
}

/** The older hub: it refuses a parameter it does not know, without saying which. */
const old =
  (body: unknown, known = ['limit', 'before']) =>
  (target: string) => {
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
    const view: HubView = { sort: 'oldest', text: 'a b', filters: { outcome: 'ok' } };
    const logs = clientOf(() => LOGS);
    expect(await loadLogs({ client: logs } as never, 'w')).not.toHaveProperty('viewed');
    await loadLogs({ client: logs } as never, 'w', null, 50, NEWEST);
    expect(await loadLogs({ client: logs } as never, 'w', 'c', 50, view)).toMatchObject({ viewed: true, total: 0 });
    expect(logs.targets).toEqual([
      '/v1/workgroups/w/logs?limit=50',
      '/v1/workgroups/w/logs?limit=50&sort=newest',
      '/v1/workgroups/w/logs?limit=50&outcome=ok&sort=oldest&q=a+b&before=c',
    ]);
    const lists = clientOf(() => ({ invites: [], confirmations: [], rows: [], next_before: null }));
    await listPlatformInvites(lists, null, 100, OLDEST);
    lists.targets.length = 0;
    expect(await listPlatformInvites(lists, null, 100, { ...OLDEST, text: '0193' })).toMatchObject({ viewed: true });
    expect(await loadConfirmations(lists, null, 100, NEWEST)).toMatchObject({ viewed: true });
    expect(await loadAccountAudit(lists, 'c', 100, OLDEST)).toMatchObject({ viewed: true });
    expect(lists.targets).toEqual([
      '/v1/platform/invites?sort=oldest&q=0193&limit=100',
      '/v1/me/step-confirmations?sort=newest&limit=100',
      '/v1/me/audit?limit=100&sort=oldest&before=c',
    ]);
  });
});

describe('a search text', () => {
  const SEARCH: HubView = { sort: 'oldest', text: 'Jane Doe', filters: {} };
  const WHOLE = '/v1/platform/invites?limit=100';
  const ORDER = '/v1/platform/invites?sort=oldest&limit=100';
  const SEARCHED = '/v1/platform/invites?sort=oldest&q=Jane+Doe&limit=100';

  it('waits for the answer to the order alone, and only for the first one of the list', async () => {
    const client = clientOf((target) => ({ invites: [], next_before: target === SEARCHED ? null : 'other' }));
    // the page shows the answer to the search, not the one before it
    expect(await listPlatformInvites(client, null, 100, SEARCH)).toMatchObject({ viewed: true, nextBefore: null });
    await listPlatformInvites(client, null, 100, SEARCH);
    expect(client.targets).toEqual([ORDER, SEARCHED, SEARCHED]);
    // another list and another hub showed nothing yet
    await loadConfirmations(client, null, 100, SEARCH).catch(() => undefined);
    expect(client.targets[3]).toBe('/v1/me/step-confirmations?sort=oldest&limit=100');
    const other = clientOf(() => ({ invites: [], next_before: null }));
    await listPlatformInvites(other, null, 100, SEARCH);
    expect(other.targets).toEqual([ORDER, SEARCHED]);
  });

  it('never reaches an older hub', async () => {
    const client = clientOf(old({ invites: [], next_before: null }));
    expect(await listPlatformInvites(client, null, 100, SEARCH)).toMatchObject({ viewed: false });
    await listPlatformInvites(client, null, 100, SEARCH);
    expect(client.targets).toEqual([ORDER, WHOLE, WHOLE]);
    // nor with the cursor of a search, on a client that read nothing of this hub yet
    const later = clientOf(old({ invites: [], next_before: null }));
    await expect(listPlatformInvites(later, 'c', 100, SEARCH)).rejects.toThrow(HubError);
    expect(later.targets).toEqual(['/v1/platform/invites?sort=oldest&before=c&limit=100']);
  });

  it('goes out with its own cursor once the hub refused that one by name', async () => {
    const client = clientOf((target) => {
      if (!target.includes('q=')) throw new HubError('request_invalid', 400, { pointers: ['/before'] });
      return { invites: [], next_before: null };
    });
    expect(await listPlatformInvites(client, 'c', 100, SEARCH)).toMatchObject({ viewed: true });
    expect(client.targets.at(-1)).toBe('/v1/platform/invites?sort=oldest&q=Jane+Doe&before=c&limit=100');
  });

  it('stays here while the hub answers nothing of its views', async () => {
    const client = clientOf(() => {
      throw new HubError('unavailable', 503);
    });
    await expect(listPlatformInvites(client, null, 100, SEARCH)).rejects.toThrow(HubError);
    await expect(listPlatformInvites(client, null, 100, SEARCH)).rejects.toThrow(HubError);
    expect(client.targets).toEqual([ORDER, ORDER]);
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
});

describe('a refusal that is no older hub', () => {
  const read = (failure: Error) => () => Promise.reject(failure);

  it.each([
    ['of a value', new HubError('request_invalid', 400, { pointers: ['/q'] }), null],
    ['of another code', new HubError('unavailable', 503), null],
    ['of a further page, whose cursor belongs to its view', new HubError('request_invalid', 400), 'c'],
  ])('%s is passed on', async (_, failure, before) => {
    const client = clientOf(() => ({}));
    await expect(readViewed(client, '/v1/x', OLDEST, before, read(failure))).rejects.toBe(failure);
    // and the next read asks for the view again
    const asked: unknown[] = [];
    await readViewed(client, '/v1/x', OLDEST, null, async (params) => {
      asked.push(params);
      return {};
    });
    expect(asked).toEqual([{ sort: 'oldest' }]);
  });
});
