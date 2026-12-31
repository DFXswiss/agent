// U-WEB-ui-subscriptions (SUB-LIMITS; calm pages ADR-796): the page "Refusals and limits" of one own subscription,
// `/subscriptions/limits/:subscription` – every limit as the hub names it, the newest first: the kind in words with
// its tone, when, the answer that made it (none for the device's own check), the model, the record version and the
// reason where there are some, what ended it and when (or until when it still holds), the session, the task (a link
// where the user reads its workgroup) and the device behind their copy controls – no ID on the page; the subscription's
// name in the title; "Load more" for the older pages with the hub's cursor; search and the filters kind and state in
// the address; loading, failure and reload (also of a further page), the empty state, German texts, the lazy route and
// the guard of a locked session. The data come from the fake hub routes.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase } from '../../src/core/store/slices/session';
import { type SubscriptionKind, subscriptionOf, SUBSCRIPTIONS } from '../../src/core/subscriptions/kinds';
import { routes } from '../../src/ui/screens/subscriptions/routes';
import { LIMITS_MAX_ROWS, SubscriptionLimitsScreen } from '../../src/ui/screens/subscriptions/SubscriptionLimitsScreen';
import { STORED } from '../core/credentials/stored';
import { credWorld, type CredWorld, storedRecord } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { mount } from './chat-world';
import { infoTexts } from './explained';
import { readOn } from './reach';

const NOW = T0 + 10 * 60_000;
const iso = (at: number) => new Date(at).toISOString();
const SUB = '0190f000-0000-7000-8000-000000000501';
const LIMITS = `GET /v1/subscriptions/${SUB}/limits`;
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-/;
const ORG = '0190f000-0000-7000-8000-000000000b01';
const TASK = '0190f000-0000-7000-8000-000000000901';

const limit = (index: number, overrides: Record<string, unknown> = {}) => ({
  id: `0190f000-0000-7000-8000-0000000007${String(index).padStart(2, '0')}`,
  at: iso(NOW - index * 60_000),
  kind: 'blocked',
  status: '401',
  model: null,
  reason: null,
  identity: '3',
  until: null,
  session_id: '0190f000-0000-7000-8000-000000000801',
  task_id: TASK,
  readable: true,
  wg_id: '0190f000-0000-7000-8000-000000000a01',
  org_id: ORG,
  device_id: '0190f000-0000-7000-8000-000000000c01',
  end: null,
  ...overrides,
});

const page = (limits: readonly unknown[], next: string | null = null) => ({
  subscription_id: SUB,
  primary: false,
  version: 3,
  at: iso(NOW),
  limits,
  next_cursor: next,
});

/** One of every kind and end. */
const EVERY = [
  limit(1),
  limit(2, { kind: 'deferred', status: '429', until: iso(NOW + 4 * 60_000) }),
  limit(3, {
    kind: 'exhausted',
    status: '429',
    reason: 'retry_after',
    until: iso(NOW + 3600_000),
    end: { cause: 'reading', at: iso(NOW - 60_000) },
  }),
  limit(4, {
    kind: 'refused_model',
    status: 'model_not_in_plan',
    model: 'model-x',
    end: { cause: 'version', at: null },
  }),
  limit(5, {
    kind: 'runner_refused',
    status: null,
    reason: 'unreadable',
    task_id: null,
    readable: false,
    wg_id: null,
    org_id: null,
    device_id: null,
    end: { cause: 'until', at: iso(NOW - 4 * 60_000) },
  }),
  // not readable: never a link to its task, whatever else the answer names
  limit(6, { status: '403', readable: false, wg_id: null, device_id: null, end: { cause: 'success', at: iso(NOW - 5 * 60_000) } }), // prettier-ignore
  limit(7, { session_id: null, end: { cause: 'version', at: iso(NOW - 6 * 60_000) } }),
];

