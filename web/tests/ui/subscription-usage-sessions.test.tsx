// U-WEB-subscriptions (ADR-103 section 5, the owner's bug of 2026-12-04; calm pages ADR-796): the page of one
// subscription of "Who used how much" lists, on request, below every person the person's sessions on the subscription
// - the task's title where the user reads its workgroup (else what the user may know of it), the last and the first
// use, tokens and requests, the session's ID behind the copy control -, the ten latest of them with the link to the list
// page of all of them, which says when the hub cut the list; an older hub's answer without sessions and a malformed
// session row show nothing of them.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { names as workNames, putSealed, setSwitch, TOPIC as WORK_TOPIC } from '../core/work/fixtures';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { EventEntry } from '../../src/core/store/slices/events';
import { putEvents } from '../../src/core/store/slices/events';
import { setPhase } from '../../src/core/store/slices/session';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { parseUsage } from '../../src/core/subscriptions/usage';
import {
  SubscriptionUsageDetailScreen,
  SubscriptionUsageSessionsScreen,
} from '../../src/ui/screens/subscriptions/SubscriptionUsageScreen';
import { titlesOf } from '../../src/ui/subscriptions/UsagePeople';
import { type SubscriptionKind, subscriptionOf, SUBSCRIPTIONS } from '../../src/core/subscriptions/kinds';
import { STORED } from '../core/credentials/stored';
import { credWorld, type CredWorld, storedRecord } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { taskRow } from '../core/tasks/world';
import { mount } from './chat-world';

const NOW = T0 + 10 * 60_000;
const iso = (at: number) => new Date(at).toISOString();
const SUB = '0190f000-0000-7000-8000-000000000701';
const TASK = '0190f000-0000-7000-8000-000000000711';
const HIDDEN = '0190f000-0000-7000-8000-000000000712';
const UNVERIFIED = '0190f000-0000-7000-8000-000000000713';
const LOADING = '0190f000-0000-7000-8000-000000000714';
const S1 = '0190f000-0000-7000-8000-0000000007a1';
const S2 = '0190f000-0000-7000-8000-0000000007a2';
const S3 = '0190f000-0000-7000-8000-0000000007a3';
const S4 = '0190f000-0000-7000-8000-0000000007a4';
const S5 = '0190f000-0000-7000-8000-0000000007a5';

const use = (session: string, task: string | null, wg: string | null, tokens: number, org: string | null = null) => ({
  session_id: session,
  task_id: task,
  readable: wg !== null,
  wg_id: wg,
  org_id: wg === null ? null : org,
  first_at: iso(NOW - 3600_000),
  last_at: iso(NOW - 600_000),
  requests: 4,
  input_tokens: tokens,
  output_tokens: 0,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  tokens,
});

function person(user: string, rows: unknown[] | undefined, cut = false, sessions = 3): Record<string, unknown> {
  return {
    user_id: user,
    requests: 3,
    input_tokens: 9_000,
    output_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    tokens: 9_000,
    sessions,
    token_share: 1,
    estimated_percent: null,
    ...(rows === undefined ? {} : { by_session: rows }),
    ...(cut ? { by_session_truncated: true } : {}),
  };
}

const title = (t: CredWorld, task: string, text: string, seq: number): EventEntry => ({
  org: t.org,
  scopeId: t.wg,
  scopeSeq: seq,
  receivedAt: null,
  event: {},
  status: 'verified',
  code: null,
  header: { id: `title-${seq}`, kind: 'task.meta', task, author: t.me.id, ts: '2026-12-04T12:00:00.000Z' },
  body: { title: text },
});

