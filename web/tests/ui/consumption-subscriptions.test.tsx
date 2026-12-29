// U-WEB-consumption (ADR-103 section 5, the owner's bug of 2026-12-04): every session row of the tab "Consumption"
// names the subscriptions that served it by their e-mail address (owner order of 2026-12-23) - an own record as
// "My subscriptions" names it (opened in the browser, only when an own record served a session), another owner's one
// by the address the hub returns with the entry sealed for the members, never by its owner, one whose address does not
// open here by its ID, one without an address not at all - with its tokens, its
// share of the session's tokens, its first and last use and the one in use now; a session on no subscription says so
// with its access; the tokens no subscription holds; an older hub's answer says "not reported".
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { relativeTime } from '../../src/core/calm/time';
import { sessionSubscriptions, taskConsumption } from '../../src/core/consumption/consumption';
import { eventDay, localTimeZone } from '../../src/core/i18n';
import { putEvents } from '../../src/core/store/slices/events';
import { setPhase } from '../../src/core/store/slices/session';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { KIND } from '../../src/core/credentials/subscriptions';
import { ConsumptionTab } from '../../src/ui/task-tabs/consumption/ConsumptionTab';
import { CHILD, consumptionBody, MAIN } from '../core/consumption/world';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { taskRow } from '../core/tasks/world';
import { addresses, type WireAddress } from './addresses-world';
import { mount, TASK, verified } from './chat-world';

const NOW = Date.parse('2026-12-04T12:00:00.000Z');
const SUB = '0190f000-0000-7000-8000-000000000601';
const OTHER = '0190f000-0000-7000-8000-000000000602';
const STRANGER = '0190f000-0000-7000-8000-0000000000c3';
const PRIMARY = '0190f000-0000-7000-8000-000000000603';

/** The addresses the hub returns with the served entries of the current world (`world`), by record ID; one of another
 *  record does not open here. */
let wire: Record<string, WireAddress> = {};

const served = (id: string, owner: string, tokens: number, share: number, primary = false) => ({
  subscription_id: id,
  owner_id: owner,
  primary,
  first_at: '2026-12-04T10:00:00.000Z',
  last_at: '2026-12-04T11:55:00.000Z',
  requests: 3,
  input_tokens: tokens,
  output_tokens: 0,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  tokens,
  token_share: share,
  address: wire[id] ?? { sealed: { org_id: owner, epoch: 1, sealed: 'x' } },
});

/** The object `subscriptions` of a session. */
interface Use {
  readonly access: string | null;
  readonly current: unknown;
  readonly served: readonly (Record<string, unknown> & { readonly requests: number; readonly tokens: number })[];
  readonly unattributed_tokens: number;
}

/** The row of a session with its subscriptions: its own figures are those of its subscriptions and the tokens without
 *  one, and a session on a subscription with none in use now has ended, as the hub answers. */
function rowOf(session: Record<string, unknown>, use: Use | undefined): Record<string, unknown> {
  if (use === undefined) return session;
  const tokens = use.served.reduce((sum, entry) => sum + entry.tokens, use.unattributed_tokens);
  const requests = use.served.reduce((sum, entry) => sum + entry.requests, use.unattributed_tokens > 0 ? 1 : 0);
  const ended = use.access === 'subscription' && use.current === null;
  return {
    ...session,
    ...(ended && { state: 'stopped', ended_at: '2026-12-04T11:55:00.000Z' }),
    requests,
    input_tokens: tokens,
    output_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    thinking_tokens: 0,
    tokens,
    subscriptions: use,
  };
}

/** The answer with the subscriptions of the main session and of the subagent (undefined: none sent, an older hub). */
function body(main: Use | undefined, child: Use | undefined): Record<string, unknown> {
  const found = consumptionBody(TASK);
  const [first, second] = found.sessions as [Record<string, unknown>, Record<string, unknown>];
  return { ...found, sessions: [rowOf(first, child), rowOf(second, main)] };
}

