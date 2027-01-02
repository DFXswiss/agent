// U-WEB-ui-attention (the start page, KOR-39): the home of an organization in jsdom against the core test world – the
// one overview of all tasks at the top (one set of tiles over every org, every open task in exactly one, their sum,
// "Finished today", the list of exactly a tile's tasks right below, the other orgs), the subscriptions that need their
// owner first in "Needs a decision", the entries of a list (reason in plain words, owner, agent state, time in the
// list, helpers), the actions without opening the task (answer, approve / decline with the exact prompt, try again,
// continue, connect, model settings, assign a computer or who can), read-only users without controls, entries of
// unknown or unreadable tasks, the agent tree, the window of a long list, live frames, reconnects, errors, the
// suggestions, the Home badge and the notification text. The Playwright specs run the same page against the hub.
import { act, cleanup as cleanupAll, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { ReactNode } from 'react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { shownTile, TILE_FIELD, TILES } from '../../src/core/attention/tiles';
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
import { orgEntry, setLog } from '../../src/core/store/slices/orgs';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { putSession, putTasks, type SessionRow } from '../../src/core/store/slices/tasks';
import { I18nProvider } from '../../src/ui/i18n';
import { BottomNav } from '../../src/ui/responsive/BottomNav';
import { COUNTING_RETRY_MS } from '../../src/core/tasks/counts';
import { EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import { arrange } from '../../src/ui/screens/home/AttentionGroup';
import { AttentionItem } from '../../src/ui/screens/home/AttentionItem';
import { AttentionBadge } from '../../src/ui/screens/home/Badge';
import { RETRY_MS } from '../../src/ui/screens/home/WaitingBadge';
import { HomeElsewhereScreen } from '../../src/ui/screens/home/ElsewhereScreen';
import { HomeScreen, HomeSituationScreen } from '../../src/ui/screens/home/HomeScreen';
import { nav } from '../../src/ui/screens/home/nav';
import { OTHER_ORGS_MS } from '../../src/ui/screens/home/Overview';
import { AGAIN_MS } from '../../src/ui/screens/home/useElsewhere';
import { NotificationText } from '../../src/ui/screens/notifications/text';
import { durationLabel } from '../../src/ui/screens/tasks/TaskItem';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { Nav } from '../../src/ui/shell/Nav';
import { idOf, T0 } from '../core/log/world';
import { MODELS } from '../core/tasks/models-fixtures';
import { asked, account as hubRow, SUMMARY as HUB_SUMMARY, variant } from '../core/subscriptions/answer';
import { at, record } from '../core/attention/rows';
import { sealedRow } from '../core/pulls/rows';
import { WEB_DIR } from '../helpers';
import { sessionRow, taskRow, type TaskWorld, taskWorld, type WorldOptions } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { serveOrganizations } from './elsewhere-hub';
import { infoTexts } from './explained';
import { readBack, readOn } from './reach';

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
  open_pending: 0,
  open_unknown: 0,
  open_waiting: 2,
  open_no_agent: 5,
  closed_since: 2,
  open_answer: 1,
  open_person: 0,
  open_merge: 1,
  open_decision: 0,
  open_stuck: 3,
  open_paused: 0,
  open_pull: 0,
  open_result: 2,
  open_todo: 0,
  open_total: 8,
};

/** The hub answers the counters of the shown org: its own route and, as the only org of the user, the route over
 *  every org (HOME-TOTALS, `GET /v1/me/attention/summary`). */
function serve(t: TaskWorld, summary: () => typeof SUMMARY): void {
  t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => summary());
  t.client.on('GET /v1/me/attention/summary', () => ({
    total: summary(),
    orgs: [{ org_id: t.org, summary: summary() }],
  }));
  serveOrganizations(t, () => []);
}

/** The committed answer of the hub over two organizations (contracts/fixtures), which the hub's test produces and the
 *  agent tool's test prints: the first org another one, the second the shown one. */