/** The page's world with one own record "Team" of `kind`, which names its address or none. */
async function worldOf(kind: SubscriptionKind, body: object = STORED[kind].body): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  t.client.on('GET /v1/me/subscriptions', () => ({
    subscriptions: [
      {
        id: SUB,
        kind,
        provider: subscriptionOf(kind).family,
        owner_id: t.me.id,
        primary: false,
        version: 3,
        epoch: 1,
        created_at: iso(NOW),
        updated_at: iso(NOW),
        reading: null,
      },
    ],
  }));
  const record = await storedRecord(t, kind, { ...body, name: 'Team' }, { id: SUB });
  t.client.on(`GET /v1/subscriptions/${SUB}`, () => ({ owner_id: t.me.id, primary: false, record }));
  return t;
}

const PAGES = [{ path: '/subscriptions/limits/:subscription', element: <SubscriptionLimitsScreen /> }];
const open = (t: CredWorld, suffix = '', locale: 'en' | 'de' = 'en') =>
  mount(t, PAGES, `/subscriptions/limits/${SUB}${suffix}`, locale);
const rows = () => screen.getAllByTestId('sublimits.limit');
const kinds = () => rows().map((row) => row.dataset.kind);

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
  cleanup();
});

describe.each(SUBSCRIPTIONS)('refusals and limits of a $kind', ({ kind }) => {
  const world = () => worldOf(kind);

  it('names a subscription whose address is not known by its record ID, with its name', async () => {
    const t = await worldOf(kind, STORED[kind].unnamed);
    t.client.on(LIMITS, () => page(EVERY));
    open(t);
    // the title of a subscription is its address; a record from before without one is named by its ID, never by a
    // sentence or a name in its place (ADR-1892 section 6e), and the own name stays the second part
    const title = `Refusals and limits: ${SUB} (Team)`;
    await waitFor(() =>
      expect(screen.getByTestId('sublimits.page.title')).toHaveTextContent(
        new RegExp(`^${title.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`),
      ),
    );
  });

  it('lists every limit as the hub names it, the newest first, with no ID on the page', async () => {
    const t = await world();
    t.client.on(LIMITS, () => page(EVERY));
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(7));
    expect(t.client.of(LIMITS)[0]!.target).toBe(`/v1/subscriptions/${SUB}/limits?sort=newest`);
    expect(kinds()).toEqual([
      'blocked',
      'deferred',
      'exhausted',
      'refused_model',
      'runner_refused',
      'blocked',
      'blocked',
    ]);
    // the address of its account as the title, the subscription's own name after it, once its record is opened
    await waitFor(() =>
      expect(screen.getByTestId('sublimits.page.title').textContent).toBe(
        `Refusals and limits: ${STORED[kind].email} (Team)`,
      ),
    );
    expect(screen.queryByText(/own error text is not stored/)).toBeNull();
    // what the list leaves out stays on the page
    expect(screen.getByTestId('sublimits.left-out')).toHaveTextContent('Refusals that made no limit are not listed.');
    expect(infoTexts('sublimits.info')).toEqual([
      expect.stringContaining("The provider's own error text is not stored"),
    ]);
    expect(screen.getByTestId('sublimits.page.back')).toHaveAttribute('href', '/subscriptions/all');
    const [blocked, deferred, exhausted, model, device, forbidden, noSession] = rows();
    const text = (row: HTMLElement, id: string) => within(row).getByTestId(id).textContent;
    expect(within(blocked!).getByTestId('sublimits.kind')).toHaveAttribute('data-tone', 'bad');
    expect(text(blocked!, 'sublimits.kind')).toBe('Refused');
    expect(text(blocked!, 'sublimits.status')).toBe('Answer 401');
    expect(text(blocked!, 'sublimits.facts')).toBe('Record version 3');
    expect(text(blocked!, 'sublimits.end')).toBe('Still holds');
    expect(within(blocked!).getByTestId('sublimits.task.link')).toHaveAttribute('href', `/o/${ORG}/t/${TASK}`);
    expect(within(blocked!).getByTestId('sublimits.session')).toHaveTextContent('Session');
    expect(within(blocked!).getByTestId('sublimits.device')).toHaveTextContent('Device');
    // a limit that ends by its time says until when, while it holds
    expect(within(deferred!).getByTestId('sublimits.kind')).toHaveAttribute('data-tone', 'warn');
    expect(text(deferred!, 'sublimits.end')).toMatch(/^Still holds/);
    expect(within(deferred!).getByTestId('sublimits.until')).toHaveTextContent('in 4 min');
    expect(within(blocked!).queryByTestId('sublimits.until')).toBeNull();
    expect(text(exhausted!, 'sublimits.facts')).toBe('Record version 3 · Reason: the provider asked to wait');
    // the runner's reason in words, never as the hub's code
    expect(text(device!, 'sublimits.facts')).toBe('Record version 3 · Reason: the device could not read the record');
    expect(text(exhausted!, 'sublimits.end')).toMatch(/^Ended by a newer reading/);
    expect(within(exhausted!).getByTestId('sublimits.end.at')).toHaveAttribute('data-variant', 'exact');
    expect(text(model!, 'sublimits.status')).toBe('Answer: model not in the plan');
    expect(text(model!, 'sublimits.facts')).toBe('Model model-x · Record version 3');
    expect(text(model!, 'sublimits.end')).toBe('Ended by a new version of the record; its time is not kept');
    expect(within(model!).queryByTestId('sublimits.end.at')).toBeNull();
    expect(within(device!).getByTestId('sublimits.kind')).toHaveAttribute('data-tone', 'neutral');
    expect(text(device!, 'sublimits.status')).toBe("No answer of the provider: the device's own check");
    expect(text(device!, 'sublimits.end')).toMatch(/^Ended when its time passed/);
    expect(within(device!).getByTestId('sublimits.task.none')).toHaveTextContent('No task known');
    expect(within(device!).queryByTestId('sublimits.device')).toBeNull();
    expect(text(forbidden!, 'sublimits.status')).toBe('Answer 403');
    expect(text(forbidden!, 'sublimits.end')).toMatch(/^Ended by an answered request/);
    expect(within(forbidden!).getByTestId('sublimits.task.unreadable')).toHaveTextContent(
      'A task of a workgroup you do not read',
    );
    expect(within(forbidden!).queryByTestId('sublimits.task.link')).toBeNull();
    expect(text(noSession!, 'sublimits.end')).toMatch(/^Ended by a new version of the record/);
    expect(within(noSession!).queryByTestId('sublimits.session')).toBeNull();
    // the IDs only behind the copy controls
    expect(screen.getByTestId('sublimits.page').textContent).not.toMatch(UUID);
    expect(screen.getByTestId('sublimits.page.count')).toHaveTextContent('7');
  });

  it('names no record version for a limit of the own subscription, and no facts where there are none', async () => {
    const t = await world();
    t.client.on(LIMITS, () => ({ ...page([limit(1, { identity: null })]), primary: true }));
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(within(rows()[0]!).queryByTestId('sublimits.facts')).toBeNull();
    expect(within(rows()[0]!).getByTestId('sublimits.status')).toHaveTextContent('Answer 401');
  });

  it('loads the older pages with the hub’s cursor on request', async () => {
    const t = await world();
    t.client.on(LIMITS, (_body, target) =>
      target.endsWith('cursor=older') ? page([limit(3, { kind: 'deferred', status: '429' })]) : page([limit(1), limit(2)], 'older'),
    ); // prettier-ignore
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    // while the hub has a further page, the page states no number of the limits
    expect(screen.queryByTestId('sublimits.page.count')).toBeNull();
    readOn('sublimits.page.rows');
    await waitFor(() => expect(rows()).toHaveLength(3));
    expect(t.client.of(LIMITS).map((request) => request.target)).toEqual([
      `/v1/subscriptions/${SUB}/limits?sort=newest`,
      `/v1/subscriptions/${SUB}/limits?sort=newest&cursor=older`,
    ]);
    expect(kinds()).toEqual(['blocked', 'blocked', 'deferred']);
    expect(screen.queryByTestId('sublimits.page.rows.older')).toBeNull();
    expect(screen.getByTestId('sublimits.page.count')).toHaveTextContent('3');
  });

  it('reads the oldest first from the hub, page by page, and drops a late page of the order before', async () => {
    const t = await world();
    const deferred = { kind: 'deferred', status: '429' };
    let late: (value: unknown) => void = () => undefined;
    t.client.on(LIMITS, (_body, target) => {
      if (target.endsWith('sort=newest&cursor=older')) return new Promise((resolve) => (late = resolve));
      if (target.endsWith('sort=oldest&cursor=newer')) return page([limit(1)]);
      return target.endsWith('sort=oldest') ? page([limit(3, deferred)], 'newer') : page([limit(1)], 'older');
    });
    open(t);
    await waitFor(() => expect(kinds()).toEqual(['blocked']));
    readOn('sublimits.page.rows');
    await waitFor(() => expect(t.client.of(LIMITS)).toHaveLength(2));
    fireEvent.change(screen.getByTestId('sublimits.page.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(kinds()).toEqual(['deferred']));
    await act(async () => late(page([limit(2), limit(4)])));
    expect(kinds()).toEqual(['deferred']);
    readOn('sublimits.page.rows');
    await waitFor(() => expect(kinds()).toEqual(['deferred', 'blocked']));
  });

  it('offers no order on a hub that takes none', async () => {
    const t = await world();
    t.client.on(LIMITS, (_body, target) => {
      if (target.includes('sort=')) throw new HubError('request_invalid', 400);
      return page([limit(1)]);
    });
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(screen.queryByTestId('sublimits.page.sort')).toBeNull();
  });

  it('renders at most LIMITS_MAX_ROWS limits, below the window of a table, however often the window moves', async () => {
    const t = await world();
    const many = Array.from({ length: 300 }, (_, index) =>
      limit(index, { id: `0190f000-0000-7000-8000-${String(index).padStart(12, '0')}` }),
    );
    t.client.on(LIMITS, () => page(many));
    open(t);
    await waitFor(() => expect(rows().length).toBeGreaterThan(0));
    // a limit is a heavy row of four lines (KOR-35): four pages of 25, not the 200 of a table
    expect(LIMITS_MAX_ROWS).toBe(100);
    for (let move = 0; move < 8 && screen.queryByTestId('sublimits.page.rows.older') !== null; move += 1) {
      readOn('sublimits.page.rows');
      expect(rows().length).toBeLessThanOrEqual(LIMITS_MAX_ROWS);
    }
    expect(rows()).toHaveLength(LIMITS_MAX_ROWS);
  });

  /** A first page of two limits with a further page, whose answer `further` gives. */
  async function failedFurtherPage(further: { answer: () => unknown }): Promise<CredWorld> {
    const t = await world();
    t.client.on(LIMITS, (_body, target) =>
      target.endsWith('cursor=older') ? further.answer() : page([limit(1), limit(2)], 'older'),
    );
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    readOn('sublimits.page.rows');
    await waitFor(() =>
      expect(screen.getByTestId('sublimits.load-failed')).toHaveAttribute('data-code', 'unavailable'),
    );
    expect(rows()).toHaveLength(2);
    return t;
  }

  const unavailable = () => {
    throw new HubError('unavailable', 503);
  };

  it('keeps the loaded limits when a further page fails; a second "Load more" is the same request again', async () => {
    const further = { answer: unavailable as () => unknown };
    const t = await failedFurtherPage(further);
    further.answer = () => page([limit(3)]);
    readOn('sublimits.page.rows');
    await waitFor(() => expect(rows()).toHaveLength(3));
    // the page arrived: the failure of the first try is gone
    expect(screen.queryByTestId('sublimits.load-failed')).toBeNull();
    expect(t.client.of(LIMITS).map((request) => request.target)).toEqual([
      `/v1/subscriptions/${SUB}/limits?sort=newest`,
      `/v1/subscriptions/${SUB}/limits?sort=newest&cursor=older`,
      `/v1/subscriptions/${SUB}/limits?sort=newest&cursor=older`,
    ]);
  });

  it('reads all limits again on "Reload" after a further page failed', async () => {
    const t = await failedFurtherPage({ answer: unavailable });
    fireEvent.click(screen.getByTestId('sublimits.reload'));
    await waitFor(() => expect(screen.queryByTestId('sublimits.load-failed')).toBeNull());
    expect(rows()).toHaveLength(2);
    expect(t.client.of(LIMITS).filter((request) => !request.target.includes('cursor'))).toHaveLength(2);
  });

  it('drops a further page that answers after "Reload"', async () => {
    const further = { answer: unavailable as () => unknown };
    const t = await failedFurtherPage(further);
    let answer: (value: unknown) => void = () => {};
    further.answer = () => new Promise((resolve) => (answer = resolve));
    readOn('sublimits.page.rows');
    await waitFor(() => expect(t.client.of(LIMITS)).toHaveLength(3));
    fireEvent.click(screen.getByTestId('sublimits.reload'));
    await waitFor(() => expect(t.client.of(LIMITS)).toHaveLength(4));
    await waitFor(() => expect(screen.queryByTestId('sublimits.load-failed')).toBeNull());
    expect(rows()).toHaveLength(2);
    // the older read's further page still waits: the new read is not held by it
    expect(screen.getByTestId('sublimits.page.rows.older')).toBeEmptyDOMElement();
    // the older read's page arrives late: the new first page stays as it is
    await act(async () => answer(page([limit(3, { kind: 'deferred', status: '429' })])));
    expect(kinds()).toEqual(['blocked', 'blocked']);
  });

  it('drops a failure of a further page that answers after "Reload", also when the reload failed', async () => {
    const t = await world();
    let first: () => unknown = () => page([limit(1), limit(2)], 'older');
    let further: () => unknown = unavailable;
    t.client.on(LIMITS, (_body, target) => (target.endsWith('cursor=older') ? further() : first()));
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    // a further page fails
    readOn('sublimits.page.rows');
    await waitFor(() =>
      expect(screen.getByTestId('sublimits.load-failed')).toHaveAttribute('data-code', 'unavailable'),
    );
    // a second "Load more" waits
    let fail: (reason: unknown) => void = () => {};
    further = () => new Promise((_resolve, reject) => (fail = reject));
    readOn('sublimits.page.rows');
    await waitFor(() => expect(t.client.of(LIMITS)).toHaveLength(3));
    // "Reload", and the reload's first page fails
    first = () => {
      throw new HubError('forbidden', 403);
    };
    fireEvent.click(screen.getByTestId('sublimits.reload'));
    await waitFor(() => expect(screen.getByTestId('sublimits.load-failed')).toHaveAttribute('data-code', 'forbidden'));
    // then the waiting one fails: the reload's failure stays, with its "Reload"
    await act(async () => fail(new HubError('unavailable', 503)));
    expect(screen.getByTestId('sublimits.load-failed')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.getByTestId('sublimits.reload')).toBeInTheDocument();
    expect(screen.queryByTestId('sublimits.loading')).toBeNull();
  });

  it('drops a further page of a subscription that is no longer open', async () => {
    const t = await world();
    let answer: (value: unknown) => void = () => {};
    t.client.on(LIMITS, (_body, target) =>
      target.endsWith('cursor=older')
        ? new Promise((resolve) => (answer = resolve))
        : page([limit(1), limit(2)], 'older'),
    );
    t.client.on(`GET /v1/subscriptions/${OTHER}/limits`, () => page([limit(4, { kind: 'deferred', status: '429' })]));
    const { router } = open(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    readOn('sublimits.page.rows');
    await waitFor(() => expect(t.client.of(LIMITS)).toHaveLength(2));
    act(() => void router.navigate(`/subscriptions/limits/${OTHER}`));
    await waitFor(() => expect(kinds()).toEqual(['deferred']));
    await act(async () => answer(page([limit(3)])));
    expect(kinds()).toEqual(['deferred']);
    expect(screen.queryByTestId('sublimits.load-failed')).toBeNull();
  });

  const OTHER = '0190f000-0000-7000-8000-000000000502';
  const OTHER_LIMITS = `GET /v1/subscriptions/${OTHER}/limits`;
  const at = (subscription: string) => `/subscriptions/limits/${subscription}`;

  it('shows no failure of an earlier visit when a subscription is opened again (A, B, A)', async () => {
    const t = await world();
    t.client.on(LIMITS, (_body, target) =>
      target.endsWith('cursor=older') ? unavailable() : page([limit(1), limit(2)], 'older'),
    );
    t.client.on(OTHER_LIMITS, () => page([limit(4, { kind: 'deferred', status: '429' })]));
    const { router } = open(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    readOn('sublimits.page.rows');
    await waitFor(() => expect(screen.getByTestId('sublimits.load-failed')).toBeInTheDocument());
    act(() => void router.navigate(at(OTHER)));
    await waitFor(() => expect(kinds()).toEqual(['deferred']));
    act(() => void router.navigate(at(SUB)));
    await waitFor(() => expect(kinds()).toEqual(['blocked', 'blocked']));
    expect(screen.queryByTestId('sublimits.load-failed')).toBeNull();
  });

  it('lists no page of an earlier visit when a subscription is opened again (A, B, A)', async () => {
    const t = await world();
    let further: (value: unknown) => void = () => {};
    let first: (value: unknown) => void = () => {};
    let visits = 0;
    t.client.on(LIMITS, (_body, target) => {
      if (target.endsWith('cursor=older')) return new Promise((resolve) => (further = resolve));
      visits += 1;
      return visits === 1 ? page([limit(1), limit(2)], 'older') : new Promise((resolve) => (first = resolve));
    });
    t.client.on(OTHER_LIMITS, () => page([limit(4, { kind: 'deferred', status: '429' })]));
    const { router } = open(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    // a "Load more" of A waits while B opens and loads, and A opens again
    readOn('sublimits.page.rows');
    await waitFor(() => expect(t.client.of(LIMITS)).toHaveLength(2));
    act(() => void router.navigate(at(OTHER)));
    await waitFor(() => expect(kinds()).toEqual(['deferred']));
    act(() => void router.navigate(at(SUB)));
    await waitFor(() => expect(t.client.of(LIMITS)).toHaveLength(3));
    // the waiting page answers before A's new first page: nothing of it, nor of B, is listed
    await act(async () => further(page([limit(3, { kind: 'exhausted', status: '429' })])));
    expect(screen.queryAllByTestId('sublimits.limit')).toHaveLength(0);
    expect(screen.getByTestId('sublimits.loading')).toBeInTheDocument();
    await act(async () => first(page([limit(1), limit(2)])));
    expect(kinds()).toEqual(['blocked', 'blocked']);
  });

  it('drops a further page of a read two reloads back', async () => {
    const t = await world();
    let first: () => unknown = () => page([limit(1), limit(2)], 'older');
    let further: () => unknown = unavailable;
    t.client.on(LIMITS, (_body, target) => (target.endsWith('cursor=older') ? further() : first()));
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    readOn('sublimits.page.rows');
    await waitFor(() => expect(screen.getByTestId('sublimits.load-failed')).toBeInTheDocument());
    let answer: (value: unknown) => void = () => {};
    further = () => new Promise((resolve) => (answer = resolve));
    readOn('sublimits.page.rows');
    await waitFor(() => expect(t.client.of(LIMITS)).toHaveLength(3));
    first = () => {
      throw new HubError('forbidden', 403);
    };
    fireEvent.click(screen.getByTestId('sublimits.reload'));
    await waitFor(() => expect(screen.getByTestId('sublimits.load-failed')).toHaveAttribute('data-code', 'forbidden'));
    first = () => page([limit(1), limit(2)], 'older');
    fireEvent.click(screen.getByTestId('sublimits.reload'));
    await waitFor(() => expect(rows()).toHaveLength(2));
    await act(async () => answer(page([limit(3, { kind: 'exhausted', status: '429' })])));
    expect(kinds()).toEqual(['blocked', 'blocked']);
  });

  it('drops a further page that answers after the page was left', async () => {
    const further = { answer: unavailable as () => unknown };
    const t = await failedFurtherPage(further);
    let fail: (reason: unknown) => void = () => {};
    further.answer = () => new Promise((_resolve, reject) => (fail = reject));
    readOn('sublimits.page.rows');
    await waitFor(() => expect(t.client.of(LIMITS)).toHaveLength(3));
    cleanup();
    await act(async () => fail(new HubError('unavailable', 503)));
    expect(screen.queryByTestId('sublimits.page')).toBeNull();
  });

  it('says while it loads, when it failed, and that nothing was ever refused', async () => {
    const t = await world();
    let answer: () => unknown = () => {
      throw new HubError('forbidden', 403);
    };
    t.client.on(LIMITS, () => answer());
    open(t);
    await waitFor(() => expect(screen.getByTestId('sublimits.load-failed')).toHaveAttribute('data-code', 'forbidden'));
    answer = () => new Promise(() => {});
    fireEvent.click(screen.getByTestId('sublimits.reload'));
    await waitFor(() => expect(screen.getByTestId('sublimits.loading')).toHaveTextContent('Loading the refusals'));
    cleanup();
    answer = () => page([]);
    open(t);
    await waitFor(() =>
      expect(screen.getByTestId('sublimits.empty')).toHaveTextContent('The hub never limited this subscription.'),
    );
  });

  it('a malformed answer of the hub is a failure', async () => {
    const t = await world();
    t.client.on(LIMITS, () => ({ ...page([]), limits: 'noise' }));
    open(t);
    await waitFor(() =>
      expect(screen.getByTestId('sublimits.load-failed')).toHaveAttribute('data-code', 'unavailable'),
    );
  });

  it('filters by kind and state in the address and searches in the state of the page only', async () => {
    const t = await world();
    t.client.on(LIMITS, () => page(EVERY));
    const { router } = open(t, '?kind=blocked');
    await waitFor(() => expect(kinds()).toEqual(['blocked', 'blocked', 'blocked']));
    act(() => void router.navigate(`/subscriptions/limits/${SUB}?state=holds`));
    await waitFor(() => expect(kinds()).toEqual(['blocked', 'deferred']));
    act(() => void router.navigate(`/subscriptions/limits/${SUB}?state=ended&kind=runner_refused`));
    await waitFor(() => expect(kinds()).toEqual(['runner_refused']));
    act(() => void router.navigate(`/subscriptions/limits/${SUB}`));
    // the search never enters the address (review of pull request 2260)
    fireEvent.change(await screen.findByTestId('calm.filter.search'), { target: { value: 'model' } });
    await waitFor(() => expect(kinds()).toEqual(['refused_model']));
    expect(router.state.location.search).toBe('');
    expect(router.state.location.hash).toBe('');
  });

  const REASONS: Readonly<Record<string, readonly [string, string]>> = {
    retry_after: ['the provider asked to wait', 'der Anbieter bat zu warten'],
    not_released: ["not released to the session's organization", 'nicht für die Organisation der Sitzung freigegeben'],
    sealed_use: ['released for sealed use only', 'nur für versiegelte Nutzung freigegeben'],
    record_invalid: ['the record is not valid', 'der Eintrag ist ungültig'],
    token_expired: ['the token expired', 'das Token ist abgelaufen'],
    unreadable: ['the device could not read the record', 'das Gerät konnte den Eintrag nicht lesen'],
    missing: ['not on the device', 'nicht auf dem Gerät'],
    order_invalid: ['the device could not carry the order out', 'das Gerät konnte den Auftrag nicht ausführen'],
    model_not_served: ["it does not serve the session's model", 'es bedient das Modell der Sitzung nicht'],
    logs_read: ['the task read production logs', 'die Aufgabe hat Produktionsprotokolle gelesen'],
    guessed: ['a reason this page does not know', 'ein Grund, den diese Seite nicht kennt'],
  };

  for (const [locale, index, label] of [
    ['en', 0, 'Reason'],
    ['de', 1, 'Grund'],
  ] as const) {
    it(`says every reason in words (${locale})`, async () => {
      const t = await world();
      const codes = Object.keys(REASONS);
      t.client.on(LIMITS, () => page(codes.map((reason, at) => limit(at + 1, { identity: null, reason }))));
      open(t, '', locale);
      await waitFor(() => expect(rows()).toHaveLength(codes.length));
      expect(rows().map((row) => within(row).getByTestId('sublimits.facts').textContent)).toEqual(
        codes.map((reason) => `${label}: ${REASONS[reason]![index]}`),
      );
    });
  }

  it('says that a limit made for another version of the record does not hold', async () => {
    const t = await world();
    t.client.on(LIMITS, () => page([limit(1, { identity: '5', end: { cause: 'other_version', at: null } })]));
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(within(rows()[0]!).getByTestId('sublimits.end')).toHaveTextContent(
      'Made for another version of the record; it does not hold',
    );
    expect(within(rows()[0]!).queryByTestId('sublimits.end.at')).toBeNull();
    expect(rows()[0]).toHaveAttribute('data-ended', 'yes');
  });

  it('speaks German', async () => {
    const t = await world();
    t.client.on(LIMITS, () => page([limit(1), limit(4, { kind: 'refused_model', status: 'model_not_in_plan', model: 'model-x', end: { cause: 'version', at: null } }), limit(5, { end: { cause: 'other_version', at: null } }), limit(6, { end: { cause: 'until', at: iso(NOW - 6 * 60_000) } })])); // prettier-ignore
    open(t, '', 'de');
    await waitFor(() => expect(rows()).toHaveLength(4));
    // "die Sperre": its time is "ihre Zeit"
    expect(within(rows()[3]!).getByTestId('sublimits.end')).toHaveTextContent(/^Beendet, als ihre Zeit ablief/);
    expect(within(rows()[2]!).getByTestId('sublimits.end')).toHaveTextContent(
      'Für eine andere Version des Eintrags gesetzt; sie gilt nicht',
    );
    expect(screen.getByTestId('sublimits.page.title')).toHaveTextContent('Ablehnungen und Sperren');
    expect(within(rows()[0]!).getByTestId('sublimits.kind')).toHaveTextContent('Abgelehnt');
    expect(within(rows()[0]!).getByTestId('sublimits.status')).toHaveTextContent('Antwort 401');
    expect(within(rows()[0]!).getByTestId('sublimits.end')).toHaveTextContent('Gilt noch');
    expect(within(rows()[1]!).getByTestId('sublimits.end')).toHaveTextContent(
      'Beendet durch eine neue Version des Eintrags; ihre Zeit ist nicht gespeichert',
    );
  });

  it('is a lazy route of the category, and a locked session signs in first', async () => {
    const t = await world();
    t.client.on(LIMITS, () => page([limit(1)]));
    mount(t, routes as never, `/subscriptions/limits/${SUB}`);
    await waitFor(() => expect(rows()).toHaveLength(1));
    cleanup();
    setPhase(t.store, 'locked');
    const { router } = open(t);
    await waitFor(() => expect(router.state.location.pathname).not.toBe(`/subscriptions/limits/${SUB}`));
    expect(t.client.of(LIMITS)).toHaveLength(1);
  });
});