async function world(answer: (t: CredWorld) => unknown): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  t.client.on('GET /v1/me/subscriptions', () => ({
    subscriptions: [
      {
        id: SUB,
        owner_id: t.me.id,
        primary: false,
        version: 1,
        epoch: 1,
        created_at: '2026-12-04T09:00:00.000Z',
        updated_at: '2026-12-04T09:00:00.000Z',
        reading: null,
      },
    ],
  }));
  const record = await storedRecord(t, KIND, { ...SUBSCRIPTION, name: 'Team' }, { id: SUB });
  t.client.on(`GET /v1/subscriptions/${SUB}`, () => ({ owner_id: t.me.id, primary: false, record }));
  putTasks(t.store, [taskRow(t, { task_id: TASK, state: 'stopped' }) as TaskRow]);
  t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => answer(t));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  // the owner of the other subscription sealed its address for the organization's members; the hub returns it with
  // each entry
  wire = await addresses(t.store, t.org, {
    [OTHER]: 'other-team@example.com',
    // the stranger's own subscription serves sessions of the organization: its owner sealed its address there too
    [PRIMARY]: 'strangers-own@example.com',
  });
  mount(t, [{ path: '/', element: <ConsumptionTab orgId={t.org} taskId={TASK} /> }], '/');
  return t;
}

/** The subscriptions of a session: in the sheet of its row in the session table ("Details" of the row menu). */
function line(session: string): HTMLElement {
  let open = screen.queryByTestId('consumption.session');
  if (open?.dataset.session !== session) {
    if (open !== null) fireEvent.click(screen.getByTestId('consumption.session.sheet.dismiss'));
    const row = screen.getAllByTestId('consumption.session.row').find((node) => node.dataset.session === session)!;
    fireEvent.click(within(row).getByTestId('consumption.session.menu.more'));
    fireEvent.click(within(row).getByTestId('consumption.session.details'));
    open = screen.getByTestId('consumption.session');
  }
  return open.querySelector('[data-testid="consumption.session.subscriptions"]') as HTMLElement;
}

beforeEach(() => {
  wire = {};
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});
afterEach(() => vi.useRealTimers());

