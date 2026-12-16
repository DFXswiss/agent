// The placeholders of removed events (the owner's decision of 2026-12-15, ADR-111 addendum 2026-12-15 on event contents): the answer of
// `GET /v1/scopes/{scope}/removed-events` is parsed strictly, read into the slice `removed` when a chat opens and
// again with every refresh (a failed read drops the task's placeholders, so the chat shows its events without them),
// only down to the chat's floor, and for the range "Earlier" adds (ADR-086 section 1: never every page in a loop),
// and each placeholder stands in the timeline where its event stood – also in
// its session's chat, never in another's – as the neutral row „Eintrag entfernt (Aufräumen 2026-12)“.
import { describe, expect, it, vi } from 'vitest';
import { chatList, loadEarlierChat, openChat } from '../../../src/core/chat/actions';
import {
  loadRemoved,
  loadRemovedBelow,
  nextBefore,
  parseRemoved,
  type RemovedEntry,
} from '../../../src/core/chat/removed';
import { refreshShown } from '../../../src/core/store/focus';
import { buildTimeline, REMOVED_KIND, removedItem, selectTimeline } from '../../../src/core/chat/timeline';
import type { SessionNode } from '../../../src/core/sessions/tree';
import { createI18n } from '../../../src/core/i18n';
import { createStore } from '../../../src/core/store';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { setRemoved } from '../../../src/core/store/slices/removed';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import type { TasksContext } from '../../../src/core/tasks/pull';

const WG = 'wg';
const TASK = 'task-1';
const MAIN = 'main-1';

const task: TaskRow = {
  task_id: TASK,
  org_id: 'org',
  wg_id: WG,
  owner_id: 'u1',
  state: 'working',
  state_reason: null,
  created_at: '2026-11-21T12:00:00.000Z',
  state_at: '2026-11-21T12:00:00.000Z',
  last_activity_at: '2026-11-21T12:00:00.000Z',
  closed_at: null,
  main_session_id: MAIN,
  title_event_id: null,
};

function event(seq: number, kind = 'session.output'): EventEntry {
  const header = {
    id: `id-${seq}`,
    kind,
    task: TASK,
    session: MAIN,
    author: 'd1',
    ts: `2026-11-21T12:00:0${seq}.000Z`,
  };
  return {
    org: 'org',
    scopeId: WG,
    scopeSeq: seq,
    receivedAt: '2026-11-21T12:00:09.000Z',
    event: { header },
    status: 'verified',
    code: null,
    header,
    body: { text: `t${seq}` },
  };
}

const placeholder = (seq: number, session: string | null = MAIN): RemovedEntry => ({
  scopeSeq: seq,
  kind: 'workvm.run',
  ts: `2026-11-21T12:00:0${seq}.000Z`,
  session,
  reason: 'cleanup-2026-12',
});

const wire = (seq: number, overrides: Record<string, unknown> = {}) => ({
  scope_seq: seq,
  kind: 'workvm.run',
  ts: `2026-11-21T12:00:0${seq}.000Z`,
  task: TASK,
  session: MAIN,
  author: 'd1',
  received_at: '2026-11-21T12:00:09.000Z',
  removed_at: '2026-12-16T08:00:00.000Z',
  reason: 'cleanup-2026-12',
  ...overrides,
});

