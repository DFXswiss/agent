// U-WEB-subscriptions (ADR-103 section 5, the owner's bug of 2026-12-04): the sub-page "Who used how much" lists below
// every person the person's sessions on the subscription - session, first and last use, the task's title where the
// user reads its workgroup (else what the user may know of it), tokens and requests - and says when the hub cut the
// list; an older hub's answer without sessions and a malformed session row show nothing of them.
import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { EventEntry } from '../../src/core/store/slices/events';
import { putEvents } from '../../src/core/store/slices/events';
import { setPhase } from '../../src/core/store/slices/session';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { parseUsage } from '../../src/core/subscriptions/usage';
import { SubscriptionUsageScreen } from '../../src/ui/screens/subscriptions/SubscriptionUsageScreen';
import { credWorld, type CredWorld } from '../core/credentials/world';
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

const use = (session: string, task: string | null, wg: string | null, tokens: number) => ({
  session_id: session,
  task_id: task,
  readable: wg !== null,
  wg_id: wg,
  first_at: iso(NOW - 3600_000),
  last_at: iso(NOW - 600_000),
  requests: 4,
  input_tokens: tokens,
  output_tokens: 0,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  tokens,
});

function person(user: string, rows: unknown[] | undefined, cut = false): Record<string, unknown> {
  return {
    user_id: user,
    requests: 3,
    input_tokens: 9_000,
    output_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    tokens: 9_000,
    sessions: 3,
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

async function world(people: (t: CredWorld) => unknown[]): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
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
    subscriptions: [
      {
        subscription_id: SUB,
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
  mount(t, [{ path: '/subscriptions/usage', element: <SubscriptionUsageScreen /> }], '/subscriptions/usage');
  return t;
}

const row = (session: string) =>
  screen.getAllByTestId('subusage.session').find((node) => node.dataset.session === session)!;

beforeEach(() => vi.useFakeTimers({ now: NOW, toFake: ['Date'] }));
afterEach(() => vi.useRealTimers());

describe('the sessions of every person', () => {
  it('lists each session with its task where the user reads it, and says when the list was cut', async () => {
    await world((t) => [
      person(
        t.me.id,
        [
          use(S1, TASK, t.wg, 6_000),
          use(S2, HIDDEN, null, 2_000),
          use(S3, null, null, 500),
          use(S4, UNVERIFIED, t.wg, 500),
          use(S5, LOADING, t.wg, 500),
        ],
        true,
      ),
    ]);
    await waitFor(() => expect(screen.getAllByTestId('subusage.session')).toHaveLength(5));
    expect(row(S1)).toHaveAttribute('data-user');
    expect(row(S1)).toHaveTextContent(`Session ${S1.slice(0, 8)},`);
    expect(within(row(S1)).getByTestId('subusage.session.task')).toHaveTextContent('Quota study');
    expect(row(S1)).toHaveTextContent('6K');
    expect(row(S1)).toHaveTextContent('requests: 4');
    expect(within(row(S2)).getByTestId('subusage.session.task')).toHaveTextContent('a task you do not read');
    expect(within(row(S3)).getByTestId('subusage.session.task')).toHaveTextContent('task no longer known');
    expect(within(row(S4)).getByTestId('subusage.session.task')).toHaveTextContent('task title not verifiable');
    // a readable task the browser does not hold yet: loaded like a linked task's
    expect(within(row(S5)).getByTestId('subusage.session.task')).toHaveTextContent('loading the task');
    expect(screen.getByTestId('subusage.session.cut')).toHaveTextContent('Only the latest 500 sessions');
  });

  it('shows no session rows for an older hub and leaves a malformed row out', async () => {
    await world((t) => [
      person(t.me.id, undefined),
      person('0190f000-0000-7000-8000-0000000000a2', [{ session_id: S5 }, use(S5, TASK, t.wg, 10)]),
    ]);
    await waitFor(() => expect(screen.getAllByTestId('subusage.person')).toHaveLength(2));
    expect(screen.getAllByTestId('subusage.session')).toHaveLength(1);
    expect(screen.queryByTestId('subusage.session.cut')).toBeNull();
  });
});

describe('reading the sessions', () => {
  const answer = (rows: unknown) => ({
    period: 'week',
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
  const good = use(S1, TASK, 'wg', 1);

  it.each([
    ['not an object', 'x'],
    ['no session ID', { ...good, session_id: 7 }],
    ['no flag', { ...good, readable: 'yes' }],
    ['a task that is no text', { ...good, task_id: 7 }],
    ['a count that is no count', { ...good, requests: -1 }],
    ['a time that is no time', { ...good, first_at: 'today' }],
    ['no last use', { ...good, last_at: null }],
  ])('leaves out %s', (_name, value) => {
    const [found] = parseUsage(answer([value, good])).subscriptions[0]!.people;
    expect(found!.bySession.map((item) => item.sessionId)).toEqual([S1]);
    expect(found!.bySessionTruncated).toBe(false);
  });

  it('reads a list that is no list as none', () => {
    expect(parseUsage(answer('x')).subscriptions[0]!.people[0]!.bySession).toEqual([]);
  });
});