describe('the subscriptions of every session', () => {
  it('names the own subscription and another person’s, the one in use now and the tokens without one', async () => {
    const t = await world((w) =>
      body(
        {
          access: 'subscription',
          current: { subscription_id: SUB, owner_id: w.me.id, primary: false },
          served: [
            { ...served(SUB, w.me.id, 4_000, 0.615), provider: 'claude' },
            { ...served(OTHER, STRANGER, 2_000, 0.308), provider: 'openai' },
          ],
          unattributed_tokens: 500,
        },
        { access: 'platform', current: null, served: [], unattributed_tokens: 6_500 },
      ),
    );
    await waitFor(() =>
      expect(line(MAIN)).toHaveTextContent(
        // an own record by its address, its own name beside it
        'claude@example.com (Team) (in use now): 4,000 tokens (61.5%; input 4,000, output 0, cache read 0, cache write 0), requests: 3,',
      ),
    );
    expect(line(MAIN)).not.toHaveTextContent(SUB);
    expect(line(MAIN)).toHaveAttribute('data-current', SUB);
    // another owner's further subscription: by its sealed address, never by its owner (owner order of 2026-12-23)
    expect(line(MAIN)).toHaveTextContent('other-team@example.com: 2,000 tokens (30.8%;');
    // each with its provider
    expect(line(MAIN)).toHaveTextContent(/\(Team\).*provider: Claude,.*other-team@example\.com.*provider: ChatGPT,/);
    expect(line(MAIN)).toHaveTextContent('500 tokens without a subscription');
    expect(line(MAIN)).not.toHaveTextContent('now on no subscription');
    expect(line(CHILD)).toHaveTextContent(
      'Subscriptions: none reported · now on no subscription (DFX access over OpenRouter) · 6,500 tokens without a subscription',
    );
    expect(t.client.of(`GET /v1/subscriptions/${SUB}`).length).toBe(1);
  });

  it('opens no own record when only other people’s subscriptions served, and says what an older hub did not send', async () => {
    const t = await world(() =>
      body(
        { access: 'api_key', current: null, served: [served(OTHER, STRANGER, 10, 1)], unattributed_tokens: 0 },
        undefined,
      ),
    );
    await waitFor(() => expect(line(MAIN)).toHaveTextContent('now on no subscription (API key)'));
    expect(line(MAIN)).not.toHaveTextContent('in use now');
    expect(line(CHILD)).toHaveTextContent('Subscriptions: not reported by the hub');
    // the address came sealed with the entry and is opened after the answer
    await waitFor(() => expect(line(MAIN)).toHaveTextContent('other-team@example.com'));
    // a provider the hub did not name is said to be missing, never guessed
    expect(line(MAIN)).toHaveTextContent('provider: not reported,');
    expect(line(MAIN)).not.toHaveTextContent('provider: Claude');
    expect(t.client.of('GET /v1/me/subscriptions')).toHaveLength(0);
  });

  it('opens the own records once an own record served', async () => {
    let own = false;
    const t = await world((w) =>
      body(
        {
          access: 'subscription',
          current: null,
          served: own
            ? [served(SUB, w.me.id, 10, 0.5), served(OTHER, STRANGER, 10, 0.5)]
            : [served(OTHER, STRANGER, 10, 1)],
          unattributed_tokens: 0,
        },
        undefined,
      ),
    );
    await waitFor(() => expect(line(MAIN)).toHaveTextContent('other-team@example.com'));
    expect(t.client.of('GET /v1/me/subscriptions')).toHaveLength(0);
    own = true;
    fireEvent.click(screen.getByTestId('consumption.reload'));
    await waitFor(() => expect(line(MAIN)).toHaveTextContent('claude@example.com (Team): 10 tokens'));
    expect(t.client.of(`GET /v1/subscriptions/${SUB}`)).toHaveLength(1);
  });

  it('names another owner’s subscription and another person’s own one by its address, never by its owner', async () => {
    const CLOSED = '0190f000-0000-7000-8000-000000000604';
    await world(() =>
      body(
        {
          access: 'subscription',
          current: null,
          served: [
            served(OTHER, STRANGER, 10, 0.4),
            served(PRIMARY, STRANGER, 10, 0.4, true),
            served(CLOSED, STRANGER, 5, 0.2),
          ],
          unattributed_tokens: 0,
        },
        undefined,
      ),
    );
    // the address the hub returned with the entry, opened with the organization's member key
    await waitFor(() => expect(line(MAIN)).toHaveTextContent('other-team@example.com: 10 tokens'));
    // another person's own one: the address its owner sealed for the organizations it is a member of
    expect(line(MAIN)).toHaveTextContent('strangers-own@example.com: 10 tokens');
    // one whose address does not open here: its record ID
    expect(line(MAIN)).toHaveTextContent(`${CLOSED}: 5 tokens`);
    expect(line(MAIN)).not.toHaveTextContent('Subscription of');
    expect(line(MAIN)).not.toHaveTextContent('Name not known yet');
  });

  it.each(['claude', 'openai'])(
    'names a subscription of %s the reader gave away by the address its entry carries',
    async (provider) => {
      await world((w) =>
        body(
          {
            access: 'subscription',
            current: null,
            served: [{ ...served(OTHER, w.me.id, 10, 1), provider }],
            unattributed_tokens: 0,
          },
          undefined,
        ),
      );
      await waitFor(() => expect(line(MAIN)).toHaveTextContent('other-team@example.com: 10 tokens'));
    },
  );

  it('counts the tokens of a subscription without an address as those of none, as the hub answers', async () => {
    // the hub leaves such a record out of `served` and counts its tokens as unattributed (ADR-1892 section 6e)
    await world(() => body({ access: 'subscription', current: null, served: [], unattributed_tokens: 15 }, undefined));
    await screen.findAllByTestId('consumption.session.row');
    expect(line(MAIN)).toHaveTextContent(/^Subscriptions: none reported · 15 tokens without a subscription$/);
  });

  it.each([
    ['another person’s subscription', () => STRANGER],
    ['one the reader gave away', (t: CredWorld) => t.me.id],
  ])('leaves out %s of an older hub, which sends no address, never saying there was none', async (_name, owner) => {
    await world((w) =>
      body(
        {
          access: 'subscription',
          current: null,
          served: [{ ...served(OTHER, owner(w), 10, 0.667), address: undefined }],
          unattributed_tokens: 5,
        },
        undefined,
      ),
    );
    await waitFor(() => expect(line(MAIN)).toHaveTextContent(/^5 tokens without a subscription$/));
  });

  it('names an own record it cannot read by its record ID, and a session that never started', async () => {
    const t = await credWorld();
    setPhase(t.store, 'unlocked');
    t.client.on('GET /v1/me/subscriptions', () => {
      throw new Error('offline');
    });
    putTasks(t.store, [taskRow(t, { task_id: TASK, state: 'stopped' }) as TaskRow]);
    const own = {
      access: 'subscription',
      current: null,
      served: [served(SUB, t.me.id, 10, 1)],
      unattributed_tokens: 0,
    };
    const unstarted = { access: null, current: null, served: [], unattributed_tokens: 0 };
    t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => body(own, unstarted));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t, [{ path: '/', element: <ConsumptionTab orgId={t.org} taskId={TASK} /> }], '/');
    await waitFor(() => expect(line(MAIN)).toHaveTextContent(`Subscriptions: ${SUB}: 10 tokens (100%;`));
    expect(line(CHILD)).toHaveTextContent('now on no subscription (not started)');
  });

  it('moves a session’s relative "last" with the clock within one day (the session rows are not day-frozen)', async () => {
    const t = await world(() =>
      body(
        {
          access: 'subscription',
          current: null,
          served: [served(OTHER, STRANGER, 10, 1)],
          unattributed_tokens: 0,
        },
        { access: 'platform', current: null, served: [], unattributed_tokens: 0 },
      ),
    );
    await waitFor(() => expect(line(MAIN)).toHaveTextContent('other-team@example.com'));
    // a running test run keeps the tab's clock ticking (`useMachines`)
    act(() =>
      putEvents(t.store, t.wg, [
        verified(
          t,
          'test.run',
          {
            run_id: 'tr-000000000009',
            operation_id: '0190f000-0000-7000-8000-000000000009',
            kind: 'unit',
            command: 'npm test',
            cwd: '/workspace',
            size: 'standard',
            state: 'running',
            exit_code: null,
            started_at: '2026-12-04T11:59:00.000Z',
            ended_at: null,
            duration_ms: 0,
            ready_ms: 0,
            summary: null,
            log: null,
            tail: '',
            reason: null,
          },
          { seq: 1 },
        ),
      ]),
    );
    const lastAt = Date.parse('2026-12-04T11:55:00.000Z');
    const last = (now: number) => relativeTime(lastAt, { locale: 'en', timeZone: localTimeZone(), now });
    const later = NOW + 50 * 60_000;
    expect(eventDay(later, { locale: 'en', timeZone: localTimeZone() })).toBe(
      eventDay(NOW, { locale: 'en', timeZone: localTimeZone() }),
    );
    expect(last(later)).not.toBe(last(NOW));
    expect(line(MAIN)).toHaveTextContent(`to ${last(NOW)}`);
    // the same day, 50 minutes on: the next tick shows the newer relative words
    vi.setSystemTime(later);
    await waitFor(() => expect(line(MAIN)).toHaveTextContent(`to ${last(later)}`), { timeout: 3000 });
  });

  it('names an access no catalog knows as the hub sends it', async () => {
    await world((w) =>
      body(
        { access: 'future_kind', current: null, served: [served(OTHER, w.me.id, 1, 1)], unattributed_tokens: 0 },
        undefined,
      ),
    );
    await waitFor(() => expect(line(MAIN)).toHaveTextContent('now on no subscription (future_kind)'));
  });

  it.each([
    ['answered', () => ({ subscriptions: [] })],
    [
      'refused',
      () => {
        throw new Error('offline');
      },
    ],
  ])('forgets own records %s after the tab closed', async (_name, answer) => {
    const t = await credWorld();
    setPhase(t.store, 'unlocked');
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let asked = false;
    t.client.on('GET /v1/me/subscriptions', async () => {
      asked = true;
      await held;
      return answer();
    });
    putTasks(t.store, [taskRow(t, { task_id: TASK, state: 'stopped' }) as TaskRow]);
    const own = {
      access: 'subscription',
      current: null,
      served: [served(SUB, t.me.id, 10, 1)],
      unattributed_tokens: 0,
    };
    t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => body(own, undefined));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t, [{ path: '/', element: <ConsumptionTab orgId={t.org} taskId={TASK} /> }], '/');
    await waitFor(() => expect(asked).toBe(true));
    cleanup();
    release();
    await held;
    expect(screen.queryByTestId('consumption.session.row')).toBeNull();
  });
});

