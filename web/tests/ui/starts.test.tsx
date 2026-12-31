// U-WEB-ui-starts (ADR-715, 06-web.md section 5.3a): "Who started whom" in jsdom against the core test world and a
// fake hub - the tree over several levels from one request (no request per session), the header with the time of the
// data and the sessions per model as the hub counted them, the creators, a pin stored at the hub that orders the tasks
// also in another browser, the live update when a session starts (by one new read of the hub, at most once per window
// of the monitoring overview), an orchestrator outside the tree, the notes of a cut answer, failures, the groups of a
// creator's tasks as the hub names them with the hub's figures (open at first, toggled, kept over a new read, a pin
// inside a group, none from a cut read or an older hub, never from the shared store; a live attention frame and a new
// connection round read again), lost access (a workgroup taken away, the live channel ended by a final refusal), the
// timer of the automatic read against a newer read, no ID and nothing by hover only, the memo of the rows, and the tab
// "Sessions" of a task as the tree of that one task with its link to the organization's.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, Route, Routes, useNavigate, useParams } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { createI18n, formatClock, localTimeZone } from '../../src/core/i18n';
import { setLiveState } from '../../src/core/store/slices/connection';
import type { VerifiedLog } from '../../src/core/log/verify';
import { HubError } from '../../src/core/net/signedFetch';
import { createStore, type Store } from '../../src/core/store';
import { RELOAD_MS } from '../../src/core/store/slices/monitoring';
import { setIdentity, setSession } from '../../src/core/store/slices/me';
import { addKeys, ensureOrg, setLog } from '../../src/core/store/slices/orgs';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { putSession, type SessionRow } from '../../src/core/store/slices/tasks';
import {
  type AttentionRow,
  flushAttention,
  putAttentionRows,
  type WorkState,
} from '../../src/core/store/slices/attention';
import { setLiveOrg } from '../../src/core/store/slices/session';
import { applyFrame } from '../../src/core/net/frames';
import { I18nProvider } from '../../src/ui/i18n';
import { sameItem, StartsScreen } from '../../src/ui/screens/starts/StartsScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { SessionsTab } from '../../src/ui/task-tabs/sessions/SessionsTab';
import { T0 } from '../core/log/world';
import { FakeClient, sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { closeSessionSheet, sessionSheet } from './session-sheet';

const T1 = '0190f000-0000-7000-8000-000000000101';
const T2 = '0190f000-0000-7000-8000-000000000102';
const T3 = '0190f000-0000-7000-8000-000000000103';
const AGENT = '0190f000-0000-7000-8000-0000000000c2';
const FABLE = 'claude-fable-5-2';
const OPUS = 'claude-opus-5-5';

const at = (second: number): string => new Date(Date.UTC(2026, 10, 21, 12, 0, second)).toISOString();
const sid = (n: number): string => `0190f000-0000-7000-8000-${(0xa00 + n).toString(16).padStart(12, '0')}`;

afterEach(() => {
  vi.useRealTimers();
});

interface Session {
  readonly session_id: string;
  readonly task_id: string;
  readonly parent_session_id: string | null;
  readonly model_id: string | null;
  readonly model_label?: string | null;
  readonly created_at: string;
}

const node = (n: number, task: string, parent: number | null, model: string | null = OPUS): Session => ({
  session_id: sid(n),
  task_id: task,
  parent_session_id: parent === null ? null : sid(parent),
  model_id: model,
  created_at: at(n),
});

/** The attention record of a task as the hub sends it in the task's row (`attention_row`), with its state (a state
 *  this client does not know as well). */
const record = (task: string, state: string, updated = at(0)): AttentionRow => ({
  task_id: task,
  category: 'needs_decision',
  reason: 'merge',
  ref_kind: null,
  ref_id: null,
  since: at(0),
  seq: 1,
  subagents_total: 0,
  subagents_active: 0,
  updated_at: updated,
  agent_state: 'merge',
  since_kind: 'needs_decision',
  overview: 'waiting',
  situation: 'merge',
  work_state: state as WorkState,
  next_action: null,
  waits_for: null,
});

/** The hub's group of each state (`GROUP_OF_STATE` of `agent_hub.sessions.starts`); another state has none. */
const GROUP_OF: Readonly<Record<string, string>> = {
  merge: 'waiting',
  waiting: 'waiting',
  working: 'running',
  pending: 'noagent',
  unknown: 'noagent',
  noagent: 'noagent',
  done: 'finished',
};
/** `state_group_of` of the same module: the two states above by their own names. */
const OWN: ReadonlySet<string> = new Set(['pending', 'unknown']);
const counted = (groups: readonly string[], of: readonly (string | null)[]) =>
  of.includes(null)
    ? null
    : Object.fromEntries(groups.map((group) => [group, of.filter((item) => item === group).length]));

/** The key of a creator's card, as the hub forms it (`creator_key`). */
const cardKey = (creator: unknown): string => {
  if (creator === null) return 'unknown';
  const { kind, id, session } = creator as { kind: string; id: string; session: Session | null };
  return session === null ? `${kind}:${id}` : `session:${session.session_id}`;
};

/** The hub of the test: the tasks with their creators and states, the sessions and the pins of the person (central,
 *  E-50); it answers each task's record and group and counts the figures of each creator's card as the hub does. */
class Hub {
  readonly pins = new Map<string, string>();
  /** The state of each task on its attention record, sent in the task's row (no entry or null: no record). */
  readonly states = new Map<string, string | null>();
  /** The reason of a task's record where the test names one. */
  readonly reasons = new Map<string, string>();
  /** An older hub: no `attention`, `group` or `creators` at all. */
  legacy = false;
  sessions: Session[] = [];
  tasks: { task: Record<string, unknown>; creator: unknown }[] = [];
  more = 0;
  cut = false;
  /** Sessions the hub counts beyond those its answer lists (a cut answer). */
  uncounted = 0;
  failure: HubError | null = null;
  clock = 200;
  /** How far the browser's clock moves while a read runs (milliseconds). */
  tick = 0;
  /** What happens in the browser while a read runs, by the number of that read (1 is the first). */
  during: ((read: number) => void) | null = null;
  /** The next read fails with this (once). */
  failNext: HubError | null = null;
  reads = 0;

  constructor(readonly t: TaskWorld) {}

  serve(client: FakeClient): void {
    client.on(`GET /v1/orgs/${this.t.org}/session-starts`, (_body, target) => {
      this.reads += 1;
      this.t.clock.now += this.tick;
      this.during?.(this.reads);
      const once = this.failNext;
      this.failNext = null;
      if (once !== null) throw once;
      if (this.failure !== null) throw this.failure;
      const only = new URLSearchParams(target.split('?')[1] ?? '').get('task');
      const tasks = this.tasks
        .filter((item) => only === null || item.task.task_id === only)
        .map((item) => {
          const id = item.task.task_id as string;
          const state = this.states.get(id) ?? null;
          // each row with its record as of the read (`updated_at` the read's time), as the hub reads it
          const shown = state === null ? null : record(id, state, at(this.clock));
          const reason = this.reasons.get(id);
          const attention = shown === null || reason === undefined ? shown : { ...shown, reason };
          const pinned_at = this.pins.get(id) ?? null;
          if (this.legacy) return { ...item, pinned_at };
          const group = state === null ? null : (GROUP_OF[state] ?? null);
          const task: Record<string, unknown> = { ...item.task, attention };
          const state_group = state !== null && OWN.has(state) ? state : group;
          return { ...item, task, pinned_at, group, state_group };
        })
        .sort(
          (a, b) =>
            Number(b.pinned_at !== null) - Number(a.pinned_at !== null) ||
            (b.pinned_at ?? '').localeCompare(a.pinned_at ?? ''),
        );
      const listed = new Set(tasks.map((item) => item.task.task_id));
      const sessions = this.sessions.filter((item) => listed.has(item.task_id));
      // the hub counts the head's figures (owner rule 2026-12-10); the page shows them as they are
      const counts = new Map<string | null, number>();
      for (const item of sessions) counts.set(item.model_id, (counts.get(item.model_id) ?? 0) + 1);
      const models = [...counts]
        .map(([model, count]) => {
          const label = sessions.find((item) => item.model_id === model)?.model_label;
          return { model, count, ...(label !== undefined && { model_label: label }) };
        })
        .sort((a, b) => b.count - a.count || (a.model ?? '').localeCompare(b.model ?? ''));
      // the figures of each creator's card: its distinct tasks and per group its tasks, none in a cut read
      type Of = (string | null)[];
      const cards = new Map<string, { creator: unknown; tasks: Set<string>; of: Of; states: Of }>();
      for (const item of tasks) {
        const key = cardKey(item.creator);
        const card = cards.get(key) ?? { creator: item.creator, tasks: new Set(), of: [], states: [] };
        const { group, state_group } = item as { group?: string | null; state_group?: string | null };
        card.tasks.add(item.task.task_id as string);
        card.of.push(group ?? null);
        card.states.push(state_group ?? null);
        cards.set(key, card);
      }
      const creators = [...cards.values()].map((card) => ({
        creator: card.creator,
        tasks: card.tasks.size,
        groups: counted(['waiting', 'running', 'noagent', 'finished'], card.of),
        state_groups: counted(['waiting', 'running', 'pending', 'unknown', 'noagent', 'finished'], card.states),
      }));
      return {
        generated_at: at(this.clock),
        tasks,
        more: this.more,
        sessions,
        sessions_cut: this.cut,
        totals: { sessions: sessions.length + this.uncounted, models },
        ...(!this.legacy && { creators: this.more > 0 || this.cut ? null : creators }),
      };
    });
    for (const task of [T1, T2, T3]) {
      client.on(`PUT /v1/tasks/${task}/pin`, () => {
        this.clock += 1;
        this.pins.set(task, at(this.clock));
        return { task_id: task, pinned_at: at(this.clock) };
      });
      client.on(`DELETE /v1/tasks/${task}/pin`, () => {
        this.pins.delete(task);
        return { task_id: task, pinned_at: null };
      });
    }
  }
}

/** A world with three tasks: T1 created by the person (a tree four levels deep), T2 by an orchestrator that is T3's
 *  main session, T3 by an agent without a session. */
async function setup(): Promise<{ t: TaskWorld; hub: Hub }> {
  const t = await taskWorld();
  t.clock.now = Date.parse(at(300));
  const hub = new Hub(t);
  const row = (task: string, number: number | null) =>
    taskRow(t, { task_id: task, ...(number === null ? {} : { number }), last_activity_at: at(number ?? 1) });
  hub.tasks = [
    { task: row(T1, 3), creator: { kind: 'user', id: t.me.id, session: null } },
    { task: row(T2, 2), creator: { kind: 'agent', id: AGENT, session: node(30, T3, null, FABLE) } },
    { task: row(T3, null), creator: { kind: 'agent', id: AGENT, session: null } },
  ];
  // the three wait (their records come with the read)
  for (const task of [T1, T2, T3]) hub.states.set(task, 'waiting');
  // the title of T1 as the event reader verified it; T2 and T3 have none in this browser
  const title: EventEntry = {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: 1,
    receivedAt: null,
    event: { header: {} } as never,
    status: 'verified',
    code: null,
    header: { id: 'title-1', ts: at(0), kind: 'task.meta', task: T1, author: t.me.id } as never,
    body: { title: 'Review the login flow' },
  };
  putEvents(t.store, t.wg, [title]);
  hub.sessions = [
    node(1, T1, null, FABLE),
    node(2, T1, 1),
    node(3, T1, 2),
    node(4, T1, 3),
    node(5, T1, 1, null),
    node(20, T2, null),
    node(30, T3, null, FABLE),
  ];
  hub.serve(t.client);
  return { t, hub };
}

function wrap(store: Store, context: TaskWorld['context'], children: ReactNode) {
  const app = appStandIn({ store, tasks: context });
  return (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>{children}</I18nProvider>
    </AppEnvProvider>
  );
}

/** The session page a link leads to: its organization and session as the route names them. */
function SessionPage() {
  const { org, session } = useParams();
  return <p data-testid="session-page" data-org={org} data-session={session} />;
}

function mount(t: TaskWorld, query = '', store: Store = t.store, context: TaskWorld['context'] = t.context) {
  return render(
    wrap(
      store,
      context,
      <MemoryRouter initialEntries={[`/o/${t.org}/starts${query}`]}>
        <Routes>
          <Route path="/o/:org/starts" element={<StartsScreen />} />
          <Route path="/o/:org/s/:session" element={<SessionPage />} />
          <Route path="*" element={<p data-testid="elsewhere">elsewhere</p>} />
        </Routes>
      </MemoryRouter>,
    ),
  );
}

/** Another browser of the same person: its own store and client, the same hub. */
function otherBrowser(t: TaskWorld, hub: Hub): { store: Store; context: TaskWorld['context']; client: FakeClient } {
  const store = createStore();
  setSession(store, t.me.id, { keyId: 'session.y', expiresAt: T0 + 3600_000 });
  setIdentity(store, t.me.identity);
  ensureOrg(store, t.org);
  setLog(store, t.org, t.world.log!);
  addKeys(store, t.org, t.world.held.get(t.me.id)!);
  const client = new FakeClient();
  hub.serve(client);
  return { store, client, context: { ...t.context, store, client } };
}

const nodes = () => screen.getAllByTestId('starts.node');
/** Opens every closed disclosure - another person's card, a closed group, what a session started (closed at first) -,
 *  then the rows of the tree. */
function opened(): HTMLElement[] {
  for (let toggle = closedToggle(); toggle !== undefined; toggle = closedToggle()) fireEvent.click(toggle);
  return nodes();
}
const closedToggle = () =>
  [...screen.queryAllByTestId('starts.toggle'), ...screen.queryAllByTestId('starts.group.toggle')].find(
    (toggle) => toggle.getAttribute('aria-expanded') === 'false',
  );
/** The group rows as [card's key, group, count (null: none shown), open]. */
const groups = () =>
  screen.getAllByTestId('starts.group').map((row) => {
    const toggle = within(row).getByTestId('starts.group.toggle');
    const count = within(row).queryByTestId('starts.group.count');
    return [
      row.dataset.key!.split(':').slice(1, -1).join(':'),
      row.dataset.group,
      count === null ? null : Number(count.dataset.count),
      toggle.getAttribute('aria-expanded') === 'true',
    ];
  });
const groupToggle = (card: string, group: string) =>
  within(
    screen.getAllByTestId('starts.group').find((row) => row.dataset.key === `group:${card}:${group}`)!,
  ).getByTestId('starts.group.toggle');
/** The flat list in its order: a group row as `[group]`, a node by its key. */
const listed = () =>
  screen
    .getAllByTestId(/^starts\.(node|group)$/)
    .map((row) => (row.dataset.testid === 'starts.group' ? `[${row.dataset.group}]` : row.dataset.key));
const keyOf = (element: HTMLElement) => [element.dataset.key, Number(element.dataset.depth)];
const starts = (client: FakeClient, t: TaskWorld) => client.of(`GET /v1/orgs/${t.org}/session-starts`);

/** Fake `setTimeout` (the page's window of `RELOAD_MS`), so a test sees every read over whole windows; `step(ms)` lets
 *  the time and the answers run. The real timers come back after each test. */
function fakeTimers(): (ms: number) => Promise<void> {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
  return async (ms: number) => {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  };
}

/** Holds the answers of the reads sent after `start()` open until `release()`, which lets the hub of the test answer
 *  them, in the order sent or (`newest`) the newest first. */
function hold(t: TaskWorld): { start: () => void; release: (newest?: boolean) => void } {
  const route = `GET /v1/orgs/${t.org}/session-starts`;
  const served = t.client.routes.get(route)!;
  const waiting: (() => void)[] = [];
  let holding = false;
  t.client.on(route, (body, target) => {
    if (!holding) return served(body, target);
    return new Promise((resolve, reject) =>
      waiting.push(() => {
        try {
          resolve(served(body, target));
        } catch (failure) {
          reject(failure);
        }
      }),
    );
  });
  return {
    start: () => {
      holding = true;
    },
    release: (newest = false) => {
      holding = false;
      const answers = waiting.splice(0);
      for (const answer of newest ? answers.reverse() : answers) answer();
    },
  };
}

describe('who started whom', () => {
  it('shows the whole tree from one request with its header', async () => {
    const { t } = await setup();
    // the person's own name, as the event reader verified it (the agent's stays unknown)
    const name: EventEntry = {
      org: t.org,
      scopeId: t.org,
      scopeSeq: 1,
      receivedAt: null,
      event: { header: {} } as never,
      status: 'verified',
      code: null,
      header: { id: 'name-1', ts: at(0), kind: 'member.profile', ref: t.me.id, author: t.me.id } as never,
      body: { display_name: 'Robin Example' },
    };
    putEvents(t.store, t.org, [name]);
    mount(t);
    await waitFor(() => expect(opened().length).toBeGreaterThan(0));
    expect(opened().map(keyOf)).toEqual([
      [`user:${t.me.id}`, 0],
      [sid(1), 1],
      [sid(2), 2],
      [sid(3), 3],
      [sid(4), 4],
      [sid(5), 2],
      [`agent:${AGENT}`, 0],
      [sid(30), 1],
      [sid(20), 2],
    ]);
    // one request for the whole tree, never one per task or session
    expect(starts(t.client, t)).toHaveLength(1);
    expect(t.client.calls.filter((call) => /^\/v1\/(tasks|sessions)\//.test(call.target))).toEqual([]);
    // the header: the time of the data and the sessions, in total and per model
    expect(screen.getByTestId('starts.as-of').textContent).toMatch(/· 7 sessions$/);
    expect(
      screen.getAllByTestId('starts.total').map((item) => [item.dataset.model, item.dataset.count, item.textContent]),
    ).toEqual([
      [OPUS, '4', 'Opus 5.54'],
      [FABLE, '2', 'Fable 5.22'],
      ['', '1', 'Model unknown1'],
    ]);
    // a node: no ID in the row (the design keeps IDs in the menu and on hover), the model, its start time relative to
    // now with the exact time as its title, and what it started in the design's words
    const main = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(1))!;
    expect(main.textContent).not.toContain('0190f000');
    const badge = within(main).getByTestId('starts.model');
    expect(badge.textContent).toBe('Fable 5.2');
    // the start time is the shared label of a time: relative, the exact time behind its button by keyboard (C7), shown
    // inside the row's time column, which wraps it, in a row of no fixed height
    const time = within(main).getByTestId('starts.time');
    const toggle = within(time).getByTestId('starts.time.toggle');
    expect(toggle.textContent).not.toMatch(/^\d\d:00$/);
    expect(toggle.className).toContain('font-mono');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    toggle.focus();
    await userEvent.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(within(time).getByTestId('starts.time.exact').textContent).toMatch(/\d\d:00/);
    expect(time.parentElement!.className).toContain('md:w-[17ch]');
    expect(time.className).toContain('flex-wrap');
    const mainRow = screen.getAllByTestId('starts.node').find((item) => item.dataset.key === sid(1))!;
    expect(mainRow.className).not.toMatch(/(^|\s)(max-)?h-\d/);
    await userEvent.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    // no ID on the page, not even in a tooltip (C7, C9)
    expect(screen.getByTestId('starts.screen').querySelector('[title*="0190f000"]')).toBeNull();
    expect(within(main).getByTestId('starts.started').dataset.count).toBe('2');
    expect(within(main).getByTestId('starts.started').textContent).toBe('2 subagents');
    expect(within(main).getByTestId('starts.task').textContent).toBe('Review the login flow');
    const titles = screen.getAllByTestId('starts.task').map((item) => item.textContent);
    expect(titles).toEqual(['Review the login flow', 'Task without a title', 'Task #2']);
    expect(within(main).getByTestId('starts.task').getAttribute('href')).toBe(`/o/${t.org}/t/${T1}`);
    // the main session's page is an item of the row's menu
    expect(within(main).queryByTestId('starts.link')).toBeNull();
    const mainNode = screen.getAllByTestId('starts.node').find((item) => item.dataset.key === sid(1))!;
    fireEvent.click(within(mainNode).getByTestId('starts.row.more'));
    expect(within(mainNode).getByTestId('starts.link').textContent).toBe('Open the session');
    fireEvent.click(within(mainNode).getByTestId('starts.row.more'));
    const leaf = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(4))!;
    // a subagent: "Subagent", a link to its session page (which shows the ID), no ID here
    expect(within(leaf).getByTestId('starts.link').textContent).toBe('Subagent');
    expect(within(leaf).getByTestId('starts.link').getAttribute('href')).toBe(`/o/${t.org}/s/${sid(4)}`);
    expect(within(leaf).getByTestId('starts.link')).not.toHaveAttribute('title');
    expect(within(leaf).queryByTestId('starts.started')).toBeNull();
    expect(within(leaf).queryByTestId('starts.pin')).toBeNull();
    expect(
      within(screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(5))!).getByTestId(
        'starts.model',
      ).textContent,
    ).toBe('Model unknown');
    // the orchestrator is T3's main session: the task it created hangs below it
    const orchestrator = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(30))!;
    expect(within(orchestrator).getByTestId('starts.started').dataset.count).toBe('1');
    // the creators at the top
    expect(screen.getAllByTestId('starts.origin').map((item) => item.dataset.origin)).toEqual(['user', 'agent']);
    // named the way people and agents are named everywhere (`personName`): never by a piece of the ID, and no ID in a
    // tooltip either; without a known name the ID is behind the copy control (`NameWithId`)
    const agent = screen.getAllByTestId('starts.origin')[1]!;
    expect(agent.querySelector('[title*="0190f000"]')).toBeNull();
    expect(agent.textContent).toContain('Name not known yet');
    expect(agent.textContent).not.toContain('Created by');
    expect(agent.textContent).not.toContain('0190f000');
    expect(await copied(within(agent).getByTestId('calm.copy-id'))).toBe(AGENT);
    // a person whose name is known: the name alone, no copy control
    const person = screen.getAllByTestId('starts.origin')[0]!;
    expect(within(person).getByTestId('starts.origin.name').textContent).toBe('Robin Example');
    expect(within(person).queryByTestId('calm.copy-id')).toBeNull();
    expect(screen.queryByTestId('starts.more')).toBeNull();
    expect(screen.queryByTestId('starts.cut')).toBeNull();
    // the menu's item opens the main session's page
    const menuOf = () => screen.getAllByTestId('starts.node').find((item) => item.dataset.key === sid(1))!;
    fireEvent.click(within(menuOf()).getByTestId('starts.row.more'));
    fireEvent.click(within(menuOf()).getByTestId('starts.link'));
    const page = screen.getByTestId('session-page');
    expect([page.dataset.org, page.dataset.session]).toEqual([t.org, sid(1)]);
  });

  it('stores a pin at the hub: the task moves to the top, also in another browser of the person', async () => {
    const { t, hub } = await setup();
    const first = mount(t);
    await waitFor(() => expect(opened().filter((row) => within(row).queryByTestId('starts.row.more'))).toHaveLength(3));
    // the pin is the action of the row's menu; the row says whether its task is pinned
    const row = () => screen.getAllByTestId('starts.node').find((item) => item.dataset.key === sid(30))!;
    const pin = () => {
      fireEvent.click(within(row()).getByTestId('starts.row.more'));
      return within(row()).getByTestId('starts.pin');
    };
    expect(row().dataset.pinned).toBe('false');
    expect(pin().textContent).toBe('Pin');
    fireEvent.click(within(row()).getByTestId('starts.pin'));
    await waitFor(() => expect(row().dataset.pinned).toBe('true'));
    expect(hub.pins.has(T3)).toBe(true);
    expect(opened()[0]!.dataset.key).toBe(`agent:${AGENT}`);
    first.unmount();
    // another browser: its own store, the same person and hub
    const other = otherBrowser(t, hub);
    mount(t, '', other.store, other.context);
    await waitFor(() => expect(opened().filter((row) => within(row).queryByTestId('starts.row.more'))).toHaveLength(3));
    expect(opened()[0]!.dataset.key).toBe(`agent:${AGENT}`);
    expect(row().dataset.pinned).toBe('true');
    expect(pin().textContent).toBe('Remove the pin');
    fireEvent.click(within(row()).getByTestId('starts.pin'));
    await waitFor(() => expect(row().dataset.pinned).toBe('false'));
    expect(hub.pins.size).toBe(0);
    expect(other.client.of(`DELETE /v1/tasks/${T3}/pin`)).toHaveLength(1);
  });

  it("starts with the person's own card open, the other cards and what a session started closed, and flips each", async () => {
    const { t } = await setup();
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
    // the person's own card open with its tasks in the group the hub names, their subagents closed; the agent's card
    // closed
    expect(listed()).toEqual([`user:${t.me.id}`, '[waiting]', sid(1), `agent:${AGENT}`]);
    const toggle = within(nodes()[1]!).getByTestId('starts.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(listed()).toEqual([`user:${t.me.id}`, '[waiting]', sid(1), sid(2), sid(5), `agent:${AGENT}`]);
    // another creator's card opens with its groups
    const agent = within(nodes().at(-1)!).getByTestId('starts.toggle');
    expect(agent).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(agent);
    expect(listed()).toEqual([
      `user:${t.me.id}`,
      '[waiting]',
      sid(1),
      sid(2),
      sid(5),
      `agent:${AGENT}`,
      '[waiting]',
      sid(30),
    ]);
    // a creator's card closes as a whole
    fireEvent.click(within(nodes()[0]!).getByTestId('starts.toggle'));
    expect(listed()).toEqual([`user:${t.me.id}`, `agent:${AGENT}`, '[waiting]', sid(30)]);
  });

  it('opens the first card at first when the person has no card of their own', async () => {
    const { t, hub } = await setup();
    hub.tasks = hub.tasks.filter((item) => item.task.task_id !== T1);
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
    expect(listed()).toEqual([`agent:${AGENT}`, '[waiting]', sid(30)]);
  });

  it('says when a pin could not be stored', async () => {
    const { t } = await setup();
    t.client.on(`PUT /v1/tasks/${T1}/pin`, () => {
      throw new HubError('forbidden', 403);
    });
    mount(t);
    await waitFor(() => expect(opened().filter((row) => within(row).queryByTestId('starts.row.more'))).toHaveLength(3));
    fireEvent.click(screen.getAllByTestId('starts.row.more')[0]!);
    fireEvent.click(screen.getByTestId('starts.pin'));
    await waitFor(() => expect(screen.getByTestId('starts.pin.error')).toBeTruthy());
    expect(starts(t.client, t)).toHaveLength(1);
  });

  it('updates live by one new read of the hub: a session of a listed task, a new task, a changed model', async () => {
    const { t, hub } = await setup();
    mount(t);
    await waitFor(() => expect(opened()).toHaveLength(9));
    const row = (n: number, task: string, parent: number | null, extra: Partial<SessionRow> = {}) =>
      sessionRow(t, {
        session_id: sid(n),
        task_id: task,
        parent_session_id: parent === null ? null : sid(parent),
        model_id: FABLE,
        created_at: at(n),
        ...extra,
      }) as unknown as SessionRow;
    // a subagent started below the deepest session: the live frame alone changes nothing on the page (owner rule
    // 2026-12-10: the page shows the hub's read) - it asks for one new read once the window of the monitoring overview
    // has passed since the last one, and the read brings it
    hub.sessions.push(node(240, T1, 4, FABLE));
    t.clock.now += RELOAD_MS;
    act(() => putSession(t.store, row(240, T1, 4), [], t.clock.now));
    expect(opened().map((item) => item.dataset.key)).not.toContain(sid(240));
    expect(screen.getByTestId('starts.as-of').textContent).toMatch(/· 7 sessions$/);
    await waitFor(() => expect(starts(t.client, t)).toHaveLength(2), { timeout: 4000 });
    await waitFor(() => expect(opened().map(keyOf)).toContainEqual([sid(240), 5]));
    expect(screen.getByText('Level 5')).toBeTruthy();
    expect(screen.getByTestId('starts.as-of').textContent).toMatch(/· 8 sessions$/);
    // a session of a task the read did not list (created after it): one new read brings the task
    const T4 = '0190f000-0000-7000-8000-000000000104';
    hub.tasks.push({ task: taskRow(t, { task_id: T4, number: 4 }), creator: null });
    hub.sessions.push(node(250, T4, null));
    t.clock.now += RELOAD_MS;
    act(() => putSession(t.store, row(250, T4, null), [], t.clock.now));
    await waitFor(() => expect(starts(t.client, t)).toHaveLength(3), { timeout: 4000 });
    await waitFor(() => expect(opened().map((item) => item.dataset.key)).toContain(sid(250)));
    expect(opened().map((item) => item.dataset.key)).toContain('unknown');
    expect(screen.getAllByTestId('starts.origin').at(-1)!.textContent).toContain('Creator not recorded');
  });

  it('shows the figures of the head as the hub counted them, also over sessions its answer cut', async () => {
    const { t, hub } = await setup();
    hub.cut = true;
    hub.uncounted = 3;
    mount(t);
    await waitFor(() => expect(opened()).toHaveLength(9));
    // 9 nodes, 7 sessions listed, the hub counts 10: the page shows the hub's figure, never a count of its nodes
    expect(screen.getByTestId('starts.as-of').textContent).toMatch(/· 10 sessions$/);
  });

  it('reads again for new tasks at most once per window of the monitoring overview', async () => {
    const { t } = await setup();
    const step = fakeTimers();
    mount(t);
    await step(10);
    expect(starts(t.client, t)).toHaveLength(1);
    const unlisted = (n: number, task: string) =>
      sessionRow(t, { session_id: sid(n), task_id: task, created_at: at(n) }) as unknown as SessionRow;
    // the window has passed since the first read; the session below is in the store when the next read is sent: once
    // that read is in, it stops asking
    t.clock.now += RELOAD_MS;
    act(() => putSession(t.store, unlisted(250, '0190f000-0000-7000-8000-000000000104'), [], t.clock.now));
    await step(10);
    expect(starts(t.client, t)).toHaveLength(2);
    // still unlisted after the read (e.g. beyond the hub's 200 tasks); a later new task waits for the whole window
    act(() => putSession(t.store, unlisted(450, '0190f000-0000-7000-8000-000000000105'), [], t.clock.now));
    await step(RELOAD_MS - 100);
    expect(starts(t.client, t)).toHaveLength(2);
    await step(200);
    expect(starts(t.client, t)).toHaveLength(3);
    // that read held it: nothing over two more windows
    await step(2 * RELOAD_MS);
    expect(starts(t.client, t)).toHaveLength(3);
  });

  it('asks again after a read that failed or that a new task outran', async () => {
    const { t, hub } = await setup();
    const step = fakeTimers();
    mount(t);
    await step(10);
    expect(starts(t.client, t)).toHaveLength(1);
    // a window passes per read; the sessions below are of tasks no answer lists (beyond the hub's limit, say)
    hub.tick = RELOAD_MS;
    hub.failNext = new HubError('unavailable', 503);
    const unlisted = (n: number, second: number) =>
      sessionRow(t, {
        session_id: sid(n),
        task_id: `0190f000-0000-7000-8000-${(0x200 + n).toString(16).padStart(12, '0')}`,
        created_at: at(second),
      }) as unknown as SessionRow;
    // while the third read runs, a session of a new task arrives that started before the answer's time (it committed
    // just after the hub's snapshot)
    hub.during = (read) => {
      if (read === 3) act(() => putSession(t.store, unlisted(460, 100), [], t.clock.now));
    };
    t.clock.now += RELOAD_MS;
    act(() => putSession(t.store, unlisted(450, 150), [], t.clock.now));
    // the second read fails and the page asks again by itself; the third one is outrun by the new session and asks
    // once more; the fourth holds every session of the store
    for (let read = 0; read < 3; read += 1) await step(10);
    expect(starts(t.client, t)).toHaveLength(4);
    expect(hub.reads).toBe(4);
    // every session was in the store when the last read was sent: nothing asks any more over two whole windows
    hub.tick = 0;
    await step(2 * RELOAD_MS);
    expect(starts(t.client, t)).toHaveLength(4);
  });

  it('shows an orchestrator whose own task is not listed as the node at the top', async () => {
    const { t, hub } = await setup();
    hub.tasks = hub.tasks.filter((item) => item.task.task_id === T2);
    mount(t);
    await waitFor(() => expect(opened().length).toBeGreaterThan(0));
    expect(opened().map(keyOf)).toEqual([
      [`session:${sid(30)}`, 0],
      [sid(20), 1],
    ]);
    const top = screen.getAllByTestId('starts.session')[0]!;
    expect(top.textContent).toContain('Orchestrator');
    // a creator's session heads its card: it is no subagent, shows no ID, and without its task listed it links nowhere
    // (the read does not say its organization); its ID is behind the copy control of its role
    expect(top.textContent).not.toContain('Subagent');
    expect(top.querySelector('[title*="0190f000"]')).toBeNull();
    expect(within(top).queryByTestId('starts.link')).toBeNull();
    expect(within(top).queryByTestId('starts.pin')).toBeNull();
    const role = within(top).getByTestId('starts.creator-session');
    expect(within(role).getByTestId('starts.creator-session.text').textContent).toBe('Orchestrator');
    expect(await copied(within(role).getByTestId('calm.copy-id'))).toBe(sid(30));
  });

  it("links a creator's session at the top to its session page while its task is listed, also in a cut read", async () => {
    const { t, hub } = await setup();
    // T3 is listed, but the cut left out its main session, which created T2: the hub names it as T2's creator
    hub.cut = true;
    hub.sessions = hub.sessions.filter((item) => item.session_id !== sid(30));
    mount(t);
    await waitFor(() => expect(opened().length).toBeGreaterThan(0));
    expect(screen.getByTestId('starts.cut')).toBeTruthy();
    const top = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(30))!;
    const link = within(top).getByTestId('starts.link');
    expect(link.textContent).toBe('Orchestrator');
    expect(link.getAttribute('href')).toBe(`/o/${t.org}/s/${sid(30)}`);
    expect(top.textContent).not.toContain('Subagent');
    // with a link, no copy control in the row
    expect(within(top).queryByTestId('calm.copy-id')).toBeNull();
  });

  it('names a session that asked a person with person.request as such, not as an orchestrator', async () => {
    const { t, hub } = await setup();
    // the hub names the person the session acted for (`user`) and the asking session
    hub.tasks = [
      { task: taskRow(t, { task_id: T2 }), creator: { kind: 'user', id: t.me.id, session: node(30, T3, null) } },
    ];
    mount(t);
    await waitFor(() => expect(opened().length).toBeGreaterThan(0));
    expect(opened().map(keyOf)).toEqual([
      [`session:${sid(30)}`, 0],
      [sid(20), 1],
    ]);
    const top = screen.getAllByTestId('starts.session')[0]!;
    expect(top.textContent).toContain('Session that asked a person');
    expect(top.textContent).not.toContain('Orchestrator');
    // in a cycle the asking session is an origin node with the same label
    hub.tasks = [
      { task: taskRow(t, { task_id: T1 }), creator: { kind: 'user', id: t.me.id, session: node(20, T2, null) } },
      { task: taskRow(t, { task_id: T2 }), creator: { kind: 'user', id: t.me.id, session: node(1, T1, null) } },
    ];
    hub.sessions = [node(1, T1, null), node(20, T2, null)];
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() =>
      expect(screen.getAllByTestId('starts.origin')[0]!.textContent).toContain('Session that asked a person'),
    );
  });

  it('names a model of every provider as the hub names it, and by its ID where the hub sends no name', async () => {
    const { t, hub } = await setup();
    hub.tasks = [{ task: taskRow(t, { task_id: T1 }), creator: { kind: 'user', id: t.me.id, session: null } }];
    hub.sessions = [{ ...node(1, T1, null, 'model-x-1'), model_label: 'Model X 1' }, node(2, T1, 1, 'model-y-1')];
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('starts.total')).toHaveLength(2));
    expect(screen.getAllByTestId('starts.total').map((item) => item.textContent)).toEqual(['Model X 11', 'model-y-11']);
    const main = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(1))!;
    expect(within(main).getAllByTestId('starts.model')[0]!.textContent).toBe('Model X 1');
  });

  it('shows each orchestrator of a cycle of creators once, each heading a card of its own tasks', async () => {
    const { t, hub } = await setup();
    hub.tasks = [
      { task: taskRow(t, { task_id: T1 }), creator: { kind: 'agent', id: AGENT, session: node(20, T2, null, FABLE) } },
      { task: taskRow(t, { task_id: T2 }), creator: { kind: 'agent', id: t.me.id, session: node(1, T1, null) } },
      { task: taskRow(t, { task_id: T3 }), creator: { kind: 'agent', id: t.me.id, session: node(1, T1, null) } },
    ];
    hub.sessions = [node(1, T1, null), node(20, T2, null, FABLE), node(30, T3, null)];
    mount(t);
    await waitFor(() => expect(opened()).toHaveLength(5));
    const tops = screen.getAllByTestId('starts.origin');
    expect(tops.map((top) => top.dataset.origin)).toEqual(['session', 'session']);
    expect(tops[0]!.textContent).toContain('Orchestrator');
    expect(within(tops[0]!).getByTestId('starts.model').textContent).toBe('Fable 5.2');
    // every session once, each task directly in its creator's card: as many rows as the hub counts for the card
    expect(opened().map(keyOf)).toEqual([
      [`session:${sid(20)}`, 0],
      [sid(1), 1],
      [`session:${sid(1)}`, 0],
      [sid(20), 1],
      [sid(30), 1],
    ]);
    expect(tops.map((top) => within(top).getByTestId('starts.started').dataset.count)).toEqual(['1', '2']);
  });

  it('says how many tasks or subagents a row started only when the read is complete (rule E-58)', async () => {
    const { t, hub } = await setup();
    const started = () => screen.queryAllByTestId('starts.started');
    const counts = () =>
      opened().map((row) => [
        row.dataset.key,
        row.querySelector('[data-testid="starts.started"]')?.textContent ?? null,
      ]);
    // a complete read: the creator's card says how many tasks it started, a session how many subagents
    mount(t);
    await waitFor(() => expect(opened()).toHaveLength(9));
    expect(counts()).toEqual([
      [`user:${t.me.id}`, 'started 1 task'],
      [sid(1), '2 subagents'],
      [sid(2), '1 subagent'],
      [sid(3), '1 subagent'],
      [sid(4), null],
      [sid(5), null],
      [`agent:${AGENT}`, 'started 1 task'],
      [sid(30), '1 subagent'],
      [sid(20), null],
    ]);
    // the hub left tasks out: the children of a row may be missing, so no row names a figure
    hub.more = 12;
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() => expect(screen.getByTestId('starts.more')).toBeTruthy());
    expect(opened()).toHaveLength(9);
    expect(started()).toEqual([]);
    // the hub cut the sessions: the same
    hub.more = 0;
    hub.cut = true;
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() => expect(screen.queryByTestId('starts.more')).toBeNull());
    expect(screen.getByTestId('starts.cut')).toBeTruthy();
    expect(started()).toEqual([]);
    // complete again: the figures are back
    hub.cut = false;
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() => expect(screen.queryByTestId('starts.cut')).toBeNull());
    expect(counts()[1]).toEqual([sid(1), '2 subagents']);
  });

  it('names the limits of a cut answer and an empty one', async () => {
    const { t, hub } = await setup();
    hub.more = 12;
    hub.cut = true;
    mount(t);
    await waitFor(() => expect(screen.getByTestId('starts.more').dataset.count).toBe('12'));
    expect(screen.getByTestId('starts.cut').textContent).toBe('Only the first 5,000 sessions are shown.');
    hub.tasks = [];
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() => expect(screen.getByTestId('starts.empty')).toBeTruthy());
  });

  it('says "more than" where the hub stopped counting the tasks it left out', async () => {
    const { t, hub } = await setup();
    const rest = 'tasks are not shown; the 200 pinned or most recently active ones are.';
    hub.more = 1000;
    mount(t);
    await waitFor(() => expect(screen.getByTestId('starts.more').textContent).toBe(`1,000 more ${rest}`));
    // the hub's bound: 1,001 means that many or more
    hub.more = 1001;
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() => expect(screen.getByTestId('starts.more').textContent).toBe(`More than 1,000 further ${rest}`));
  });

  it('shows a failure of the read and keeps the last tree, but drops it when the hub denies the read', async () => {
    const { t, hub } = await setup();
    hub.failure = new HubError('unavailable', 503);
    mount(t);
    await waitFor(() => expect(screen.getByTestId('starts.error').dataset.code).toBe('unavailable'));
    expect(screen.queryByTestId('starts.loading')).toBeNull();
    hub.failure = null;
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() => expect(opened()).toHaveLength(9));
    // a failure of the hub: the last tree stays, with the note of the failure
    hub.failure = new HubError('unavailable', 503);
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() => expect(screen.getByTestId('starts.error').dataset.code).toBe('unavailable'));
    expect(opened()).toHaveLength(9);
    // the hub denies the read (not found, forbidden) or no longer takes the key (the session ended, the passkey was
    // removed, the person disabled): the neutral page, no tree, no state, no figure kept
    for (const denied of [
      new HubError('not_found', 404),
      new HubError('forbidden', 403),
      new HubError('key_revoked', 401),
    ]) {
      cleanup();
      const fresh = await setup();
      mount(fresh.t);
      await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
      fresh.hub.failure = denied;
      fireEvent.click(screen.getByTestId('starts.reload'));
      await waitFor(() => expect(screen.getByTestId('starts.hidden')).toBeTruthy());
      expect(screen.queryByTestId('starts.screen')).toBeNull();
      expect(screen.queryAllByTestId('starts.node')).toEqual([]);
      expect(screen.queryAllByTestId('starts.state')).toEqual([]);
    }
  });

  it('shows nothing of the first organization after a switch on the same route, also when the read fails', async () => {
    const { t } = await setup();
    const OTHER = '0190f000-0000-7000-8000-0000000000aa';
    let fail: (reason: unknown) => void = () => undefined;
    t.client.on(`GET /v1/orgs/${OTHER}/session-starts`, () => new Promise((_resolve, reject) => (fail = reject)));
    render(
      wrap(
        t.store,
        t.context,
        <MemoryRouter initialEntries={[`/o/${t.org}/starts`]}>
          <Routes>
            <Route
              path="/o/:org/starts"
              element={
                <>
                  <StartsScreen />
                  <Go org={OTHER} />
                </>
              }
            />
          </Routes>
        </MemoryRouter>,
      ),
    );
    await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
    fireEvent.click(screen.getByTestId('go'));
    // the second organization's read runs (its answer is delayed): nothing of the first one is shown
    expect(screen.getByTestId('starts.loading')).toBeTruthy();
    expect(screen.queryAllByTestId('starts.node')).toEqual([]);
    expect(screen.queryByTestId('starts.header')).toBeNull();
    // and it fails: still nothing of the first organization, no row linking into it
    await act(async () => {
      fail(new HubError('unavailable', 503));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.getByTestId('starts.error').dataset.code).toBe('unavailable');
    expect(screen.queryAllByTestId('starts.node')).toEqual([]);
    expect(screen.queryByTestId('starts.header')).toBeNull();
    expect(document.querySelector(`a[href*="${t.org}"]`)).toBeNull();
  });

  it('shows the loading state until the answer arrives', async () => {
    const { t } = await setup();
    let release: (value: unknown) => void = () => undefined;
    t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => new Promise((resolve) => (release = resolve)));
    const view = mount(t);
    expect(screen.getByTestId('starts.loading')).toBeTruthy();
    view.unmount();
    release({
      generated_at: at(1),
      tasks: [],
      more: 0,
      sessions: [],
      sessions_cut: false,
      totals: { sessions: 0, models: [] },
    });
  });

  it('keeps the newer tree when an older read fails after it', async () => {
    const { t } = await setup();
    const route = `GET /v1/orgs/${t.org}/session-starts`;
    const served = t.client.routes.get(route)!;
    let fail: (reason: unknown) => void = () => undefined;
    let first = true;
    // the first read hangs; every later one is answered by the hub of the test
    t.client.on(route, (body, target) => {
      if (!first) return served(body, target);
      first = false;
      return new Promise((_resolve, reject) => (fail = reject));
    });
    mount(t);
    expect(screen.getByTestId('starts.loading')).toBeTruthy();
    // a second read while the first one runs, on the mounted page: it answers first
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
    // the older read fails afterwards with a 404: it writes nothing, the newer tree stays
    await act(async () => {
      fail(new HubError('not_found', 404));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.queryByTestId('starts.hidden')).toBeNull();
    expect(screen.queryByTestId('starts.error')).toBeNull();
    expect(nodes().length).toBeGreaterThan(0);
  });

  it('cancels the timer of the automatic read when a newer read starts: "Reload" or a new connection round', async () => {
    for (const start of ['reload', 'round'] as const) {
      cleanup();
      const { t, hub } = await setup();
      const held = hold(t);
      const step = fakeTimers();
      mount(t);
      await step(10);
      expect(starts(t.client, t)).toHaveLength(1);
      // half a window after the first read a session arrives: the automatic read is due at the end of the window
      t.clock.now += RELOAD_MS / 2;
      hub.sessions.push(node(77, T1, 1));
      act(() =>
        putSession(
          t.store,
          sessionRow(t, { session_id: sid(77), task_id: T1, parent_session_id: sid(1), created_at: at(77) }) as never,
          [],
          t.clock.now,
        ),
      );
      // a newer read starts first, and its answer stays open while the old time passes
      held.start();
      if (start === 'reload') fireEvent.click(screen.getByTestId('starts.reload'));
      else act(() => applyFrame(t.store, 'hello', {}, t.clock.now));
      await step(10);
      expect(starts(t.client, t), start).toHaveLength(2);
      t.clock.now += RELOAD_MS;
      await step(RELOAD_MS);
      expect(starts(t.client, t), start).toHaveLength(2);
      // its answer is shown, and it held the session: nothing reads again
      held.release();
      await step(10);
      expect(screen.getByTestId('starts.as-of').textContent, start).toMatch(/· 8 sessions$/);
      await step(2 * RELOAD_MS);
      expect(starts(t.client, t), start).toHaveLength(2);
      vi.useRealTimers();
    }
  });

  it('drops the tree when a workgroup is lost, ignores the read on its way and reads again; a gained one reads again', async () => {
    const { t, hub } = await setup();
    const log = t.store.getState().orgs.byId[t.org]!.log!;
    // the verified organization state without the person's right to read the workgroup of the test
    const lost = rights(log, { [t.wg]: { read: false } });
    const held = hold(t);
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
    // a new organization state with the same readable workgroups: nothing to do
    act(() => setLog(t.store, t.org, rights(log, {})));
    expect(starts(t.client, t)).toHaveLength(1);
    expect(nodes().length).toBeGreaterThan(0);
    // a read is on its way ("Reload") when the workgroup is taken away
    held.start();
    fireEvent.click(screen.getByTestId('starts.reload'));
    expect(starts(t.client, t)).toHaveLength(2);
    act(() => setLog(t.store, t.org, lost));
    // dropped at once, and read again
    expect(screen.queryAllByTestId('starts.node')).toEqual([]);
    expect(starts(t.client, t)).toHaveLength(3);
    // the newer read answers first (60 s later on the hub), the one that was on its way after it: it writes nothing,
    // not even a task row into the shared store (T9 is only in that discarded answer)
    let served = 0;
    hub.during = () => {
      served += 1;
      hub.clock = served === 1 ? 260 : 250;
      if (served === 2) hub.tasks.push({ task: taskRow(t, { task_id: T9 }), creator: null });
    };
    held.release(true);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(served).toBe(2);
    expect(screen.getByTestId('starts.as-of').textContent).toContain(
      formatClock(Date.parse(at(260)), { locale: 'en', timeZone: localTimeZone(), now: t.clock.now }),
    );
    expect(t.store.getState().tasks.tasks[T9]).toBeUndefined();
    // a workgroup gained: read again, the tree kept meanwhile
    hub.during = null;
    hub.tasks.pop();
    act(() => setLog(t.store, t.org, log));
    expect(nodes().length).toBeGreaterThan(0);
    await waitFor(() => expect(starts(t.client, t)).toHaveLength(4));
  });

  it('reads once when the organization state first arrives after the page opened', async () => {
    const { t, hub } = await setup();
    const log = t.store.getState().orgs.byId[t.org]!.log!;
    // another browser of the person whose organization state is not verified yet when the page opens
    const store = createStore();
    setSession(store, t.me.id, { keyId: 'session.y', expiresAt: T0 + 3600_000 });
    setIdentity(store, t.me.identity);
    ensureOrg(store, t.org);
    const client = new FakeClient();
    hub.serve(client);
    mount(t, '', store, { ...t.context, store, client });
    await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
    act(() => setLog(store, t.org, log));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(starts(client, t)).toHaveLength(1);
    expect(nodes().length).toBeGreaterThan(0);
  });

  it('checks the tree once against the first organization state: a task outside it drops the tree and reads again', async () => {
    for (const when of ['shown', 'on its way'] as const) {
      cleanup();
      const { t, hub } = await setup();
      const log = t.store.getState().orgs.byId[t.org]!.log!;
      // another browser of the person whose organization state is not verified yet when the page opens
      const store = createStore();
      setSession(store, t.me.id, { keyId: 'session.y', expiresAt: T0 + 3600_000 });
      setIdentity(store, t.me.identity);
      ensureOrg(store, t.org);
      const client = new FakeClient();
      hub.serve(client);
      const route = `GET /v1/orgs/${t.org}/session-starts`;
      const served = client.routes.get(route)!;
      let release: () => void = () => undefined;
      if (when === 'on its way')
        client.on(route, (body, target) => {
          client.on(route, served);
          return new Promise((resolve) => (release = () => resolve(served(body, target))));
        });
      mount(t, '', store, { ...t.context, store, client });
      if (when === 'shown') await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
      // the first state does not let the person read the workgroup of the listed tasks; it is only released to
      // support, which counts for a creator's session, never for a listed task
      act(() => setLog(store, t.org, rights(log, { [t.wg]: { read: false, release: 'read' } })));
      if (when === 'on its way') {
        // the answer sent before that state arrives after it
        await act(async () => {
          release();
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
      }
      expect(starts(client, t), when).toHaveLength(2);
      // the read sent after the first state is not checked (the hub may know a newer grant): it stays, no loop
      await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(starts(client, t), when).toHaveLength(2);
    }
  });

  it('watches the workgroups released to support too: a revoked release drops the tree and reads again', async () => {
    const { t } = await setup();
    const log = t.store.getState().orgs.byId[t.org]!.log!;
    // the listed tasks are of the workgroup the person reads (the hub lists no others); another workgroup is released
    // to support, through which the hub may name a creator's session
    const RELEASED = '0190f000-0000-7000-8000-0000000000e1';
    act(() => setLog(t.store, t.org, rights(log, { [RELEASED]: { read: false, release: 'read' } })));
    const held = hold(t);
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
    // the first check holds: every listed task is of a workgroup the person reads
    expect(starts(t.client, t)).toHaveLength(1);
    held.start();
    act(() => setLog(t.store, t.org, rights(log, { [RELEASED]: { read: false, release: null } })));
    expect(screen.queryAllByTestId('starts.node')).toEqual([]);
    expect(starts(t.client, t)).toHaveLength(2);
    held.release();
  });

  it('drops the tree when a member loses a workgroup that stays released to support', async () => {
    const { t } = await setup();
    const log = t.store.getState().orgs.byId[t.org]!.log!;
    // the person reads the workgroup of the listed tasks, and it is released to support as well
    act(() => setLog(t.store, t.org, rights(log, { [t.wg]: { release: 'read' } })));
    const held = hold(t);
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
    expect(starts(t.client, t)).toHaveLength(1);
    // the person loses the workgroup while its release stays active: no support person, so the tree goes at once
    held.start();
    act(() => setLog(t.store, t.org, rights(log, { [t.wg]: { read: false, release: 'read' } })));
    expect(screen.queryAllByTestId('starts.node')).toEqual([]);
    expect(starts(t.client, t)).toHaveLength(2);
    held.release();
  });

  it('drops the tree when the live channel of the organization ends with a final refusal, not for session_expired', async () => {
    for (const code of ['key_revoked', 'forbidden', 'not_found', 'unauthorized', 'session_expired']) {
      cleanup();
      const { t, hub } = await setup();
      // T9 is only in the answer on its way, which the page discards
      hub.during = (read) => {
        if (read === 2) hub.tasks.push({ task: taskRow(t, { task_id: T9 }), creator: null });
      };
      const held = hold(t);
      mount(t);
      await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
      // a read is on its way when the channel ends
      held.start();
      fireEvent.click(screen.getByTestId('starts.reload'));
      act(() => {
        setLiveOrg(t.store, t.org);
        setLiveState(t.store, { status: 'stopped', retryAt: null, error: code } as never);
      });
      if (code === 'session_expired') {
        // the person signs in again without leaving the page: the tree stays
        expect(nodes().length, code).toBeGreaterThan(0);
        continue;
      }
      expect(screen.getByTestId('starts.hidden'), code).toBeTruthy();
      expect(screen.queryAllByTestId('starts.node')).toEqual([]);
      // the answer on its way writes nothing
      held.release();
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(screen.getByTestId('starts.hidden'), code).toBeTruthy();
      expect(starts(t.client, t)).toHaveLength(2);
      expect(hub.reads, code).toBe(2);
      expect(t.store.getState().tasks.tasks[T9], code).toBeUndefined();
    }
  });
});

const T9 = '0190f000-0000-7000-8000-000000000109';

/** What a copy control writes to the clipboard when pressed. */
async function copied(control: HTMLElement): Promise<string> {
  const written: string[] = [];
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: async (text: string) => void written.push(text) },
  });
  await act(async () => {
    fireEvent.click(control);
    await Promise.resolve();
  });
  return written.join('\n');
}

