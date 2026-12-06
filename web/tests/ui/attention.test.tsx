// U-WEB-ui-attention (the start page, KOR-39): the home of an organization in jsdom against the core test world – the
// DFX Work page head and welcome state with one overview of all tasks (one set of tiles over every org, every open task
// in exactly one, their sum, "Finished today", the list of exactly a tile's tasks right below, the other orgs), the
// subscriptions that need their owner first in "Needs a decision", the entries of a list (reason in plain words,
// owner, agent state, time in the list, helpers), the actions without opening the task, read-only users without
// controls, entries of unknown or unreadable tasks, the agent tree, the window of a long list, live frames,
// reconnects, errors, the composer suggestions, Home badge and notification text. The Playwright specs run the same
// page against the hub.
import { act, cleanup as cleanupAll, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { openEvent } from '../../src/core/crypto/event';
import { createI18n, formatClock, localTimeZone } from '../../src/core/i18n';
import { epochKey, WG } from '../../src/core/log/state';
import { applyFrame, frameHandlers } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import {
  type AttentionRow,
  flushAttention,
  inList,
  type ListKind,
  putSummary,
  queueAttention,
} from '../../src/core/store/slices/attention';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { putOperations } from '../../src/core/store/slices/operations';
import { addKeys, ensureOrg, setLog } from '../../src/core/store/slices/orgs';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { putSession, type SessionRow } from '../../src/core/store/slices/tasks';
import { I18nProvider } from '../../src/ui/i18n';
import { BottomNav } from '../../src/ui/responsive/BottomNav';
import { AttentionBadge } from '../../src/ui/screens/home/Badge';
import { HomeScreen, shownTile } from '../../src/ui/screens/home/HomeScreen';
import { nav } from '../../src/ui/screens/home/nav';
import { OTHER_ORGS_MS } from '../../src/ui/screens/home/Overview';
import { NotificationText } from '../../src/ui/screens/notifications/text';
import { durationLabel } from '../../src/ui/screens/tasks/TaskItem';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { Nav } from '../../src/ui/shell/Nav';
import { type CredWorld, storedRecord } from '../core/credentials/world';
import { idOf, World } from '../core/log/world';
import { at, record } from '../core/attention/rows';
import { sessionRow, taskRow, type TaskWorld, taskWorld, type WorldOptions } from '../core/tasks/world';

const OP = '0190f000-0000-7000-8000-0000000000b1';
const DEVICE = '0190f000-0000-7000-8000-0000000000d1';
const [Q, A, E, F] = ['201', '202', '203', '204'].map((n) => `0190f000-0000-7000-8000-000000000${n}`) as [
  string,
  string,
  string,
  string,
];
const SUMMARY = {
  needs_decision: 2,
  needs_decision_mine: 1,
  blocked: 3,
  working: 1,
  done_since: 4,
  open_working: 1,
  open_waiting: 2,
  open_no_agent: 5,
  closed_since: 2,
  open_answer: 1,
  open_person: 0,
  open_merge: 1,
  open_decision: 0,
  open_stuck: 3,
  open_paused: 0,
  open_result: 2,
  open_todo: 0,
};
const EMPTY_SUMMARY = {
  needs_decision: 0,
  needs_decision_mine: 0,
  blocked: 0,
  working: 0,
  done_since: 0,
  open_working: 0,
  open_waiting: 0,
  open_no_agent: 0,
  closed_since: 0,
  open_answer: 0,
  open_person: 0,
  open_merge: 0,
  open_decision: 0,
  open_stuck: 0,
  open_paused: 0,
  open_result: 0,
  open_todo: 0,
};

const taskCounts = (total: number) => ({
  by_status: { todo: 0, inProgress: 0, completed: total },
  by_urgency: { low: 0, normal: total, high: 0, urgent: 0 },
  by_situation: {
    answer: 0,
    person: 0,
    merge: 0,
    decision: 0,
    stuck: 0,
    paused: 0,
    result: 0,
    todo: 0,
    working: 0,
  },
  total,
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function wrap(t: TaskWorld, children: ReactNode) {
  const app = { store: t.store, tasks: t.context } as never;
  return (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>{children}</I18nProvider>
    </AppEnvProvider>
  );
}

function mount(t: TaskWorld, path = `/o/${t.org}`) {
  const router = createMemoryRouter(
    [
      { path: '/o/:org', element: <HomeScreen /> },
      { path: '*', element: <p data-testid="elsewhere">elsewhere</p> },
    ],
    { initialEntries: [path] },
  );
  render(wrap(t, <RouterProvider router={router} />));
  return router;
}

type Groups = Partial<Record<string, unknown[]>>;

/** A world whose hub answers the groups (by category) and the counters. */
async function world(groups: (t: TaskWorld) => Groups = () => ({}), options: WorldOptions = {}) {
  const t = await taskWorld(options);
  const items = groups(t);
  t.client.on(`GET /v1/orgs/${t.org}/attention`, (_body, target) => {
    const query = new URLSearchParams(target.split('?')[1]);
    const situation = query.get('situation');
    if (situation !== null) {
      // a situation (HOT-53): every prepared record of it, as the hub selects them by record
      const kind = (situation === 'closed' ? 'closed' : `situation:${situation}`) as ListKind;
      const all = Object.values(items).flatMap((list) => (list ?? []) as { attention: AttentionRow }[]);
      const seen = new Set<string>();
      const found = all.filter((one) => {
        const fresh = !seen.has(one.attention.task_id) && inList(kind, one.attention);
        seen.add(one.attention.task_id);
        return fresh;
      });
      return { items: found, next_before: null };
    }
    const category = query.get('category') ?? `overview:${query.get('overview')}`;
    return { items: items[category] ?? [], next_before: null };
  });
  t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => SUMMARY);
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => taskCounts(1));
  for (const scope of [t.org, t.wg])
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return t;
}

function emptyOrg(t: TaskWorld): void {
  t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => EMPTY_SUMMARY);
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => taskCounts(0));
}

const item = (
  t: TaskWorld,
  task: string,
  attention: Record<string, unknown> = {},
  row: Record<string, unknown> = {},
) => ({
  task: taskRow(t, { task_id: task, main_session_id: null, ...row }),
  attention: record(task, attention),
});

function entry(task: string): HTMLElement {
  return screen.getAllByTestId('attention.item').find((node) => node.dataset.task === task)!;
}

const verified = (t: TaskWorld, seq: number, header: Record<string, unknown>, body: unknown): EventEntry => ({
  org: t.org,
  scopeId: t.wg,
  scopeSeq: seq,
  receivedAt: null,
  event: { header },
  status: 'verified',
  code: null,
  header: { id: `e${seq}`, ts: '2026-11-21T12:00:00.000Z', ...header },
  body,
});

/** The texts of the prompts sent to `task` (opened with the workgroup key). */
async function sent(t: TaskWorld, task: string): Promise<string[]> {
  const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
  const sig = b64uDecode(t.me.identity.public().sig);
  return Promise.all(
    t.client.of(`POST /v1/tasks/${task}/prompts`).map(async (call) => {
      const event = (call.body as { event: never }).event;
      return (JSON.parse(fromUtf8(await openEvent(key, event, sig))) as { text: string }).text;
    }),
  );
}