describe('removed events', () => {
  it('parses the placeholders of the answer and leaves out what is none', () => {
    expect(parseRemoved({ removed: [wire(2), wire(3, { session: null })], next_before: null })).toEqual([
      placeholder(2),
      placeholder(3, null),
    ]);
    expect(parseRemoved({ removed: [wire(0), wire(2, { kind: 7 }), wire(2, { session: 1 }), 'x'] })).toEqual([]);
    expect(parseRemoved(null)).toEqual([]);
    expect(parseRemoved({ removed: 'x' })).toEqual([]);
  });

  it('stands where the removed event stood, as a neutral row', () => {
    const scope = { entries: new Map([1, 3].map((seq) => [seq, event(seq)])) };
    const items = buildTimeline({ task, sessions: {}, scope, removed: [placeholder(2)] });
    expect(items.map((item) => [item.key, item.kind, item.source])).toEqual([
      ['e1', 'session.output', 'event'],
      ['r2', REMOVED_KIND, 'removed'],
      ['e3', 'session.output', 'event'],
    ]);
    expect(items[1]!.body).toEqual({ kind: 'workvm.run', reason: 'cleanup-2026-12' });
    // the session chat shows its own placeholders only; below the chat's floor none
    expect(
      buildTimeline({
        task,
        sessions: {},
        scope,
        session: MAIN,
        removed: [placeholder(2), placeholder(4, 'other')],
      }).map((item) => item.key),
    ).toEqual(['e1', 'r2', 'e3']);
    expect(
      buildTimeline({ task, sessions: {}, scope, floor: 3, removed: [placeholder(2)] }).map((item) => item.key),
    ).toEqual(['e3']);
  });

  it('is read into the store once per chat and joins the selected timeline', async () => {
    const store = createStore();
    putTasks(store, [task]);
    putEvents(store, WG, [event(1), event(3)]);
    const select = selectTimeline(WG, TASK);
    expect(select(store.getState()).map((item) => item.key)).toEqual(['e1', 'e3']);
    const request = vi.fn().mockResolvedValue({ removed: [wire(2)], next_before: null });
    const context = { store, client: { request } } as unknown as TasksContext;
    await loadRemoved(context, WG, TASK);
    expect(request).toHaveBeenCalledWith('GET', `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000`);
    expect(store.getState().removed.byTask[TASK]).toEqual([placeholder(2)]);
    expect(select(store.getState()).map((item) => item.key)).toEqual(['e1', 'r2', 'e3']);
    // a hub without the route: nothing changes
    const failing = { store, client: { request: vi.fn().mockRejectedValue(new Error('not_found')) } };
    setRemoved(store, 'task-2', []);
    await loadRemoved(failing as unknown as TasksContext, WG, 'task-3');
    expect(store.getState().removed.byTask['task-3']).toBeUndefined();
  });

  it('follows next_before over every page, newest first', async () => {
    const store = createStore();
    const pages: Record<string, unknown> = {
      '': { removed: [wire(9), wire(8)], next_before: 8 },
      '8': { removed: [wire(5), wire(4)], next_before: 4 },
      '4': { removed: [wire(2)], next_before: null },
    };
    const request = vi.fn((_method: string, path: string) => {
      const before = new URL(path, 'https://hub').searchParams.get('before') ?? '';
      return Promise.resolve(pages[before]);
    });
    await loadRemoved({ store, client: { request } } as unknown as TasksContext, WG, TASK);
    expect(request.mock.calls.map((call) => call[1])).toEqual([
      `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000`,
      `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000&before=8`,
      `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000&before=4`,
    ]);
    expect(store.getState().removed.byTask[TASK]!.map((entry) => entry.scopeSeq)).toEqual([9, 8, 5, 4, 2]);
  });

  it('reads only down to the chat floor and stops once the next page lies below it', async () => {
    const store = createStore();
    const pages: Record<string, unknown> = {
      '': { removed: [wire(9), wire(8)], next_before: 8 },
      '8': { removed: [wire(5), wire(4)], next_before: 4 },
      '4': { removed: [wire(2)], next_before: null },
    };
    const request = vi.fn((_method: string, path: string) => {
      const before = new URL(path, 'https://hub').searchParams.get('before') ?? '';
      return Promise.resolve(pages[before]);
    });
    await loadRemoved({ store, client: { request } } as unknown as TasksContext, WG, TASK, 5);
    expect(request.mock.calls.map((call) => call[1])).toEqual([
      `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000`,
      `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000&before=8`,
    ]);
    expect(store.getState().removed.byTask[TASK]!.map((entry) => entry.scopeSeq)).toEqual([9, 8, 5]);
    // a floor at the page's next_before: nothing older is shown, so no further page
    request.mockClear();
    await loadRemoved({ store, client: { request } } as unknown as TasksContext, WG, TASK, 8);
    expect(request).toHaveBeenCalledTimes(1);
    expect(store.getState().removed.byTask[TASK]!.map((entry) => entry.scopeSeq)).toEqual([9, 8]);
  });

  it('adds the range "Earlier" opens below the old floor', async () => {
    const store = createStore();
    const request = vi.fn().mockResolvedValue({ removed: [wire(4), wire(2)], next_before: 2 });
    const context = { store, client: { request } } as unknown as TasksContext;
    setRemoved(store, TASK, [placeholder(9)]);
    await loadRemovedBelow(context, WG, TASK, 5, 3);
    expect(request.mock.calls.map((call) => call[1])).toEqual([
      `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000&before=5`,
    ]);
    expect(store.getState().removed.byTask[TASK]!.map((entry) => entry.scopeSeq)).toEqual([9, 4]);
    // a floor that did not go down reads nothing
    await loadRemovedBelow(context, WG, TASK, 3, 3);
    expect(request).toHaveBeenCalledTimes(1);
    // without an entry of the task the whole shown range is read
    request.mockResolvedValueOnce({ removed: [wire(8), wire(2)], next_before: null });
    await loadRemovedBelow(context, WG, 'task-2', 5, 0);
    expect(request.mock.calls[1]![1]).toBe(`/v1/scopes/${WG}/removed-events?task=task-2&limit=1000`);
    expect(store.getState().removed.byTask['task-2']!.map((entry) => entry.scopeSeq)).toEqual([8, 2]);
  });

  it('runs the reads of a task one after another: a read for a higher floor keeps the range added below it', async () => {
    const store = createStore();
    let answerFirst!: (answer: unknown) => void;
    const first = new Promise((resolve) => {
      answerFirst = resolve;
    });
    const request = vi.fn((_method: string, path: string) =>
      path.includes('before=50') ? Promise.resolve({ removed: [wire(40), wire(7)], next_before: null }) : first,
    );
    const context = { store, client: { request } } as unknown as TasksContext;
    setRemoved(store, TASK, [placeholder(60)]);
    // the chat's refresh reads at floor 50; while that read waits, "Earlier" lowers the floor to 0
    const refresh = loadRemoved(context, WG, TASK, 50);
    const earlier = loadRemovedBelow(context, WG, TASK, 50, 0);
    await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(1));
    await new Promise((resolve) => setTimeout(resolve, 0));
    // the range below 50 waits for the read at floor 50
    expect(request).toHaveBeenCalledTimes(1);
    answerFirst({ removed: [wire(60), wire(55)], next_before: null });
    await Promise.all([refresh, earlier]);
    expect(request.mock.calls.map((call) => call[1])).toEqual([
      `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000`,
      `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000&before=50`,
    ]);
    // every placeholder of the shown range (floor 0) is there
    expect(store.getState().removed.byTask[TASK]!.map((entry) => entry.scopeSeq)).toEqual([60, 55, 40, 7]);
  });

  it('skips a read that waited in the queue across a sign-out: no request, no write', async () => {
    const store = createStore();
    let answerFirst!: (answer: unknown) => void;
    const first = new Promise((resolve) => {
      answerFirst = resolve;
    });
    const request = vi.fn(() => first);
    const context = { store, client: { request } } as unknown as TasksContext;
    setRemoved(store, TASK, [placeholder(60)]);
    const opened = loadRemoved(context, WG, TASK, 50);
    const earlier = loadRemovedBelow(context, WG, TASK, 50, 0);
    const again = loadRemoved(context, WG, TASK, 0);
    await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(1));
    // the sign-out comes while the first read runs and the other two wait in the queue
    store.reset();
    answerFirst({ removed: [wire(60), wire(55)], next_before: null });
    await Promise.all([opened, earlier, again]);
    expect(request).toHaveBeenCalledTimes(1);
    expect(store.getState().removed.byTask[TASK]).toBeUndefined();
  });

  it('drops the entry when the added range fails, and writes nothing over a dropped entry or a sign-out', async () => {
    const store = createStore();
    setRemoved(store, TASK, [placeholder(9)]);
    const failing = vi.fn().mockRejectedValue(new Error('unavailable'));
    await loadRemovedBelow({ store, client: { request: failing } } as unknown as TasksContext, WG, TASK, 5, 0);
    expect(store.getState().removed.byTask[TASK]).toBeUndefined();
    // a refresh failed while the range was read: the range alone does not stand for the task
    setRemoved(store, TASK, [placeholder(9)]);
    const dropping = vi.fn(() => {
      store.update('removed', () => ({ byTask: {} }));
      return Promise.resolve({ removed: [wire(4)], next_before: null });
    });
    await loadRemovedBelow({ store, client: { request: dropping } } as unknown as TasksContext, WG, TASK, 5, 0);
    expect(store.getState().removed.byTask[TASK]).toBeUndefined();
    // a sign-out while the range was read, and a sign-out before it failed
    setRemoved(store, TASK, [placeholder(9)]);
    const signOut = vi.fn(() => {
      store.reset();
      setRemoved(store, TASK, [placeholder(7)]);
      return Promise.resolve({ removed: [wire(4)], next_before: null });
    });
    await loadRemovedBelow({ store, client: { request: signOut } } as unknown as TasksContext, WG, TASK, 5, 0);
    expect(store.getState().removed.byTask[TASK]).toEqual([placeholder(7)]);
    const signOutFailing = vi.fn(() => {
      store.reset();
      setRemoved(store, TASK, [placeholder(6)]);
      return Promise.reject(new Error('unavailable'));
    });
    setRemoved(store, TASK, [placeholder(9)]);
    await loadRemovedBelow({ store, client: { request: signOutFailing } } as unknown as TasksContext, WG, TASK, 5, 0);
    expect(store.getState().removed.byTask[TASK]).toEqual([placeholder(6)]);
  });

  it('reads the placeholders of the chat after its newest page, at its floor, and the range of "Earlier"', async () => {
    const store = createStore();
    putTasks(store, [task]);
    let eventPages = 0;
    const removedCalls: string[] = [];
    const request = vi.fn((_method: string, path: string) => {
      if (!path.includes('/removed-events')) {
        eventPages += 1;
        return Promise.resolve({ events: [], next_before: eventPages === 1 ? 50 : null, next_after: null, head: 60 });
      }
      removedCalls.push(path);
      const before = new URL(path, 'https://hub').searchParams.get('before');
      const pages: Record<string, unknown> = {
        '': { removed: [wire(60), wire(55)], next_before: 55 },
        '55': { removed: [wire(52), wire(40)], next_before: 40 },
        '50': { removed: [wire(40), wire(7)], next_before: null },
      };
      return Promise.resolve(pages[before ?? '']);
    });
    const ingest = vi.fn().mockResolvedValue(undefined);
    const context = { store, client: { request }, ingest } as unknown as TasksContext;
    const list = chatList('org', WG, TASK);
    const release = openChat(context, list);
    await vi.waitFor(() => expect(store.getState().removed.byTask[TASK]).toBeDefined());
    // the newest page's floor is 50: the second page reaches below it, so no third page is read
    expect(removedCalls).toEqual([
      `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000`,
      `/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000&before=55`,
    ]);
    expect(store.getState().removed.byTask[TASK]!.map((entry) => entry.scopeSeq)).toEqual([60, 55, 52]);
    // "Earlier" lowers the floor to 0 (nothing older): the range below 50 is read and added
    await loadEarlierChat(context, list);
    expect(removedCalls[2]).toBe(`/v1/scopes/${WG}/removed-events?task=${TASK}&limit=1000&before=50`);
    expect(store.getState().removed.byTask[TASK]!.map((entry) => entry.scopeSeq)).toEqual([60, 55, 52, 40, 7]);
    release();
    // "Earlier" of a list without a task reads no placeholders
    const calls = removedCalls.length;
    await loadEarlierChat(context, { org: 'org', scope: WG, query: { kinds: ['prompt'] } });
    expect(removedCalls).toHaveLength(calls);
  });

  it('stops at a next_before that does not go back, and keeps nothing when a later page fails', async () => {
    expect(nextBefore({ next_before: 7 }, null)).toBe(7);
    expect(nextBefore({ next_before: 7 }, 7)).toBeNull();
    expect(nextBefore({ next_before: 9 }, 7)).toBeNull();
    expect(nextBefore({ next_before: 0 }, null)).toBeNull();
    expect(nextBefore({ next_before: 'x' }, null)).toBeNull();
    expect(nextBefore(null, null)).toBeNull();
    const store = createStore();
    const stuck = vi.fn().mockResolvedValue({ removed: [wire(3)], next_before: 3 });
    await loadRemoved({ store, client: { request: stuck } } as unknown as TasksContext, WG, TASK);
    expect(stuck).toHaveBeenCalledTimes(2);
    expect(store.getState().removed.byTask[TASK]!.map((entry) => entry.scopeSeq)).toEqual([3, 3]);
    const failing = vi
      .fn()
      .mockResolvedValueOnce({ removed: [wire(9)], next_before: 9 })
      .mockRejectedValueOnce(new Error('unavailable'));
    await loadRemoved({ store, client: { request: failing } } as unknown as TasksContext, WG, 'task-2');
    expect(store.getState().removed.byTask['task-2']).toBeUndefined();
  });

  it('keeps nothing when the store was reset (sign-out) while a page was read', async () => {
    const store = createStore();
    const request = vi.fn(() => {
      store.reset();
      return Promise.resolve({ removed: [wire(2)], next_before: null });
    });
    await loadRemoved({ store, client: { request } } as unknown as TasksContext, WG, TASK);
    expect(request).toHaveBeenCalledTimes(1);
    expect(store.getState().removed.byTask[TASK]).toBeUndefined();
  });

  it('reads the placeholders again with every refresh of the chat and drops them when a read fails', async () => {
    const store = createStore();
    putTasks(store, [task]);
    const answers: unknown[] = [
      { removed: [wire(2)], next_before: null },
      { removed: [wire(5), wire(2)], next_before: null },
      new Error('unavailable'),
    ];
    const removedCalls: string[] = [];
    const request = vi.fn((_method: string, path: string) => {
      if (!path.includes('/removed-events'))
        return Promise.resolve({ events: [], next_before: null, next_after: null, head: 0 });
      removedCalls.push(path);
      const answer = answers.shift();
      return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer);
    });
    const context = { store, client: { request } } as unknown as TasksContext;
    const release = openChat(context, chatList('org', WG, TASK));
    await vi.waitFor(() => expect(store.getState().removed.byTask[TASK]).toEqual([placeholder(2)]));
    // the live channel's resync: the chat reads its newest events and its placeholders again
    refreshShown(store);
    await vi.waitFor(() =>
      expect(store.getState().removed.byTask[TASK]!.map((entry) => entry.scopeSeq)).toEqual([5, 2]),
    );
    // a refresh whose read fails keeps no old copy
    refreshShown(store);
    await vi.waitFor(() => expect(store.getState().removed.byTask[TASK]).toBeUndefined());
    expect(removedCalls).toHaveLength(3);
    release();
    // a chat of no task (a list without `task`) reads no placeholders
    const before = request.mock.calls.length;
    const other = openChat(context, { org: 'org', scope: WG, query: { kinds: ['prompt'] } });
    await vi.waitFor(() => expect(request.mock.calls.length).toBeGreaterThan(before));
    expect(removedCalls).toHaveLength(3);
    other();
  });

  it('names no session for a placeholder without one, and the node of a subagent session', () => {
    const child = { depth: 1, path: [1] } as unknown as SessionNode;
    const main = { depth: 0, path: [] } as unknown as SessionNode;
    const nodes = new Map<string, SessionNode>([
      ['child-1', child],
      [MAIN, main],
    ]);
    const none = removedItem(placeholder(3, null), nodes);
    expect([none.sessionId, none.subagent]).toEqual([null, null]);
    const sub = removedItem(placeholder(4, 'child-1'), nodes);
    expect(sub.sessionId).toBe('child-1');
    expect(sub.subagent).toBe(child);
    // the main session is no subagent; an unknown session neither
    expect(removedItem(placeholder(5, MAIN), nodes).subagent).toBeNull();
    expect(removedItem(placeholder(6, 'gone'), nodes).subagent).toBeNull();
    // in the task chat a placeholder without a session stands in its place too
    const scope = { entries: new Map([1, 7].map((seq) => [seq, event(seq)])) };
    expect(
      buildTimeline({ task, sessions: {}, scope, removed: [placeholder(3, null)] }).map((item) => item.key),
    ).toEqual(['e1', 'r3', 'e7']);
  });

  it('neither clears nor writes when the store was reset before a page failed', async () => {
    const store = createStore();
    const request = vi.fn(() => {
      store.reset();
      // what the next sign-in wrote meanwhile stays untouched
      setRemoved(store, TASK, [placeholder(7)]);
      return Promise.reject(new Error('unavailable'));
    });
    await loadRemoved({ store, client: { request } } as unknown as TasksContext, WG, TASK);
    expect(store.getState().removed.byTask[TASK]).toEqual([placeholder(7)]);
  });

  it('names the placeholder in both languages', () => {
    expect(createI18n('de').t('task.chat.removed')).toBe('Eintrag entfernt (Aufräumen 2026-12)');
    expect(createI18n('en').t('task.chat.removed')).toBe('Entry removed (cleanup 2026-12)');
  });
});