type Rights = { readonly read?: boolean; readonly release?: string | null };

/** The verified log `log` with the person's rights on workgroups changed, per workgroup: `read` (absent: as it is) and
 *  its support release (`release`, absent: as it is); a workgroup the log does not know yet is added to it. */
function rights(log: VerifiedLog, changes: Readonly<Record<string, Rights>>) {
  const own = (target: object, name: string | symbol) => {
    const value: unknown = Reflect.get(target, name, target);
    return typeof value === 'function' ? (value as (...args: unknown[]) => unknown).bind(target) : value;
  };
  const workgroups = new Map(log.state.workgroups);
  for (const wg of Object.keys(changes))
    if (!workgroups.has(wg)) workgroups.set(wg, [...log.state.workgroups.values()][0]!);
  // the target is an empty object over the state (the state's own properties are frozen, so a proxy of it could not
  // answer another `workgroups`); every other property is the state's own
  const target = log.state;
  const state = new Proxy(Object.create(target) as typeof target, {
    get: (_empty, name) => {
      if (name === 'workgroups') return workgroups;
      if (name === 'canRead')
        return (user: string, kind: string, id: string) => changes[id]?.read ?? target.canRead(user, kind as never, id);
      if (name === 'supportRelease')
        return (id: string) => {
          const change = changes[id];
          return change !== undefined && change.release !== undefined ? change.release : target.supportRelease(id);
        };
      return own(target, name);
    },
  });
  return new Proxy(log, { get: (target, name) => (name === 'state' ? state : own(target, name)) });
}

