// The reads and writes of work logs, watchers, mentions and the notification preferences against a scripted hub
// (ADR-906 section 9; WM-17): exact requests, the hub's answers in their form, the sealed note under the workgroup key
// with the log's ID as its `ref`, the notes of shown logs older than the newest page read by their ID (bounded), a
// change applied in place, and nothing written after a sign-out.
import { describe, expect, it } from 'vitest';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openCheckedEvent } from '../../../src/core/log/events';
import { epochKey, WG } from '../../../src/core/log/state';
import { setProfile } from '../../../src/core/store/slices/me';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { sendErrorCode } from '../../../src/core/tasks/send';
import { NEWEST, PAGE_MAX } from '../../../src/core/net/pages';
import { savePreference, selectPreferences, preferenceOn } from '../../../src/core/work/preferences';
import { addWatcher, loadWatchers, postMentions } from '../../../src/core/work/watchers';
import {
  applyLogChange,
  loadNotes,
  loadWorkLogs,
  logWork,
  NOTE_REFS_MAX,
  rowTime,
  voidWorkLog,
  type WorkLog,
  writeNote,
} from '../../../src/core/work/worklogs';
import { putSealed, sealed } from './fixtures';
import { taskRow, type TaskWorld, taskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const ME = '0190f000-0000-7000-8000-0000000000a1';
const time = { original: 28800, remaining: 21600, spent: 3600 };

const log = (id: string, over: Partial<WorkLog> = {}): WorkLog => ({
  worklog_id: id,
  user_id: ME,
  started_at: '2026-12-14T08:00:00.000Z',
  seconds: 3600,
  created_at: '2026-12-14T10:00:00.000Z',
  created_by: ME,
  voided_at: null,
  voided_by: null,
  replaces_id: null,
  ...over,
});

const id = (n: number) => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`;

async function rejects(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return sendErrorCode(error);
  }
  throw new Error('resolved');
}

async function world(): Promise<{ t: TaskWorld; row: TaskRow }> {
  const t = await taskWorld();
  const row = taskRow(t, { task_id: TASK }) as TaskRow;
  return { t, row };
}

describe('the log of work and its sealed note', () => {
  it('sends the log with its ID, puts the hub time into the store, and seals the note with the log ID as ref', async () => {
    const { t, row } = await world();
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => ({
      worklog: log((body as { worklog_id: string }).worklog_id, { seconds: 5400 }),
      time: { ...time, spent: 9000 },
    }));
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 7 }] }));
    const answer = await logWork(
      t.context,
      row,
      {
        startedAt: Date.parse('2026-12-14T08:00:00.000Z'),
        seconds: 5400,
        note: '  Fixed it  ',
        adjust: 'set',
        remaining: 0,
      },
      id(1),
    );
    expect(answer).toMatchObject({ noted: true, time: { spent: 9000 }, log: { worklog_id: id(1), seconds: 5400 } });
    expect(t.client.of(`POST /v1/tasks/${TASK}/worklogs`)[0]!.body).toEqual({
      worklog_id: id(1),
      started_at: '2026-12-14T08:00:00.000Z',
      seconds: 5400,
      adjust: 'set',
      remaining_seconds: 0,
    });
    expect(rowTime(t.store.getState().tasks.tasks[TASK]!)).toEqual({ ...time, spent: 9000 });
    const { event } = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!;
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    const { checked, plaintext } = await openCheckedEvent(event, t.world.log!, key);
    expect(checked.header).toMatchObject({ kind: 'task.worklog', scope: WG, wg: t.wg, task: TASK, ref: id(1) });
    expect(JSON.parse(fromUtf8(plaintext))).toEqual({ note: 'Fixed it' });
    expect(t.ingested.map((item) => [item.scope, item.items[0]!.scope_seq])).toEqual([[t.wg, 7]]);
  });

  it('keeps the log when its note could not be stored, and names the replaced log and the person of an edit', async () => {
    const { t, row } = await world();
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => ({
      worklog: log((body as { worklog_id: string }).worklog_id),
      time,
    }));
    t.client.on('POST /v1/events', () => ({ results: [] }));
    const answer = await logWork(
      t.context,
      row,
      { startedAt: 0, seconds: 3600, note: 'kept apart', adjust: 'leave', replaces: id(9), userId: ME },
      id(2),
    );
    expect(answer.noted).toBe(false);
    expect(t.client.of(`POST /v1/tasks/${TASK}/worklogs`)[0]!.body).toMatchObject({
      adjust: 'leave',
      replaces_id: id(9),
      user_id: ME,
    });
    expect(await rejects(writeNote(t.context, row, id(2), 'x'))).toBe('unavailable');
  });

  it('refuses an answer out of its form, and writes nothing into the store after a sign-out', async () => {
    const { t, row } = await world();
    for (const bad of [null, { worklog: { worklog_id: id(3) }, time }, { worklog: log(id(3)), time: null }]) {
      t.client.on(`POST /v1/tasks/${TASK}/worklogs`, () => bad);
      expect(
        await rejects(logWork(t.context, row, { startedAt: 0, seconds: 60, note: '', adjust: 'auto' }, id(3))),
      ).toBe('unavailable');
    }
    t.client.on('POST /v1/events', () => null);
    expect(await rejects(writeNote(t.context, row, id(3), 'x'))).toBe('unavailable');
    t.client.on(`POST /v1/tasks/${TASK}/worklogs/${id(4)}/void`, () => {
      t.store.reset();
      return { worklog: log(id(4), { voided_at: '2026-12-14T11:00:00.000Z', voided_by: ME }), time };
    });
    const voided = await voidWorkLog(t.context, row, id(4), 600);
    expect(voided.log!.voided_at).toBe('2026-12-14T11:00:00.000Z');
    expect(t.client.of(`POST /v1/tasks/${TASK}/worklogs/${id(4)}/void`)[0]!.body).toEqual({ remaining_seconds: 600 });
    expect(t.store.getState().tasks.tasks[TASK]).toBeUndefined();
  });

  it('writes the note after a sign-out to the hub but not into the next person store', async () => {
    const { t, row } = await world();
    t.client.on('POST /v1/events', () => {
      t.store.reset();
      return { results: [{ id: 'x', scope_id: t.wg, scope_seq: 3 }] };
    });
    await writeNote(t.context, row, id(5), 'late');
    expect(t.ingested).toEqual([]);
  });

  it('reads a page of the logs by the cursor and refuses an answer out of form', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, (_body, target) =>
      target.includes('before=') ? { worklogs: [] } : { worklogs: [log(id(1))], next_before: 'c1', time },
    );
    expect(await loadWorkLogs(t.context, TASK, null, 5)).toEqual({ logs: [log(id(1))], next: 'c1', time });
    expect(await rejects(loadWorkLogs(t.context, TASK, 'c1', 5))).toBe('unavailable');
    expect(t.client.of(`GET /v1/tasks/${TASK}/worklogs`).map((call) => call.target.split('?')[1])).toEqual([
      'limit=5',
      'limit=5&before=c1',
    ]);
  });
});

describe('the notes of the shown logs', () => {
  const queriesOf = (t: TaskWorld) =>
    t.client
      .of(`GET /v1/scopes/${t.wg}/events`)
      .map((call) => Object.fromEntries(new URLSearchParams(call.target.split('?')[1])));

  it('reads the newest page once, then every shown log without a note by its ID, NOTE_REFS_MAX side by side', async () => {
    const { t } = await world();
    // more than 1000 note events: the newest page (the hub's bound) holds the note of the first log only, and older
    // notes exist; 44 more logs are shown, all of them older than that page
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) =>
      target.includes('ref=')
        ? { events: [], next_before: null, head: 0 }
        : { events: [], next_before: 500, head: 1200 },
    );
    putSealed(t.store, t.wg, [{ ...sealed(t.wg, 1, 'task.worklog', id(100), { note: 'newest' }) }]);
    const shown = Array.from({ length: 45 }, (_, n) => id(100 + n));
    let inFlight = 0;
    let most = 0;
    const read = t.client.routes.get(`GET /v1/scopes/${t.wg}/events`)!;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, async (body, target) => {
      inFlight += 1;
      most = Math.max(most, inFlight);
      await Promise.resolve();
      inFlight -= 1;
      return read(body, target);
    });
    const known = await loadNotes(t.context, t.org, t.wg, TASK, shown, null);
    const queries = queriesOf(t);
    expect(queries[0]).toMatchObject({ kinds: 'task.worklog', task: TASK, limit: String(PAGE_MAX) });
    expect(queries[0]!.ref).toBeUndefined();
    // every shown log without a note is read by its ID - none left out - in batches of NOTE_REFS_MAX
    expect(queries.slice(1).map((query) => [query.ref, query.limit])).toEqual(shown.slice(1).map((ref) => [ref, '1']));
    expect(most).toBe(NOTE_REFS_MAX);
    expect(known).toEqual({ complete: false, ids: new Set(shown) });
    expect(NEWEST).toBeGreaterThan(0);
    // a change later (a new log, a row that came into view): only the logs not known are read, never the newest page
    const later = await loadNotes(t.context, t.org, t.wg, TASK, [id(99), ...shown, id(200)], known);
    expect(
      queriesOf(t)
        .slice(1 + 44)
        .map((query) => query.ref),
    ).toEqual([id(99), id(200)]);
    expect(later!.ids.has(id(200))).toBe(true);
  });

  it('reads nothing by ID where the first page held every note of the task, also for logs known later', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 3 }));
    const known = await loadNotes(t.context, t.org, t.wg, TASK, [id(1), id(2), id(3)], null);
    expect(known).toEqual({ complete: true, ids: new Set([id(1), id(2), id(3)]) });
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(1);
    const later = await loadNotes(t.context, t.org, t.wg, TASK, [id(4), id(1)], known);
    expect(later).toEqual({ complete: true, ids: new Set([id(1), id(2), id(3), id(4)]) });
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(1);
  });

  it('stops after a sign-out, also between the reads by ID, and answers what was known before', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      t.store.reset();
      return { events: [], next_before: null, head: 0 };
    });
    expect(await loadNotes(t.context, t.org, t.wg, TASK, [id(1), id(2)], null)).toBeNull();
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(1);
    const second = await world();
    second.t.client.on(`GET /v1/scopes/${second.t.wg}/events`, (_body, target) => {
      if (!target.includes('ref=')) return { events: [], next_before: 500, head: 900 };
      second.t.store.reset();
      return { events: [], next_before: null, head: 0 };
    });
    // the reads by ID go side by side: each answer after the sign-out writes nothing
    const before = { complete: false, ids: new Set([id(9)]) };
    expect(await loadNotes(second.t.context, second.t.org, second.t.wg, TASK, [id(1), id(2)], before)).toBe(before);
    expect(second.t.client.of(`GET /v1/scopes/${second.t.wg}/events`)).toHaveLength(2);
  });
});

describe('a change applied in place', () => {
  it('replaces the answered log, puts a new one first and voids the log it replaces, the rest as it was', () => {
    const page = Array.from({ length: 250 }, (_, n) => log(id(n)));
    const voided = log(id(240), { voided_at: '2026-12-14T11:00:00.000Z', voided_by: ME });
    const after = applyLogChange(page, voided);
    expect(after).toHaveLength(250);
    expect(after[240]).toBe(voided);
    expect(after.filter((item) => item.voided_at !== null)).toEqual([voided]);
    const correction = log(id(999), { replaces_id: id(245), created_at: '2026-12-15T09:00:00.000Z' });
    const corrected = applyLogChange(after, correction);
    expect(corrected).toHaveLength(251);
    expect(corrected[0]).toBe(correction);
    expect(corrected[246]).toEqual({ ...page[245], voided_at: '2026-12-15T09:00:00.000Z', voided_by: ME });
    // oldest first, a new log is the last one, and an answered one stays in its place
    expect(applyLogChange(page, correction, true).at(-1)).toBe(correction);
    expect(applyLogChange(page, voided, true)[240]).toBe(voided);
    // a log voided before keeps its own void
    expect(applyLogChange([voided], log(id(7), { replaces_id: id(240) }))[1]).toBe(voided);
  });
});

describe('watchers and mentions at the hub', () => {
  it('adds a watcher, reads a page by the cursor, and refuses answers out of form', async () => {
    const { t } = await world();
    t.client.on(`POST /v1/tasks/${TASK}/watchers`, (body) => ({
      task_id: TASK,
      user_id: (body as { user_id: string }).user_id,
      watching: true,
    }));
    await addWatcher(t.context, TASK, ME);
    expect(t.client.of(`POST /v1/tasks/${TASK}/watchers`)[0]!.body).toEqual({ user_id: ME });
    t.client.on(`POST /v1/tasks/${TASK}/watchers`, () => ({ task_id: TASK, user_id: id(1), watching: true }));
    expect(await rejects(addWatcher(t.context, TASK, ME))).toBe('unavailable');
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null }));
    expect(await rejects(loadWatchers(t.context, TASK, 'c2', 200))).toBe('unavailable');
    expect(t.client.of(`GET /v1/tasks/${TASK}/watchers`)[0]!.target.split('?')[1]).toBe('limit=200&before=c2');
    t.client.on(`POST /v1/tasks/${TASK}/mentions`, () => ({ mentioned: [ME] }));
    expect(await rejects(postMentions(t.context, TASK, id(3), [ME]))).toBe('unavailable');
  });
});

describe('the notification preferences', () => {
  it('reads the hub settings right before, sends only the changed key with them, and shows the hub answer', async () => {
    const { t } = await world();
    // this tab's copy is stale: another tab chose another model meanwhile
    setProfile(t.store, {
      ...t.store.getState().me.profile,
      settings: { model_access: 'auto', model_id: null, locale: 'en', work_notifications: { mentioned: true } },
    });
    t.client.on('GET /v1/me', () => ({
      settings: { model_access: 'platform', model_id: 'm-2', locale: 'de', work_notifications: { mentioned: true } },
    }));
    t.client.on('PUT /v1/me/settings', () => ({
      model_access: 'platform',
      model_id: 'm-2',
      locale: 'de',
      work_notifications: { mentioned: false, assigned: true },
    }));
    await savePreference(t.context, 'mentioned', false);
    expect(t.client.of('PUT /v1/me/settings')[0]!.body).toEqual({
      model_access: 'platform',
      model_id: 'm-2',
      locale: 'de',
      work_notifications: { mentioned: false },
    });
    const preferences = selectPreferences(t.store.getState())!;
    expect([preferenceOn(preferences, 'mentioned'), preferenceOn(preferences, 'due')]).toEqual([false, true]);
  });

  it('writes nothing when the read fails or is out of form, and refuses an answer without the value sent', async () => {
    const { t } = await world();
    for (const me of [null, { settings: { model_access: 'auto', model_id: 3, locale: 'en' } }]) {
      t.client.on('GET /v1/me', () => me);
      expect(await rejects(savePreference(t.context, 'due', false))).toBe('unavailable');
    }
    expect(t.client.of('PUT /v1/me/settings')).toHaveLength(0);
    t.client.on('GET /v1/me', () => ({ settings: { model_access: 'auto', model_id: null, locale: 'en' } }));
    for (const answer of [null, { work_notifications: null }, { work_notifications: { due: true } }]) {
      t.client.on('PUT /v1/me/settings', () => answer);
      expect(await rejects(savePreference(t.context, 'due', false))).toBe('unavailable');
    }
    // after a sign-out the answer enters no store
    t.client.on('PUT /v1/me/settings', () => {
      t.store.reset();
      return { work_notifications: { due: false } };
    });
    await savePreference(t.context, 'due', false);
    expect(selectPreferences(t.store.getState())).toBeNull();
    setProfile(t.store, { settings: { work_notifications: { due: 'no' } } });
    expect(selectPreferences(t.store.getState())).toBeNull();
  });
});
