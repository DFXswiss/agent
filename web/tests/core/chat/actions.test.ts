// Chat actions against the scriptable client of the task world: loading task and chat events, sending prompts with
// a kept sealed event for retries, session control, closing the task; the session detail load.
import { describe, expect, it, vi } from 'vitest';
import {
  CHAT_KINDS,
  chatList,
  closeTask,
  controlSession,
  loadChat,
  loadEarlierChat,
  openChat,
  sendPrompt,
} from '../../../src/core/chat/actions';
import type { PlatformConfig } from '../../../src/core/config/check';
import { PR_FIX_INSTRUCTION } from '../../../src/core/chat/fixInstruction';
import { setConfig } from '../../../src/core/store/slices/config';
import { NEWEST } from '../../../src/core/net/pages';
import { isShown, noteSkipped, refreshShown } from '../../../src/core/store/focus';
import { selectPages } from '../../../src/core/tasks/pages';
import { HubError } from '../../../src/core/net/signedFetch';
import { keepPrompt, setLoad } from '../../../src/core/store/slices/chat';
import { putExpiredBefore } from '../../../src/core/store/slices/operations';
import { loadSession } from '../../../src/core/store/slices/sessions';
import { sessionRow, taskRow, taskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const SESSION = '0190f000-0000-7000-8000-0000000000a1';

describe('loadChat', () => {
  it('loads the task with its sessions and pulls the chat events of the task once', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: taskRow(t),
      sessions: [{ session: sessionRow(t), transitions: [] }],
    }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
    const row = await loadChat(t.context, TASK);
    expect(row!.task_id).toBe(TASK);
    expect(t.store.getState().chat.loads[TASK]).toEqual({ status: 'ready', code: null });
    const pull = new URL(t.client.of(`GET /v1/scopes/${t.wg}/events`)[0]!.target, 'https://h');
    expect(pull.searchParams.get('task')).toBe(TASK);
    expect(pull.searchParams.get('kinds')).toBe(CHAT_KINDS.join(','));
    expect(pull.searchParams.get('before')).toBe(String(NEWEST));
    await loadChat(t.context, TASK);
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(1);
    // a bulk event of the task skipped meanwhile makes the next open read the newest page again
    noteSkipped(t.store, TASK, null);
    await loadChat(t.context, TASK);
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(2);
  });

  it('names the chat kind of a feature only to a hub that has it on (ADR-1088)', async () => {
    const t = await taskWorld();
    const on = { features: { auto_fix_conflicts: true } } as unknown as PlatformConfig;
    setConfig(t.store, on);
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
    await loadChat(t.context, TASK);
    const pull = new URL(t.client.of(`GET /v1/scopes/${t.wg}/events`)[0]!.target, 'https://h');
    expect(pull.searchParams.get('kinds')).toBe([...CHAT_KINDS, PR_FIX_INSTRUCTION].join(','));
    expect(chatList(t.org, t.wg, TASK, SESSION, on).query).toEqual({
      kinds: [...CHAT_KINDS, PR_FIX_INSTRUCTION],
      task: TASK,
      session: SESSION,
    });
  });

  it('records the code of a failed newest page', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('rate_limited', 429);
    });
    expect(await loadChat(t.context, TASK)).toBeNull();
    expect(t.store.getState().chat.loads[TASK]).toEqual({ status: 'error', code: 'rate_limited' });
  });

  it('opens a chat view: shown for the reader, newest page, again after resync, earlier pages on demand', async () => {
    const t = await taskWorld();
    const targets: string[] = [];
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
      targets.push(target);
      return { events: [], next_before: target.includes(`before=${NEWEST}`) ? 50 : null, head: 60 };
    });
    const list = chatList(t.org, t.wg, TASK, SESSION);
    expect(list.query).toEqual({ kinds: CHAT_KINDS, task: TASK, session: SESSION });
    expect(chatList(t.org, t.wg, TASK).query).toEqual({ kinds: CHAT_KINDS, task: TASK });
    const close = openChat(t.context, list);
    expect(isShown(t.store, TASK, null)).toBe(true);
    expect(isShown(t.store, null, SESSION)).toBe(true);
    await vi.waitFor(() => expect(selectPages(list)(t.store.getState()).before).toBe(50));
    await loadEarlierChat(t.context, list);
    expect(selectPages(list)(t.store.getState()).before).toBeNull();
    refreshShown(t.store);
    await vi.waitFor(() => expect(targets).toHaveLength(3));
    close();
    expect(isShown(t.store, TASK, SESSION)).toBe(false);
    const taskOnly = openChat(t.context, { org: t.org, scope: t.wg, query: {} });
    taskOnly();
  });

  it('records the code of a failed load', async () => {
    const t = await taskWorld();
    expect(await loadChat(t.context, TASK)).toBeNull();
    expect(t.store.getState().chat.loads[TASK]).toEqual({ status: 'error', code: 'not_found' });
  });

  it('writes no load state after a sign-out, at any step of the load', async () => {
    const t = await taskWorld();
    let signedOut = null as ReturnType<typeof t.store.getState> | null;
    const signOut = () => {
      t.store.reset();
      signedOut = t.store.getState();
    };
    // while the task is read: the row comes back, nothing is written and nothing more is read
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      signOut();
      return { task: taskRow(t), sessions: [] };
    });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
    expect((await loadChat(t.context, TASK))!.task_id).toBe(TASK);
    expect(t.store.getState()).toBe(signedOut);
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(0);
    // a failure after a sign-out records no error
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      signOut();
      throw new HubError('unavailable', 503);
    });
    expect(await loadChat(t.context, TASK)).toBeNull();
    expect(t.store.getState()).toBe(signedOut);
    // while the newest page is read: no `ready`
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      signOut();
      return { events: [], next_before: null, head: 0 };
    });
    expect((await loadChat(t.context, TASK))!.task_id).toBe(TASK);
    expect(t.store.getState().chat.loads[TASK]).toBeUndefined();
  });

  it('changes the load state only when it differs', async () => {
    const t = await taskWorld();
    setLoad(t.store, TASK, 'loading');
    const state = t.store.getState().chat;
    setLoad(t.store, TASK, 'loading');
    expect(t.store.getState().chat).toBe(state);
    keepPrompt(t.store, TASK, null);
    expect(t.store.getState().chat).toBe(state);
  });
});