/** Goes to the page of another organization on the same route (the organization switcher). */
function Go({ org }: { readonly org: string }) {
  const navigate = useNavigate();
  return <button type="button" data-testid="go" onClick={() => navigate(`/o/${org}/starts`)} />;
}

describe('the groups of a creator', () => {
  const T4 = '0190f000-0000-7000-8000-000000000104';
  const T5 = '0190f000-0000-7000-8000-000000000105';
  /** Five tasks of the person, one per state, in the read's order T2, T1, T3, T4, T5 (no pin yet); the states only on
   *  the hub, which sends them with the read: the browser's attention slice is empty (a direct visit of the page). */
  async function grouped(): Promise<{ t: TaskWorld; hub: Hub }> {
    const { t, hub } = await setup();
    const mine = { kind: 'user', id: t.me.id, session: null };
    hub.tasks = [T2, T1, T3, T4, T5].map((task, index) => ({
      task: taskRow(t, { task_id: task, number: index + 1 }),
      creator: mine,
    }));
    hub.sessions = [node(1, T1, null), node(2, T2, null), node(3, T3, null), node(4, T4, null), node(5, T5, null)];
    hub.states.clear();
    for (const [task, state] of [
      [T1, 'waiting'],
      [T2, 'merge'],
      [T3, 'working'],
      [T4, 'noagent'],
      [T5, 'done'],
    ] as const)
      hub.states.set(task, state);
    expect(t.store.getState().attention.rows).toEqual({});
    return { t, hub };
  }

  it('groups the tasks of a direct visit from the read alone, "Waiting" and "Running" open', async () => {
    const { t } = await grouped();
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const me = `user:${t.me.id}`;
    // grouped from the one read: no other request, nothing of the shared attention store
    expect(screen.getAllByTestId('starts.group').length).toBe(4);
    expect(starts(t.client, t)).toHaveLength(1);
    expect(t.client.calls.filter((call) => /\/tasks(\?|$)/.test(call.target))).toEqual([]);
    expect(t.store.getState().attention.rows).toEqual({});
    expect(groups()).toEqual([
      [me, 'waiting', 2, true],
      [me, 'running', 1, true],
      [me, 'noagent', 1, false],
      [me, 'finished', 1, false],
    ]);
    // in the read's order within a group
    expect(listed()).toEqual([me, '[waiting]', sid(2), sid(1), '[running]', sid(3), '[noagent]', '[finished]']);
    // the group and the ring with its word never contradict each other: both come from the read
    const states = screen.getAllByTestId('starts.state').map((item) => item.dataset.state);
    expect(states).toEqual(['merge', 'waiting', 'working']);
    // the head of the open card: how many it started, once; its groups carry their own counts
    const head = screen.getByTestId('starts.origin');
    expect(within(head).getByTestId('starts.head.counts').textContent).toBe('started 5 tasks');
    expect(within(head).queryByTestId('starts.head.waiting')).toBeNull();
    // closed, the head also says how many wait and run
    fireEvent.click(within(head).getByTestId('starts.toggle'));
    const closed = screen.getByTestId('starts.origin');
    expect(within(closed).getByTestId('starts.head.waiting').textContent).toBe('2 waiting ·');
    expect(within(closed).getByTestId('starts.head.running').textContent).toBe('1 running');
    // each part keeps its words on one line with the separator after it: a line never starts with "·"
    expect(within(closed).getByTestId('starts.head.counts').textContent).toBe(
      'started 5 tasks · 2 waiting · 1 running',
    );
    const parts = within(closed).getByTestId('starts.head.counts').querySelectorAll(':scope > span');
    expect([...parts].map((part) => [part.className, (part.textContent ?? '').startsWith('·')])).toEqual([
      ['inline-block whitespace-nowrap', false],
      ['inline-block whitespace-nowrap', false],
      ['inline-block whitespace-nowrap', false],
    ]);
    fireEvent.click(within(closed).getByTestId('starts.toggle'));
    // one kind of icon: the creator's and the session rows' disclosures are the shared toggle, the chevron alone
    for (const toggle of [within(screen.getByTestId('starts.origin')).getByTestId('starts.toggle')]) {
      expect(toggle.getAttribute('aria-label')).toBe('Hide what it started');
      expect(toggle.className).toContain('h-11 w-11');
      expect(toggle.querySelector('path')!.getAttribute('d')).toBe('M7 4l6 6-6 6');
    }
    expect(screen.queryAllByTestId('starts.group.toggle')[0]!.querySelector('path')!.getAttribute('d')).toBe(
      'M7 4l6 6-6 6',
    );
    // a task's row: the menu right after the title, the facts after it on a phone (`order-last`), starting at the
    // title's left edge (44 px disclosure + 8 px gap)
    const row = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(2))!;
    expect(within(row).getByTestId('starts.facts').className).toContain('max-md:pl-[52px]');
    expect(within(row).getByTestId('starts.facts').className).not.toContain('max-md:pl-11');
    const children = [...row.children];
    const menu = children.findIndex((child) => child.querySelector('[data-testid="starts.row.more"]') !== null);
    const title = children.findIndex((child) => child.querySelector('[data-testid="starts.task"]') !== null);
    expect(menu).toBeGreaterThan(title);
    expect(children.slice(title + 1, menu).every((child) => child.className.includes('max-md:order-last'))).toBe(true);
    // the group row: the shared toggle of a list row with its label, its count and its chevron, a divider above every
    // group but the first
    const toggle = groupToggle(me, 'noagent');
    expect(toggle.tagName).toBe('BUTTON');
    expect(toggle.textContent).toBe('No agent1');
    expect(toggle).not.toHaveAttribute('aria-controls');
    expect(toggle.className).toContain('min-h-11');
    expect(toggle.parentElement!.className).toBe('border-t border-gray-200');
    expect(groupToggle(me, 'waiting').parentElement!.className).toBe('');
  });

  it('shows a task that goes on by itself and an unknown one in groups of their own, never under "No agent"', async () => {
    const { t, hub } = await grouped();
    hub.states.set(T1, 'pending');
    hub.states.set(T2, 'unknown');
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const me = `user:${t.me.id}`;
    expect(groups()).toEqual([
      [me, 'running', 1, true],
      [me, 'pending', 1, false],
      [me, 'unknown', 1, false],
      [me, 'noagent', 1, false],
      [me, 'finished', 1, false],
    ]);
    expect(groupToggle(me, 'pending').textContent).toBe('Goes on by itself1');
    expect(groupToggle(me, 'unknown').textContent).toBe('Not known1');
  });

  it('leaves out a part of the head and a group without a task, and opens the first group when none waits or runs', async () => {
    const { t, hub } = await grouped();
    for (const task of [T1, T2, T3]) hub.states.set(task, 'done');
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const me = `user:${t.me.id}`;
    expect(groups()).toEqual([
      [me, 'noagent', 1, true],
      [me, 'finished', 4, false],
    ]);
    expect(listed()).toEqual([me, '[noagent]', sid(4), '[finished]']);
    fireEvent.click(within(screen.getByTestId('starts.origin')).getByTestId('starts.toggle'));
    const head = screen.getByTestId('starts.origin');
    expect(within(head).queryByTestId('starts.head.waiting')).toBeNull();
    expect(within(head).queryByTestId('starts.head.running')).toBeNull();
    expect(within(head).getByTestId('starts.head.counts').textContent).toBe('started 5 tasks');
  });

  it("shows a creator's tasks ungrouped while one has no known state, the other creators grouped", async () => {
    const { t, hub } = await grouped();
    // T5 has no record; an agent's task with a record stands in a card of its own
    hub.states.set(T5, null);
    const T6 = '0190f000-0000-7000-8000-000000000106';
    hub.tasks.push({
      task: taskRow(t, { task_id: T6, number: 9 }),
      creator: { kind: 'agent', id: AGENT, session: null },
    });
    hub.sessions.push(node(6, T6, null));
    hub.states.set(T6, 'working');
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const me = `user:${t.me.id}`;
    // as before the groups: one list in the read's order, the head only "started 5 tasks"
    expect(listed()).toEqual([me, sid(2), sid(1), sid(3), sid(4), sid(5), `agent:${AGENT}`]);
    const head = screen.getAllByTestId('starts.origin')[0]!;
    expect(within(head).getByTestId('starts.head.counts').textContent).toBe('started 5 tasks');
    // T5 shows no ring, and no group or "waiting" counts it
    const unknown = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(5))!;
    expect(within(unknown).queryByTestId('starts.state')).toBeNull();
    fireEvent.click(within(nodes().at(-1)!).getByTestId('starts.toggle'));
    expect(listed().slice(-3)).toEqual([`agent:${AGENT}`, '[running]', sid(6)]);
  });

  it('reads by the one rule over several windows, counting the reads', async () => {
    const UNAVAILABLE = new HubError('unavailable', 503);
    /** A session of T1 reaches the store through the live channel (`model` for the main session sid(1)). */
    const frame = (t: TaskWorld, n: number, model: string | null = null) =>
      act(() =>
        putSession(
          t.store,
          sessionRow(t, {
            session_id: sid(n),
            task_id: T1,
            parent_session_id: n === 1 ? null : sid(1),
            model_id: model,
            created_at: at(n),
          }) as unknown as SessionRow,
          [],
          t.clock.now,
        ),
      );
    const answers = (hub: Hub, model: string) => {
      hub.sessions = hub.sessions.map((item) => (item.session_id === sid(1) ? { ...item, model_id: model } : item));
    };
    const left = (t: TaskWorld) => act(() => putAttentionRows(t.store, t.org, [record(T1, 'waiting', at(5))]));
    /** A record of T1 newer than every answer reaches the store through the live channel. */
    const newer = (t: TaskWorld, hub: Hub) =>
      act(() => putAttentionRows(t.store, t.org, [record(T1, 'working', at(hub.clock + 9))]));
    interface Scenario {
      /** Before the page opens. */
      readonly before?: (t: TaskWorld, hub: Hub) => void;
      /** After the first read ended. */
      readonly after?: (t: TaskWorld, hub: Hub) => void;
      /** What happens before each window (at least four windows). */
      readonly windows?: readonly ((t: TaskWorld, hub: Hub) => void)[];
      readonly reads: number;
    }
    const none = () => undefined;
    const SCENARIOS: Readonly<Record<string, Scenario>> = {
      // the frame asks once, its failure gets one retry, the second failure in a row consumes it
      'one frame, then lasting 503': {
        after: (t, hub) => {
          hub.failure = UNAVAILABLE;
          frame(t, 77);
        },
        reads: 3,
      },
      'the first read fails, and its retry': {
        before: (_t, hub) => {
          hub.failure = UNAVAILABLE;
        },
        reads: 2,
      },
      // the store keeps the old model, the hub answers the new one: no change since the snapshot
      'a model missed while offline': {
        before: (t, hub) => {
          frame(t, 1, OPUS);
          answers(hub, FABLE);
        },
        reads: 1,
      },
      // the store's model changes while the first read runs, which answers the old one: one more read shows it
      'a model changed while a read runs': {
        before: (t, hub) => {
          frame(t, 1, OPUS);
          hub.during = (read) => {
            if (read === 1) frame(t, 1, FABLE);
          };
        },
        after: (_t, hub) => answers(hub, FABLE),
        reads: 2,
      },
      // the hub writes done/idle and done/closed with the same seq in the same millisecond
      'the same updated_at and seq with another state': {
        after: (t, hub) => {
          act(() => putAttentionRows(t.store, t.org, [record(T1, 'noagent', at(hub.clock))]));
          hub.states.set(T1, 'noagent');
        },
        reads: 2,
      },
      'a really new change after a consumed retry': {
        after: (t, hub) => {
          hub.failure = UNAVAILABLE;
          frame(t, 77);
        },
        windows: [none, none, none, (t) => frame(t, 78), none, none],
        reads: 5,
      },
      // another page left a record of T1 before the page opened; a later frame asks nothing of an older hub
      'older hub': {
        before: (t, hub) => {
          left(t);
          hub.legacy = true;
        },
        after: (t, hub) => newer(t, hub),
        reads: 1,
      },
      'explicit null': {
        before: (t, hub) => {
          left(t);
          hub.states.set(T1, null);
        },
        reads: 1,
      },
      'explicit null, then a frame': {
        before: (t, hub) => {
          left(t);
          hub.states.set(T1, null);
        },
        after: (t, hub) => newer(t, hub),
        reads: 2,
      },
      'unknown state': {
        before: (t, hub) => {
          left(t);
          hub.states.set(T1, 'later');
        },
        reads: 1,
      },
    };
    for (const [name, scenario] of Object.entries(SCENARIOS)) {
      cleanup();
      const { t, hub } = await grouped();
      scenario.before?.(t, hub);
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
      const step = async (ms: number) => {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(ms);
        });
      };
      mount(t);
      await step(10);
      expect(starts(t.client, t), name).toHaveLength(1);
      scenario.after?.(t, hub);
      for (const before of scenario.windows ?? [none, none, none, none]) {
        before(t, hub);
        t.clock.now += RELOAD_MS;
        await step(RELOAD_MS);
      }
      expect(starts(t.client, t), name).toHaveLength(scenario.reads);
      vi.useRealTimers();
    }
  });

  it('shows no group, ring or figure from an older hub, also with records of another page in the store', async () => {
    const { t, hub } = await grouped();
    hub.legacy = true;
    // another page (a task list) left records of these tasks in the shared store
    putAttentionRows(t.store, t.org, [record(T1, 'waiting'), record(T3, 'working'), record(T5, 'done')]);
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    expect(screen.queryByTestId('starts.error')).toBeNull();
    expect(listed()).toEqual([`user:${t.me.id}`, sid(2), sid(1), sid(3), sid(4), sid(5)]);
    // no figure at all: the hub sent none, and the page counts nothing
    expect(screen.queryByTestId('starts.head.counts')).toBeNull();
    expect(screen.queryByTestId('starts.started')).toBeNull();
    expect(screen.queryAllByTestId('starts.state')).toEqual([]);
  });

  it('does not keep a group of the store for a task whose new state the client does not know', async () => {
    const { t, hub } = await grouped();
    // the store holds T3 as running (another page); the hub's newer record names a state this client does not know
    putAttentionRows(t.store, t.org, [record(T3, 'working')]);
    hub.states.set(T3, 'later');
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const me = `user:${t.me.id}`;
    // the hub names no group for it: the person's tasks stand ungrouped, T3 without a ring
    expect(listed()).toEqual([me, sid(2), sid(1), sid(3), sid(4), sid(5)]);
    const row = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(3))!;
    expect(within(row).queryByTestId('starts.state')).toBeNull();
    expect(screen.getByTestId('starts.head.counts').textContent).toBe('started 5 tasks');
  });

  it('reads again for a live attention frame of a listed task: group, ring and figures change together', async () => {
    const { t, hub } = await grouped();
    const step = fakeTimers();
    mount(t);
    await step(10);
    expect(nodes().length).toBeGreaterThan(1);
    const me = `user:${t.me.id}`;
    expect(groups()[1]).toEqual([me, 'running', 1, true]);
    // T3 finished: the hub says so in a frame through the live channel's own path, and in its next read
    hub.states.set(T3, 'done');
    hub.clock += 10;
    t.clock.now += RELOAD_MS;
    act(() => {
      setLiveOrg(t.store, t.org); // the channel of the org, as the live channel binds it
      applyFrame(t.store, 'attention', record(T3, 'done', at(hub.clock)), t.clock.now);
      flushAttention(t.store);
    });
    await step(10);
    expect(starts(t.client, t)).toHaveLength(2);
    expect(groups()).toEqual([
      [me, 'waiting', 2, true],
      [me, 'noagent', 1, false],
      [me, 'finished', 2, false],
    ]);
    fireEvent.click(groupToggle(me, 'finished'));
    const row = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(3))!;
    expect(within(row).getByTestId('starts.state').dataset.state).toBe('done');
    // the read holds the frame's record now: nothing asks again over two whole windows
    await step(2 * RELOAD_MS);
    expect(starts(t.client, t)).toHaveLength(2);
  });

  it('reads again after a new connection round, as missed frames are not replayed', async () => {
    const { t, hub } = await grouped();
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const me = `user:${t.me.id}`;
    // T1 started running while the channel was down: no frame reached the page
    hub.states.set(T1, 'working');
    hub.clock += 10;
    expect(groups()[0]).toEqual([me, 'waiting', 2, true]);
    act(() => {
      applyFrame(t.store, 'hello', {}, t.clock.now);
    });
    await waitFor(() => expect(starts(t.client, t)).toHaveLength(2));
    await waitFor(() =>
      expect(groups().slice(0, 2)).toEqual([
        [me, 'waiting', 1, true],
        [me, 'running', 2, true],
      ]),
    );
  });

  it('puts a task that already has a result into "No agent", the words of its ring', async () => {
    const { t, hub } = await grouped();
    // the hub gives a task whose agent ended its turn with a result the state "noagent" (done/idle)
    hub.states.set(T1, 'noagent');
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const me = `user:${t.me.id}`;
    fireEvent.click(groupToggle(me, 'noagent'));
    expect(groupToggle(me, 'noagent').textContent).toBe('No agent2');
    const row = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(1))!;
    expect(within(row).getByTestId('starts.state').textContent).toBe('No agent');
  });

  it('names what the pull request of a resting task lacks', async () => {
    const { t, hub } = await grouped();
    hub.states.set(T1, 'noagent');
    hub.reasons.set(T1, 'pull_review_missing');
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    fireEvent.click(groupToggle(`user:${t.me.id}`, 'noagent'));
    const row = screen.getAllByTestId('starts.session').find((item) => item.dataset.session === sid(1))!;
    expect(within(row).getByTestId('starts.state').textContent).toBe('Review missing');
  });

  it('counts a task with two main sessions once, both sessions staying rows of its group', async () => {
    const { t, hub } = await grouped();
    // T3 was continued: a second main session of the same task
    hub.sessions.push(node(9, T3, null));
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const me = `user:${t.me.id}`;
    expect(listed().slice(4, 7)).toEqual(['[running]', sid(3), sid(9)]);
    expect(groups()[1]).toEqual([me, 'running', 1, true]);
    expect(screen.getByTestId('starts.head.counts').textContent).toBe('started 5 tasks');
  });

  it('opens and closes a group with its button, the focus staying on it', async () => {
    const { t } = await grouped();
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const me = `user:${t.me.id}`;
    const finished = groupToggle(me, 'finished');
    finished.focus();
    fireEvent.click(finished);
    expect(groupToggle(me, 'finished')).toHaveAttribute('aria-expanded', 'true');
    expect(listed().slice(-2)).toEqual(['[finished]', sid(5)]);
    expect(document.activeElement).toBe(groupToggle(me, 'finished'));
    expect(document.activeElement).toBe(finished);
    fireEvent.click(groupToggle(me, 'waiting'));
    expect(groupToggle(me, 'waiting')).toHaveAttribute('aria-expanded', 'false');
    expect(listed()).toEqual([me, '[waiting]', '[running]', sid(3), '[noagent]', '[finished]', sid(5)]);
    // the last open group ends the card 16 px below its last row; a closed card ends below its head
    const last = nodes().at(-1)!;
    expect(last.className).toContain('rounded-b-xl');
    expect(last.className).toContain('pb-4');
    fireEvent.click(groupToggle(me, 'finished'));
    const end = screen.getAllByTestId('starts.group').at(-1)!;
    expect(end.className).toContain('rounded-b-xl');
    expect(end.className).toContain('pb-2');
  });

  it('keeps what the person opened or closed when the page reads the tree again', async () => {
    const { t, hub } = await setup();
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(0));
    const me = `user:${t.me.id}`;
    // the agent's card opened, the subagents of T1 shown, the person's group "Waiting" closed
    fireEvent.click(within(nodes().at(-1)!).getByTestId('starts.toggle'));
    fireEvent.click(within(nodes()[1]!).getByTestId('starts.toggle'));
    fireEvent.click(groupToggle(me, 'waiting'));
    const before = [me, '[waiting]', `agent:${AGENT}`, '[waiting]', sid(30)];
    expect(listed()).toEqual(before);
    // a new read with another time of the data
    hub.clock += 60;
    const asOf = screen.getByTestId('starts.as-of').textContent;
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() => expect(screen.getByTestId('starts.as-of').textContent).not.toBe(asOf));
    expect(starts(t.client, t)).toHaveLength(2);
    expect(listed()).toEqual(before);
    // T1 runs now, and the tree is read again: T1 stands in "Running", open at first, with its subagents shown as the
    // person chose; the agent's card stays open
    hub.states.set(T1, 'working');
    hub.clock += 60;
    const later = screen.getByTestId('starts.as-of').textContent;
    fireEvent.click(screen.getByTestId('starts.reload'));
    await waitFor(() => expect(screen.getByTestId('starts.as-of').textContent).not.toBe(later));
    expect(listed()).toEqual([me, '[running]', sid(1), sid(2), sid(5), `agent:${AGENT}`, '[waiting]', sid(30)]);
  });

  it('moves a pinned task to the top of its group, the order of the creators as it is', async () => {
    const { t, hub } = await grouped();
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const me = `user:${t.me.id}`;
    expect(listed().slice(0, 4)).toEqual([me, '[waiting]', sid(2), sid(1)]);
    const row = () => nodes().find((item) => item.dataset.key === sid(1))!;
    fireEvent.click(within(row()).getByTestId('starts.row.more'));
    fireEvent.click(within(row()).getByTestId('starts.pin'));
    await waitFor(() => expect(row().dataset.pinned).toBe('true'));
    expect(hub.pins.has(T1)).toBe(true);
    // first in "Waiting" now; the other groups as they were
    expect(listed()).toEqual([me, '[waiting]', sid(1), sid(2), '[running]', sid(3), '[noagent]', '[finished]']);
  });

  it('shows no count of a group or of the head when the read is cut (rule E-58)', async () => {
    const { t, hub } = await grouped();
    hub.more = 3;
    mount(t);
    await waitFor(() => expect(screen.getByTestId('starts.more')).toBeTruthy());
    const me = `user:${t.me.id}`;
    expect(groups()).toEqual([
      [me, 'waiting', null, true],
      [me, 'running', null, true],
      [me, 'noagent', null, false],
      [me, 'finished', null, false],
    ]);
    expect(screen.queryByTestId('starts.started')).toBeNull();
    expect(screen.queryByTestId('starts.head.waiting')).toBeNull();
    expect(screen.queryByTestId('starts.head.running')).toBeNull();
  });

  it('groups the tasks below an orchestrator at the top like those below a person', async () => {
    const { t, hub } = await grouped();
    // T1 and T3 created by the orchestrator whose own task is not listed
    const orchestrator = { kind: 'agent', id: AGENT, session: node(30, '0190f000-0000-7000-8000-000000000109', null) };
    hub.tasks = hub.tasks
      .filter((item) => item.task.task_id === T1 || item.task.task_id === T3)
      .map((item) => ({ ...item, creator: orchestrator }));
    mount(t);
    await waitFor(() => expect(nodes().length).toBeGreaterThan(1));
    const top = `session:${sid(30)}`;
    expect(listed()).toEqual([top, '[waiting]', sid(1), '[running]', sid(3)]);
    const head = () => screen.getAllByTestId('starts.session')[0]!;
    expect(within(head()).getByTestId('starts.head.counts').textContent).toBe('started 2 tasks');
    fireEvent.click(within(head()).getByTestId('starts.toggle'));
    expect(within(head()).getByTestId('starts.head.counts').textContent).toBe(
      'started 2 tasks · 1 waiting · 1 running',
    );
  });
});