async function worldOf(
  kind: SubscriptionKind,
  people: (t: CredWorld) => unknown[],
  at = `/subscriptions/usage/${SUB}`,
): Promise<CredWorld> {
  const provider = subscriptionOf(kind).family;
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  const record = await storedRecord(t, kind, STORED[kind].body, { id: SUB });
  t.client.on(`GET /v1/subscriptions/${SUB}`, () => ({ owner_id: t.me.id, primary: false, record }));
  const stored = iso(NOW);
  const times = { created_at: stored, updated_at: stored };
  const own = { id: SUB, kind, provider, owner_id: t.me.id, primary: false, version: 1, epoch: 1, ...times };
  t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [{ ...own, reading: null }] }));
  const rows = [
    taskRow(t, { task_id: TASK, title_event_id: 'title-1' }) as TaskRow,
    taskRow(t, { task_id: UNVERIFIED, title_event_id: 'tev' }) as TaskRow,
  ];
  putTasks(t.store, rows);
  putEvents(t.store, t.wg, [
    title(t, TASK, 'Quota study', 1),
    {
      ...title(t, UNVERIFIED, 'x', 2),
      status: 'unverifiable',
      code: 'signature_invalid',
      event: { header: { id: 'tev' } },
    },
  ]);
  for (const row of rows) t.client.on(`GET /v1/tasks/${row.task_id}`, () => ({ task: row, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on('GET /v1/me/subscriptions/usage', () => ({
    period: 'five_hour',
    ...NOBODY,
    subscriptions: [
      {
        subscription_id: SUB,
        provider,
        owner_id: t.me.id,
        primary: false,
        own: true,
        since: iso(NOW - 3 * 3600_000),
        until: iso(NOW),
        measured: null,
        total: null,
        people: people(t),
      },
    ],
  }));
  mount(
    t,
    [
      { path: '/subscriptions/usage/:subscription', element: <SubscriptionUsageDetailScreen /> },
      { path: '/subscriptions/usage/:subscription/people/:person', element: <SubscriptionUsageSessionsScreen /> },
    ],
    at,
  );
  return t;
}

const row = (session: string) =>
  screen.getAllByTestId('subusage.session').find((node) => node.dataset.session === session)!;

/** The people of the page, once it is read. */
const people = async () => {
  await waitFor(() => expect(screen.queryAllByTestId('subusage.person').length).toBeGreaterThan(0));
  return screen.getAllByTestId('subusage.person');
};

/** Opens the sessions of a person. */
const sessionsOf = (node: HTMLElement) => fireEvent.click(within(node).getByTestId('subusage.person.sessions.toggle'));

beforeEach(() => vi.useFakeTimers({ now: NOW, toFake: ['Date'] }));
afterEach(() => vi.useRealTimers());

describe.each(SUBSCRIPTIONS)('the sessions of every person on a $kind', ({ kind }) => {
  const world = (people: (t: CredWorld) => unknown[], at?: string) => worldOf(kind, people, at);

  it('lists the sessions only on request, the latest first, with their task where the user reads it', async () => {
    const t = await world((w) => [
      person(
        w.me.id,
        [
          use(S1, TASK, w.wg, 6_000, w.org),
          use(S2, HIDDEN, null, 2_000),
          use(S3, null, null, 500),
          use(S4, UNVERIFIED, w.wg, 500, w.org),
          use(S5, LOADING, w.wg, 500, w.org),
          // as many as the page asks for, of twelve
          ...Array.from({ length: 5 }, (_, index) => use(`${S5.slice(0, -2)}b${index}`, null, null, 1)),
        ],
        true,
        12,
      ),
    ]);
    const [me] = await people();
    // the page names the subscription by its address
    await waitFor(() => expect(screen.getByRole('main')).toHaveTextContent(STORED[kind].email));
    // the page asks for its subscription alone: only then the hub lists the sessions (ADR-103 section 8), ten of each
    expect(t.client.of('GET /v1/me/subscriptions/usage')[0]!.target).toBe(
      `/v1/me/subscriptions/usage?period=five_hour&subscription=${SUB}&by_session=10`,
    );
    // closed until asked for: no session row, no title read
    expect(screen.queryByTestId('subusage.session')).toBeNull();
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(0);
    expect(within(me!).getByTestId('subusage.person.sessions.toggle')).toHaveTextContent('Sessions12');
    sessionsOf(me!);
    expect(screen.getAllByTestId('subusage.session')).toHaveLength(10);
    const all = screen.getByTestId('subusage.sessions.first.show-all');
    expect(all).toHaveAttribute('data-total', '12');
    expect(all).toHaveAttribute('href', `/subscriptions/usage/${SUB}/people/${t.me.id}`);
    expect(row(S1)).toHaveAttribute('data-user', t.me.id);
    expect(within(row(S1)).getByTestId('subusage.session.task.text')).toHaveTextContent(/^Quota study$/);
    // the session's ID is behind the copy control, never on the page, which names the subscription by its
    // address
    expect(within(row(S1)).getByRole('button', { name: 'Copy the ID of Quota study' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('main').textContent).not.toMatch(/[0-9a-f]{8}-[0-9a-f]{4}-/));
    expect(row(S1)).not.toHaveTextContent(S1.slice(0, 8));
    expect(within(row(S1)).getByTestId('subusage.session.tokens')).toHaveTextContent(
      'Input 6K · Output 0 · Cache read 0 · Cache write 0 · Tokens in total 6K · requests 4',
    );
    expect(row(S1)).toHaveTextContent('last used 10 min ago');
    expect(within(row(S1)).getByTestId('subusage.session.first')).toHaveAttribute('data-variant', 'exact');
    expect(within(row(S2)).getByTestId('subusage.session.task.text')).toHaveTextContent('a task you do not read');
    expect(within(row(S3)).getByTestId('subusage.session.task.text')).toHaveTextContent('task no longer known');
    expect(within(row(S4)).getByTestId('subusage.session.task.text')).toHaveTextContent(
      'Title cannot be verified (signature_invalid)',
    );
    // a readable task the browser holds no title of yet: the titles are loaded once for the opened list
    expect(within(row(S5)).getByTestId('subusage.session.task.text')).toHaveTextContent('Loading the task…');
    await waitFor(() => expect(t.client.of(`GET /v1/scopes/${t.wg}/events`).length).toBeGreaterThan(0));
    // the rest is a link away, not a command
    expect(screen.queryByTestId('subusage.session.cut')).toBeNull();
    expect(screen.getByRole('main')).not.toHaveTextContent('agent-platform');
  });

  it('shows no sessions for an older hub, leaves a malformed row out and says nothing of a cut without one', async () => {
    const w = await world((t) => [
      person(t.me.id, undefined),
      person('0190f000-0000-7000-8000-0000000000a2', [
        { session_id: S5 },
        // readable, but from a hub that names no workgroup: no title can be loaded for it
        use(S5, LOADING, t.wg, 10, null),
        use(S2, HIDDEN, null, 1),
      ]),
    ]);
    const found = await people();
    expect(found).toHaveLength(2);
    // equal shares: the order is by the person's ID, so each is found by it
    const me = found.find((node) => node.dataset.user === w.me.id);
    const other = found.find((node) => node.dataset.user !== w.me.id);
    expect(within(me!).queryByTestId('subusage.person.sessions')).toBeNull();
    sessionsOf(other!);
    expect(screen.getAllByTestId('subusage.session')).toHaveLength(2);
    expect(within(row(S5)).getByTestId('subusage.session.task.text')).toHaveTextContent('Loading the task…');
    expect(screen.queryByTestId('subusage.sessions.first.show-all')).toBeNull();
  });

  it('shows ten of the longer list of a hub that does not know the number asked for', async () => {
    await world((w) => [
      person(
        w.me.id,
        Array.from({ length: 12 }, (_, index) => use(`${S5.slice(0, -2)}${20 + index}`, null, null, 1)),
        false,
        12,
      ),
    ]);
    const [me] = await people();
    sessionsOf(me!);
    expect(screen.getAllByTestId('subusage.session')).toHaveLength(10);
    expect(screen.getByTestId('subusage.sessions.first.show-all')).toHaveAttribute('data-total', '12');
  });

  it('has a list page with every session the hub lists, its search, order and the note of a cut', async () => {
    const other = '0190f000-0000-7000-8000-0000000000a2';
    const t = await world(
      (w) => [
        person(
          other,
          [
            use(S1, TASK, w.wg, 6_000, w.org),
            ...Array.from({ length: 11 }, (_, index) => use(`${S5.slice(0, -2)}${20 + index}`, null, null, index)),
          ],
          true,
          612,
        ),
        person(w.me.id, [use(S2, null, null, 1)]),
      ],
      `/subscriptions/usage/${SUB}/people/${other}?period=week`,
    );
    await waitFor(() => expect(screen.queryAllByTestId('subusage.session')).toHaveLength(12));
    // every session the hub lists: no number is asked for
    expect(t.client.of('GET /v1/me/subscriptions/usage')[0]!.target).toBe(
      `/v1/me/subscriptions/usage?period=week&subscription=${SUB}`,
    );
    expect(screen.getAllByTestId('subusage.session').every((node) => node.dataset.user === other)).toBe(true);
    expect(within(row(S1)).getByTestId('subusage.session.task.text')).toHaveTextContent(/^Quota study$/);
    expect(screen.getByTestId('subusage.session.cut')).toHaveTextContent('The hub lists the latest 500 sessions');
    expect(screen.getByTestId('subusage.sessions.all.back')).toHaveAttribute(
      'href',
      `/subscriptions/usage/${SUB}?period=week`,
    );
  });

  it('orders the list page by the last use, or by the tokens, and shows a new title of a task at once', async () => {
    const user = '0190f000-0000-7000-8000-0000000000a2';
    const t = await world(
      (w) => [
        person(user, [
          use(S1, TASK, w.wg, 10, w.org),
          { ...use(S2, HIDDEN, null, 9_000), last_at: iso(NOW - 1_200_000) },
          { ...use(S3, null, null, 500), last_at: iso(NOW - 1_800_000) },
        ]),
      ],
      `/subscriptions/usage/${SUB}/people/${user}`,
    );
    const order = () => screen.queryAllByTestId('subusage.session').map((node) => node.dataset.session);
    await waitFor(() => expect(order()).toEqual([S1, S2, S3]));
    fireEvent.change(screen.getByTestId('subusage.sessions.all.sort'), { target: { value: 'tokens' } });
    expect(order()).toEqual([S2, S3, S1]);
    const text = (session: string) => within(row(session)).getByTestId('subusage.session.task.text');
    expect(text(S1)).toHaveTextContent(/^Quota study$/);
    act(() => {
      putEvents(t.store, t.wg, [title(t, TASK, 'Quota report', 3)]);
      putTasks(t.store, [taskRow(t, { task_id: TASK, title_event_id: 'title-3' }) as TaskRow]);
    });
    await waitFor(() => expect(text(S1)).toHaveTextContent(/^Quota report$/));
    expect(text(S2)).toHaveTextContent('a task you do not read');
    expect(text(S3)).toHaveTextContent('task no longer known');
    expect(order()).toEqual([S2, S3, S1]);
  });

  it('shows the list page no more once the browser is locked', async () => {
    const user = '0190f000-0000-7000-8000-0000000000a2';
    const t = await world(() => [person(user, [use(S2, null, null, 1)])], `/subscriptions/usage/${SUB}/people/${user}`);
    await waitFor(() => expect(screen.queryAllByTestId('subusage.session')).toHaveLength(1));
    act(() => setPhase(t.store, 'locked'));
    // the sign-in, a page of another part of the app
    expect(await screen.findByTestId('elsewhere')).toBeInTheDocument();
    expect(screen.queryByTestId('subusage.session')).toBeNull();
  });

  it('says so when the person used the subscription in no session of the period', async () => {
    await world((w) => [person(w.me.id, [])], `/subscriptions/usage/${SUB}/people/${UNVERIFIED}`);
    expect(await screen.findByTestId('subusage.sessions.none')).toBeInTheDocument();
    expect(screen.queryByTestId('subusage.session')).toBeNull();
  });

  it("names a session's task by its key on a cold start, after a late switch (WM-06)", async () => {
    const t = await world((w) => [person(w.me.id, [use(S1, TASK, w.wg, 6_000, w.org)])]);
    setSwitch(t.store, false);
    putTasks(t.store, [
      taskRow(t, {
        task_id: TASK,
        title_event_id: 'title-1',
        number: 7,
        key: { topic_id: WORK_TOPIC, number: 12 },
      }) as TaskRow,
    ]);
    // the names are not in the store: the list pulls them (the hub's answer stands for the opened names)
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      if (decodeURIComponent(target).includes('topic.key')) putSealed(t.store, t.org, workNames(t.org));
      return { events: [], next_after: null, head: 0 };
    });
    const [me] = await people();
    sessionsOf(me!);
    const text = () => within(row(S1)).getByTestId('subusage.session.task.text');
    expect(text()).toHaveTextContent(/^Quota study$/);
    act(() => setSwitch(t.store, true));
    await waitFor(() => expect(text()).toHaveTextContent(/^SEC-12 Quota study$/));
  });

  it("reads the row of a session's task the store does not hold once and names it by its key (WM-06)", async () => {
    const t = await world((w) => [person(w.me.id, [use(S1, TASK, w.wg, 6_000, w.org)])]);
    setSwitch(t.store, true);
    // no row of the task in the store (the world put one): the list has it read
    t.store.update('tasks', (slice) => {
      const { [TASK]: _gone, ...rest } = slice.tasks;
      return { ...slice, tasks: rest };
    });
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: taskRow(t, {
        task_id: TASK,
        title_event_id: 'title-1',
        number: 7,
        key: { topic_id: WORK_TOPIC, number: 12 },
      }),
      sessions: [],
    }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      if (decodeURIComponent(target).includes('topic.key')) putSealed(t.store, t.org, workNames(t.org));
      return { events: [], next_after: null, head: 0 };
    });
    expect(t.store.getState().tasks.tasks[TASK]).toBeUndefined();
    const [me] = await people();
    sessionsOf(me!);
    await waitFor(() =>
      expect(within(row(S1)).getByTestId('subusage.session.task.text')).toHaveTextContent(/^SEC-12 Quota study$/),
    );
    expect(t.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(1);
  });

  it('reads no title when no session has a readable task', async () => {
    const t = await world((w) => [person(w.me.id, [use(S2, HIDDEN, null, 1)])]);
    const [me] = await people();
    sessionsOf(me!);
    expect(screen.getAllByTestId('subusage.session')).toHaveLength(1);
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(0);
  });
});