describe('situation view', () => {
  it('deduplicates only an automatic agent name equal to the verified card title', async () => {
    const t = await world((w) => ({
      needs_decision: [
        item(w, 'automatic', { reason: 'question' }, { number: 1 }),
        item(w, 'given', { reason: 'question' }, { name_event_id: 'e3', number: 2 }),
      ],
    }));
    putEvents(t.store, t.wg, [
      verified(t, 1, { kind: 'task.meta', task: 'automatic', author: t.me.id }, { title: 'Review the plan' }),
      verified(t, 2, { kind: 'task.meta', task: 'given', author: t.me.id }, { title: 'Human reviewer' }),
      verified(t, 3, { kind: 'task.agent_name', task: 'given', author: t.me.id }, { name: 'Human reviewer' }),
    ]);
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(2));

    expect(within(entry('automatic')).getByTestId('tasks.row.title')).toHaveTextContent('Review the plan');
    expect(within(entry('automatic')).queryByTestId('tasks.row.agent.name')).toBeNull();
    expect(within(entry('automatic')).getByTestId('tasks.row.agent.handle')).toHaveTextContent('#1');
    expect(within(entry('given')).getByTestId('tasks.row.title')).toHaveTextContent('Human reviewer');
    expect(within(entry('given')).getByTestId('tasks.row.agent.name')).toHaveTextContent('Human reviewer');
    expect(within(entry('given')).getByTestId('tasks.row.agent.handle')).toHaveTextContent('#2');
  });

  it('waits while the signed-in user is not known yet', async () => {
    const t = await world(() => ({}));
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    mount(t);
    expect(screen.getByTestId('home.loading')).toBeInTheDocument();
    act(() => t.store.update('me', (me) => ({ ...me, userId: t.me.id })));
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
  });

  it('shows the list of each tile with its entries', async () => {
    const t = await world((w) => ({
      needs_decision: [item(w, 'q', { reason: 'question' })],
      'situation:stuck': [item(w, 'r', { category: 'blocked', reason: 'operation_refused' })],
      working: [
        item(
          w,
          'w',
          { category: 'working', reason: 'subagents', subagents_total: 3, subagents_active: 2 },
          { main_session_id: 'mw' },
        ),
        item(w, 'w2', { category: 'working', reason: 'later_phase' }),
        // the record still says "working", the main session already ended its turn
        item(
          w,
          'w3',
          { category: 'working', reason: 'working', subagents_total: 1, subagents_active: 0 },
          { main_session_id: 'm3' },
        ),
      ],
    }));
    putSession(t.store, sessionRow(t, { session_id: 'mw', task_id: 'w', state: 'idle' }) as SessionRow, [], 0);
    putSession(t.store, sessionRow(t, { session_id: 'm3', task_id: 'w3', state: 'idle' }) as SessionRow, [], 0);
    putEvents(t.store, t.wg, [verified(t, 1, { kind: 'task.meta', task: 'q', author: t.me.id }, { title: 'Ask me' })]);
    const profile = { kind: 'member.profile', ref: t.me.id, author: t.me.id };
    putEvents(t.store, t.org, [{ ...verified(t, 1, profile, { display_name: 'Bob' }), scopeId: t.org }]);
    const router = mount(t);
    // the first tile's list: what needs a decision
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    const lists = () => screen.getAllByTestId(/^attention\.group\./).map((node) => node.dataset.testid);
    expect(lists()).toEqual(['attention.group.situation:answer']);
    expect(screen.getByTestId('attention.group.situation:answer')).toHaveTextContent('Waiting for an answer');
    expect(within(entry('q')).getByTestId('tasks.row.title')).toHaveTextContent('Ask me');
    // the signed author of the title is a member: named; a task without a known author shows the neutral word
    expect(within(entry('q')).getByTestId('tasks.row.owner')).toHaveTextContent(/^Bob$/);
    // one state per card: the state word alone (the question says no more), no ticket status, no task or agent state
    expect(within(entry('q')).getByTestId('attention.item.state')).toHaveTextContent(/^Question for you$/);
    expect(within(entry('q')).getByTestId('attention.item.state')).toHaveAttribute('data-state', 'question');
    expect(within(entry('q')).queryByTestId('attention.item.reason')).toBeNull();
    expect(within(entry('q')).queryByTestId('tasks.row.status')).toBeNull();
    expect(within(entry('q')).queryByTestId('tasks.row.state')).toBeNull();
    expect(within(entry('q')).getByTestId('attention.item.since')).toHaveTextContent(/^Waiting for /);
    fireEvent.click(screen.getByTestId('overview.count.stuck'));
    expect(router.state.location.search).toBe('?show=stuck');
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(lists()).toEqual(['attention.group.situation:stuck']);
    expect(within(entry('r')).getByTestId('tasks.row.owner')).toHaveTextContent(/^Member$/);
    expect(within(entry('r')).getByTestId('attention.item.state')).toHaveTextContent('Failed · An action was refused');
    expect(within(entry('r')).getByTestId('attention.item.reason')).toHaveTextContent('An action was refused');
    // a refused action offers no further step than opening the task
    expect(within(entry('r')).queryByTestId('attention.actions')).toBeNull();
    expect(within(entry('r')).getByTestId('attention.open')).toHaveAttribute('href', `/o/${t.org}/t/r`);
    fireEvent.click(screen.getByTestId('overview.count.working'));
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(3));
    expect(within(entry('w')).getByTestId('attention.item.subagents')).toHaveTextContent('2 of 3 helpers active');
    // under "Running" a card whose agent ended its turn says so twice alike: never "Running for …" beside "Result ready"
    expect(within(entry('w3')).getByTestId('attention.item.state')).toHaveTextContent(
      /^Result ready – waiting for you$/,
    );
    expect(within(entry('w3')).getByTestId('attention.item.since')).toHaveTextContent(/^Finished /);
    expect(within(entry('w3')).queryByTestId('attention.item.subagents')).toBeNull();
    // helpers work while the main agent waits for them: a session works, and the card says so once
    expect(within(entry('w')).getByTestId('attention.item.state')).toHaveTextContent(
      /^Agent is working · Helpers are working$/,
    );
    expect(within(entry('w')).queryByTestId('attention.item.agent')).toBeNull();
    expect(within(entry('w')).getByTestId('attention.item.since')).toHaveTextContent(/^Running for /);
    // an unknown phase reads as the category's state word alone
    expect(within(entry('w2')).getByTestId('attention.item.state')).toHaveTextContent(/^Agent is working$/);
    expect(within(entry('w2')).queryByTestId('attention.item.reason')).toBeNull();
    expect(within(entry('w2')).queryByTestId('attention.item.subagents')).toBeNull();
    // the suggestions are behind a toggle once the organization has tasks; the welcome card is not
    expect(screen.queryByTestId('home.welcome')).toBeNull();
    expect(screen.queryByTestId('composer.chips')).toBeNull();
    fireEvent.click(screen.getByTestId('home.suggestions'));
    expect(screen.getByTestId('composer.chips')).toBeInTheDocument();
    // "Finished today": the tasks closed since local midnight, and the link to the default workgroup's tasks
    fireEvent.click(screen.getByTestId('overview.count.done'));
    expect(screen.getByTestId('home.all-tasks')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}`);
    await waitFor(() =>
      expect(t.client.calls.map((call) => call.target)).toContainEqual(
        expect.stringMatching(new RegExp(`^/v1/orgs/${t.org}/attention\\?situation=closed&.*since=`)),
      ),
    );
    // the first tile again: the address names none
    fireEvent.click(screen.getByTestId('overview.count.answer'));
    expect(router.state.location.search).toBe('');
  });

  it('opens the composer suggestions when the organization has no task and says when a list is empty', async () => {
    const t = await world();
    emptyOrg(t);
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('attention.empty')).toHaveLength(1));
    expect(screen.getByTestId('composer.chips')).toBeInTheDocument();
    expect(screen.queryByTestId('home.suggestions')).toBeNull();
    expect(screen.getByTestId('home.welcome')).toHaveTextContent('Your private organization is ready.');
    expect(screen.getByTestId('home.welcome.task')).toHaveAttribute('href', '#composer-prompt');
    expect(screen.getByTestId('home.welcome.subscription')).toHaveAttribute(
      'href',
      '/settings#settings-subscription-logins',
    );
    expect(screen.getByTestId('home.welcome.people')).toHaveAttribute('href', `/o/${t.org}/members`);
    fireEvent.click(screen.getByTestId('home.welcome.task'));
    expect(screen.getByTestId('composer.prompt')).toHaveFocus();
    const texts: (string | null)[] = [];
    for (const name of ['answer', 'person', 'merge', 'decision', 'stuck', 'result', 'working', 'done']) {
      fireEvent.click(screen.getByTestId(`overview.count.${name}`));
      await waitFor(() => expect(screen.getByTestId('attention.empty')).toBeInTheDocument());
      texts.push(screen.getByTestId('attention.empty').textContent);
    }
    expect(texts).toEqual([
      'No question or approval waits.',
      'No task waits for a person.',
      'No pull request waits for the merge.',
      'Nothing waits for a decision.',
      'Nothing is stuck.',
      'No result waits.',
      'No agent is running.',
      'Nothing has finished today yet.',
    ]);
  });

  it('keeps the daily suggestions but omits first steps when an earlier task exists', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => EMPTY_SUMMARY);
    mount(t);
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`)).toHaveLength(1));
    expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`)[0]?.target).toBe(`/v1/orgs/${t.org}/tasks/counts`);
    expect(screen.getByTestId('composer.chips')).toBeInTheDocument();
    expect(screen.queryByTestId('home.suggestions')).toBeNull();
    expect(screen.queryByTestId('home.welcome')).toBeNull();
  });

  it('stops claiming first steps when the all-time count becomes unavailable', async () => {
    const t = await world();
    emptyOrg(t);
    mount(t);
    expect(await screen.findByTestId('home.welcome')).toBeInTheDocument();
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => {
      throw new HubError('unavailable', 503);
    });
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`)).toHaveLength(2));
    expect(screen.getByTestId('composer.chips')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId('home.welcome')).toBeNull());
  });

  it('does not carry a verified empty count across an organization switch', async () => {
    const t = await world();
    emptyOrg(t);
    const router = mount(t);
    expect(await screen.findByTestId('home.welcome')).toBeInTheDocument();

    const other = new World(await idOf('switch org'), await idOf('switch default wg'));
    other.add(t.ada);
    await other.batch(t.ada, [
      {
        type: 'genesis',
        subject: t.ada.id,
        pub: t.ada.identity.public(),
        default_wg: other.defaultWg,
        private: false,
      },
    ]);
    ensureOrg(t.store, other.org);
    setLog(t.store, other.org, other.log!);
    addKeys(t.store, other.org, other.held.get(t.me.id)!);
    putSummary(t.store, other.org, EMPTY_SUMMARY);
    t.client.on(`GET /v1/orgs/${other.org}/attention`, () => ({ items: [], next_before: null }));
    t.client.on(`GET /v1/orgs/${other.org}/attention/summary`, () => EMPTY_SUMMARY);
    for (const scope of [other.org, other.defaultWg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    let answer!: (value: unknown) => void;
    t.client.on(
      `GET /v1/orgs/${other.org}/tasks/counts`,
      () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );

    await act(() => router.navigate(`/o/${other.org}`));
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${other.org}/tasks/counts`)).toHaveLength(1));
    expect(screen.queryByTestId('home.welcome')).toBeNull();
    await act(async () => answer(taskCounts(0)));
    expect(await screen.findByTestId('home.welcome')).toHaveTextContent('Your organization is ready.');
  });

  it('leaves the welcome task anchor default intact when the composer field is unavailable', async () => {
    const t = await world();
    emptyOrg(t);
    mount(t);
    const task = await screen.findByTestId('home.welcome.task');
    const query = vi.spyOn(document, 'querySelector').mockReturnValueOnce(null);
    try {
      expect(fireEvent.click(task)).toBe(true);
    } finally {
      query.mockRestore();
    }
  });

  it('uses a neutral welcome when the organization is not private, and keeps analysis in the bar', async () => {
    const t = await world(() => ({}), { private: false });
    emptyOrg(t);
    mount(t);
    await waitFor(() => expect(screen.getByTestId('home.welcome')).toBeInTheDocument());
    const welcome = screen.getByTestId('home.welcome');
    expect(welcome).toHaveTextContent('Your organization is ready.');
    expect(welcome).not.toHaveTextContent('private');
    const bar = screen.getByTestId('composer.bar');
    expect(bar).toContainElement(screen.getByTestId('analysis.open'));
    expect(bar).toContainElement(screen.getByTestId('composer.send'));
    expect(screen.getByTestId('home.context').contains(screen.getByTestId('analysis.open'))).toBe(false);
  });

  it('uses the neutral welcome for an admitted non-founder of a private organization', async () => {
    const t = await world(() => ({}), { member: true });
    emptyOrg(t);
    expect(t.world.state.private).toBe(true);
    expect(t.world.state.member(t.me.id)?.sig).not.toBe(t.world.state.founder);
    mount(t);
    const welcome = await screen.findByTestId('home.welcome');
    expect(welcome).toHaveTextContent('Your organization is ready.');
    expect(welcome).not.toHaveTextContent('Your private organization is ready.');
    expect(screen.getByTestId('home.welcome.task')).toHaveAttribute('href', '#composer-prompt');
    expect(screen.queryByTestId('home.welcome.people')).toBeNull();
  });

  it('keeps the empty-organization welcome without unavailable controls after verified membership removal', async () => {
    const t = await world(() => ({}), { member: true });
    await t.world.batch(t.ada, [{ type: 'remove', subject: t.me.id }]);
    setLog(t.store, t.org, t.world.log!);
    emptyOrg(t);
    mount(t);
    const welcome = await screen.findByTestId('home.welcome');
    expect(welcome).toHaveTextContent('Your organization is ready.');
    expect(screen.queryByTestId('home.welcome.task')).toBeNull();
    expect(screen.queryByTestId('home.welcome.people')).toBeNull();
    expect(screen.getByTestId('home.welcome.subscription')).toHaveAttribute(
      'href',
      '/settings#settings-subscription-logins',
    );
    expect(screen.queryByTestId('composer.prompt')).toBeNull();
    expect(screen.getByTestId('home.read-only')).toBeInTheDocument();
  });

  it('puts a subscription that needs its owner first into "Needs a decision" and counts it in its tile', async () => {
    const SUB = '0190f000-0000-7000-8000-0000000006a1';
    const at = '2026-11-21T00:00:00.000Z';
    const need = { cause: 'token_expired', blocker: 'human_check', since: at };
    const listed = (needs: boolean) => ({
      subscriptions: [
        {
          id: SUB,
          owner_id: 'x',
          primary: false,
          version: 1,
          epoch: 1,
          created_at: at,
          updated_at: at,
          reading: { fetched_at: at, device_id: null, unreadable: true, windows: [] },
          need: needs ? need : null,
        },
      ],
    });
    /** The record of the subscription, sealed by the user (it verifies: one that does not is "not verifiable" and asks
     *  nobody, ADR-082 section 9.14). */
    const serveRecord = async (w: TaskWorld) => {
      w.client.on('GET /v1/wraps', () => ({ wraps: [{ ...w.credWrap, created_at: at }] }));
      // the record needs only the user and its `CK` of the task world (no device, no credential store)
      const world = w as unknown as CredWorld;
      const sealed = await storedRecord(
        world,
        'claude_subscription',
        { kind: 'setup_token', email: null },
        { id: SUB },
      );
      w.client.on(`GET /v1/subscriptions/${SUB}`, () => ({ owner_id: w.me.id, primary: false, record: sealed }));
    };
    const tile = () => screen.getByTestId('overview.count.decision');
    // only the subscription asks: the list is not empty, the tile counts it (0 tasks of the summary + 1), the sum of the
    // open tasks does not (it is no task)
    const t = await world();
    t.client.on('GET /v1/me/subscriptions', () => listed(true));
    await serveRecord(t);
    const router = mount(t, `/o/${t.org}?show=decision`);
    const group = screen.getByTestId('attention.group.situation:decision');
    const entry = await within(group).findByTestId('attention.subscription');
    expect(entry).toHaveAttribute('data-key', SUB);
    expect(entry).toHaveTextContent('Check needed – pass the check now');
    expect(within(entry).getByTestId('subscriptions.need.action')).toHaveAttribute(
      'href',
      `/subscriptions?login=${SUB}`,
    );
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '1'));
    expect(screen.getByTestId('overview.total')).toHaveAttribute('data-count', '8');
    expect(within(group).queryByTestId('attention.empty')).toBeNull();
    // the list of another tile shows no subscription; the first tile shows it again
    fireEvent.click(screen.getByTestId('overview.count.working'));
    expect(router.state.location.search).toBe('?show=working');
    expect(await screen.findByTestId('attention.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('attention.subscription')).toBeNull();
    fireEvent.click(tile());
    expect(await screen.findByTestId('attention.subscription')).toBeInTheDocument();
    // with a task as well: the subscription stands first
    const both = await world((w) => ({ needs_decision: [item(w, 'q', { reason: 'credit_empty' })] }));
    both.client.on('GET /v1/me/subscriptions', () => listed(true));
    await serveRecord(both);
    cleanupAll();
    mount(both, `/o/${both.org}?show=decision`);
    const second = screen.getByTestId('attention.group.situation:decision');
    const lead = await within(second).findByTestId('attention.subscriptions');
    const list = await within(second).findByTestId('attention.list');
    expect(lead.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // a subscription that needs nothing asks nobody: the empty list says so
    const none = await world();
    none.client.on('GET /v1/me/subscriptions', () => listed(false));
    await serveRecord(none);
    cleanupAll();
    mount(none, `/o/${none.org}?show=decision`);
    const third = screen.getByTestId('attention.group.situation:decision');
    expect(await within(third).findByTestId('attention.empty')).toHaveTextContent('Nothing waits for a decision.');
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '0'));
    expect(within(third).queryByTestId('attention.subscription')).toBeNull();
  });

  it('answers a question from the view and reports a failed send', async () => {
    const t = await world((w) => ({ needs_decision: [item(w, Q, { reason: 'question', ref_id: OP })] }));
    t.client.on(`GET /v1/operations/${OP}`, () => {
      throw new HubError('unavailable', 503);
    });
    putEvents(t.store, t.wg, [
      verified(
        t,
        2,
        { kind: 'operation.params', ref: OP, author: DEVICE, task: Q },
        {
          operation_id: OP,
          type: 'human.question',
          params: { question: 'Which branch?' },
        },
      ),
    ]);
    // the hub's row of the operation: its device is the author of the sealed parameters, its task the record's task
    putOperations(t.store, [
      {
        operation_id: OP,
        org_id: t.org,
        wg_id: t.wg,
        task_id: Q,
        session_id: 's1',
        device_id: DEVICE,
        actor_id: DEVICE,
        type: 'human.question',
        state: 'succeeded',
        error_code: null,
        retryable: false,
        duplicate_of: null,
        attempt: 1,
        params_event_id: null,
        result_event_id: null,
        created_at: '2026-11-21T12:00:00.000Z',
        decided_at: null,
        started_at: null,
        finished_at: null,
      },
    ]);
    let fail = true;
    t.client.on(`POST /v1/tasks/${Q}/prompts`, () => {
      if (fail) throw new HubError('forbidden', 403);
      return { scope_seq: 9, session_id: 's9' };
    });
    mount(t);
    const question = await screen.findByTestId('attention.question');
    expect(question).toHaveAttribute('data-status', 'verified');
    expect(question).toHaveTextContent('Which branch?');
    const send = screen.getByTestId('attention.answer.send');
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByTestId('attention.answer'), { target: { value: 'main' } });
    fireEvent.click(send);
    expect(await screen.findByTestId('attention.error')).toHaveAttribute('data-code', 'forbidden');
    fail = false;
    fireEvent.submit(send.closest('form')!);
    expect(await screen.findByTestId('attention.sent')).toBeInTheDocument();
    expect(screen.getByTestId('attention.answer')).toHaveValue('');
    // an empty field sends nothing
    fireEvent.submit(send.closest('form')!);
    expect(await sent(t, Q)).toEqual(['main', 'main']);
  });

  it('shows a question that is not read yet or cannot be verified', async () => {
    const t = await world((w) => ({
      needs_decision: [
        item(w, 'q', { reason: 'question', ref_id: OP }),
        item(w, 'p', { reason: 'question', ref_id: null, ref_kind: null }),
      ],
    }));
    t.client.on(`GET /v1/operations/${OP}`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('attention.question')).toHaveLength(2));
    expect(within(entry('p')).getByTestId('attention.question')).toHaveTextContent('Loading the question…');
    act(() =>
      putEvents(t.store, t.wg, [
        {
          ...verified(t, 3, { kind: 'operation.params', ref: OP }, null),
          status: 'unverifiable',
          code: 'signature_invalid',
          header: null,
        },
      ]),
    );
    expect(within(entry('q')).getByTestId('attention.question')).toHaveTextContent(
      'The question cannot be verified (signature_invalid).',
    );
  });

  it('approves and declines with exactly "Approved." / "Declined." and the comment', async () => {
    const t = await world((w) => ({ needs_decision: [item(w, A, { reason: 'approval', ref_id: OP })] }));
    t.client.on(`GET /v1/operations/${OP}`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`POST /v1/tasks/${A}/prompts`, () => ({ scope_seq: 9, session_id: 's9' }));
    mount(t);
    fireEvent.click(await screen.findByTestId('attention.approve'));
    await screen.findByTestId('attention.sent');
    fireEvent.change(screen.getByTestId('attention.comment'), { target: { value: 'Not on Friday' } });
    fireEvent.click(screen.getByTestId('attention.decline'));
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${A}/prompts`)).toHaveLength(2));
    expect(await sent(t, A)).toEqual(['Approved.', 'Declined.\n\nNot on Friday']);
  });

  it('offers try again, continue, connect, the model settings and assigning a computer to an admin', async () => {
    const t = await world((w) => ({
      needs_decision: [
        item(w, 'c', { reason: 'connection_missing', ref_id: null, ref_kind: null }),
        item(w, 'd', { reason: 'device_missing', ref_id: null, ref_kind: null }),
        item(w, E, { reason: 'credit_empty', ref_id: null, ref_kind: null }),
      ],
      'situation:stuck': [
        item(w, F, { category: 'blocked', reason: 'session_failed', ref_kind: 'session' }),
        item(w, 'm', { category: 'blocked', reason: 'model_access_missing', ref_id: null, ref_kind: null }),
      ],
    }));
    putEvents(t.store, t.wg, [verified(t, 4, { kind: 'prompt', task: F }, { text: 'Build it', attachments: [] })]);
    for (const task of [E, F])
      t.client.on(`POST /v1/tasks/${task}/prompts`, () => ({ scope_seq: 9, session_id: 's9' }));
    mount(t, `/o/${t.org}?show=decision`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(3));
    expect(within(entry('c')).getByTestId('attention.connect')).toHaveAttribute('href', '/settings');
    expect(within(entry('d')).getByTestId('attention.assign')).toHaveAttribute('href', `/o/${t.org}/devices`);
    expect(within(entry(E)).getByTestId('attention.credit')).toHaveTextContent('Credit has been requested from DFX');
    fireEvent.click(within(entry(E)).getByTestId('attention.continue'));
    await waitFor(() => expect(within(entry(E)).getByTestId('attention.sent')).toBeInTheDocument());
    expect(await sent(t, E)).toEqual(['Continue.']);
    fireEvent.click(screen.getByTestId('overview.count.stuck'));
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(2));
    expect(within(entry('m')).getByTestId('attention.model')).toHaveAttribute('href', '/settings');
    fireEvent.click(within(entry(F)).getByTestId('attention.retry'));
    await waitFor(() => expect(within(entry(F)).getByTestId('attention.sent')).toBeInTheDocument());
    expect(await sent(t, F)).toEqual(['Build it']);
  });

  it('names a failed computer and offers the automatic choice only for a task pinned to it (KOR-58)', async () => {
    const placement = { device_id: DEVICE, vm_id: null };
    const failed = { category: 'blocked', reason: 'device_failed', ref_id: null, ref_kind: null };
    const t = await world((w) => ({
      'situation:stuck': [item(w, E, failed, { placement }), item(w, F, failed)],
    }));
    t.client.on(`PUT /v1/tasks/${E}/placement`, () => ({ task: taskRow(t, { task_id: E, main_session_id: null }) }));
    mount(t, `/o/${t.org}?show=stuck`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(2));
    for (const task of [E, F])
      expect(within(entry(task)).getByTestId('attention.item.reason')).toHaveTextContent(
        'Interrupted – the computer failed',
      );
    // an unpinned task continues on another computer or there by itself: nothing to do
    expect(within(entry(F)).queryByTestId('attention.actions')).toBeNull();
    expect(within(entry(E)).getByTestId('attention.automatic.hint')).toHaveTextContent('tied to the failed computer');
    fireEvent.click(within(entry(E)).getByTestId('attention.automatic'));
    await waitFor(() => expect(t.client.of(`PUT /v1/tasks/${E}/placement`)).toHaveLength(1));
    expect(t.client.of(`PUT /v1/tasks/${E}/placement`)[0]!.body).toEqual({ device_id: null, vm_id: null });
  });

  it('tells a member who cannot assign a computer who can, and shows read-only users no controls', async () => {
    const t = await world(undefined, { member: true, private: false });
    const research = await idOf('research');
    const secret = await idOf('secret');
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: research, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: research, access: 'read' },
      { type: 'wg_create', wg: secret, epoch: 1 },
    ]);
    setLog(t.store, t.org, t.world.log!);
    t.client.on(`GET /v1/orgs/${t.org}/attention`, (_body, target) => {
      const situation = new URLSearchParams(target.split('?')[1]).get('situation');
      const items =
        situation === 'decision' || situation === 'answer'
          ? [
              item(t, 'd', { reason: 'device_missing', ref_id: null, ref_kind: null }),
              item(t, 'ro', { reason: 'connection_missing' }, { wg_id: research }),
              item(t, 'hidden', { reason: 'connection_missing' }, { wg_id: secret }),
            ]
          : [];
      return { items, next_before: null };
    });
    mount(t, `/o/${t.org}?show=decision`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(2));
    expect(within(entry('d')).getByTestId('attention.assign.hint')).toHaveTextContent(
      'The administrators of the organization have been asked',
    );
    expect(within(entry('d')).queryByTestId('attention.assign')).toBeNull();
    expect(within(entry('ro')).queryByTestId('attention.actions')).toBeNull();
    expect(within(entry('ro')).getByTestId('attention.open')).toBeInTheDocument();
    // a workgroup the verified log does not let the user read never appears
    expect(screen.queryAllByTestId('attention.item').some((node) => node.dataset.task === 'hidden')).toBe(false);
  });

  it('loads the row of a task a live frame named, follows frames and refetches the counters', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await world((w) => ({
      needs_decision: [item(w, 'q', { reason: 'question', ref_id: null, ref_kind: null })],
    }));
    setActiveOrg(t.store, t.org);
    t.client.on('GET /v1/tasks/n', () => ({ task: taskRow(t, { task_id: 'n', main_session_id: null }), sessions: [] }));
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    const summaries = () => t.client.of(`GET /v1/orgs/${t.org}/attention/summary`).length;
    const before = summaries();
    act(() => {
      applyFrame(
        t.store,
        'attention',
        record('q', { category: 'working', reason: 'working', since: at(5), updated_at: at(5), seq: 2 }),
        0,
      );
      flushAttention(t.store);
    });
    // the task leaves the shown list without a reload
    expect(within(screen.getByTestId('attention.group.situation:answer')).queryByTestId('attention.item')).toBeNull();
    // a stuck task of a live frame enters the shown list "No agent", and its row is loaded
    fireEvent.click(screen.getByTestId('overview.count.stuck'));
    await waitFor(() =>
      expect(
        within(screen.getByTestId('attention.group.situation:stuck')).getByTestId('attention.empty'),
      ).toBeInTheDocument(),
    );
    act(() => {
      applyFrame(
        t.store,
        'attention',
        record('n', { category: 'blocked', reason: 'no_capacity', since: at(6), updated_at: at(6) }),
        0,
      );
      flushAttention(t.store);
    });
    await waitFor(() => expect(within(entry('n')).getByTestId('attention.retry')).toBeInTheDocument());
    await act(async () => vi.advanceTimersByTimeAsync(1100));
    expect(summaries()).toBeGreaterThan(before);
  });

  it('shows a loading line until the row of a task is known', async () => {
    const t = await world();
    setActiveOrg(t.store, t.org);
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('attention.empty')).toHaveLength(1));
    act(() => {
      queueAttention(t.store, record('x', { since: at(1) }));
      flushAttention(t.store);
    });
    expect(entry('x')).toHaveAttribute('data-loading', 'true');
    expect(entry('x')).toHaveTextContent('Loading the task…');
  });

  it('loads the list again after a reconnect and offers to retry a failed list', async () => {
    const t = await world();
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/attention`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { items: [item(t, 'q')], next_before: null };
    });
    mount(t, `/o/${t.org}?show=stuck`);
    await waitFor(() => expect(screen.getAllByTestId('attention.error.load')).toHaveLength(1));
    fail = false;
    fireEvent.click(within(screen.getByTestId('attention.group.situation:stuck')).getByTestId('attention.reload'));
    await waitFor(() =>
      expect(
        within(screen.getByTestId('attention.group.situation:stuck')).queryByTestId('attention.error.load'),
      ).toBeNull(),
    );
    const calls = t.client.of(`GET /v1/orgs/${t.org}/attention`).length;
    act(() => {
      applyFrame(t.store, 'hello', { heads: {}, hub_time: '2026-11-22T12:00:00Z' }, 0, frameHandlers());
    });
    await waitFor(() =>
      expect(t.client.of(`GET /v1/orgs/${t.org}/attention`).length).toBeGreaterThanOrEqual(calls + 1),
    );
  });
});

describe('model quota (ADR-081)', () => {
  const UNTIL = '2026-11-24T14:05:00.000Z';
  const clock = (value: string) =>
    formatClock(Date.parse(value), { locale: 'en', timeZone: localTimeZone(), now: Date.now() });
  const QUOTAS = {
    own: { windows: [], unreadable: null, limited: null },
    operator: { granted: true, subscriptions: [] },
    platform: { available: true },
    summary: { usable: 2, exhausted: 1, next_release: UNTIL },
  };

  it('offers DFX access on the card, "Always" to the owner only, and names when a wait continues', async () => {
    const other = '0190f000-0000-7000-8000-0000000000c9';
    const t = await world((w) => ({
      needs_decision: [
        item(w, Q, { reason: 'quota_choice', ref_id: null, ref_kind: null, wait_until: UNTIL }),
        item(w, A, { reason: 'quota_choice', ref_id: null, ref_kind: null }, { owner_id: other }),
      ],
      'situation:stuck': [
        item(w, E, { category: 'blocked', reason: 'quota_wait', ref_kind: 'session', wait_until: UNTIL }),
      ],
    }));
    t.client.on(`POST /v1/tasks/${Q}/model-consent`, () => ({ task_id: Q, model_consent: true }));
    t.client.on(`POST /v1/tasks/${A}/model-consent`, () => {
      throw new HubError('forbidden', 403);
    });
    t.client.on('PUT /v1/me/settings', (body) => body);
    mount(t, `/o/${t.org}?show=decision`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(2));
    expect(within(entry(Q)).getByTestId('attention.item.reason')).toHaveTextContent(
      `Your subscription is used up until ${clock(UNTIL)} – continue with DFX access?`,
    );
    expect(within(entry(A)).getByTestId('attention.item.reason')).toHaveTextContent(
      'Your subscription is used up – continue with DFX access?',
    );
    expect(within(entry(Q)).getByTestId('attention.consent.hint')).toHaveTextContent('charged by use');
    // the owner may say "always"; another writer only for this task
    expect(within(entry(A)).queryByTestId('attention.consent.always')).toBeNull();
    fireEvent.click(within(entry(A)).getByTestId('attention.consent'));
    expect(await within(entry(A)).findByTestId('attention.error')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.click(within(entry(Q)).getByTestId('attention.consent'));
    await within(entry(Q)).findByTestId('attention.sent');
    expect(t.client.of(`POST /v1/tasks/${Q}/model-consent`)).toHaveLength(1);
    expect(within(entry(Q)).getByTestId('attention.consent.always.hint')).toHaveTextContent('switch it off');
    fireEvent.click(within(entry(Q)).getByTestId('attention.consent.always'));
    await waitFor(() =>
      expect(within(entry(Q)).getByTestId('attention.consent.always.hint')).toHaveTextContent(
        'your tasks continue with DFX access',
      ),
    );
    expect(within(entry(Q)).getByTestId('attention.consent.always')).toBeDisabled();
    expect(t.client.of('PUT /v1/me/settings')[0]!.body).toMatchObject({
      fallback: { own_to_dfx: true, operator_to_platform: true },
    });
    // a task waiting for model quota goes on by itself: no agent works on it, so it is never "Running" - it says
    // why and until when, and offers nothing to do (2026-12-01)
    // "Paused", not "Stuck": the tile says what the card says (#376)
    fireEvent.click(screen.getByTestId('overview.count.paused'));
    await waitFor(() => expect(within(entry(E)).getByTestId('attention.item.reason')).toBeInTheDocument());
    expect(within(entry(E)).getByTestId('attention.item.reason')).toHaveTextContent(
      `Waiting for model quota – continues at ${clock(UNTIL)}`,
    );
    expect(within(entry(E)).queryByTestId('attention.actions')).toBeNull();
  });

  it('shows no second count of the subscriptions above "My subscriptions" (ADR-091 section 3b)', async () => {
    const t = await world((w) => ({ needs_decision: [item(w, Q)] }));
    // a hub of an older release still answers with its count of the own subscription and the token files
    t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => QUOTAS);
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(screen.queryByTestId('attention.quotas')).toBeNull();
    expect(screen.queryByText(/available · \d+ used up/)).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/quotas`)).toHaveLength(0);
  });
});