function shared(t: TaskWorld, other: string) {
  const path = join(WEB_DIR, '../contracts/fixtures/api/me-attention-summary.response/valid/two-orgs.json');
  const answer = JSON.parse(readFileSync(path, 'utf8')) as {
    total: typeof SUMMARY;
    orgs: { org_id: string; summary: typeof SUMMARY }[];
  };
  answer.orgs[0]!.org_id = other;
  answer.orgs[1]!.org_id = t.org;
  return answer;
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function wrap(t: TaskWorld, children: ReactNode) {
  const app = appStandIn({ store: t.store, tasks: t.context, userId: t.me.id });
  return (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>{children}</I18nProvider>
    </AppEnvProvider>
  );
}

function mount(t: TaskWorld, path = `/o/${t.org}/situation`) {
  const router = createMemoryRouter(
    [
      { path: '/o/:org', element: <HomeScreen /> },
      { path: '/o/:org/situation', element: <HomeSituationScreen /> },
      { path: '/o/:org/situation/organizations', element: <HomeElsewhereScreen /> },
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
  serve(t, () => SUMMARY);
  for (const scope of [t.org, t.wg])
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return t;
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

/** The control of an entry's detail: "Next step" when the entry has one for the user, else "Details". */
const detailToggle = (task: string): HTMLElement => within(entry(task)).getByTestId('attention.item.detail.toggle');

/** The entry of `task` with its detail open: the other columns of the task row, the exact time, the pull requests, the
 *  next step and the agent tree exist only while it is open (ADR-796 C6). */
function opened(task: string): HTMLElement {
  const toggle = detailToggle(task);
  if (toggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(toggle);
  expect(within(entry(task)).getByTestId('attention.item.detail')).toHaveAttribute('data-open', 'true');
  return entry(task);
}

/** The number of a tile, the switch of its list; a situation behind "More situations" opens that control first. */
function count(name: string): HTMLElement {
  if (screen.queryByTestId(`overview.count.${name}`) === null)
    fireEvent.click(screen.getByTestId('overview.more.toggle'));
  return screen.getByTestId(`overview.count.${name}`);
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
  it('waits while the signed-in user is not known yet', async () => {
    const t = await world(() => ({}));
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    mount(t);
    expect(screen.getByTestId('home.loading')).toBeInTheDocument();
    act(() => t.store.update('me', (me) => ({ ...me, userId: t.me.id })));
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
  });

  it('waits on Home as well while the signed-in user is not known yet', async () => {
    const t = await world(() => ({}));
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    mount(t, `/o/${t.org}`);
    expect(screen.getByTestId('home.loading')).toBeInTheDocument();
    expect(screen.queryByTestId('home.screen')).toBeNull();
    act(() => t.store.update('me', (me) => ({ ...me, userId: t.me.id })));
    expect(await screen.findByTestId('home.screen')).toBeInTheDocument();
    expect(screen.queryByTestId('home.loading')).toBeNull();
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
    const lists = () => screen.getAllByTestId(/^attention\.group\.(?!scope$)/).map((node) => node.dataset.testid);
    expect(lists()).toEqual(['attention.group.situation:answer']);
    // the sub-page of the situations names the shown one in its title
    expect(screen.getByTestId('home.situation.title')).toHaveTextContent(/^Waiting for an answer$/);
    // the title once, as the link to the task
    expect(within(entry('q')).getAllByTestId('tasks.row.title')).toHaveLength(1);
    expect(within(within(entry('q')).getByTestId('attention.open')).getByTestId('tasks.row.title')).toHaveTextContent(
      'Ask me',
    );
    // everything else is the entry's detail, closed until it is asked for and built only then; its control names the
    // next step of an entry that has one
    expect(within(entry('q')).getByTestId('attention.item.detail')).toHaveAttribute('data-open', 'false');
    expect(within(entry('q')).queryByTestId('tasks.row.owner')).toBeNull();
    expect(within(entry('q')).queryByTestId('attention.actions')).toBeNull();
    expect(detailToggle('q')).toHaveTextContent(/^Next step$/);
    // the signed author of the title is a member: named; a task without a known author shows the neutral word
    expect(within(opened('q')).getByTestId('tasks.row.owner')).toHaveTextContent(/^Bob$/);
    expect(within(entry('q')).getByTestId('attention.actions')).toBeInTheDocument();
    expect(within(entry('q')).getByTestId('tasks.row.wg')).toHaveAttribute('data-wg', t.wg);
    expect(within(entry('q')).getAllByTestId('tasks.row.title')).toHaveLength(1);
    // one state per card: the state word alone (the question says no more), no ticket status, no task or agent state
    expect(within(entry('q')).getByTestId('attention.item.state')).toHaveTextContent(/^Question for you$/);
    expect(within(entry('q')).getByTestId('attention.item.state')).toHaveAttribute('data-state', 'question');
    expect(within(entry('q')).queryByTestId('attention.item.reason')).toBeNull();
    expect(within(entry('q')).queryByTestId('tasks.row.status')).toBeNull();
    expect(within(entry('q')).queryByTestId('tasks.row.state')).toBeNull();
    expect(within(entry('q')).getByTestId('attention.item.since')).toHaveTextContent(/^Waiting for /);
    fireEvent.click(count('stuck'));
    expect(router.state.location.search).toBe('?show=stuck');
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(lists()).toEqual(['attention.group.situation:stuck']);
    // an entry without a next step: its detail is just "Details"
    expect(detailToggle('r')).toHaveTextContent(/^Details$/);
    expect(within(opened('r')).getByTestId('tasks.row.owner')).toHaveTextContent(/^Member$/);
    expect(within(entry('r')).getByTestId('attention.item.state')).toHaveTextContent('Failed · An action was refused');
    expect(within(entry('r')).getByTestId('attention.item.reason')).toHaveTextContent('An action was refused');
    // a refused action offers no further step than opening the task
    expect(within(entry('r')).queryByTestId('attention.actions')).toBeNull();
    expect(within(entry('r')).getByTestId('attention.open')).toHaveAttribute('href', `/o/${t.org}/t/r`);
    fireEvent.click(count('working'));
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(3));
    expect(within(entry('w')).getByTestId('attention.item.subagents')).toHaveTextContent('2 of 3 helpers active');
    // the card says the hub's word and its "since" line, whatever the main session's row says meanwhile (the hub
    // sends the record again with the session's change)
    expect(within(entry('w3')).getByTestId('attention.item.state')).toHaveTextContent(/^Agent is working$/);
    expect(within(entry('w3')).getByTestId('attention.item.since')).toHaveTextContent(/^Running for /);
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
    // "Finished today": the tasks closed since local midnight
    fireEvent.click(count('done'));
    await waitFor(() =>
      expect(t.client.calls.map((call) => call.target)).toContainEqual(
        expect.stringMatching(new RegExp(`^/v1/orgs/${t.org}/attention\\?situation=closed&.*since=`)),
      ),
    );
    // the first tile again: the address names none
    fireEvent.click(count('answer'));
    expect(router.state.location.search).toBe('');
  });

  it('opens the composer suggestions when the organization has no task and says when a list is empty', async () => {
    const t = await world();
    const none = {
      ...SUMMARY,
      done_since: 0,
      closed_since: 0,
      open_working: 0,
      open_waiting: 0,
      open_no_agent: 0,
      open_answer: 0,
      open_merge: 0,
      open_stuck: 0,
      open_paused: 0,
      open_pull: 0,
      open_result: 0,
      open_todo: 0,
      open_total: 0,
    };
    serve(t, () => none);
    const router = mount(t, `/o/${t.org}`);
    // "New task" stands open on Home while the organization has no task yet, with the suggestions shown
    await waitFor(() => expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true'));
    expect(screen.getByTestId('composer.chips')).toBeInTheDocument();
    expect(screen.queryByTestId('home.suggestions')).toBeNull();
    // the situations stand at their sub-page, linked once from Home
    fireEvent.click(screen.getByTestId('home.situations'));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/situation`);
    await waitFor(() => expect(screen.getAllByTestId('attention.empty')).toHaveLength(1));
    const texts: (string | null)[] = [];
    for (const name of ['answer', 'person', 'merge', 'decision', 'stuck', 'result', 'working', 'done']) {
      fireEvent.click(count(name));
      await waitFor(() => expect(screen.getByTestId('attention.empty')).toBeInTheDocument());
      texts.push(screen.getByTestId('attention.empty').textContent);
    }
    expect(texts).toEqual([
      'No question or approval waits.',
      'No task waits for a person.',
      'No pull request waits for the merge.',
      'No task waits for a decision.',
      'Nothing is stuck.',
      'No result waits.',
      'No agent is running.',
      'Nothing has finished today yet.',
    ]);
  });

  it('keeps "New task" open with the typed prompt when the first task of the organization appears', async () => {
    const t = await world();
    const none = { ...SUMMARY, done_since: 0, open_total: 0 };
    let counters = none;
    serve(t, () => counters);
    const router = mount(t, `/o/${t.org}`);
    // it stands open because the organization has no task yet
    await waitFor(() => expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true'));
    // untouched, it closes with the first task (an answer of this visit that counts it)
    act(() => putSummary(t.store, t.org, SUMMARY));
    expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'false');
    expect(screen.queryByTestId('attention.compose')).toBeNull();
    act(() => putSummary(t.store, t.org, none));
    expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true');
    // the person types into the composer that stands open by itself
    const prompt = screen.getByTestId('composer.prompt');
    fireEvent.change(prompt, { target: { value: 'Half a sentence' } });
    // the first task appears while the person types (a live frame updates the counters)
    counters = SUMMARY;
    act(() => putSummary(t.store, t.org, SUMMARY));
    // the organization has tasks now: the suggestions are behind their toggle …
    expect(await screen.findByTestId('home.suggestions')).toBeInTheDocument();
    // … and the composer is still the same one, with the typed text
    expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true');
    expect(screen.getByTestId('composer.prompt')).toBe(prompt);
    expect(prompt).toHaveValue('Half a sentence');
    expect(router.state.location.search).toBe('');
    // until the person closes it; the address then names it closed, and opening it again is its state of before
    fireEvent.click(screen.getByTestId('home.new.toggle'));
    expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'false');
    expect(screen.queryByTestId('attention.compose')).toBeNull();
    expect(router.state.location.search).toBe('?new=0');
    fireEvent.click(screen.getByTestId('home.new.toggle'));
    expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true');
    expect(router.state.location.search).toBe('');
  });

  it.each(['by a click', 'by the keyboard'])('counts a searched choice of the composer as its use, %s', async (how) => {
    const t = await world();
    const none = { ...SUMMARY, done_since: 0, open_total: 0 };
    serve(t, () => none);
    const [first] = MODELS.models;
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => ({
      ...MODELS,
      models: Array.from({ length: 12 }, (_, index) => ({ ...first!, model_id: `m${index}`, label: `Model ${index}` })),
    }));
    mount(t, `/o/${t.org}`);
    const field = await screen.findByTestId('composer.model');
    fireEvent.click(field);
    if (how === 'by a click') {
      fireEvent.click(screen.getAllByTestId('composer.model.option')[3]!);
    } else {
      for (const key of ['ArrowDown', 'ArrowDown', 'ArrowDown', 'Enter']) fireEvent.keyDown(field, { key });
    }
    expect(field).toHaveAttribute('data-value', 'm2');
    // the first task appears: the used composer stays
    act(() => putSummary(t.store, t.org, SUMMARY));
    expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true');
    expect(field).toBeInTheDocument();
  });

  /** The org's counters of an earlier visit in the store, and the hub's counters of this visit held back until
   *  `release` is called (the page opens before the hub answers). */
  async function revisit(now: typeof SUMMARY) {
    const t = await world();
    putSummary(t.store, t.org, { ...SUMMARY, done_since: 0, open_total: 0 });
    let release = () => {};
    const gate = new Promise<void>((resolve) => (release = resolve));
    t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, async () => {
      await gate;
      return now;
    });
    t.client.on('GET /v1/me/attention/summary', async () => {
      await gate;
      return { total: now, orgs: [{ org_id: t.org, summary: now }] };
    });
    // Home itself: this file's `mount` opens the sub-page of the situations by default
    mount(t, `/o/${t.org}`);
    return { t, release };
  }

  it('does not open "New task" on counters of an earlier visit that count no task yet', async () => {
    // the store still holds the counters of before the org's first task; the hub counts the task now
    const { t, release } = await revisit(SUMMARY);
    // the page opens closed: a stale "none" would open it and the hub's answer would close it again under the user
    expect(await screen.findByTestId('home.new')).toHaveAttribute('data-open', 'false');
    expect(screen.queryByTestId('attention.compose')).toBeNull();
    release();
    // the answer of this visit counts the task: it stays closed
    await waitFor(() => expect(t.store.getState().attention.summaries[t.org]?.open_total).toBe(SUMMARY.open_total));
    expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'false');
    expect(screen.queryByTestId('attention.compose')).toBeNull();
  });

  it('does not carry the use of the composer over an org switch of the same page', async () => {
    const t = await world();
    const none = { ...SUMMARY, done_since: 0, open_total: 0 };
    let counters = none;
    serve(t, () => counters);
    const router = mount(t, `/o/${t.org}`);
    // the person types into the composer of an org without a task; when its first task appears, it stays open for them
    await waitFor(() => expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true'));
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Half a sentence' } });
    counters = SUMMARY;
    act(() => putSummary(t.store, t.org, SUMMARY));
    expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true');
    // another org is opened (the route keeps the page) and then this one again: the use stayed with the earlier visit,
    // and the org has tasks, so "New task" is closed
    await act(() => router.navigate('/o/0190f000-0000-7000-8000-0000000007b2'));
    expect(screen.queryByTestId('home.new')).toBeNull();
    await act(() => router.navigate(`/o/${t.org}`));
    expect(await screen.findByTestId('home.new')).toHaveAttribute('data-open', 'false');
    expect(screen.queryByTestId('attention.compose')).toBeNull();
    // the suggestions opened in one visit are closed after an org switch as well
    fireEvent.click(screen.getByTestId('home.new.toggle'));
    fireEvent.click(screen.getByTestId('home.suggestions'));
    expect(screen.getByTestId('home.suggestions')).toHaveAttribute('aria-expanded', 'true');
    await act(() => router.navigate('/o/0190f000-0000-7000-8000-0000000007b2'));
    await act(() => router.navigate(`/o/${t.org}?new=1`));
    expect(await screen.findByTestId('home.suggestions')).toHaveAttribute('aria-expanded', 'false');
  });

  it('opens "New task" once the counters of this visit count no task either', async () => {
    const none = { ...SUMMARY, done_since: 0, open_total: 0 };
    const { release } = await revisit(none);
    expect(await screen.findByTestId('home.new')).toHaveAttribute('data-open', 'false');
    release();
    await waitFor(() => expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true'));
    expect(screen.getByTestId('composer.chips')).toBeInTheDocument();
  });

  it('counts a subscription that needs its owner in the tile "Needs a decision" and lists no other than tasks', async () => {
    const tile = () => screen.getByTestId('overview.count.decision');
    /** The hub counts the subscriptions that ask their owner (`subscription_requests`, owner rule 2026-12-10): the tile
     *  shows that number; the home page reads no list of subscriptions. */
    const requests = (w: TaskWorld, count: number) => {
      const across = w.client.routes.get('GET /v1/me/attention/summary')!;
      w.client.on('GET /v1/me/attention/summary', async (body, target) => ({
        ...((await across(body, target)) as object),
        subscription_requests: count,
      }));
    };
    // on purpose without `GET /v1/me/subscriptions/summary`: the way to the subscriptions stands without a number then
    // only the subscription asks: the tile counts it (0 tasks of the summary + the hub's 1), the sum of the open tasks
    // does not (it is no task), and the list, of tasks only, says that none waits
    const t = await world();
    requests(t, 1);
    const router = mount(t, `/o/${t.org}?show=decision`);
    const group = screen.getByTestId('attention.group.situation:decision');
    expect(await within(group).findByTestId('attention.empty')).toHaveTextContent('No task waits for a decision.');
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '1'));
    const way = await screen.findByTestId('home.situation.subscriptions');
    expect(way).toHaveAttribute('href', '/subscriptions/all');
    expect(group).not.toContainElement(way);
    // a new `subscription.attention` reads the hub's figures again at once - and with them the hub's count of the tile
    // (owner rule 2026-12-10)
    const figures = t.client.of(HUB_SUMMARY).length;
    const counts = t.client.of('GET /v1/me/attention/summary').length;
    act(() =>
      t.store.update('notifications', (notifications) => ({
        ...notifications,
        rows: {
          ...notifications.rows,
          signal: {
            notification_id: 'signal',
            kind: 'subscription.attention',
            created_at: '2099-01-01T00:00:00.000Z',
          } as never,
        },
      })),
    );
    await waitFor(() => expect(t.client.of(HUB_SUMMARY).length).toBeGreaterThan(figures));
    // (at most once a second: `refreshAcross` reads after its throttle)
    await waitFor(() => expect(t.client.of('GET /v1/me/attention/summary').length).toBeGreaterThan(counts), {
      timeout: 3000,
    });
    // another tile leads to no subscription
    fireEvent.click(count('working'));
    expect(router.state.location.search).toBe('?show=working');
    await waitFor(() => expect(screen.queryByTestId('home.situation.subscriptions')).toBeNull());
    fireEvent.click(tile());
    expect(await screen.findByTestId('home.situation.subscriptions')).toBeInTheDocument();
    // a subscription that needs nothing asks nobody: no way leads there
    const none = await world();
    requests(none, 0);
    cleanupAll();
    mount(none, `/o/${none.org}?show=decision`);
    const third = screen.getByTestId('attention.group.situation:decision');
    expect(await within(third).findByTestId('attention.empty')).toHaveTextContent('No task waits for a decision.');
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '0'));
    expect(screen.queryByTestId('home.situation.subscriptions')).toBeNull();
    // the tile shows the hub's number, whatever it is: the database decides
    const several = await world();
    requests(several, 3);
    cleanupAll();
    mount(several, `/o/${several.org}?show=decision`);
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '3'));
  });

  it('leads from "Needs a decision" to the subscriptions that need the user and lists its tasks only', async () => {
    const sub = (index: number) => `0190f000-0000-7000-8000-0000000006b${index}`;
    /** A world whose user has `subs` subscriptions that need a check and `tasks` tasks that need a decision, as the hub
     *  counts them. */
    const scene = async (subs: number, tasks: number) => {
      const w = await world((t) => ({
        needs_decision: Array.from({ length: tasks }, (_, index) =>
          item(t, `d${String(index).padStart(2, '0')}`, { reason: 'credit_empty' }),
        ),
      }));
      serve(w, () => ({ ...SUMMARY, open_decision: tasks }));
      const across = w.client.routes.get('GET /v1/me/attention/summary')!;
      w.client.on('GET /v1/me/attention/summary', async (body, target) => ({
        ...((await across(body, target)) as object),
        subscription_requests: subs,
      }));
      // the figures of the hub name every one of them as asking (`owner_requests`); the page reads no list of them
      // in the hub's order, the newest first
      const ids = Array.from({ length: subs }, (_, index) => sub(subs - 1 - index));
      const rows = ids.map((id) => hubRow(id, { measured_at: '2026-11-01T00:00:00.000Z', unreadable: true }));
      w.client.on(HUB_SUMMARY, () => asked(T0, ids, variant(T0, rows)));
      cleanupAll();
      mount(w, `/o/${w.org}?show=decision`);
      const group = screen.getByTestId('attention.group.situation:decision');
      await screen.findByTestId('home.situation.subscriptions');
      if (tasks > 0) await within(group).findByTestId('attention.list');
      return { w, group };
    };
    const tile = () => screen.getByTestId('overview.count.decision');

    // five subscriptions and no task: the one way to all of them at their one place, with the hub's number, above the
    // list; the list holds tasks only and says that none waits
    const none = await scene(5, 0);
    const all = screen.getByTestId('home.situation.subscriptions');
    expect(none.group).not.toContainElement(all);
    expect(all).toHaveTextContent(/^Show all 5 subscriptions that need you$/);
    expect(all).toHaveAttribute('href', '/subscriptions/all?waiting=1');
    expect(all).toHaveAttribute('data-total', '5');
    expect(await within(none.group).findByTestId('attention.empty')).toHaveTextContent('No task waits for a decision.');
    // the tile keeps counting the tasks and the subscriptions
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '5'));

    // twelve tasks and three subscriptions: the sub-page lists every task
    const twelve = await scene(3, 12);
    await waitFor(() => expect(within(twelve.group).getAllByTestId('attention.item')).toHaveLength(12));
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '15'));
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
    let fail: HubError | null = new HubError('forbidden', 403);
    t.client.on(`POST /v1/tasks/${Q}/prompts`, () => {
      if (fail !== null) throw fail;
      return { scope_seq: 9, session_id: 's9' };
    });
    mount(t);
    // the question and its answer are the entry's next step: behind the control that says so
    const next = await screen.findByTestId('attention.item.detail.toggle');
    expect(next).toHaveTextContent(/^Next step$/);
    expect(screen.queryByTestId('attention.question')).toBeNull();
    fireEvent.click(next);
    const question = await screen.findByTestId('attention.question');
    expect(question).toHaveAttribute('data-status', 'verified');
    expect(question).toHaveTextContent('Which branch?');
    // a question of a session before ADR-2194 names no reason: shown as before
    expect(within(question).queryByTestId('attention.question.reason')).toBeNull();
    const send = screen.getByTestId('attention.answer.send');
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByTestId('attention.answer'), { target: { value: 'main' } });
    fireEvent.click(send);
    expect(await screen.findByTestId('attention.error')).toHaveAttribute('data-code', 'forbidden');
    // a running review of a release takes no answer, and says so
    fail = new HubError('conflict', 409, { reason: 'release_review_running' });
    fireEvent.submit(send.closest('form')!);
    expect(await screen.findByText(/^This task is a review of a release that is still running\./)).toHaveAttribute(
      'data-code',
      'conflict',
    );
    fail = null;
    fireEvent.submit(send.closest('form')!);
    expect(await screen.findByTestId('attention.sent')).toBeInTheDocument();
    expect(screen.getByTestId('attention.answer')).toHaveValue('');
    // an empty field sends nothing
    fireEvent.submit(send.closest('form')!);
    expect(await sent(t, Q)).toEqual(['main', 'main', 'main']);
  });

  it('shows with the question why only a person can answer it (ADR-2194)', async () => {
    const t = await world((w) => ({ needs_decision: [item(w, Q, { reason: 'question', ref_id: OP })] }));
    t.client.on(`GET /v1/operations/${OP}`, () => {
      throw new HubError('unavailable', 503);
    });
    const asked = (params: Record<string, unknown>) =>
      verified(
        t,
        2,
        { kind: 'operation.params', ref: OP, author: DEVICE, task: Q },
        { operation_id: OP, type: 'human.question', params },
      );
    putEvents(t.store, t.wg, [asked({ question: 'Which branch?', reason: 'missing_access' })]);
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
    mount(t);
    fireEvent.click(await screen.findByTestId('attention.item.detail.toggle'));
    const question = await screen.findByTestId('attention.question');
    expect(question).toHaveTextContent('Which branch?');
    expect(within(question).getByTestId('attention.question.reason')).toHaveTextContent(
      'Why a person: a missing right, connection or secret.',
    );
    // only a sign-in leads to the session's browser, whose page has the button that takes the screen over
    expect(within(question).queryByTestId('attention.question.browser')).toBeNull();
    act(() => {
      putTasks(t.store, [taskRow(t, { task_id: Q, main_session_id: 'm9' })]);
      putEvents(t.store, t.wg, [asked({ question: 'Sign in?', reason: 'sign_in' })]);
    });
    expect(await screen.findByTestId('attention.question.browser')).toHaveAttribute(
      'href',
      `/o/${t.org}/s/m9?tab=browser`,
    );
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
    await waitFor(() => expect(screen.getAllByTestId('attention.item.detail.toggle')).toHaveLength(2));
    for (const task of ['q', 'p']) opened(task);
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
    fireEvent.click(await screen.findByTestId('attention.item.detail.toggle'));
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
    expect(within(opened('c')).getByTestId('attention.connect')).toHaveAttribute('href', '/settings/connections');
    expect(within(opened('d')).getByTestId('attention.assign')).toHaveAttribute('href', `/o/${t.org}/devices`);
    expect(within(opened(E)).getByTestId('attention.credit')).toHaveTextContent('Credit has been requested from DFX');
    fireEvent.click(within(entry(E)).getByTestId('attention.continue'));
    await waitFor(() => expect(within(entry(E)).getByTestId('attention.sent')).toBeInTheDocument());
    expect(await sent(t, E)).toEqual(['Continue.']);
    fireEvent.click(count('stuck'));
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(2));
    expect(within(opened('m')).getByTestId('attention.model')).toHaveAttribute('href', '/subscriptions/access');
    expect(within(opened('m')).getByTestId('attention.model')).toHaveTextContent(/^Connect a subscription$/);
    fireEvent.click(within(opened(F)).getByTestId('attention.retry'));
    await waitFor(() => expect(within(entry(F)).getByTestId('attention.sent')).toBeInTheDocument());
    expect(await sent(t, F)).toEqual(['Build it']);
  });

  it.each([
    ['auto', 'Connect a subscription'],
    ['subscription', 'Connect a subscription'],
    ['api_key', 'Connect an API key'],
    ['platform', 'Choose another access'],
  ])('names the access that continues the task, with the preference %s: %s', async (access, link) => {
    const missing = { category: 'blocked', reason: 'model_access_missing', ref_id: null, ref_kind: null };
    const pinned = (agent_program: string, provider_family: string, access_kind: string) => ({
      combination: { agent_program, provider_family, access_kind, model_id: null },
    });
    const t = await world((w) => ({
      'situation:stuck': [
        item(w, 'own', missing),
        item(w, 'other', missing, { owner_id: 'x' }),
        item(w, 'first', missing, pinned('claude-code', 'claude', 'api_key')),
        item(w, 'second', missing, pinned('codex-app-server', 'openai', 'api_key')),
        item(w, 'login', missing, pinned('codex-app-server', 'openai', 'subscription')),
        item(w, 'served', missing, { serving_org_id: 'org' }),
      ],
    }));
    const settings = { model_access: access };
    act(() => t.store.update('me', (me) => ({ ...me, profile: { ...me.profile, settings } })));
    mount(t, `/o/${t.org}?show=stuck`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(6));
    const named = (task: string) => within(opened(task)).getByTestId('attention.model').textContent;
    // without a pin the owner's preference; somebody else's task says nothing of it, and a pin goes before it
    expect(named('own')).toBe(link);
    expect(named('other')).toBe('Connect a subscription');
    for (const task of ['first', 'second']) expect(named(task)).toBe('Connect an API key');
    expect(named('login')).toBe('Connect a subscription');
    // the organization that serves a hosted orchestrator goes before both, and its link opens the subscriptions
    expect(named('served')).toBe('Show the subscriptions');
    expect(within(entry('served')).getByTestId('attention.model')).toHaveAttribute('href', '/subscriptions');
  });

  it('names a failed computer and offers nothing, also for a task with a chosen computer (KOR-58, E-78)', async () => {
    const placement = { device_id: DEVICE, vm_id: null };
    const failed = { category: 'blocked', reason: 'device_failed', ref_id: null, ref_kind: null };
    const t = await world((w) => ({
      // the hub offers no next step for `device_failed` (`next_action` null): the task moves by itself
      'situation:stuck': [item(w, E, failed, { placement }), item(w, F, failed)],
    }));
    mount(t, `/o/${t.org}?show=stuck`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(2));
    for (const task of [E, F]) {
      expect(within(entry(task)).getByTestId('attention.item.reason')).toHaveTextContent(
        'Interrupted – the computer failed',
      );
      // nothing to do for either: the detail holds no next step, so its control reads "Details"
      expect(detailToggle(task)).toHaveTextContent(/^Details$/);
      expect(within(opened(task)).queryByTestId('attention.actions')).toBeNull();
    }
    expect(t.client.of(`PUT /v1/tasks/${E}/placement`)).toHaveLength(0);
  });

  it('reads the links of a conflict_untold task without own links and shows the reason (ADR-608)', async () => {
    // review 2 of PR 1048, defect 3: the entry of a task whose record is `blocked/conflict_untold` loads its list
    // (`?task=`) although the hub names no link of its own (`pr_links` 0): the untold link is a closed task's that it
    // works on (`watching_task_id`)
    const untold = { category: 'blocked', reason: 'conflict_untold', ref_kind: 'session' };
    const t = await world((w) => ({
      'situation:stuck': [item(w, E, untold, { pr_links: 0, pr_open: 0 }), item(w, F, untold, { pr_links: 0 })],
    }));
    const row = await sealedRow(t, { task: OP, ref: { repo: 'Org/App', number: 7 } });
    const shown = { since: '2026-11-21T11:00:00.000Z', basis: 'conflict', reason: 'device_away' };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => ({
      items: target.includes(`task=${E}`) ? [{ ...row, untold: shown, watching_task_id: E }] : [],
      next_cursor: null,
    }));
    mount(t, `/o/${t.org}?show=stuck`);
    // the pull requests are part of an entry's detail (ADR-796): they are read and shown once it is opened
    await waitFor(() => expect(entry(F)).toBeDefined());
    opened(E);
    opened(F);
    const line = await within(entry(E)).findByTestId('attention.pull.untold');
    expect(line).toHaveAttribute('data-reason', 'device_away');
    expect(within(entry(E)).getByTestId('attention.pull')).toHaveAttribute('data-pull', 'Org/App#7');
    const reads = t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`).map((call) => call.target);
    expect(reads).toContain(`/v1/workgroups/${t.wg}/pr-links?task=${E}&limit=100`);
    expect(reads).toContain(`/v1/workgroups/${t.wg}/pr-links?task=${F}&limit=100`);
    expect(within(entry(F)).queryByTestId('attention.pull')).toBeNull(); // nothing listed for it: no line
  });

  it("names the hub's reader as the cause, with GitHub's error and quota (ADR-1316 P3)", async () => {
    // D2 of Review 2 of #1968: a covered link whose reader does not keep its repository current showed the device's
    // `pending` ("GitHub has not computed the merge state yet"); the hub names its own reason `reader` and the cause
    const untold = { category: 'blocked', reason: 'conflict_untold', ref_kind: 'session' };
    const t = await world((w) => ({ 'situation:stuck': [item(w, E, untold, { pr_links: 1, pr_open: 1 })] }));
    const row = await sealedRow(t, { task: E, ref: { repo: 'Org/App', number: 7 } });
    const read = {
      source: 'hub',
      code: 'rate_limited',
      status: 403,
      message: 'API rate limit exceeded',
      remaining: 0,
    };
    const shown = { since: '2026-11-21T11:00:00.000Z', basis: 'read', reason: 'reader', read };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [{ ...row, untold: shown }],
      next_cursor: null,
    }));
    mount(t, `/o/${t.org}?show=stuck`);
    await waitFor(() => expect(entry(E)).toBeDefined());
    opened(E);
    const line = await within(entry(E)).findByTestId('attention.pull.untold');
    expect(line).toHaveAttribute('data-reason', 'reader');
    expect(line).toHaveTextContent("the platform's reader of this repository cannot read it from GitHub");
    expect(line).not.toHaveTextContent('GitHub has not computed the merge state yet');
    const cause = within(line).getByTestId('attention.pull.untold.read');
    expect(cause).toHaveAttribute('data-code', 'rate_limited');
    expect(cause).toHaveTextContent('rate limit reached');
    expect(cause).toHaveTextContent('HTTP 403');
    expect(cause).toHaveTextContent('"API rate limit exceeded"');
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
    expect(within(opened('d')).getByTestId('attention.assign.hint')).toHaveTextContent(
      'The administrators of the organization have been asked',
    );
    expect(within(entry('d')).queryByTestId('attention.assign')).toBeNull();
    // a reader has no next step: the detail is "Details" and holds no control
    expect(detailToggle('ro')).toHaveTextContent(/^Details$/);
    expect(within(opened('ro')).queryByTestId('attention.actions')).toBeNull();
    expect(within(entry('ro')).getByTestId('attention.item.since.exact')).toBeInTheDocument();
    expect(within(entry('ro')).getByTestId('attention.open')).toBeInTheDocument();
    // a workgroup the verified log does not let the user read never appears
    expect(screen.queryAllByTestId('attention.item').some((node) => node.dataset.task === 'hidden')).toBe(false);
    // the entry checks it again itself (the second check): given such a task directly, it renders nothing
    expect(t.store.getState().tasks.tasks.hidden).toBeDefined();
    const alone = render(
      wrap(
        t,
        <MemoryRouter>
          <AttentionItem
            org={t.org}
            id="hidden"
            state={t.store.getState().orgs.byId[t.org]!.log!.state}
            userId={t.me.id}
            directory={EMPTY_DIRECTORY}
            now={Date.now()}
          />
        </MemoryRouter>,
      ),
    );
    expect(alone.container).toBeEmptyDOMElement();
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
    const summaries = () => t.client.of('GET /v1/me/attention/summary').length;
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
    fireEvent.click(count('stuck'));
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
    await waitFor(() => expect(detailToggle('n')).toHaveTextContent(/^Next step$/));
    expect(within(opened('n')).getByTestId('attention.retry')).toBeInTheDocument();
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
    expect(within(opened(Q)).getByTestId('attention.consent.hint')).toHaveTextContent('charged by use');
    // the owner may say "always"; another writer only for this task
    expect(within(opened(A)).queryByTestId('attention.consent.always')).toBeNull();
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
    fireEvent.click(count('paused'));
    await waitFor(() => expect(within(entry(E)).getByTestId('attention.item.reason')).toBeInTheDocument());
    expect(within(entry(E)).getByTestId('attention.item.reason')).toHaveTextContent(
      `Waiting for model quota – continues at ${clock(UNTIL)}`,
    );
    expect(detailToggle(E)).toHaveTextContent(/^Details$/);
    expect(within(opened(E)).queryByTestId('attention.actions')).toBeNull();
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
  it('loads the newest agents when opened, subagents indented below their parent, and links all of them', async () => {
    const t = await world((w) => ({
      working: [item(w, 'w', { category: 'working', reason: 'subagents', subagents_total: 150, subagents_active: 1 })],
    }));
    const session = (id: string, parent: string | null, path: string, state: string, minute: number) => ({
      session: sessionRow(t, {
        session_id: id,
        task_id: 'w',
        parent_session_id: parent,
        depth: path === '' ? 0 : path.split('.').length,
        agent_path: path === '' ? null : path,
        state,
        created_at: at(minute),
      }),
      usage: null,
      children: 0,
    });
    // the hub's list: newest first, the ten asked for with the number of all; one parent is not among them
    t.client.on('GET /v1/tasks/w/sessions', () => ({
      sessions: [
        session('s911', 's91', '9.1.1', 'idle', 4),
        session('s11', 's1', '1.1', 'idle', 3),
        session('s2', 'm', '2', 'stopped', 2),
        session('s1', 'm', '1', 'working', 1),
        session('m', null, '', 'working', 0),
      ],
      next_before: 'c1',
      total: 151,
    }));
    mount(t, `/o/${t.org}?show=working`);
    // the agent tree is part of the entry's detail
    fireEvent.click(await screen.findByTestId('attention.item.detail.toggle'));
    const toggle = await screen.findByTestId('attention.item.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveTextContent('Show agents');
    fireEvent.click(toggle);
    expect(screen.getByTestId('attention.tree')).toHaveTextContent('Loading the agents…');
    await waitFor(() => expect(screen.getAllByTestId('attention.tree.node')).toHaveLength(5));
    expect(screen.getAllByTestId('attention.tree.node').map((node) => [node.textContent, node.dataset.depth])).toEqual([
      ['Main agentRunning', '0'],
      ['Subagent 1Running', '1'],
      ['Subagent 1.1Resting', '2'],
      ['Subagent 2Finished', '1'],
      ['Subagent 9.1.1Resting', '3'],
    ]);
    // ten are shown, so ten are read; the rest stands on the task's page
    expect(t.client.of('GET /v1/tasks/w/sessions').map((call) => call.target)).toEqual([
      '/v1/tasks/w/sessions?limit=10',
    ]);
    const all = screen.getByTestId('attention.tree.all.show-all');
    expect(all).toHaveTextContent('Show all 151');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/w/sessions`);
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
    t.client.on('GET /v1/tasks/d/sessions', () => ({ sessions: [], next_before: null, total: 0 }));
    mount(t, `/o/${t.org}?show=done`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item.detail.toggle')).toHaveLength(2));
    for (const task of ['d', 'x']) opened(task);
    expect(screen.getAllByTestId('attention.item.toggle')).toHaveLength(2);
    // a closed task reads the hub's "Closed" and when it was finished: a relative time on the line, the exact local
    // time in the detail (never milliseconds)
    expect(within(entry('d')).getByTestId('attention.item.state')).toHaveTextContent(/^Closed$/);
    expect(within(entry('d')).getByTestId('attention.item.since')).toHaveTextContent(/^Finished 1 h ago$/);
    expect(within(entry('d')).getByTestId('attention.item.since.exact')).toHaveTextContent(/11\/21\/2026, 11:00$/);
    fireEvent.click(within(entry('d')).getByTestId('attention.item.toggle'));
    await waitFor(() =>
      expect(within(entry('d')).getByTestId('attention.tree')).toHaveTextContent('No agent has started yet.'),
    );
    fireEvent.click(within(entry('x')).getByTestId('attention.item.toggle'));
    expect(await within(entry('x')).findByTestId('attention.tree.error')).toBeInTheDocument();
  });

  it('names a task nobody started "No agent started" with the time it was captured', async () => {
    const t = await world((w) => ({
      'situation:todo': [item(w, 'u', { category: 'done', reason: 'unstarted', ref_kind: null, ref_id: null })],
    }));
    mount(t, `/o/${t.org}?show=todo`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(within(entry('u')).getByTestId('attention.item.state')).toHaveTextContent(/^No agent started$/);
    expect(within(entry('u')).getByTestId('attention.item.since')).toHaveTextContent(/^Captured /);
  });
});

describe('window', () => {
  it('shows the full list in the shared windowed list: 50 entries, moved by 25, the next page at its end', async () => {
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
    serve(t, () => SUMMARY);
    // the window is the sub-page's (ADR-796 C4): the start page shows the first ten entries only
    mount(t, `/o/${t.org}/situation`);
    const group = () => screen.getByTestId('attention.group.situation:answer');
    const shown = () =>
      within(group())
        .getAllByTestId('attention.item')
        .map((node) => node.dataset.task);
    const control = (name: string) => within(group()).queryByTestId(`attention.list.${name}`);
    const requests = () => t.client.of(`GET /v1/orgs/${t.org}/attention`).length;
    await waitFor(() => expect(shown()).toHaveLength(50));
    // the one building block of every list: the entries are the rows of `attention.list`
    const list = () => within(group()).getByTestId('attention.list');
    expect(list().parentElement).toHaveAttribute('data-list', 'attention.list');
    expect(list()).not.toHaveAttribute('data-calm-list');
    expect(list()).toHaveAttribute('data-total', '50');
    expect(list()).toHaveAttribute('data-shown', '50');
    const first = within(group()).getAllByTestId('attention.item')[0]!;
    expect(first.tagName).toBe('DIV');
    expect(first.parentElement!.tagName).toBe('LI');
    expect(first.parentElement).toHaveAttribute('data-key', 't000');
    expect(first.parentElement).toHaveAttribute('aria-posinset', '1');
    expect(group()).toHaveAttribute('data-total', '50');
    expect(control('older')).toBeEmptyDOMElement();
    expect(control('newer')).toBeNull();
    // the end of the list reads the next page of the hub, and the window moves by 25
    readOn('attention.list', group());
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '100'));
    await waitFor(() => expect(shown()[0]).toBe('t025'));
    expect(shown()).toHaveLength(50);
    expect(control('newer')).toBeInTheDocument();
    // enough entries loaded: the window moves without a request
    const before = requests();
    readOn('attention.list', group());
    expect(shown()[0]).toBe('t050');
    expect(shown()).toHaveLength(50);
    expect(requests()).toBe(before);
    // the loaded end again: the last page of the hub, then nothing more to load
    readOn('attention.list', group());
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '120'));
    await waitFor(() => expect(shown()[0]).toBe('t070'));
    expect(shown().at(-1)).toBe('t119');
    expect(control('older')).toBeNull();
    readBack('attention.list');
    expect(shown()[0]).toBe('t045');
    // "Jump to the newest" returns to the first entries (jsdom has no `scrollIntoView`)
    Element.prototype.scrollIntoView = vi.fn();
    fireEvent.click(control('newest')!);
    expect(shown()[0]).toBe('t000');
    expect(control('newer')).toBeNull();
    // an entry that leaves the situation leaves the list
    act(() => {
      queueAttention(t.store, record('t001', { category: 'done', reason: 'closed', updated_at: at(9) }));
      flushAttention(t.store);
    });
    expect(group()).toHaveAttribute('data-total', '119');
    expect(shown().slice(0, 2)).toEqual(['t000', 't002']);
    expect(shown()).toHaveLength(50);
  });
});

describe('the one overview of all tasks', () => {
  /** The line of a situation behind "More situations": its number, its name and its hint. */
  const line = (name: string) => count(name).closest('li')!;

  it('comes first, counts every open task in exactly one tile and shows exactly the tasks of a tile', async () => {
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
    // the situations stand at their own sub-page (Home shows the five task states instead, `OrgCard`): their overview
    // is the switch of its list, the only set of their counters on the page
    expect(screen.getByTestId('home.situation')).toContainElement(screen.getByTestId('overview'));
    expect(screen.queryByTestId('home.org-card')).toBeNull();
    expect(screen.queryByTestId('attention.counters')).toBeNull();
    // one tile per situation instead of the collective "No agent" (HOT-53), then "Finished today", all of them behind
    // "More situations", the six that need a person first: none is removed
    const tiles = () =>
      screen.queryAllByTestId(/^overview\.count\.(?!value$)[a-z_]+$/).map((node) => node.dataset.testid);
    const summary = [
      'overview.count.answer',
      'overview.count.person',
      'overview.count.merge',
      'overview.count.decision',
      'overview.count.stuck',
      'overview.count.result',
    ];
    const more = screen.getByTestId('overview.more');
    expect(within(more).getByTestId('overview.more.toggle')).toHaveTextContent(/^More situations$/);
    // `count` opened it
    expect(screen.getByTestId('overview.more')).toHaveAttribute('data-open', 'true');
    expect(tiles()).toEqual([
      ...summary,
      'overview.count.paused',
      'overview.count.pull',
      'overview.count.todo',
      'overview.count.unknown',
      'overview.count.pending',
      'overview.count.working',
      'overview.count.done',
    ]);
    expect(screen.queryByTestId('overview.count.no_agent')).toBeNull();
    // a line is the situation's number and its name; what each means stands behind the one (i) of "More situations"
    expect(line('answer')).toHaveTextContent(/^1Waiting for an answer/);
    expect(line('merge')).toHaveTextContent(/^1Waiting for the merge/);
    expect(line('stuck')).toHaveTextContent(/^3Stuck/);
    expect(line('result')).toHaveTextContent(/^2Result ready/);
    expect(infoTexts('home.situation.info')).toEqual(['A question or an approval of the agent']);
    expect(line('working')).toHaveTextContent(/^1Running$/);
    expect(line('done')).toHaveTextContent(/^2Finished today$/);
    expect(infoTexts('overview.more.info')).toContain(
      'Running: An agent is working or a machine is running its action',
    );
    // the number is the switch: it carries the value and names the situation for assistive technology
    expect(within(count('answer')).getByTestId('overview.count.value')).toHaveTextContent(/^1$/);
    expect(count('answer')).toHaveAccessibleName('Waiting for an answer: 1');
    expect(count('working')).toHaveAccessibleName('Running: 1');
    fireEvent.click(screen.getByTestId('overview.more.toggle'));
    expect(screen.getByTestId('overview.more')).toHaveAttribute('data-open', 'false');
    expect(tiles()).toEqual([]);
    // the sum of the open tiles is every open task; "Finished today" is not part of it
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
    expect(infoTexts('home.situation.info')).toEqual([
      "The pull request is finished, only a person's merge is missing",
    ]);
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
    expect(screen.getByTestId('overview.more')).toHaveAttribute('data-open', 'true');
    fireEvent.click(count('working'));
    await waitFor(() =>
      expect(screen.getAllByTestId('attention.item').map((node) => node.dataset.task)).toEqual(['w']),
    );
    // "More situations" stays open while one of its situations is shown, and shows which
    expect(screen.getByTestId('overview.more')).toHaveAttribute('data-open', 'true');
    expect(screen.getByTestId('overview.count.working')).toHaveAttribute('aria-pressed', 'true');
    expect(count('result')).toHaveAttribute('aria-pressed', 'false');
    // "By person" leads to the page of every person (`/o/:org/people`), the list of the situations stays here
    fireEvent.click(count('answer'));
    expect(router.state.location.search).toBe('');
    expect(await screen.findByTestId('attention.group.situation:answer')).toBeInTheDocument();
    // the chosen "By situation" leads nowhere
    fireEvent.click(screen.getByTestId('agents.switch.situation'));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/situation`);
    expect(screen.getByTestId('agents.switch.situation')).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByTestId('agents.switch.person'));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/people`);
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

  it('shows the hub numbers over every organization of the user and names the others in the list of a number', async () => {
    // the committed answer behind the hub's and the agent tool's tests: one value for the same data (HOME-TOTALS)
    const other = '0190f000-0000-7000-8000-0000000000e9';
    const t = await world(() => ({}));
    const answer = shared(t, other);
    t.client.on('GET /v1/me/attention/summary', () => answer);
    serveOrganizations(t, () => answer.orgs);
    t.client.on(`GET /v1/scopes/${other}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t, `/o/${t.org}?show=stuck`);
    await waitFor(() => expect(count('answer')).toHaveAttribute('data-count', '2'));
    for (const name of TILES) expect(count(name)).toHaveAttribute('data-count', String(answer.total[TILE_FIELD[name]]));
    expect(count('done')).toHaveAttribute('data-count', '1');
    // "Stuck" counts this organization's task only: tile and list count the same, nothing to explain
    expect(screen.queryByTestId('overview.elsewhere')).toBeNull();
    expect(infoTexts('home.situation.info')).toEqual([
      'Failed, or not known to be finished – somebody has to look at it',
    ]);
    // "Waiting for an answer" counts the other organization's two
    fireEvent.click(count('answer'));
    // the other organizations are a detail of the summary (C6): one link that says how many they are
    const others = await screen.findByTestId('overview.elsewhere');
    expect(others).toHaveTextContent(/^In other organizations \(1\)$/);
    expect(others).toHaveAttribute('href', `/o/${t.org}/situation/organizations?show=answer`);
    expect(screen.queryByTestId('overview.elsewhere.org')).toBeNull();
    // the tile counts 2, the list below shows this organization's none: the split stands right at the list, after
    // what the situation means
    expect(infoTexts('home.situation.info')).toEqual(['A question or an approval of the agent']);
    expect(screen.getByTestId('home.situation.scope')).toHaveTextContent(/0 here, 2 in other organizations/);
  });

  it('leads to the page of all other organizations, by situation or by person', async () => {
    const t = await world(() => ({}));
    const others = Array.from({ length: 12 }, (_, index) => `0190f000-0000-7000-8000-0000000001${index + 10}`);
    const summary = { ...SUMMARY, open_working: 3 };
    let known = false;
    serveOrganizations(t, () => {
      if (!known) throw new HubError('unavailable', 503);
      return [t.org, ...others].map((org_id) => ({ org_id, summary }));
    });
    for (const org of others)
      t.client.on(`GET /v1/scopes/${org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    // before the numbers are known the page never says that there is none
    mount(t, `/o/${t.org}/situation/organizations?show=working`);
    expect(screen.getByTestId('home.elsewhere.loading')).toHaveTextContent(/^Loading/);
    // a first read that failed is no loading: its reason and a way to read again
    const failed = await screen.findByTestId('home.elsewhere.failed');
    expect(failed).toHaveTextContent('The numbers of the other organizations could not be read');
    expect(screen.queryByTestId('home.elsewhere.loading')).toBeNull();
    expect(screen.queryByTestId('home.elsewhere.empty')).toBeNull();
    known = true;
    fireEvent.click(screen.getByTestId('home.elsewhere.reload'));
    // ten of them, and the hub's number of all: the page counts nothing
    await waitFor(() => expect(screen.getAllByTestId('overview.elsewhere.org')).toHaveLength(10), { timeout: 4000 });
    expect(screen.getByTestId('home.elsewhere.count')).toHaveTextContent(/^12 entries$/);
    expect(screen.queryByTestId('home.elsewhere.failed')).toBeNull();
    cleanupAll();
    const router = mount(t, `/o/${t.org}/situation?show=working`);
    const all = await screen.findByTestId('overview.elsewhere', {}, { timeout: 4000 });
    expect(all).toHaveTextContent(/^In other organizations \(12\)$/);
    expect(all).toHaveAttribute('href', `/o/${t.org}/situation/organizations?show=working`);
    fireEvent.click(all);
    expect(await screen.findByTestId('home.elsewhere')).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.getByTestId('home.elsewhere.of')).toHaveAttribute('data-of', 'working');
    expect(screen.getByTestId('home.elsewhere.back')).toHaveAttribute('href', `/o/${t.org}/situation?show=working`);
    await waitFor(() => expect(screen.getAllByTestId('overview.elsewhere.org')).toHaveLength(10));
    readOn('home.elsewhere.rows');
    await waitFor(() =>
      expect(screen.getAllByTestId('overview.elsewhere.org').map((node) => node.dataset.org)).toEqual(others),
    );
    expect(screen.getByTestId('home.elsewhere.count')).toHaveTextContent(/^12 entries$/);
    // the open tasks of the view by person: its own numbers, its own rows and its own way back
    await act(() => router.navigate(`/o/${t.org}/situation/organizations?by=person`));
    expect(screen.getByTestId('home.elsewhere.of')).toHaveAttribute('data-of', 'open');
    expect(screen.getByTestId('home.elsewhere.back')).toHaveAttribute('href', `/o/${t.org}/people`);
    // no other organization has a task of the situation
    await act(() => router.navigate(`/o/${t.org}/situation/organizations?show=paused`));
    expect(await screen.findByTestId('home.elsewhere.empty')).toHaveTextContent(
      'No other organization has such a task.',
    );
  });

  it('says that a search still reads the other organizations, and no result before all of them are read', async () => {
    const t = await world(() => ({}));
    const others = Array.from({ length: 12 }, (_, index) => `0190f000-0000-7000-8000-0000000001${index + 10}`);
    const summary = { ...SUMMARY, open_working: 3 };
    let further: Promise<void> | null = null;
    serveOrganizations(t, async () => {
      await further;
      return [t.org, ...others].map((org_id) => ({ org_id, summary }));
    });
    for (const org of others)
      t.client.on(`GET /v1/scopes/${org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t, `/o/${t.org}/situation/organizations?show=working`);
    await waitFor(() => expect(screen.getAllByTestId('overview.elsewhere.org')).toHaveLength(10), { timeout: 4000 });
    const asked = () => t.client.of('GET /v1/me/attention/organizations').length;
    const before = asked();
    let go!: () => void;
    further = new Promise((resolve) => (go = resolve));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'no such organization' } });
    await waitFor(() => expect(asked()).toBeGreaterThan(before));
    expect(await screen.findByTestId('home.elsewhere.loading')).toBeInTheDocument();
    await act(async () => go());
    await waitFor(() => expect(screen.queryByTestId('home.elsewhere.loading')).toBeNull());
    expect(screen.queryAllByTestId('overview.elsewhere.org')).toHaveLength(0);
  });

  it('reads the other organizations again on the live frame and after a reconnect, never by a timer', async () => {
    const t = await world(() => ({}));
    const other = '0190f000-0000-7000-8000-0000000000e9';
    let orgs = [] as { org_id: string; summary: typeof SUMMARY }[];
    serveOrganizations(t, () => orgs);
    mount(t, `/o/${t.org}/situation?show=working`);
    const asked = () => t.client.of('GET /v1/me/attention/organizations').length;
    await waitFor(() => expect(asked()).toBe(1));
    expect(screen.queryByTestId('overview.elsewhere')).toBeNull();
    orgs = [{ org_id: other, summary: { ...SUMMARY, open_working: 3 } }];
    // a record of a task is not the event: the hub has counted only when its frame comes
    act(() => applyFrame(t.store, 'attention_orgs', {}, 0));
    expect(await screen.findByTestId('overview.elsewhere', {}, { timeout: 4000 })).toHaveAttribute('data-total', '1');
    orgs = [];
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(screen.queryByTestId('overview.elsewhere')).toBeNull(), { timeout: 4000 });
    expect(asked()).toBe(3);
  });

  it('reads the other organizations at once for every frame, one read at a time and none while the tab is hidden', async () => {
    const t = await world(() => ({}));
    const working = (org: string, tasks: number) => ({ org_id: org, summary: { ...SUMMARY, open_working: tasks } });
    const others = ['e8', 'e9'].map((end) => `0190f000-0000-7000-8000-0000000000${end}`);
    const answers: ((orgs: ReturnType<typeof working>[]) => void)[] = [];
    serveOrganizations(t, () => new Promise((resolve) => answers.push(resolve)));
    mount(t, `/o/${t.org}/situation?show=working`);
    const frame = () => act(async () => applyFrame(t.store, 'attention_orgs', {}, 0));
    const number = () => screen.queryByTestId('overview.elsewhere')?.dataset.total;
    await waitFor(() => expect(answers).toHaveLength(1));
    await act(async () => answers[0]!([working(others[0]!, 1)]));
    expect(number()).toBe('1');
    // no clock between them: a frame right after a read is read at once
    await frame();
    expect(answers).toHaveLength(2);
    // the frames during a read wait for its end, then one read covers them all
    await frame();
    await frame();
    expect(answers).toHaveLength(2);
    await act(async () => answers[1]!([working(others[0]!, 1)]));
    expect(answers).toHaveLength(3);
    await act(async () => answers[2]!(others.map((org) => working(org, 1))));
    expect(number()).toBe('2');
    expect(answers).toHaveLength(3);
    // a hidden tab reads once, as soon as it is shown again
    const visible = vi.spyOn(document, 'visibilityState', 'get');
    const turned = (state: DocumentVisibilityState) =>
      act(async () => {
        visible.mockReturnValue(state);
        document.dispatchEvent(new Event('visibilitychange'));
      });
    await turned('hidden');
    await frame();
    await frame();
    expect(answers).toHaveLength(3);
    await turned('visible');
    expect(answers).toHaveLength(4);
    visible.mockRestore();
  });

  it('waits while the hub has not counted the other organizations, and then says that there is none', async () => {
    const t = await world(() => ({}));
    let orgs: [] | null = null;
    serveOrganizations(t, () => orgs);
    mount(t, `/o/${t.org}/situation/organizations?show=done`);
    await waitFor(() => expect(t.client.of('GET /v1/me/attention/organizations')).toHaveLength(1));
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(screen.getByTestId('home.elsewhere.loading')).toHaveTextContent(/^Loading/);
    expect(screen.queryByTestId('home.elsewhere.empty')).toBeNull();
    orgs = [];
    act(() => applyFrame(t.store, 'attention_orgs', {}, 0));
    expect(await screen.findByTestId('home.elsewhere.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('home.elsewhere.loading')).toBeNull();
  });

  it('asks for the tasks finished since the local midnight, and again after a failed read', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const t = await world(() => ({}));
    let broken = true;
    serveOrganizations(t, () => {
      if (broken) throw new HubError('unavailable', 503);
      return [{ org_id: '0190f000-0000-7000-8000-0000000000e9', summary: { ...SUMMARY, closed_since: 2 } }];
    });
    mount(t, `/o/${t.org}/situation?show=done`);
    const asked = () => t.client.of('GET /v1/me/attention/organizations');
    await waitFor(() => expect(asked()).toHaveLength(1));
    const midnight = new Date();
    midnight.setHours(0, 0, 0, 0);
    expect(new URLSearchParams(asked()[0]!.target.split('?')[1]).get('since')).toBe(midnight.toISOString());
    broken = false;
    // the failed answer is taken in, then its time passes; never inside `waitFor`, whose own interval is that clock's
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    act(() => vi.advanceTimersByTime(AGAIN_MS));
    expect(await screen.findByTestId('overview.elsewhere', {}, { timeout: 4000 })).toHaveAttribute('data-total', '1');
  });

  it('applies a search and an order only to the whole list, and keeps the rows of a failed read', async () => {
    const t = await world(() => ({}));
    const orgs = Array.from({ length: 12 }, (_, index) => ({
      org_id: `0190f000-0000-7000-8000-0000000003${index + 10}`,
      summary: { ...SUMMARY, open_working: index + 1 },
    }));
    for (const { org_id } of orgs)
      t.client.on(`GET /v1/scopes/${org_id}/events`, () => ({ events: [], next_after: null, head: 0 }));
    let broken = false;
    serveOrganizations(t, () => {
      if (broken) throw new HubError('unavailable', 503);
      return orgs;
    });
    const router = mount(t, `/o/${t.org}/situation/organizations?show=working&sort=count`);
    const most = Array.from({ length: 12 }, (_, index) => String(12 - index));
    const counts = () => screen.queryAllByTestId('overview.elsewhere.org').map((node) => node.dataset.count);
    const sorts = () =>
      t.client.of('GET /v1/me/attention/organizations').map(({ target }) => new URLSearchParams(target).get('sort'));
    // the most tasks first is the hub's order: ten rows of one page, and no further page before somebody scrolls
    await waitFor(() => expect(counts()).toEqual(most.slice(0, 10)));
    expect(sorts()).toEqual(['tasks']);
    readOn('home.elsewhere.rows');
    await waitFor(() => expect(counts()).toEqual(most));
    expect(sorts()).toEqual(['tasks', 'tasks']);
    // the names are sealed for the hub: the order by name reads the whole list in the hub's first order
    await act(() => router.navigate(`/o/${t.org}/situation/organizations?show=working&sort=name`));
    await waitFor(() => expect(counts()).toHaveLength(12));
    expect(sorts()).toEqual(['tasks', 'tasks', null, null]);
    broken = true;
    act(() => applyFrame(t.store, 'attention_orgs', {}, 0));
    expect(await screen.findByTestId('home.elsewhere.failed', {}, { timeout: 4000 })).toHaveTextContent(
      'The numbers of the other organizations could not be read',
    );
    expect(screen.getAllByTestId('overview.elsewhere.org')).toHaveLength(12);
  });

  /** Other organizations with their numbers, each without a readable name. */
  async function elsewhereWorld(numbers: readonly { readonly open_person: number; readonly open_total: number }[]) {
    const t = await world(() => ({}));
    const orgs = numbers.map((of, index) => ({
      org_id: `0190f000-0000-7000-8000-0000000002${index + 10}`,
      summary: { ...SUMMARY, ...of },
    }));
    t.client.on('GET /v1/me/attention/summary', () => ({
      total: { ...SUMMARY, open_person: 9, open_total: 99 },
      orgs: [{ org_id: t.org, summary: SUMMARY }, ...orgs],
    }));
    serveOrganizations(t, () => orgs);
    for (const { org_id } of orgs)
      t.client.on(`GET /v1/scopes/${org_id}/events`, () => ({ events: [], next_after: null, head: 0 }));
    return { t, ids: orgs.map(({ org_id }) => org_id) };
  }
  const listed = () =>
    screen
      .getAllByTestId('overview.elsewhere.org')
      .map((node) => [node.dataset.org, node.dataset.count, node.getAttribute('href')]);

  it('counts the tasks "With a person" elsewhere and leads to that situation, never to the view by person', async () => {
    const { t, ids } = await elsewhereWorld([
      { open_person: 3, open_total: 20 },
      { open_person: 0, open_total: 30 },
    ]);
    mount(t, `/o/${t.org}/situation?show=person`);
    const all = await screen.findByTestId('overview.elsewhere', {}, { timeout: 4000 });
    expect(all).toHaveTextContent(/^In other organizations \(1\)$/);
    fireEvent.click(all);
    // the page behind it: the same situation, its own number, the way back to it
    await waitFor(() => expect(listed()).toEqual([[ids[0], '3', `/o/${ids[0]}/situation?show=person`]]));
    expect(screen.getByTestId('home.elsewhere.of')).toHaveAttribute('data-of', 'person');
    expect(screen.getByTestId('home.elsewhere.of')).toHaveTextContent('With a person');
    expect(screen.getByTestId('home.elsewhere.back')).toHaveAttribute('href', `/o/${t.org}/situation?show=person`);
  });

  it('counts every open task elsewhere for the view by person and leads to that view', async () => {
    const { t, ids } = await elsewhereWorld([
      { open_person: 3, open_total: 20 },
      { open_person: 0, open_total: 30 },
    ]);
    mount(t, `/o/${t.org}/situation/organizations?by=person`);
    await waitFor(() =>
      expect(listed()).toEqual([
        [ids[0], '20', `/o/${ids[0]}/people`],
        [ids[1], '30', `/o/${ids[1]}/people`],
      ]),
    );
    expect(screen.getByTestId('home.elsewhere.of')).toHaveAttribute('data-of', 'open');
    expect(screen.getByTestId('home.elsewhere.back')).toHaveAttribute('href', `/o/${t.org}/people`);
    // the most tasks first, and no organization of a name nobody reads
    fireEvent.change(screen.getByTestId('home.elsewhere.sort'), { target: { value: 'count' } });
    await waitFor(() => expect(listed().map(([org]) => org)).toEqual([ids[1], ids[0]]));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'no such organization' } });
    await waitFor(() => expect(screen.queryAllByTestId('overview.elsewhere.org')).toHaveLength(0));
  });

  it('loads the counters again every half minute and after a reconnect', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const t = await world(() => ({}));
    let working = 1;
    serve(t, () => ({ ...SUMMARY, open_working: working }));
    mount(t);
    // the counters are asked at most once a second (`SUMMARY_MS`, real time here)
    const slow = { timeout: 4000 };
    await waitFor(() => expect(count('working')).toHaveAttribute('data-count', '1'), slow);
    working = 6;
    act(() => vi.advanceTimersByTime(OTHER_ORGS_MS));
    await waitFor(() => expect(count('working')).toHaveAttribute('data-count', '6'), slow);
    working = 2;
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(count('working')).toHaveAttribute('data-count', '2'), slow);
  });

  it('shows a dash until a count is known and ignores an unknown tile in the address', async () => {
    const t = await taskWorld();
    t.client.on('GET /v1/me/attention/summary', () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`GET /v1/orgs/${t.org}/attention`, () => ({ items: [], next_before: null }));
    for (const scope of [t.org, t.wg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t, `/o/${t.org}?show=closed`);
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
    await waitFor(() => expect(t.client.of('GET /v1/me/attention/summary').length).toBeGreaterThan(0));
    expect(count('working')).toHaveTextContent('–');
    expect(count('working')).toHaveAttribute('data-count', '');
    // without the hub's counters no organization is named: the list says what its situation means and no split
    expect(screen.queryByTestId('overview.elsewhere')).toBeNull();
    expect(infoTexts('home.situation.info')).toEqual(['A question or an approval of the agent']);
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

describe('a calm landing page and the sub-page of a situation (ADR-796)', () => {
  const ids = (n: number) => Array.from({ length: n }, (_, index) => `t${String(index).padStart(3, '0')}`);
  const shown = () => screen.getAllByTestId('attention.item').map((node) => node.dataset.task);
  const group = () => screen.getByTestId('attention.group.situation:answer');
  /** A hub that pages `tasks` of "Waiting for an answer" by `page`, the longest waiting first (the order of `tasks`),
   *  and answers no other situation. */
  function paged(t: TaskWorld, tasks: readonly string[], page: number): void {
    const all = tasks.map((task, index) => item(t, task, { since: at(index) }));
    t.client.on(`GET /v1/orgs/${t.org}/attention`, (_body, target) => {
      const params = new URLSearchParams(target.split('?')[1]);
      if (params.get('situation') !== 'answer') return { items: [], next_before: null };
      const start = Number(params.get('before') ?? 0);
      const end = start + page;
      return { items: all.slice(start, end), next_before: end < all.length ? String(end) : null };
    });
    for (const scope of [t.org, t.wg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
  }
  const title = (t: TaskWorld, seq: number, task: string, text: string) =>
    verified(t, seq, { kind: 'task.meta', task, author: t.me.id }, { title: text });

  it('lists every entry of a situation on its sub-page, linked once from Home, with the way back to Home', async () => {
    const t = await taskWorld();
    paged(t, ids(12), 50);
    // the hub counts twelve tasks of this organization in the tile
    serve(t, () => ({ ...SUMMARY, open_answer: 12 }));
    const router = mount(t, `/o/${t.org}`);
    // Home shows no entry of a situation: the five task states are its summary, the situations one link away
    const link = await screen.findByTestId('home.situations');
    expect(link).toHaveAttribute('href', `/o/${t.org}/situation`);
    expect(screen.getAllByTestId('home.situations')).toHaveLength(1);
    expect(screen.queryByTestId('overview')).toBeNull();
    expect(screen.queryByTestId('attention.item')).toBeNull();
    fireEvent.click(link);
    expect(router.state.location.pathname).toBe(`/o/${t.org}/situation`);
    const page = screen.getByTestId('home.situation');
    expect(page).toHaveAttribute('data-calm-page', 'full-list');
    expect(within(page).getByTestId('home.situation.title')).toHaveTextContent(/^Waiting for an answer$/);
    expect(within(page).getByTestId('home.situation.back')).toHaveAttribute('href', `/o/${t.org}`);
    expect(within(page).getByTestId('home.situation.back')).toHaveTextContent('Home');
    expect(group()).toHaveTextContent('All tasks of this situation');
    // every entry, in the windowed list of the sub-page
    await waitFor(() => expect(shown()).toEqual(ids(12)));
    // an address of the situation view of before opens the sub-page of the situation it named
    cleanupAll();
    const again = mount(t, `/o/${t.org}?show=answer`);
    await waitFor(() => expect(again.state.location.pathname).toBe(`/o/${t.org}/situation`));
    expect(again.state.location.search).toBe('?show=answer');
  });

  it('searches the titles of the loaded entries and orders them by title on the sub-page', async () => {
    const t = await taskWorld();
    paged(t, ['c', 'a', 'b', 'y', 'x'], 50);
    serve(t, () => SUMMARY);
    // "x" and "y" have no readable title: they match no search text and stand last by title, in the order of their IDs
    putEvents(t.store, t.wg, [
      title(t, 1, 'c', 'Charlie reviews'),
      title(t, 2, 'a', 'alpha release'),
      title(t, 3, 'b', 'Bravo release'),
    ]);
    const router = mount(t, `/o/${t.org}/situation?show=answer`);
    await waitFor(() => expect(shown()).toEqual(['c', 'a', 'b', 'y', 'x']));
    // the order: the hub's by default, by title on request, kept in the address
    const sort = screen.getByTestId('home.situation.sort') as HTMLSelectElement;
    expect([...sort.options].map((option) => [option.value, option.textContent])).toEqual([
      ['hub', 'Order of the situation'],
      ['title', 'Title'],
    ]);
    expect(sort).toHaveValue('hub');
    fireEvent.change(sort, { target: { value: 'title' } });
    expect(router.state.location.search).toBe('?show=answer&sort=title');
    await waitFor(() => expect(shown()).toEqual(['a', 'b', 'c', 'x', 'y']));
    // the search: over the titles of the loaded entries, without case, the text in the fragment of the address (it
    // never reaches the hub)
    const search = screen.getByTestId('calm.filter.search');
    expect(search).toHaveAccessibleName('Search title');
    const requests = t.client.of(`GET /v1/orgs/${t.org}/attention`).length;
    fireEvent.change(search, { target: { value: ' RELEASE ' } });
    expect(router.state.location.hash).toBe('#q=+RELEASE+');
    expect(router.state.location.search).toBe('?show=answer&sort=title');
    expect(shown()).toEqual(['a', 'b']);
    // no number of the hits, to a screen reader neither (E-101)
    expect(within(group()).getByTestId('attention.list').firstElementChild).toHaveAttribute('aria-setsize', '-1');
    expect(group()).toHaveAttribute('data-total', '5');
    fireEvent.change(sort, { target: { value: 'hub' } });
    expect(router.state.location.search).toBe('?show=answer');
    expect(shown()).toEqual(['a', 'b']);
    fireEvent.change(search, { target: { value: 'charlie' } });
    expect(shown()).toEqual(['c']);
    // nothing matches: the page says so and shows no list; the list itself is not empty
    fireEvent.change(search, { target: { value: 'zulu' } });
    expect(screen.getByTestId('attention.none')).toHaveTextContent(/^No loaded task matches the search\.$/);
    expect(screen.queryByTestId('attention.list')).toBeNull();
    expect(screen.queryByTestId('attention.empty')).toBeNull();
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(router.state.location.hash).toBe('');
    expect(shown()).toEqual(['c', 'a', 'b', 'y', 'x']);
    expect(screen.queryByTestId('attention.none')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/attention`)).toHaveLength(requests);
    expect(t.client.calls.every((call) => !/release|charlie|zulu/i.test(call.target))).toBe(true);
  });

  /** Holds every further page of the hub back until the returned function lets it go, or lets it fail. */
  function holdFurther(t: TaskWorld): (ends: 'answers' | 'fails') => Promise<void> {
    const route = `GET /v1/orgs/${t.org}/attention`;
    const pages = t.client.routes.get(route)!;
    let end: (ends: 'answers' | 'fails') => void = () => undefined;
    t.client.on(route, (body, target) =>
      target.includes('before=')
        ? new Promise((resolve, reject) => {
            end = (ends) =>
              ends === 'answers' ? resolve(pages(body, target)) : reject(new HubError('unavailable', 503));
          })
        : pages(body, target),
    );
    return (ends) => act(async () => end(ends));
  }
  const further = (t: TaskWorld) =>
    t.client.of(`GET /v1/orgs/${t.org}/attention`).filter((call) => call.target.includes('before='));

  it('keeps the order of the hub until every page is read, also after a failed one, and then orders by title', async () => {
    const t = await taskWorld();
    // the longest waiting first: the other way round than by title
    paged(t, ids(60).reverse(), 50);
    serve(t, () => SUMMARY);
    const release = holdFurther(t);
    putEvents(
      t.store,
      t.wg,
      ids(60).map((task, index) => title(t, index + 1, task, `Title ${task}`)),
    );
    mount(t, `/o/${t.org}/situation?sort=title`);
    // the page asks for the rest by itself; a part of the list is never ordered by title
    await waitFor(() => expect(further(t)).toHaveLength(1));
    expect(shown()).toEqual(ids(60).reverse().slice(0, 50));
    expect(within(group()).getByTestId('attention.reading')).toHaveTextContent('once the whole list is loaded');
    await release('fails');
    expect(await within(group()).findByTestId('attention.error.load')).toBeInTheDocument();
    expect(shown()).toEqual(ids(60).reverse().slice(0, 50));
    expect(within(group()).getByTestId('attention.reading')).toBeInTheDocument();
    // a failed page is read again on request only
    expect(further(t)).toHaveLength(1);
    fireEvent.click(within(group()).getByTestId('attention.reload'));
    await waitFor(() => expect(further(t)).toHaveLength(2));
    await release('answers');
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '60'));
    await waitFor(() => expect(shown()).toEqual(ids(50)));
    expect(within(group()).queryByTestId('attention.reading')).toBeNull();
    expect(within(group()).queryByTestId('attention.error.load')).toBeNull();
  });

  it('orders by title from the first row on, and hands the focus that waits to the page it waited for', async () => {
    const t = await taskWorld();
    const hub = ids(60).reverse();
    paged(t, hub, 60);
    serve(t, () => SUMMARY);
    putEvents(
      t.store,
      t.wg,
      hub.map((task, index) => title(t, index + 1, task, `Title ${task}`)),
    );
    mount(t, `/o/${t.org}/situation?show=answer`);
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '60'));
    readOn('attention.list', group());
    expect(shown()[0]).not.toBe(hub[0]);
    fireEvent.change(screen.getByTestId('home.situation.sort'), { target: { value: 'title' } });
    expect(shown()).toEqual(ids(50));
    cleanupAll();
    // the last page: by title one of its rows stands first, and a known one last
    const other = await taskWorld();
    paged(other, ['k1', 'k2', 'p1', 'p2'], 2);
    serve(other, () => SUMMARY);
    const release = holdFurther(other);
    putEvents(other.store, other.wg, [
      title(other, 1, 'p2', 'a'),
      title(other, 2, 'k1', 'b'),
      title(other, 3, 'p1', 'c'),
      title(other, 4, 'k2', 'd'),
    ]);
    mount(other, `/o/${other.org}/situation?show=answer&sort=title`);
    await waitFor(() => expect(further(other)).toHaveLength(1));
    act(() => within(group()).getByTestId('attention.list.older').focus());
    await release('answers');
    await waitFor(() => expect(shown()).toEqual(['p2', 'k1', 'p1', 'k2']));
    expect(document.activeElement!.closest('[data-key]')).toHaveAttribute('data-key', 'p2');
  });

  it('reads the first page again when opened by title over a part of the list an earlier visit left', async () => {
    const t = await taskWorld();
    const all = ids(60);
    putEvents(
      t.store,
      t.wg,
      all.map((task, index) => title(t, index + 1, task, `Title ${task}`)),
    );
    // the earlier visit, in the hub's order, read the first page only
    paged(t, all.slice(1), 50);
    serve(t, () => SUMMARY);
    mount(t, `/o/${t.org}/situation?show=answer`);
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '50'));
    expect(further(t)).toHaveLength(0);
    cleanupAll();
    // meanwhile the hub lists one more task on the first page, and no frame told the client
    paged(t, all, 50);
    const earlier = t.client.of(`GET /v1/orgs/${t.org}/attention`).length;
    mount(t, `/o/${t.org}/situation?show=answer&sort=title`);
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '60'));
    const asked = t.client.of(`GET /v1/orgs/${t.org}/attention`).slice(earlier);
    expect(asked.map((call) => new URLSearchParams(call.target.split('?')[1]).get('before'))).toEqual([null, '50']);
    await waitFor(() => expect(shown()).toEqual(all.slice(0, 50)));
  });

  const places = (t: TaskWorld, from: number) =>
    t.client
      .of(`GET /v1/orgs/${t.org}/attention`)
      .slice(from)
      .map((call) => new URLSearchParams(call.target.split('?')[1]).get('before'));

  it.each([
    { left: 'a part of the list', search: '?show=answer', held: '50' },
    { left: 'the whole list', search: '?show=answer&sort=title', held: '60' },
  ])('repeats a failed first page over $left an earlier visit left', async ({ search, held }) => {
    const t = await taskWorld();
    paged(t, ids(60), 50);
    serve(t, () => SUMMARY);
    mount(t, `/o/${t.org}/situation${search}`);
    await waitFor(() => expect(group()).toHaveAttribute('data-total', held));
    cleanupAll();
    const route = `GET /v1/orgs/${t.org}/attention`;
    const pages = t.client.routes.get(route)!;
    t.client.on(route, () => {
      throw new HubError('unavailable', 503);
    });
    const earlier = t.client.of(route).length;
    mount(t, `/o/${t.org}/situation?show=answer`);
    const reload = await within(group()).findByTestId('attention.reload');
    expect(group()).toHaveAttribute('data-total', held);
    t.client.on(route, pages);
    fireEvent.click(reload);
    await waitFor(() => expect(within(group()).queryByTestId('attention.error.load')).toBeNull());
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '50'));
    expect(places(t, earlier)).toEqual([null, null]);
  });

  it('starts over when opened again while a further page of the earlier visit still loads', async () => {
    const t = await taskWorld();
    const all = ids(60);
    paged(t, all.slice(1), 50);
    serve(t, () => SUMMARY);
    const release = holdFurther(t);
    mount(t, `/o/${t.org}/situation?show=answer&sort=title`);
    await waitFor(() => expect(further(t)).toHaveLength(1));
    cleanupAll();
    // meanwhile the hub lists one more task on the first page
    paged(t, all, 50);
    const earlier = t.client.of(`GET /v1/orgs/${t.org}/attention`).length;
    mount(t, `/o/${t.org}/situation?show=answer&sort=title`);
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '60'));
    expect(places(t, earlier)).toEqual([null, '50']);
    // the answer of the earlier visit's page, late, changes nothing
    await release('fails');
    expect(group()).toHaveAttribute('data-total', '60');
    expect(within(group()).queryByTestId('attention.error.load')).toBeNull();
  });

  it('keeps the window of the sub-page and reads every page of the hub while ordered by title', async () => {
    const t = await taskWorld();
    paged(t, ids(60), 50);
    serve(t, () => SUMMARY);
    mount(t, `/o/${t.org}/situation?sort=title`);
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '60'));
    expect(further(t).map((call) => call.target)).toEqual([expect.stringContaining('before=50')]);
    await waitFor(() => expect(shown()).toEqual(ids(50)));
    const control = (name: string) => within(group()).queryByTestId(`attention.list.${name}`);
    // the window moves on within the loaded entries
    readOn('attention.list', group());
    await waitFor(() => expect(shown()).toEqual(ids(60).slice(10)));
    expect(control('older')).toBeNull();
    readBack('attention.list');
    expect(shown()).toEqual(ids(50));
  });

  it('moves the ordered window with the first page, also past an entry whose task row is not known yet', async () => {
    const t = await taskWorld();
    paged(t, ids(60), 50);
    serve(t, () => SUMMARY);
    const release = holdFurther(t);
    setActiveOrg(t.store, t.org);
    // the row of the task a live frame names is never answered in this test: the entry stays without its row
    t.client.on('GET /v1/tasks/zz', () => new Promise(() => {}));
    putEvents(
      t.store,
      t.wg,
      ids(60).map((task, index) => title(t, index + 1, task, index % 2 === 0 ? `Even ${task}` : `Odd ${task}`)),
    );
    mount(t, `/o/${t.org}/situation?sort=title`);
    await waitFor(() => expect(shown()).toHaveLength(50));
    // a live frame of a task that waits longest: it joins the loaded entries, its row is not in the store
    act(() => {
      queueAttention(t.store, record('zz', { since: '2026-11-21T11:00:00.000Z', updated_at: at(9) }));
      flushAttention(t.store);
    });
    expect(group()).toHaveAttribute('data-total', '51');
    expect(t.store.getState().tasks.tasks.zz).toBeUndefined();
    // a page is still missing: the order of the hub, whose first entry is the one that waits longest
    await waitFor(() => expect(shown()).toContain('zz'));
    expect(shown().indexOf('zz')).toBeLessThan(shown().indexOf('t001'));
    await release('answers');
    await waitFor(() => expect(group()).toHaveAttribute('data-total', '61'));
    // by title: "Even …" before "Odd …", the entry without a readable title last
    const even = ids(60).filter((_, index) => index % 2 === 0);
    const odd = ids(60).filter((_, index) => index % 2 === 1);
    await waitFor(() => expect(shown()).toEqual([...even, ...odd, 'zz'].slice(0, 50)));
    // the window moves to the end of the list
    readOn('attention.list', group());
    await waitFor(() => expect(shown()).toEqual([...even, ...odd, 'zz'].slice(11)));
    expect(entry('zz')).toHaveAttribute('data-loading', 'true');
    expect(within(group()).queryByTestId('attention.list.older')).toBeNull();
  });

  it('arranges the loaded entries: the search, the order of the hub or by title with unreadable titles last', () => {
    const texts: Readonly<Record<string, string>> = { a: 'beta', b: 'Alpha', c: '', d: 'alpha', e: '', f: 'Gamma' };
    const text = (id: string) => texts[id]!;
    const all = ['f', 'e', 'd', 'c', 'b', 'a'];
    // the order of the hub: untouched, a search leaves the titles that contain it (without case, trimmed)
    expect(arrange(all, text, '', false, 'en')).toEqual(all);
    expect(arrange(all, text, ' ALPHA ', false, 'en')).toEqual(['d', 'b']);
    expect(arrange(all, text, 'nothing', false, 'en')).toEqual([]);
    // by title: by the rules of the locale, equal titles by ID, entries without a readable title last by ID
    expect(arrange(all, text, '', true, 'en')).toEqual(['d', 'b', 'a', 'f', 'c', 'e']);
    expect(arrange(all, text, 'a', true, 'en')).toEqual(['d', 'b', 'a', 'f']);
    expect(arrange(['e', 'c'], text, '', true, 'en')).toEqual(['c', 'e']);
    expect(arrange(['z', 'y', 'a'], (id) => (id === 'a' ? 'beta' : 'Same'), '', true, 'en')).toEqual(['a', 'y', 'z']);
    // the given list is not changed
    expect(all).toEqual(['f', 'e', 'd', 'c', 'b', 'a']);
  });

  it('waits on the sub-page for the verified log and the signed-in user, and opens the first tile for an unknown one', async () => {
    const t = await taskWorld();
    paged(t, ['q'], 50);
    serve(t, () => SUMMARY);
    const log = t.world.log!;
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    mount(t, `/o/${t.org}/situation?show=closed`);
    expect(screen.getByTestId('home.loading')).toBeInTheDocument();
    expect(screen.queryByTestId('home.situation')).toBeNull();
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    act(() => setLog(t.store, t.org, log));
    expect(screen.getByTestId('home.loading')).toBeInTheDocument();
    expect(screen.queryByTestId('home.situation')).toBeNull();
    act(() => t.store.update('me', (me) => ({ ...me, userId: t.me.id })));
    expect(screen.getByTestId('home.situation.title')).toHaveTextContent(/^Waiting for an answer$/);
    expect(screen.getByTestId('home.situation.back')).toHaveAttribute('href', `/o/${t.org}`);
    await waitFor(() => expect(shown()).toEqual(['q']));
  });

  it('links, with work management, the open tasks by person in the head of the overview', async () => {
    const t = await world();
    mount(t);
    const overview = await screen.findByTestId('overview');
    // the user's AI subscriptions are linked from Home's card "Model availability", not here
    expect(screen.queryByTestId('home.subscriptions')).toBeNull();
    // the hub has work management switched off: no link to its view
    expect(screen.queryByTestId('home.dashboard.people')).toBeNull();
    act(() =>
      t.store.update('config', (config) => ({
        ...config,
        config: { ...config.config, features: { work_management: true } } as never,
      })),
    );
    const people = within(overview).getByTestId('home.dashboard.people');
    expect(people).toHaveAttribute('href', `/o/${t.org}/tasks/all?group=person`);
    expect(people).toHaveTextContent('Open tasks by responsible person');
  });

  it('lets a writer of a private organization assign a computer without being an administrator', async () => {
    const t = await world(
      (w) => ({ needs_decision: [item(w, 'd', { reason: 'device_missing', ref_id: null, ref_kind: null })] }),
      { member: true },
    );
    mount(t, `/o/${t.org}?show=decision`);
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(within(opened('d')).getByTestId('attention.assign')).toHaveAttribute('href', `/o/${t.org}/devices`);
    expect(within(entry('d')).queryByTestId('attention.assign.hint')).toBeNull();
  });
});

/** The hub's counters with `waiting` tasks of the reader in the states "Waiting" and "Waiting for merge" (the list of
 *  Home's card "Waiting for you", whose number the badge of Home shows). */
const waitingCounts = (waiting: number) => ({
  by_status: { todo: 0, inProgress: waiting, completed: 0 },
  by_urgency: { low: 0, normal: waiting, high: 0, urgent: 0 },
  by_overview: { working: 0, waiting, no_agent: 0 },
  by_situation: {
    answer: 0,
    person: 0,
    merge: 0,
    decision: 0,
    stuck: 0,
    paused: 0,
    pull: 0,
    result: 0,
    todo: 0,
    working: 0,
  },
  total: waiting,
});

describe('badge and notifications', () => {
  it('shows next to Home the number of Home\'s card "Waiting for you", from the hub (sidebar and bottom bar)', async () => {
    const t = await taskWorld();
    let waiting = 0;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) => {
      // the list of the card: the reader's tasks in the overview `waiting`
      expect(target).toContain('mine=');
      expect(target).toContain('overview=waiting');
      return waitingCounts(waiting);
    });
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
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).length).toBeGreaterThan(0));
    expect(screen.queryByTestId('shell.badge.attention')).toBeNull();
    waiting = 3;
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() =>
      expect(screen.getAllByTestId('shell.badge.attention').map((node) => node.textContent)).toEqual([
        '33 waiting for you',
        '33 waiting for you',
      ]),
    );
    waiting = 120;
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(screen.getAllByTestId('shell.badge.attention')[0]).toHaveTextContent('99+'));
  });

  it("reads its count with the page once the organization is verified, as Home's card does", async () => {
    const t = await taskWorld();
    const log = orgEntry(t.store.getState().orgs, t.org).log!;
    // the first load: the organization is known, its log not verified yet
    act(() =>
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
      })),
    );
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => waitingCounts(2));
    render(wrap(t, <AttentionBadge org={t.org} />));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`)).toHaveLength(0);
    expect(screen.queryByTestId('shell.badge.attention')).toBeNull();
    // the log arrives: the count is read at once, without a reload
    act(() => setLog(t.store, t.org, log));
    await waitFor(() => expect(screen.getByTestId('shell.badge.attention')).toHaveAttribute('data-count', '2'));
  });

  it('follows an organization joined after the page loaded and the changes of its tasks, without a reload', async () => {
    const t = await taskWorld();
    const log = orgEntry(t.store.getState().orgs, t.org).log!;
    // the page loads before the user joined: no active organization, its log not there
    act(() =>
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
      })),
    );
    let waiting = 2;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => waitingCounts(waiting));
    render(
      wrap(
        t,
        <MemoryRouter>
          <Nav entries={nav} />
          <BottomNav entries={nav} />
        </MemoryRouter>,
      ),
    );
    expect(screen.queryByTestId('shell.badge.attention')).toBeNull();
    // the join: the organization becomes active, then its log is verified
    act(() => setActiveOrg(t.store, t.org));
    act(() => setLog(t.store, t.org, log));
    await waitFor(() =>
      expect(screen.getAllByTestId('shell.badge.attention').map((badge) => badge.dataset.count)).toEqual(['2', '2']),
    );
    // later in the session a task of the organization changes (a row from any list of the app): read again
    waiting = 3;
    act(() => putTasks(t.store, [taskRow(t, { task_id: 'joined', main_session_id: null, state: 'waiting' })]));
    await waitFor(() =>
      expect(screen.getAllByTestId('shell.badge.attention').map((badge) => badge.dataset.count)).toEqual(['3', '3']),
    );
  });

  it('reads a count that failed again after a while instead of showing nothing until a reload', async () => {
    const t = await taskWorld();
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return waitingCounts(5);
    });
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      render(wrap(t, <AttentionBadge org={t.org} />));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`)).toHaveLength(1);
      expect(screen.queryByTestId('shell.badge.attention')).toBeNull();
      fail = false;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(RETRY_MS);
      });
      expect(screen.getByTestId('shell.badge.attention')).toHaveAttribute('data-count', '5');
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows a quiet mark while the hub counts the tasks, never an earlier figure, and the new one when it has it', async () => {
    // KEPT-COUNTS: `counting` is neither a failure nor a count of zero, which shows no badge; the earlier figure is no
    // longer current. The badge holds no sentence: a grey dash, the dash of every figure not known yet (the tiles, the
    // counters), never red, with the counters' note as its phrase for screen readers and as its title
    const t = await taskWorld();
    let answer: unknown = waitingCounts(3);
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => answer);
    vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ['setTimeout', 'clearTimeout'] });
    try {
      render(wrap(t, <AttentionBadge org={t.org} />));
      await waitFor(() => expect(screen.getByTestId('shell.badge.attention')).toHaveAttribute('data-count', '3'));
      answer = { counting: { reason: 'marked' } };
      act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
      const mark = await screen.findByTestId('shell.badge.attention.counting');
      expect(screen.queryByTestId('shell.badge.attention')).toBeNull();
      const note = 'The tasks are being counted. The figures appear shortly.';
      expect(mark).toHaveAttribute('title', note);
      expect(mark).toHaveTextContent(new RegExp(`^–${note.replace(/\./g, '\\.')}$`));
      expect(mark).not.toHaveClass('bg-red-700');
      // asked again after `COUNTING_RETRY_MS`, not after the badge's own retry of a failure
      const before = t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).length;
      answer = waitingCounts(4);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(COUNTING_RETRY_MS);
      });
      await waitFor(() => expect(screen.getByTestId('shell.badge.attention')).toHaveAttribute('data-count', '4'));
      expect(screen.queryByTestId('shell.badge.attention.counting')).toBeNull();
      expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).length).toBeGreaterThan(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it('reads the counters of the badge again after a reconnect', async () => {
    const t = await taskWorld();
    let mine = 1;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => waitingCounts(mine));
    render(wrap(t, <AttentionBadge org={t.org} />));
    await waitFor(() => expect(screen.getByTestId('shell.badge.attention')).toHaveAttribute('data-count', '1'));
    // the frames sent while the channel was down are not replayed: the counters are read again
    mine = 4;
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(screen.getByTestId('shell.badge.attention')).toHaveAttribute('data-count', '4'), {
      timeout: 4000,
    });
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
      ref: null,
      detail: { category: 'needs_decision', reason: 'question', occasion: 2 },
      target: { kind: 'org', org: t.org },
      created_at: at(0),
      read_at: null,
    };
    const blocked = { category: 'blocked', reason: 'no_capacity', occasion: 'wg' };
    render(
      wrap(
        t,
        <MemoryRouter>
          <NotificationText row={row} />
          <NotificationText row={{ ...row, detail: blocked }} />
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
      ref: null,
      detail: { from: 'subscription', to: 'platform', until },
      target: { kind: 'task', org: t.org, task: 'q' },
      created_at: at(0),
      read_at: null,
    };
    render(
      wrap(
        t,
        <MemoryRouter>
          <NotificationText row={row} />
          <NotificationText row={{ ...row, detail: { from: 'platform', to: 'api_key', until: null } }} />
          <NotificationText row={{ ...row, detail: { from: 'operator', to: 'platform', until: null } }} />
          <NotificationText row={{ ...row, detail: null }} />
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

  it('renders the notice that no subscription of the organization is usable, with its release (2026-12-14)', async () => {
    const t = await taskWorld();
    const until = '2026-11-21T14:05:00.000Z';
    const row = {
      notification_id: 'n3',
      kind: 'model.access_none',
      org_id: t.org,
      wg_id: null,
      task_id: null,
      ref: null,
      detail: { until },
      target: { kind: 'org', org: t.org },
      created_at: at(0),
      read_at: null,
    };
    render(
      wrap(
        t,
        <MemoryRouter>
          <NotificationText row={row} />
          <NotificationText row={{ ...row, detail: { until: null } }} />
        </MemoryRouter>,
      ),
    );
    const time = formatClock(Date.parse(until), { locale: 'en', timeZone: localTimeZone(), now: Date.now() });
    const texts = screen.getAllByTestId('notifications.text').map((node) => node.textContent);
    expect(texts[0]).toMatch(new RegExp(`^No subscription of “.+” is usable until ${time} – sessions on them wait$`));
    expect(texts[1]).toMatch(/^No subscription of “.+” is usable for an unknown time – sessions on them wait$/);
  });

  it('formats durations in the largest whole unit', () => {
    expect(durationLabel('en', 5_000)).toBe('5 sec');
    expect(durationLabel('en', -1)).toBe('0 sec');
    expect(durationLabel('en', 3 * 60_000)).toBe('3 min');
    expect(durationLabel('en', 2 * 3_600_000 + 1)).toBe('2 hr');
    expect(durationLabel('en', 3 * 86_400_000)).toBe('3 days');
  });
});

const deployItem = (wg: string) => ({
  target: '0190f000-0000-7000-8000-0000000000d1',
  request: 'ab'.repeat(32),
  wg,
  category: 'needs_decision',
  reason: 'approval',
  ref: `deploy:0190f000-0000-7000-8000-0000000000d1:${'ab'.repeat(32)}`,
  link: `/deploy/0190f000-0000-7000-8000-0000000000d1/${'ab'.repeat(32)}`,
  since: '2026-12-21T09:00:00.000Z',
  not_after: '2099-12-22T09:00:00.000Z',
});

describe('the open deploy requests beside "Needs a decision" (ADR-849 section 7)', () => {
  it("leads to their page with the hub's number, and stands beside no other situation", async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/deploy-attention`, () => ({
      items: [deployItem(t.wg)],
      next_before: 'c1',
      total: 12,
    }));
    mount(t, `/o/${t.org}/situation?show=decision`);
    const way = await screen.findByTestId('home.situation.deploys');
    expect(way).toHaveTextContent(/^Production deploys waiting for your approval \(12\)$/);
    expect(way).toHaveAttribute('href', `/o/${t.org}/deploys`);
    // the page has one list, the tasks: no request is a row of it
    expect(screen.getByTestId('attention.group.situation:decision')).not.toContainElement(way);
    expect(screen.queryByTestId('home.deploys.open')).toBeNull();
    fireEvent.click(count('answer'));
    await waitFor(() => expect(screen.queryByTestId('home.situation.deploys')).toBeNull());
  });
});