describe('the tasks whose titles a list of sessions reads', () => {
  it('names each readable task once, with its workgroup and organization', () => {
    const rows = [
      use(S1, TASK, 'wg', 1, 'org'),
      use(S2, TASK, 'wg', 1, 'org'),
      use(S3, null, 'wg', 1, 'org'),
      use(S4, HIDDEN, null, 1),
      use(S5, LOADING, 'wg', 1, null),
    ];
    const sessions = parseUsage({
      period: 'week',
      ...NOBODY,
      subscriptions: [
        {
          subscription_id: SUB,
          owner_id: SUB,
          own: false,
          since: iso(NOW),
          until: iso(NOW),
          measured: null,
          total: null,
          people: [person(SUB, rows)],
        },
      ],
    }).subscriptions[0]!.people[0]!.bySession;
    expect(sessions).toHaveLength(5);
    expect(titlesOf(sessions)).toEqual([{ org_id: 'org', wg_id: 'wg', task_id: TASK, title_event_id: null }]);
    expect(titlesOf([])).toEqual([]);
  });
});

/** The people across subscriptions of an answer whose people this suite does not look at. */
const NOBODY = {
  people: [],
  people_total: {
    people: 0,
    requests: 0,
    input_tokens: 0,
    output_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    tokens: 0,
    sessions: 0,
    quota_percent: null,
  },
};