describe('agent tree', () => {
  it('loads the agents when opened: main agent, subagents indented below their parent, the rest counted', async () => {
    const t = await world((w) => ({
      working: [item(w, 'w', { category: 'working', reason: 'subagents', subagents_total: 150, subagents_active: 1 })],
    }));
    const session = (id: string, parent: string | null, depth: number, state: string, minute: number) => ({
      session: sessionRow(t, {
        session_id: id,
        task_id: 'w',
        parent_session_id: parent,
        depth,
        state,
        created_at: at(minute),
      }),
      transitions: [],
    });
    t.client.on('GET /v1/tasks/w', () => ({
      task: taskRow(t, { task_id: 'w', main_session_id: 'm' }),
      sessions: [
        session('m', null, 0, 'working', 0),
        session('s1', 'm', 1, 'working', 1),
        session('s2', 'm', 1, 'stopped', 2),
        session('s11', 's1', 2, 'idle', 3),
      ],
    }));
    mount(t, `/o/${t.org}?show=working`);
    const toggle = await screen.findByTestId('attention.item.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveTextContent('Show agents');
    fireEvent.click(toggle);
    expect(screen.getByTestId('attention.tree')).toHaveTextContent('Loading the agents…');
    await waitFor(() => expect(screen.getAllByTestId('attention.tree.node')).toHaveLength(4));
    expect(screen.getAllByTestId('attention.tree.node').map((node) => [node.textContent, node.dataset.depth])).toEqual([
      ['Main agentWorking', '0'],
      ['Subagent 1Working', '1'],
      ['Subagent 1.1Idle', '2'],
      ['Subagent 2Ended', '1'],
    ]);
    expect(screen.getByTestId('attention.tree.more')).toHaveTextContent('147 more');
    fireEvent.click(toggle);
    expect(screen.queryByTestId('attention.tree')).toBeNull();
  });

  it('says when no agent started yet and when the agents cannot be loaded', async () => {
    // a fixed clock at local noon: the records an hour before are finished today in every time zone and on every run
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 10, 21, 12, 0, 0));
    const today = new Date(2026, 10, 21, 11, 0, 0).toISOString();
    const t = await world((w) => ({
      // finished today (the list of "Finished today" holds the tasks closed since local midnight, HOT-53)
      done: [
        item(w, 'd', { category: 'done', reason: 'closed', since: today }),
        item(w, 'i', { category: 'done', reason: 'idle', since: today }),
        item(w, 'x', { category: 'done', reason: 'closed', since: today }),
      ],
    }));
    t.client.on('GET /v1/tasks/d', () => ({ task: taskRow(t, { task_id: 'd', main_session_id: null }), sessions: [] }));
    mount(t, `/o/${t.org}?show=done`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item.toggle')).toHaveLength(2));
    // never started: the hub's done/idle reads "No agent started" and when it was captured, never "Finished"
    expect(within(entry('d')).getByTestId('attention.item.state')).toHaveTextContent(/^No agent started$/);
    expect(within(entry('d')).getByTestId('attention.item.since')).toHaveTextContent(/^Captured /);
    fireEvent.click(within(entry('d')).getByTestId('attention.item.toggle'));
    await waitFor(() =>
      expect(within(entry('d')).getByTestId('attention.tree')).toHaveTextContent('No agent has started yet.'),
    );
    fireEvent.click(within(entry('x')).getByTestId('attention.item.toggle'));
    expect(await within(entry('x')).findByTestId('attention.tree.error')).toBeInTheDocument();
  });
});