describe('the memo of the rows', () => {
  // the items of the windowed list as the page builds them (`sameItem` decides whether a row renders again)
  type Any = Parameters<typeof sameItem>[0];
  const toggle = () => undefined;
  const pin = () => undefined;
  const tree = { kind: 'origin', key: 'user:x', origin: { kind: 'user', id: 'x' }, children: [] } as const;
  // every field of the row types (`satisfies`: a field added to `GroupItem` or `NodeItem` must be named here)
  const group = {
    kind: 'group',
    key: 'group:user:x:waiting',
    group: 'waiting',
    count: 2,
    index: 0,
    open: true,
    last: false,
    onToggle: toggle,
  } as const satisfies Extract<Any, { kind: 'group' }>;
  const counts = { tasks: 3, groups: { waiting: 2, running: 1, noagent: 0, finished: 0 } };
  const item = {
    kind: 'node',
    row: { node: tree, depth: 0 },
    counts,
    org: 'o',
    main: { id: 't', title: 'Title', state: 'waiting', reason: null },
    linked: true,
    label: 'Name',
    unnamed: false,
    pinned: false,
    busy: false,
    onPin: pin,
    first: true,
    last: false,
    open: true,
    onToggle: toggle,
    cut: false,
  } as const satisfies Extract<Any, { kind: 'node' }>;
  const same = (a: object, b: object) => sameItem(a as Any, b as Any);
  /** The fields a list of changes touches, beside `kind`, which tells the two types apart. */
  const touched = (changes: readonly object[]) => [...new Set(changes.flatMap((change) => Object.keys(change)))].sort();
  const fields = (row: object) =>
    Object.keys(row)
      .filter((name) => name !== 'kind')
      .sort();

  it('takes a row of the other kind for another row', () => {
    expect(same(group, item)).toBe(false);
    expect(same(item, group)).toBe(false);
  });

  it('keeps a group row with the same fields and renders it again on a change of each', () => {
    expect(same(group, { ...group })).toBe(true);
    const changes = [
      { key: 'group:user:x:running' },
      { group: 'running' },
      { count: 3 },
      { count: null },
      { index: 1 },
      { open: false },
      { last: true },
      { onToggle: () => undefined },
    ];
    expect(touched(changes)).toEqual(fields(group));
    for (const change of changes) expect(same(group, { ...group, ...change }), JSON.stringify(change)).toBe(false);
  });

  it('keeps a node row with the same fields and renders it again on a change of each', () => {
    // the same figures in another object are the same
    expect(same(item, { ...item, counts: { ...counts, groups: { ...counts.groups } } })).toBe(true);
    expect(same({ ...item, counts: null, main: null }, { ...item, counts: null, main: null })).toBe(true);
    const changes = [
      { row: { node: { ...tree }, depth: 0 } },
      { row: { node: tree, depth: 1 } },
      { counts: null },
      { counts: { ...counts, tasks: 4 } },
      { counts: { ...counts, groups: null } },
      { counts: { ...counts, groups: { ...counts.groups, finished: 1 } } },
      { org: 'p' },
      { main: null },
      { main: { ...item.main, id: 'u' } },
      { main: { ...item.main, title: 'Other' } },
      { main: { ...item.main, state: 'working' } },
      { main: { ...item.main, state: null } },
      { main: { ...item.main, reason: 'pull_draft' } },
      { linked: false },
      { label: 'Other' },
      { unnamed: true },
      { pinned: true },
      { busy: true },
      { onPin: () => undefined },
      { first: false },
      { last: true },
      { open: false },
      { onToggle: () => undefined },
      { cut: true },
    ];
    expect(touched(changes)).toEqual(fields(item));
    for (const change of changes) expect(same(item, { ...item, ...change }), JSON.stringify(change)).toBe(false);
    expect(same({ ...item, counts: { ...counts, groups: null } }, item)).toBe(false);
  });
});