describe('reading the answer', () => {
  const good = {
    access: 'subscription',
    current: null,
    served: [served(SUB, STRANGER, 1, 0.5)],
    unattributed_tokens: 1,
  };

  it('reads the subscriptions of a session, null from an older hub', () => {
    expect(sessionSubscriptions(undefined)).toBeNull();
    expect(sessionSubscriptions(good)).toMatchObject({ access: 'subscription', current: null, unattributedTokens: 1 });
    const current = { subscription_id: SUB, owner_id: STRANGER, primary: false };
    expect(sessionSubscriptions({ ...good, current })?.current).toEqual({ subscriptionId: SUB, ownerId: STRANGER });
    expect(sessionSubscriptions(good)?.served[0]).toMatchObject({ subscriptionId: SUB, ownerId: STRANGER, tokens: 1 });
    // the provider as the hub names it; an older hub names none
    const named = { ...good, served: [{ ...good.served[0], provider: 'openai' }] };
    expect([good, named].map((block) => sessionSubscriptions(block)?.served[0]?.provider)).toEqual([null, 'openai']);
  });

  it.each([
    ['not an object', null],
    ['no list', { ...good, served: 'x' }],
    ['an access that is no text', { ...good, access: 7 }],
    ['no count', { ...good, unattributed_tokens: -1 }],
    ['a current without its ID', { ...good, current: { owner_id: STRANGER, primary: false } }],
    ['a current without its owner', { ...good, current: { subscription_id: SUB, primary: false } }],
    ['a current without its flag', { ...good, current: { subscription_id: SUB, owner_id: STRANGER } }],
    ['a current that is no object', { ...good, current: 'x' }],
    ['an entry that is no object', { ...good, served: ['x'] }],
    ['an entry without IDs', { ...good, served: [{ ...served(SUB, STRANGER, 1, 1), owner_id: 7 }] }],
    ['an entry without a flag', { ...good, served: [{ ...served(SUB, STRANGER, 1, 1), primary: 'no' }] }],
    ['an entry without a time', { ...good, served: [{ ...served(SUB, STRANGER, 1, 1), last_at: 'later' }] }],
    ['an entry without a share', { ...good, served: [{ ...served(SUB, STRANGER, 1, 1), token_share: -1 }] }],
    ['an entry with a share above one', { ...good, served: [{ ...served(SUB, STRANGER, 1, 1), token_share: 1.5 }] }],
    ['an entry without a count', { ...good, served: [{ ...served(SUB, STRANGER, 1, 1), cache_write_tokens: -1 }] }],
  ])('refuses %s, and with it the whole answer', (_name, value) => {
    expect(sessionSubscriptions(value)).toBeUndefined();
    const answer = consumptionBody(TASK);
    const [first, second] = answer.sessions as Record<string, unknown>[];
    expect(taskConsumption({ ...answer, sessions: [first, { ...second, subscriptions: value }] }, TASK)).toBeNull();
  });
});