describe('window', () => {
  it('keeps at most 50 entries in the DOM, pages from the hub and moves by 25', async () => {
    const t = await taskWorld();
    const all = Array.from({ length: 120 }, (_, index) =>
      item(t, `t${String(index).padStart(3, '0')}`, { since: at(0) }),
    );
    t.client.on(`GET /v1/orgs/${t.org}/attention`, (_body, target) => {
      const params = new URLSearchParams(target.split('?')[1]);
      if (params.get('situation') !== 'answer') return { items: [], next_before: null };
      const start = Number(params.get('before') ?? 0);
      const end = start + 50;
      return { items: all.slice(start, end), next_before: end < all.length ? String(end) : null };
    });
    t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => SUMMARY);
    let observed: IntersectionObserverCallback | null = null;
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(callback: IntersectionObserverCallback) {
          observed = callback;
        }
        observe() {}
        disconnect() {}
      },
    );
    mount(t);
    const group = () => screen.getByTestId('attention.group.situation:answer');
    const shown = () =>
      within(group())
        .getAllByTestId('attention.item')
        .map((node) => node.dataset.task);
    await waitFor(() => expect(shown()).toHaveLength(50));
    expect(group()).toHaveAttribute('data-total', '50');
    expect(within(group()).queryByTestId('attention.earlier')).toBeNull();
    expect(within(group()).getByTestId('attention.more')).toHaveTextContent('Load more');
    // the end of the list becomes visible: the next page loads and the window moves by 25
    await act(async () =>
      observed!([{ isIntersecting: true } as IntersectionObserverEntry], {} as IntersectionObserver),
    );
    await waitFor(() => expect(group()).toHaveAttribute('data-from', '25'));
    expect(group()).toHaveAttribute('data-total', '100');
    expect(shown()).toHaveLength(50);
    expect(shown()[0]).toBe('t025');
    expect(within(group()).getByTestId('attention.more')).toHaveTextContent('Show later entries');
    await act(async () =>
      observed!([{ isIntersecting: false } as IntersectionObserverEntry], {} as IntersectionObserver),
    );
    fireEvent.click(within(group()).getByTestId('attention.more'));
    // enough entries loaded: the window moves without a request
    await waitFor(() => expect(group()).toHaveAttribute('data-from', '50'));
    expect(group()).toHaveAttribute('data-total', '100');
    fireEvent.click(within(group()).getByTestId('attention.more'));
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '120'));
    await waitFor(() => expect(group()).toHaveAttribute('data-from', '70'));
    expect(within(group()).queryByTestId('attention.more')).toBeNull();
    fireEvent.click(within(group()).getByTestId('attention.earlier'));
    expect(group()).toHaveAttribute('data-from', '45');
    fireEvent.click(within(group()).getByTestId('attention.earlier'));
    fireEvent.click(within(group()).getByTestId('attention.earlier'));
    expect(group()).toHaveAttribute('data-from', '0');
    expect(within(group()).queryByTestId('attention.earlier')).toBeNull();
    // the first entry of a moved window leaves the group: the window stays near its place
    fireEvent.click(within(group()).getByTestId('attention.more'));
    await waitFor(() => expect(group()).toHaveAttribute('data-from', '25'));
    act(() => {
      queueAttention(t.store, record('t025', { category: 'done', reason: 'closed', updated_at: at(9) }));
      flushAttention(t.store);
    });
    expect(group()).toHaveAttribute('data-total', '119');
    expect(group()).toHaveAttribute('data-from', '25');
    expect(shown()[0]).toBe('t026');
    // an entry above the window leaves: the window keeps its first entry
    act(() => {
      queueAttention(t.store, record('t001', { category: 'done', reason: 'closed', updated_at: at(9) }));
      flushAttention(t.store);
    });
    expect(group()).toHaveAttribute('data-from', '24');
    expect(shown()[0]).toBe('t026');
  });
});