describe('the tab "Sessions" of a task', () => {
  it('shows when each session started and how many it started, and links to the tree of the organization', async () => {
    const { t } = await setup();
    const row = (n: number, parent: number | null, created = at(n)) =>
      sessionRow(t, {
        session_id: sid(n),
        task_id: T1,
        parent_session_id: parent === null ? null : sid(parent),
        depth: parent === null ? 0 : 1,
        created_at: created,
      }) as unknown as SessionRow;
    const rows = [row(3, 1, 'not a time'), row(2, 1), row(1, null)];
    t.client.on(`GET /v1/tasks/${T1}/sessions`, () => ({
      sessions: rows.map((session) => ({ session, usage: null, children: session.session_id === sid(1) ? 2 : 0 })),
      next_before: null,
      total: 3,
    }));
    render(
      wrap(
        t.store,
        t.context,
        <MemoryRouter>
          <SessionsTab orgId={t.org} taskId={T1} />
        </MemoryRouter>,
      ),
    );
    expect(screen.getByTestId('sessions.starts').getAttribute('href')).toBe(`/o/${t.org}/starts`);
    expect(screen.getByTestId('sessions.starts').textContent).toBe('Who started whom in the organization');
    // the hub's number of the sessions each one started, never counted from the rows here
    const started = await screen.findAllByTestId('sessions.started');
    await waitFor(() => expect(started.map((item) => item.dataset.count)).toEqual(['0', '0', '2']));
    // the start as the kit's relative time with the exact time on demand, never milliseconds
    expect(within(started[2]!).getByTestId('sessions.started.time.toggle')).toHaveAttribute(
      'title',
      expect.not.stringMatching(/\.\d{3}/),
    );
    // a malformed time is shown as received
    expect(started[0]!.textContent).toBe('not a time');
    expect(within(started[1]!).getByTestId('sessions.started.time')).toBeInTheDocument();
    // how many subagents a session started: the row's sheet
    const sheet = sessionSheet(screen.getAllByTestId('sessions.node')[2]!);
    expect(within(sheet).getByTestId('sessions.started-count')).toHaveTextContent('Started 2 subagents');
  });

  it('says on a stopped session whether its device failed', async () => {
    const { t } = await setup();
    const row = (n: number, state: string, reason: string | null) =>
      sessionRow(t, {
        session_id: sid(n),
        task_id: T1,
        parent_session_id: n === 1 ? null : sid(1),
        depth: n === 1 ? 0 : 1,
        created_at: at(n),
        state,
        state_reason: reason,
      }) as unknown as SessionRow;
    const rows = [row(1, 'working', null), row(2, 'stopped', 'device_failed'), row(3, 'stopped', null)];
    for (const item of rows) putSession(t.store, item, [], t.clock.now);
    render(
      wrap(
        t.store,
        t.context,
        <MemoryRouter>
          <SessionsTab orgId={t.org} taskId={T1} />
        </MemoryRouter>,
      ),
    );
    const nodes = screen.getAllByTestId('sessions.node');
    expect(nodes).toHaveLength(3);
    // the row's sheet says it
    const failed = nodes.map((node) => {
      const said = within(sessionSheet(node)).queryByTestId('sessions.device-failed') !== null;
      closeSessionSheet();
      return said;
    });
    expect(failed).toEqual([false, true, false]);
  });
});
