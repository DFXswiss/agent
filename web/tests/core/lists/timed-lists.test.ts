// The lists that stand by a stored time and take their order from the hub (contracts/changes/LISTS-VIEWS-TIMES.md): each
// one names its order with every page and goes on with the cursor of the hub, reads once more without an order where an
// older hub refuses it, asks that hub for none again, and asks for nothing new where a part of the list is shown.
import { describe, expect, it, vi } from 'vitest';
import billingFixture from '../../../../contracts/fixtures/api/market-prices.response/valid/page.json';
import ruleRuns from '../../../../contracts/fixtures/api/task-rule-runs.response/valid/oldest.json';
import { loadBillingPage } from '../../../src/core/billing/billing';
import { readCiRuns } from '../../../src/core/ci/runs';
import { loadMarketPrices } from '../../../src/core/consumption/prices';
import type { HubView } from '../../../src/core/lists/view';
import { HubError } from '../../../src/core/net/signedFetch';
import { pullPath, readRecords } from '../../../src/core/records/api';
import { loadLimits } from '../../../src/core/subscriptions/limits';
import { readTaskRuns } from '../../../src/core/work/task-automation';
import { loadWatchers } from '../../../src/core/work/watchers';
import { loadWorkLogs } from '../../../src/core/work/worklogs';

const TASK = '0190f000-0000-7000-8000-000000000001';
const REF = { repo: 'example-org/app', number: 7 };
const CURSOR = 'A'.repeat(60);
/** A cursor as the hub answers it for the oldest first. */
const HUB_CURSOR = ruleRuns.next_before;
const OLDEST: HubView = { sort: 'oldest', text: '', filters: {} };

type Read = (context: never, before: string | null, view?: HubView) => Promise<{ readonly viewed?: boolean }>;

interface Listed {
  readonly path: string;
  /** The parameters beside the order and the cursor. */
  readonly asked: Readonly<Record<string, string>>;
  readonly cursor?: string;
  /** The field of the answer that names the place of the next page. */
  readonly next?: string;
  readonly answer: unknown;
  readonly read: Read;
}

const LISTS: Readonly<Record<string, Listed>> = {
  watchers: {
    path: `/v1/tasks/${TASK}/watchers`,
    asked: { limit: '5' },
    answer: { watchers: [], next_before: null, total: 0 },
    read: (context, before, view) => loadWatchers(context, TASK, before, 5, view),
  },
  'work logs': {
    path: `/v1/tasks/${TASK}/worklogs`,
    asked: { limit: '5' },
    answer: { worklogs: [], next_before: null, time: { original: null, remaining: null, spent: 0 } },
    read: (context, before, view) => loadWorkLogs(context, TASK, before, 5, view),
  },
  'rule runs': {
    path: `/v1/tasks/${TASK}/rule-runs`,
    asked: { limit: '5' },
    answer: { runs: [], next_before: null },
    read: (context, before, view) => readTaskRuns(context, TASK, 5, before ?? undefined, view),
  },
  'CI runs': {
    path: `/v1/tasks/${TASK}/ci-runs`,
    asked: { limit: '10', events: '20' },
    answer: { runs: [], next_before: null, total: 0 },
    read: (context, before, view) => readCiRuns(context, 'org-1', 'wg-1', TASK, before, view),
  },
  'records of a pull request': {
    path: `${pullPath('org-1', REF)}/records`,
    asked: { limit: '5', heads: 'earlier' },
    next: 'next',
    answer: { records: [], next: null, total: 0 },
    read: (context, before, view) =>
      readRecords(context, 'org-1', REF, before, { limit: 5, earlier: true, ...(view && { view }) }),
  },
  'days of the billing': {
    path: '/v1/orgs/org-1/billing',
    asked: { part: 'days', limit: '5' },
    answer: { days: [], next_before: null, total: 0 },
    read: (context, before, view) => loadBillingPage(context, 'org-1', 'days', before, 5, view),
  },
  'market prices': {
    path: '/v1/orgs/org-1/market-prices',
    asked: { limit: '5' },
    answer: billingFixture,
    read: (context, before, view) => loadMarketPrices(context, 'org-1', before, 5, view),
  },
  'limits of a subscription': {
    path: '/v1/subscriptions/sub-1/limits',
    asked: {},
    cursor: 'cursor',
    next: 'next_cursor',
    answer: { primary: false, limits: [], next_cursor: null },
    read: (context, before, view) => loadLimits(context, 'sub-1', before, view),
  },
};

/** A context whose hub answers `answer`, or refuses an order as a hub before the orders does. */
function hub(answer: unknown, { older = false } = {}) {
  const request = vi.fn(async (_method: string, target: string) => {
    if (older && target.includes('sort=')) throw new HubError('request_invalid', 400, null);
    return answer;
  });
  const context = { client: { request }, store: { generation: 1, getState: () => ({ events: {} }) } } as never;
  const targets = () =>
    request.mock.calls.map(([method, target]) => {
      const url = new URL(target, 'https://hub.example');
      return { method, path: url.pathname, asked: Object.fromEntries(url.searchParams) };
    });
  return { context, targets };
}

describe.each(Object.entries(LISTS))('the %s', (_name, listed) => {
  const { path, asked, cursor = 'before', next = 'next_before', answer, read } = listed;

  it('come in the order of the view, page after page', async () => {
    const { context, targets } = hub(answer);
    expect((await read(context, null, OLDEST)).viewed).toBe(true);
    expect((await read(context, CURSOR, OLDEST)).viewed).toBe(true);
    expect(targets()).toEqual([
      { method: 'GET', path, asked: { ...asked, sort: 'oldest' } },
      { method: 'GET', path, asked: { ...asked, sort: 'oldest', [cursor]: CURSOR } },
    ]);
  });

  it('go on with the opaque cursor the hub names behind a page with the oldest first, unchanged', async () => {
    const { context, targets } = hub({ ...(answer as object), [next]: HUB_CURSOR });
    await read(context, null, OLDEST);
    await read(context, HUB_CURSOR, OLDEST);
    expect(targets().map((target) => target.asked)).toEqual([
      { ...asked, sort: 'oldest' },
      { ...asked, sort: 'oldest', [cursor]: HUB_CURSOR },
    ]);
  });

  it('are read once without an order on a hub that knows none, which is asked for none again', async () => {
    const { context, targets } = hub(answer, { older: true });
    expect((await read(context, null, OLDEST)).viewed).toBe(false);
    expect((await read(context, null, OLDEST)).viewed).toBe(false);
    expect(targets().map((target) => target.asked)).toEqual([{ ...asked, sort: 'oldest' }, asked, asked]);
  });

  it('ask for no order where a part of the list is shown', async () => {
    const { context, targets } = hub(answer);
    expect((await read(context, null)).viewed).toBeUndefined();
    expect(targets()).toEqual([{ method: 'GET', path, asked }]);
  });
});