describe('sendPrompt', () => {
  it('sends a sealed prompt and forgets it after success', async () => {
    const t = await taskWorld();
    const bodies: unknown[] = [];
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, (body) => {
      bodies.push(body);
      return { scope_seq: 4, session_id: SESSION };
    });
    expect(await sendPrompt(t.context, taskRow(t), 'Next step')).toBe(SESSION);
    expect(t.store.getState().chat.kept).toEqual({});
    expect(t.ingested).toHaveLength(1);
    expect(bodies).toHaveLength(1);
  });

  it('re-sends the identical event after a retryable failure, a new one for another text or refusal', async () => {
    const t = await taskWorld();
    const events: unknown[] = [];
    let fail: HubError | null = new HubError('unavailable', 503);
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, (body) => {
      events.push((body as { event: unknown }).event);
      if (fail !== null) throw fail;
      return { scope_seq: 4, session_id: SESSION };
    });
    const row = taskRow(t);
    await expect(sendPrompt(t.context, row, 'Again')).rejects.toMatchObject({ code: 'unavailable' });
    expect(t.store.getState().chat.kept[TASK]!.text).toBe('Again');
    fail = new HubError('rate_limited', 429);
    await expect(sendPrompt(t.context, row, 'Again')).rejects.toMatchObject({ code: 'rate_limited' });
    expect(events[1]).toBe(events[0]);
    fail = new HubError('forbidden', 403);
    await expect(sendPrompt(t.context, row, 'Changed')).rejects.toMatchObject({ code: 'forbidden' });
    expect(events[2]).not.toBe(events[0]);
    expect(t.store.getState().chat.kept).toEqual({});
    fail = null;
    await sendPrompt(t.context, row, 'Changed');
    expect(events[3]).not.toBe(events[2]);
  });

  it('re-sends the identical event only for the same text and the same files (ADR-109)', async () => {
    const t = await taskWorld();
    const events: unknown[] = [];
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, (body) => {
      events.push((body as { event: unknown }).event);
      throw new HubError('unavailable', 503);
    });
    const row = taskRow(t);
    const ref = {
      object: '0190f000-0000-7000-8000-00000000f001',
      name: 'a.png',
      type: 'image/png',
      bytes: 1,
      epoch: 1,
      salt: 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8',
      digest: 'ICEiIyQlJicoKSorLC0uLzAxMjM0NTY3ODk6Ozw9Pj8',
    };
    await expect(sendPrompt(t.context, row, 'Look', [ref])).rejects.toMatchObject({ code: 'unavailable' });
    expect(t.store.getState().chat.kept[TASK]!.attachments).toEqual([ref.object]);
    await expect(sendPrompt(t.context, row, 'Look', [ref])).rejects.toMatchObject({ code: 'unavailable' });
    expect(events[1]).toBe(events[0]);
    await expect(sendPrompt(t.context, row, 'Look')).rejects.toMatchObject({ code: 'unavailable' });
    expect(events[2]).not.toBe(events[1]);
    expect(t.store.getState().chat.kept[TASK]!.attachments).toEqual([]);
  });
});