describe('reading the sessions', () => {
  const answer = (rows: unknown) => ({
    period: 'week',
    ...NOBODY,
    subscriptions: [
      {
        subscription_id: SUB,
        owner_id: SUB,
        own: false,
        since: iso(NOW),
        until: iso(NOW),
        measured: null,
        total: null,
        people: [person(SUB, rows as unknown[])],
      },
    ],
  });
  const good = use(S1, TASK, 'wg', 1, 'org');

  it.each([
    ['not an object', 'x'],
    ['no session ID', { ...good, session_id: 7 }],
    ['no flag', { ...good, readable: 'yes' }],
    ['a task that is no text', { ...good, task_id: 7 }],
    ['no task at all', { ...good, task_id: undefined }],
    ['a workgroup that is no text', { ...good, wg_id: 7 }],
    ['an organization that is no text', { ...good, org_id: 7 }],
    ['a count that is no count', { ...good, requests: -1 }],
    ['a time that is no time', { ...good, first_at: 'today' }],
    ['no last use', { ...good, last_at: null }],
  ])('leaves out %s', (_name, value) => {
    const [found] = parseUsage(answer([value, good])).subscriptions[0]!.people;
    expect(found!.bySession.map((item) => item.sessionId)).toEqual([S1]);
    expect(found!.bySessionTruncated).toBe(false);
  });

  it('reads a list that is no list as none, and a row of a hub before the workgroup was named', () => {
    expect(parseUsage(answer('x')).subscriptions[0]!.people[0]!.bySession).toEqual([]);
    const older: Record<string, unknown> = { ...good };
    delete older.wg_id;
    delete older.org_id;
    const [found] = parseUsage(answer([older])).subscriptions[0]!.people;
    expect(found!.bySession[0]).toMatchObject({ wgId: null, orgId: null, readable: true });
  });
});