describe('the one overview of all tasks', () => {
  const count = (name: string) => screen.getByTestId(`overview.count.${name}`);

  it('comes before the composer, counts every open task in exactly one tile and shows a tile list', async () => {
    const t = await world((w) => ({
      needs_decision: [
        item(w, 'q', { reason: 'question' }),
        item(w, 'm', { reason: 'merge', ref_id: null, ref_kind: null, since: at(4) }),
      ],
      working: [item(w, 'w', { category: 'working', reason: 'working' })],
      'situation:stuck': [
        item(w, 'r', { category: 'blocked', reason: 'session_failed', since: at(3) }),
        // the owner's case: ticket status "inProgress", the task idle, its main agent idle
        item(
          w,
          'i',
          { category: 'done', reason: 'idle', since: at(2) },
          { state: 'idle', status: 'inProgress', main_session_id: 'mi' },
        ),
      ],
    }));
    const router = mount(t);
    await waitFor(() => expect(count('stuck')).toHaveAttribute('data-count', '3'));
    // The DFX Work title is first; within its content the overview comes first and is the only set of counters.
    expect(screen.getByTestId('home.screen').firstElementChild).toBe(screen.getByTestId('home.head'));
    expect(screen.getByTestId('home.content').firstElementChild).toBe(screen.getByTestId('overview'));
    expect(screen.queryByTestId('attention.counters')).toBeNull();
    // one tile per situation instead of the collective "No agent" (HOT-53), then "Finished today"
    const tiles = screen.getAllByTestId(/^overview\.count\.(?!value$)[a-z_]+$/);
    expect(tiles.map((node) => node.dataset.testid)).toEqual([
      'overview.count.answer',
      'overview.count.person',
      'overview.count.merge',
      'overview.count.decision',
      'overview.count.stuck',
      'overview.count.paused',
      'overview.count.result',
      'overview.count.todo',
      'overview.count.working',
      'overview.count.done',
    ]);
    expect(screen.queryByTestId('overview.count.no_agent')).toBeNull();
    expect(count('answer')).toHaveTextContent('1Waiting for an answerA question or an approval of the agent');
    expect(count('merge')).toHaveTextContent('1Waiting for the mergeA pull request waits for its merge');
    expect(count('stuck')).toHaveTextContent('3StuckFailed – somebody has to give it a push');
    expect(count('result')).toHaveTextContent('2Result readyThe agent is finished – close it or go on');
    expect(count('working')).toHaveTextContent('1RunningAn agent is starting or working');
    expect(count('done')).toHaveTextContent('2Finished todaySince midnight – not among the open ones');
    // the sum of the open tiles is every open task; "Finished today" is not part of it
    expect(screen.getByTestId('overview.total')).toHaveAttribute('data-count', '8');
    expect(screen.getByTestId('overview.total')).toHaveTextContent(
      '8 open – across all your organizations and workgroups',
    );
    expect(screen.getByTestId('home.dashboard')).toHaveAttribute('href', `/o/${t.org}/tasks`);
    // what needs a person is shown first
    expect(count('answer')).toHaveAttribute('aria-pressed', 'true');
    expect(count('stuck')).toHaveAttribute('aria-pressed', 'false');
    await waitFor(() =>
      expect(screen.getAllByTestId('attention.item').map((node) => node.dataset.task)).toEqual(['q']),
    );
    // "Waiting for the merge": only the task whose pull request waits
    fireEvent.click(count('merge'));
    expect(router.state.location.search).toBe('?show=merge');
    const merge = await screen.findByTestId('attention.group.situation:merge');
    await waitFor(() => expect(within(merge).getAllByTestId('attention.item')).toHaveLength(1));
    // the card says what the tile says (#376: one state per card)
    expect(within(entry('m')).getByTestId('attention.item.state')).toHaveTextContent(/^Waiting for the merge$/);
    expect(t.client.calls.map((call) => call.target)).toContain(`/v1/orgs/${t.org}/attention?situation=merge&limit=50`);
    // "Stuck" holds only what somebody must push, "Result ready" the idle task
    fireEvent.click(count('stuck'));
    expect(router.state.location.search).toBe('?show=stuck');
    expect(count('stuck')).toHaveAttribute('aria-pressed', 'true');
    expect(count('answer')).toHaveAttribute('aria-pressed', 'false');
    const list = await screen.findByTestId('attention.group.situation:stuck');
    await waitFor(() =>
      expect(
        within(list)
          .getAllByTestId('attention.item')
          .map((node) => node.dataset.task),
      ).toEqual(['r']),
    );
    expect(within(entry('r')).getByTestId('attention.item.state')).toHaveTextContent(/^Failed/);
    expect(within(entry('r')).getByTestId('attention.item.since')).toHaveTextContent(/^Failed for /);
    expect(screen.queryByTestId('attention.group.situation:answer')).toBeNull();
    fireEvent.click(count('result'));
    const result = await screen.findByTestId('attention.group.situation:result');
    await waitFor(() =>
      expect(
        within(result)
          .getAllByTestId('attention.item')
          .map((node) => node.dataset.task),
      ).toEqual(['i']),
    );
    // the owner's case (2026-12-01): idle after a turn reads one state, never "In progress"
    expect(within(entry('i')).getByTestId('attention.item.state')).toHaveTextContent(
      /^Result ready – waiting for you$/,
    );
    expect(within(entry('i')).getByTestId('attention.item.since')).toHaveTextContent(/^Finished /);
    // a second click keeps the tile; "Running" shows the running task
    fireEvent.click(count('result'));
    expect(router.state.location.search).toBe('?show=result');
    fireEvent.click(count('working'));
    await waitFor(() =>
      expect(screen.getAllByTestId('attention.item').map((node) => node.dataset.task)).toEqual(['w']),
    );
    // "By person" is a view of the same overview: the tiles stay, the people replace the list; a tile returns
    fireEvent.click(screen.getByTestId('agents.switch.person'));
    expect(router.state.location.search).toBe('?show=working&by=person');
    expect(screen.getByTestId('overview.counts')).toBeInTheDocument();
    expect(screen.queryByTestId('attention.group.situation:working')).toBeNull();
    expect(count('working')).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(screen.getByTestId('agents.switch.situation'));
    expect(router.state.location.search).toBe('?show=working');
    fireEvent.click(screen.getByTestId('agents.switch.person'));
    fireEvent.click(count('answer'));
    expect(router.state.location.search).toBe('');
    expect(await screen.findByTestId('attention.group.situation:answer')).toBeInTheDocument();
  });

  it('names the person a task waits for in "With a person"', async () => {
    const t = await world((w) => ({
      needs_decision: [item(w, 'p', { reason: 'assigned', ref_kind: 'user', ref_id: w.me.id })],
    }));
    const profile = { kind: 'member.profile', ref: t.me.id, author: t.me.id };
    putEvents(t.store, t.org, [{ ...verified(t, 1, profile, { display_name: 'Bob' }), scopeId: t.org }]);
    mount(t, `/o/${t.org}?show=person`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(within(entry('p')).getByTestId('attention.item.state')).toHaveTextContent(/^Waiting for Bob$/);
  });

  it('sums every organization of the user and names the others in the list of a number', async () => {
    const other = '0190f000-0000-7000-8000-0000000000e9';
    const t = await world(() => ({}));
    t.client.on(`GET /v1/orgs/${other}/attention/summary`, () => ({
      ...SUMMARY,
      open_working: 4,
      open_answer: 0,
      open_merge: 0,
      open_stuck: 2,
      open_paused: 0,
      open_result: 0,
      open_todo: 0,
    }));
    t.client.on(`GET /v1/scopes/${other}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const orgs = [t.org, other].map((org) => ({ org_id: org, role: 'member', private: false, default_wg: t.wg }));
    act(() => t.store.update('me', (me) => ({ ...me, profile: { orgs } })));
    mount(t, `/o/${t.org}?show=stuck`);
    await waitFor(() => expect(count('working')).toHaveAttribute('data-count', '5'));
    expect(count('answer')).toHaveAttribute('data-count', '1');
    expect(count('stuck')).toHaveAttribute('data-count', '5');
    const elsewhere = screen.getByTestId('overview.elsewhere.org');
    expect(elsewhere).toHaveAttribute('href', `/o/${other}?show=stuck`);
    expect(elsewhere).toHaveAttribute('data-count', '2');
    expect(elsewhere).toHaveTextContent('2 in another organization: Organization');
    // the sum over both organizations: 8 + 6, and "Finished today" summed alike
    expect(screen.getByTestId('overview.total')).toHaveAttribute('data-count', '14');
    expect(count('done')).toHaveAttribute('data-count', '4');
    // the tile counts 5, the list below shows this organization's 3: the split stands right at the list
    expect(screen.getByTestId('attention.group.scope')).toHaveTextContent(
      '3 here, 2 in other organizations – 5 together, as in the tile',
    );
    // waiting for an answer: no other org has one – tile and list count the same, nothing to explain
    fireEvent.click(count('answer'));
    expect(screen.queryByTestId('overview.elsewhere')).toBeNull();
    expect(screen.queryByTestId('attention.group.scope')).toBeNull();
    // by person the other organization is named with its open tasks
    fireEvent.click(screen.getByTestId('agents.switch.person'));
    expect(screen.getByTestId('overview.elsewhere.org')).toHaveAttribute('href', `/o/${other}`);
    expect(screen.getByTestId('overview.elsewhere.org')).toHaveAttribute('data-count', '6');
  });

  it('loads the other organizations again every half minute and after a reconnect', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const other = '0190f000-0000-7000-8000-0000000000e8';
    const t = await world(() => ({}));
    let working = 1;
    t.client.on(`GET /v1/orgs/${other}/attention/summary`, () => ({ ...SUMMARY, open_working: working }));
    t.client.on(`GET /v1/scopes/${other}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const orgs = [other].map((org) => ({ org_id: org, role: 'member', private: false, default_wg: t.wg }));
    act(() => t.store.update('me', (me) => ({ ...me, profile: { orgs } })));
    mount(t);
    // the counters of one org are asked at most once a second (`SUMMARY_MS`, real time here)
    const slow = { timeout: 4000 };
    await waitFor(() => expect(count('working')).toHaveAttribute('data-count', '2'), slow);
    working = 6;
    act(() => vi.advanceTimersByTime(OTHER_ORGS_MS));
    await waitFor(() => expect(count('working')).toHaveAttribute('data-count', '7'), slow);
    working = 2;
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(count('working')).toHaveAttribute('data-count', '3'), slow);
  });

  it('shows a dash until a count is known and ignores an unknown tile in the address', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`GET /v1/orgs/${t.org}/attention`, () => ({ items: [], next_before: null }));
    // a second organization whose counters do not arrive either
    const other = '0190f000-0000-7000-8000-0000000000e7';
    t.client.on(`GET /v1/orgs/${other}/attention/summary`, () => {
      throw new HubError('unavailable', 503);
    });
    for (const scope of [t.org, t.wg, other])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const orgs = [t.org, other].map((org) => ({ org_id: org, role: 'member', private: false, default_wg: t.wg }));
    act(() => t.store.update('me', (me) => ({ ...me, profile: { orgs } })));
    mount(t, `/o/${t.org}?show=closed`);
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${other}/attention/summary`).length).toBeGreaterThan(0));
    expect(count('working')).toHaveTextContent('–');
    expect(count('working')).toHaveAttribute('data-count', '');
    expect(screen.getByTestId('overview.total')).toHaveTextContent('Across all your organizations and workgroups');
    expect(screen.getByTestId('overview.total')).toHaveAttribute('data-count', '');
    // an organization without known counters is not named
    expect(screen.queryByTestId('overview.elsewhere')).toBeNull();
    expect(screen.queryByTestId('attention.group.scope')).toBeNull();
    // an unknown tile: the first one
    expect(screen.getByTestId('attention.group.situation:answer')).toBeInTheDocument();
    expect(shownTile('merge')).toBe('merge');
    // the former tiles open the tile that holds their tasks now (HOT-53)
    expect(shownTile('no_agent')).toBe('stuck');
    expect(shownTile('waiting')).toBe('answer');
    expect(shownTile('closed')).toBe('answer');
    expect(shownTile(null)).toBe('answer');
  });
});

describe('badge and notifications', () => {
  it('shows the decisions waiting for the user next to Home (sidebar, row and bottom bar)', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => ({ ...SUMMARY, needs_decision_mine: 0 }));
    setActiveOrg(t.store, t.org);
    render(
      wrap(
        t,
        <MemoryRouter>
          <Nav entries={nav} />
          <BottomNav entries={nav} />
        </MemoryRouter>,
      ),
    );
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/attention/summary`)).toHaveLength(1));
    expect(screen.queryByTestId('shell.badge.attention')).toBeNull();
    expect(screen.getByTestId('shell.nav.home')).toHaveAccessibleName('Home');
    expect(screen.getByTestId('shell.bottom.home')).toHaveAccessibleName('Home');
    act(() => putSummary(t.store, t.org, { ...SUMMARY, needs_decision_mine: 1 }));
    expect(screen.getAllByTestId('shell.badge.attention').map((node) => node.textContent)).toEqual([
      '11 waiting for your decision',
      '11 waiting for your decision',
    ]);
    expect(screen.getByTestId('shell.nav.home')).toHaveAccessibleName('Home 1 waiting for your decision');
    expect(screen.getByTestId('shell.bottom.home')).toHaveAccessibleName('Home 1 waiting for your decision');
    act(() => putSummary(t.store, t.org, { ...SUMMARY, needs_decision_mine: 100 }));
    expect(screen.getAllByTestId('shell.badge.attention')[0]).toHaveTextContent('99+');
    expect(screen.getByTestId('shell.nav.home')).toHaveAccessibleName('Home 99+ waiting for your decision');
    expect(screen.getByTestId('shell.bottom.home')).toHaveAccessibleName('Home 99+ waiting for your decision');
  });

  it('renders the badge alone and the text of a task that needs attention', async () => {
    const t = await taskWorld();
    render(wrap(t, <AttentionBadge org={t.org} />));
    expect(screen.queryByTestId('shell.badge.attention')).toBeNull();
    const row = {
      notification_id: 'n1',
      kind: 'task.attention',
      org_id: t.org,
      wg_id: t.wg,
      task_id: 'q',
      ref: 'needs_decision:question:2',
      created_at: at(0),
      read_at: null,
    };
    render(
      wrap(
        t,
        <MemoryRouter>
          <NotificationText row={row} />
          <NotificationText row={{ ...row, ref: 'blocked:no_capacity:wg' }} />
        </MemoryRouter>,
      ),
    );
    expect(screen.getAllByTestId('notifications.text').map((node) => node.textContent)).toEqual([
      'Task “…” needs your decision: The agent has a question',
      'Task “…” is stuck: All computers are busy',
    ]);
  });

  it('renders a model switch with its accesses and release (ADR-081)', async () => {
    const t = await taskWorld();
    const until = '2026-11-21T14:05:00.000Z';
    const row = {
      notification_id: 'n2',
      kind: 'model.switched',
      org_id: t.org,
      wg_id: t.wg,
      task_id: 'q',
      ref: `subscription:platform:${until}`,
      created_at: at(0),
      read_at: null,
    };
    render(
      wrap(
        t,
        <MemoryRouter>
          <NotificationText row={row} />
          <NotificationText row={{ ...row, ref: 'platform:api_key:' }} />
          <NotificationText row={{ ...row, ref: 'operator:platform:' }} />
          <NotificationText row={{ ...row, ref: 'broken' }} />
        </MemoryRouter>,
      ),
    );
    const time = formatClock(Date.parse(until), { locale: 'en', timeZone: localTimeZone(), now: Date.now() });
    expect(screen.getAllByTestId('notifications.text').map((node) => node.textContent)).toEqual([
      `Task “…”: model switched: own subscription → DFX access over OpenRouter (own subscription used up until ${time})`,
      'Task “…”: model switched: DFX access over OpenRouter → API key',
      "Task “…”: model switched: organization's subscription → DFX access over OpenRouter",
      'Task “…”: model switched',
    ]);
  });

  it('formats durations in the largest whole unit', () => {
    expect(durationLabel('en', 5_000)).toBe('5 sec');
    expect(durationLabel('en', -1)).toBe('0 sec');
    expect(durationLabel('en', 3 * 60_000)).toBe('3 min');
    expect(durationLabel('en', 2 * 3_600_000 + 1)).toBe('2 hr');
    expect(durationLabel('en', 3 * 86_400_000)).toBe('3 days');
  });
});