describe('controls', () => {
  it('posts interrupt and stop, closes the task and stores the closed row', async () => {
    const t = await taskWorld();
    const bodies: unknown[] = [];
    t.client.on(`POST /v1/sessions/${SESSION}/control`, (body) => {
      bodies.push(body);
      return {};
    });
    await controlSession(t.context, SESSION, 'interrupt');
    await controlSession(t.context, SESSION, 'stop');
    expect(bodies).toEqual([{ action: 'interrupt' }, { action: 'stop' }]);
    const closed = taskRow(t, { state: 'closed', closed_at: '2026-11-21T12:00:05.000Z' });
    t.client.on(`POST /v1/tasks/${TASK}/close`, () => ({ task: closed }));
    await closeTask(t.context, TASK);
    expect(t.store.getState().tasks.tasks[TASK]!.state).toBe('closed');
    t.client.on(`POST /v1/tasks/${TASK}/close`, () => ({ task: null }));
    await expect(closeTask(t.context, TASK)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('stores no closed row when the person signed out while the hub closed the task', async () => {
    const t = await taskWorld();
    const closed = taskRow(t, { state: 'closed', closed_at: '2026-11-21T12:00:05.000Z' });
    let signedOut = null as ReturnType<typeof t.store.getState> | null;
    t.client.on(`POST /v1/tasks/${TASK}/close`, () => {
      t.store.reset();
      signedOut = t.store.getState();
      return { task: closed };
    });
    await expect(closeTask(t.context, TASK)).resolves.toBeUndefined();
    expect(t.store.getState()).toBe(signedOut);
    expect(t.store.getState().tasks.tasks[TASK]).toBeUndefined();
  });
});

describe('loadSession', () => {
  it('keeps the time before which the records of the session and of its task are gone (ADR-3022)', async () => {
    const t = await taskWorld();
    const times = { task: '2026-11-07T12:00:00.000Z', session: '2026-11-08T12:00:00.000Z' };
    t.client.on(`GET /v1/sessions/${SESSION}`, () => ({
      session: sessionRow(t),
      contents_expired_before: times.session,
    }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: taskRow(t),
      sessions: [],
      contents_expired_before: times.task,
    }));
    await loadSession(t.context, SESSION);
    const kept = () => t.store.getState().operations.expiredBefore;
    expect(kept()).toEqual({ [TASK]: times.task, [SESSION]: times.session });
    // null, an older hub without the field and an earlier time take nothing back: what is removed never returns
    t.client.on(`GET /v1/sessions/${SESSION}`, () => ({ session: sessionRow(t), contents_expired_before: null }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
    await loadSession(t.context, SESSION);
    expect(kept()).toEqual({ [TASK]: times.task, [SESSION]: times.session });
    putExpiredBefore(t.store, TASK, '2026-11-01T12:00:00.000Z');
    expect(kept()[TASK]).toBe(times.task);
    putExpiredBefore(t.store, TASK, times.session);
    expect(kept()[TASK]).toBe(times.session);
  });

  it('stores the session, loads its task and keeps the child IDs', async () => {
    const t = await taskWorld();
    const transition = { seq: 1, state: 'working', reason: null, at: 'x', received_at: 'y' };
    t.client.on(`GET /v1/sessions/${SESSION}`, () => ({
      session: sessionRow(t),
      transitions: [transition, { bad: true }],
      children: ['c1', 3],
    }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
    const row = await loadSession(t.context, SESSION);
    expect(row!.session_id).toBe(SESSION);
    // an answer without `subscriptions` (an older hub) keeps none (ADR-103 section 5)
    expect(t.store.getState().sessions.details[SESSION]).toEqual({
      status: 'ready',
      code: null,
      children: ['c1'],
      subscriptions: null,
    });
    expect(t.store.getState().tasks.sessions[SESSION]!.transitions).toEqual([transition]);
    expect(t.store.getState().tasks.tasks[TASK]).toBeDefined();
    // a second answer without lists keeps the session and has no children; an odd one fails
    t.client.on(`GET /v1/sessions/${SESSION}`, () => ({ session: sessionRow(t) }));
    await loadSession(t.context, SESSION);
    expect(t.store.getState().sessions.details[SESSION]!.children).toEqual([]);
    t.client.on(`GET /v1/sessions/${SESSION}`, () => ({ session: null }));
    expect(await loadSession(t.context, SESSION)).toBeNull();
    expect(t.store.getState().sessions.details[SESSION]).toEqual({
      status: 'error',
      code: 'unavailable',
      children: [],
      subscriptions: null,
    });
    expect(await loadSession(t.context, 'unknown')).toBeNull();
    expect(t.store.getState().sessions.details.unknown!.code).toBe('not_found');
  });

  it('writes no session after a sign-out during the request (KOR-11)', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/sessions/${SESSION}`, () => {
      t.store.reset();
      return { session: sessionRow(t), transitions: [], children: [] };
    });
    expect((await loadSession(t.context, SESSION))!.session_id).toBe(SESSION);
    expect(t.store.getState().tasks.sessions).toEqual({});
    expect(t.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(0);
  });

  it('writes no detail after a sign-out during the task’s load or a failed request', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/sessions/${SESSION}`, () => ({ session: sessionRow(t), transitions: [], children: ['c1'] }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      // a sign-out while the session's task is loaded
      t.store.reset();
      return { task: taskRow(t), sessions: [] };
    });
    expect((await loadSession(t.context, SESSION))!.session_id).toBe(SESSION);
    expect(t.store.getState().sessions.details).toEqual({});
    t.client.on(`GET /v1/sessions/${SESSION}`, () => {
      // a sign-out while the session is read, then the hub refuses
      t.store.reset();
      throw new HubError('forbidden', 403);
    });
    expect(await loadSession(t.context, SESSION)).toBeNull();
    expect(t.store.getState().sessions.details).toEqual({});
  });
});
