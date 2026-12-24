// U-WEB-ui-tasks (captured tasks, E-41, ADR-107): the hub fields of a row (also from an older hub), the sealed fields
// from the newest `task.meta` carrying each, the form checks, capture (`POST /v1/tasks` with `task.meta` only) and its
// answer checks, the field changes (`PUT …/fields`), a new `task.meta` with the full set, "Start agent", the people of
// the org and the topics (`topic.profile`: read, pulled, created).
import { queuedKeys } from '../../../src/core/tasks/queue';
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, ORG, type OrgState, WG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { blockOrg } from '../../../src/core/store/slices/orgs';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { sendErrorCode } from '../../../src/core/tasks/send';
import {
  assignablePeople,
  changedFields,
  createTopic,
  editMeta,
  EMPTY_META,
  keepUnchanged,
  loadTopics,
  metaBody,
  metaChanged,
  prepareCapture,
  putFields,
  readMeta,
  selectMeta,
  selectMetaLocked,
  selectTopics,
  sendCapture,
  startAgent,
  startPrompt,
  taskAssignee,
  taskStatus,
  taskTopic,
  taskUrgency,
  topicName,
  writeMeta,
} from '../../../src/core/tasks/tickets';
import { actor } from '../log/world';
import { taskRow, type TaskWorld, taskWorld } from './world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const TOPIC = '0190f000-0000-7000-8000-0000000000c1';

async function rejects(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return sendErrorCode(error);
  }
  throw new Error('expected a rejection');
}

const row = (t: TaskWorld, overrides: Record<string, unknown> = {}) =>
  taskRow(t, { state: 'idle', main_session_id: null, ...overrides }) as TaskRow;

function entry(
  t: TaskWorld,
  scope: string,
  seq: number,
  header: Record<string, unknown>,
  body: unknown,
  status: EventEntry['status'] = 'verified',
): EventEntry {
  return {
    org: t.org,
    scopeId: scope,
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `e${seq}` } },
    status,
    code: status === 'verified' ? null : 'signature_invalid',
    header: status === 'verified' ? { id: `e${seq}`, author: t.me.id, ...header } : null,
    body: status === 'verified' ? body : null,
  };
}

const INPUT = { title: '  Look at invoices ', description: ' Before Friday ', githubOrg: 'DFXswiss', githubRepo: '' };

describe('the hub fields of a row', () => {
  it('reads the hub fields, and derives them for an older hub', async () => {
    const t = await taskWorld();
    const full = row(t, { status: 'todo', urgency: 'high', assignee_id: t.ada.id, topic_id: TOPIC });
    expect([taskStatus(full), taskUrgency(full), taskAssignee(full), taskTopic(full)]).toEqual([
      'todo',
      'high',
      t.ada.id,
      TOPIC,
    ]);
    const old = row(t, { state: 'working', urgency: 'whatever' });
    expect([taskStatus(old), taskUrgency(old), taskAssignee(old), taskTopic(old)]).toEqual([
      'inProgress',
      'normal',
      null,
      null,
    ]);
    expect(taskStatus(row(t, { state: 'closed', status: 'bogus' }))).toBe('completed');
  });

  it('lists only the changed hub fields', async () => {
    const t = await taskWorld();
    const base = row(t, { status: 'todo', urgency: 'normal', assignee_id: null, topic_id: TOPIC });
    const same = { status: 'todo', urgency: 'normal', assignee_id: null, topic_id: TOPIC } as const;
    expect(changedFields(base, same)).toEqual({});
    expect(
      changedFields(base, { status: 'completed', urgency: 'urgent', assignee_id: t.ada.id, topic_id: null }),
    ).toEqual({ status: 'completed', urgency: 'urgent', assignee_id: t.ada.id, topic_id: null });
  });
});

describe('the sealed fields', () => {
  it('takes each field from the newest verified task.meta that carries it', async () => {
    const t = await taskWorld();
    expect(selectMeta(t.wg, TASK)(t.store.getState())).toBeNull();
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 1, { kind: 'task.meta', task: TASK }, { title: 'First', description: 'Desc', github_org: 'acme' }),
      entry(t, t.wg, 2, { kind: 'prompt', task: TASK }, { text: 'x' }),
      // a device's task.set_title writes only the title
      entry(t, t.wg, 3, { kind: 'task.meta', task: TASK }, { title: 'Renamed', github_repo: 7 }),
      entry(t, t.wg, 4, { kind: 'task.meta', task: TASK }, null, 'unverifiable'),
      entry(t, t.wg, 5, { kind: 'task.meta', task: 'other' }, 'not a body'),
    ]);
    expect(selectMeta(t.wg, TASK)(t.store.getState())).toEqual({
      title: 'Renamed',
      description: 'Desc',
      github_org: 'acme',
      github_repo: '',
    });
    expect(selectMeta(t.wg, 'other')(t.store.getState())).toEqual(EMPTY_META);
    expect(selectMeta(t.wg, 'unknown')(t.store.getState())).toBeNull();
  });

  it('checks and trims the form input', () => {
    expect(metaBody(INPUT)).toEqual({
      title: 'Look at invoices',
      description: 'Before Friday',
      github_org: 'DFXswiss',
      github_repo: '',
    });
    expect(metaBody({ ...INPUT, githubRepo: 'dfxswiss/agent' }).github_repo).toBe('dfxswiss/agent');
    expect(metaBody({ ...INPUT, githubOrg: '', githubRepo: 'acme/web' }).github_repo).toBe('acme/web');
    const invalid = [
      { title: '  ' },
      { title: 'x'.repeat(121) },
      { title: 'two\nlines' },
      { description: 'x'.repeat(4097) },
      { githubOrg: '-bad' },
      { githubRepo: 'no-slash' },
      { githubRepo: 'other/agent' },
    ];
    for (const change of invalid) expect(() => metaBody({ ...INPUT, ...change })).toThrow('request_invalid');
  });

  it('trims and counts as the agent tool: strip() and code points', () => {
    // U+0085 is white space to strip(), U+FEFF is not (JavaScript's trim() does the opposite)
    expect(metaBody({ ...INPUT, title: '\u0085Title\u0085', description: '\uFEFFText\u0085' })).toMatchObject({
      title: 'Title',
      description: '\uFEFFText',
    });
    expect(metaBody({ ...INPUT, title: '\uFEFF' }).title).toBe('\uFEFF');
    expect(() => metaBody({ ...INPUT, title: '\u0085' })).toThrow('request_invalid');
    // a title of 120 characters beyond U+FFFF (240 UTF-16 code units) is valid, 121 are not
    expect(metaBody({ ...INPUT, title: '😀'.repeat(120) }).title).toBe('😀'.repeat(120));
    expect(() => metaBody({ ...INPUT, title: '😀'.repeat(121) })).toThrow('request_invalid');
    expect(metaBody({ ...INPUT, description: '😀'.repeat(4096) }).description).toHaveLength(8192);
    expect(() => metaBody({ ...INPUT, description: '😀'.repeat(4097) })).toThrow('request_invalid');
    expect(startPrompt({ title: 'Title', description: '\u0085' })).toBe('Title');
    expect(startPrompt({ title: 'Title', description: '\uFEFF' })).toBe('Title\n\n\uFEFF');
  });

  it('compares sealed fields and builds the start prompt', () => {
    expect(metaChanged(EMPTY_META, { ...EMPTY_META })).toBe(false);
    expect(metaChanged(EMPTY_META, { ...EMPTY_META, github_repo: 'a/b' })).toBe(true);
    expect(startPrompt({ title: 'Title', description: '  ' })).toBe('Title');
    expect(startPrompt({ title: 'Title', description: ' Text \n' })).toBe('Title\n\nText');
  });
});

describe('capture', () => {
  it('seals the task.meta only, with the optional hub fields', async () => {
    const t = await taskWorld();
    const prepared = await prepareCapture(t.context, {
      org: t.org,
      wg: t.wg,
      meta: INPUT,
      urgency: 'high',
      assigneeId: t.ada.id,
      topicId: TOPIC,
    });
    expect(prepared.body).toMatchObject({
      task_id: prepared.taskId,
      wg_id: t.wg,
      urgency: 'high',
      assignee_id: t.ada.id,
      topic_id: TOPIC,
    });
    expect(prepared.body.events).toHaveLength(1);
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    const event = prepared.body.events[0] as { header: Record<string, unknown> };
    expect(event.header).toMatchObject({ kind: 'task.meta', task: prepared.taskId, scope_id: t.wg });
    const sig = b64uDecode(t.me.identity.public().sig);
    // a capture leaves the empty fields out
    expect(JSON.parse(fromUtf8(await openEvent(key, event, sig)))).toEqual({
      title: 'Look at invoices',
      description: 'Before Friday',
      github_org: 'DFXswiss',
    });
    const plain = await prepareCapture(t.context, { org: t.org, wg: t.wg, meta: INPUT, assigneeId: null });
    expect(Object.keys(plain.body).sort()).toEqual(['events', 'task_id', 'wg_id']);
  });

  it('refuses without rights, a usable log or valid input', async () => {
    const t = await taskWorld();
    const input = { org: t.org, wg: t.wg, meta: INPUT };
    expect(await rejects(prepareCapture(t.context, { ...input, wg: 'unknown' }))).toBe('forbidden');
    expect(await rejects(prepareCapture(t.context, { ...input, urgency: 'soon' as never }))).toBe('request_invalid');
    expect(await rejects(prepareCapture(t.context, { ...input, meta: { ...INPUT, title: '' } }))).toBe(
      'request_invalid',
    );
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    expect(await rejects(prepareCapture(t.context, input))).toBe('log_empty');
    blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: 3 });
    expect(await rejects(prepareCapture(t.context, input))).toBe('log_fork');
    t.store.update('me', (me) => ({ ...me, userId: null }));
    expect(await rejects(prepareCapture(t.context, input))).toBe('unauthorized');
  });

  it('sends the capture, stores the row and reads the own event', async () => {
    const t = await taskWorld();
    const prepared = await prepareCapture(t.context, { org: t.org, wg: t.wg, meta: INPUT });
    const answer = (session: unknown, events: unknown, task = row(t, { task_id: prepared.taskId })) => {
      t.client.on('POST /v1/tasks', () => ({ task, session, events }));
    };
    answer(null, [
      { id: 'x', scope_id: t.wg, scope_seq: 7 },
      { id: 'y', scope_id: t.wg, scope_seq: 8 },
    ]);
    const sent = await sendCapture(t.context, prepared);
    expect(sent.task_id).toBe(prepared.taskId);
    expect(t.store.getState().tasks.tasks[prepared.taskId]).toEqual(sent);
    expect(t.ingested).toEqual([
      { org: t.org, scope: t.wg, items: [{ scope_seq: 7, received_at: null, event: prepared.body.events[0] }] },
    ]);
    expect(t.client.of('POST /v1/tasks')[0]!.body).toBe(prepared.body);
    // answers without usable event results are stored without reading
    answer(null, 'none');
    await sendCapture(t.context, prepared);
    answer(null, [null, { id: 'x', scope_id: 'other', scope_seq: 1 }]);
    await sendCapture(t.context, prepared);
    expect(t.ingested).toHaveLength(1);
    // malformed answers
    answer({ session_id: 's' }, []);
    expect(await rejects(sendCapture(t.context, prepared))).toBe('unavailable');
    answer(null, [], row(t, { task_id: 'another' }));
    expect(await rejects(sendCapture(t.context, prepared))).toBe('unavailable');
    t.client.on('POST /v1/tasks', () => ({ task: { task_id: prepared.taskId }, session: null }));
    expect(await rejects(sendCapture(t.context, prepared))).toBe('unavailable');
    t.client.on('POST /v1/tasks', () => 'nothing');
    expect(await rejects(sendCapture(t.context, prepared))).toBe('unavailable');
  });

  it('writes neither the row nor the own event into the store when the hub answers after a sign-out', async () => {
    const t = await taskWorld();
    const prepared = await prepareCapture(t.context, { org: t.org, wg: t.wg, meta: INPUT });
    const task = row(t, { task_id: prepared.taskId });
    t.client.on('POST /v1/tasks', () => {
      // a sign-out while the capture runs
      t.store.reset();
      return { task, session: null, events: [{ id: 'x', scope_id: t.wg, scope_seq: 7 }] };
    });
    expect(await sendCapture(t.context, prepared)).toEqual(task);
    expect(t.store.getState().tasks.tasks[prepared.taskId]).toBeUndefined();
    expect(t.ingested).toEqual([]);
  });
});

describe('edit', () => {
  it('puts the changed hub fields and stores the answer', async () => {
    const t = await taskWorld();
    const task = row(t, { status: 'todo' });
    expect(await putFields(t.context, task, {})).toBe(task);
    expect(t.client.calls).toEqual([]);
    const changed = row(t, { status: 'completed', state: 'closed', state_at: '2026-11-21T12:00:01.000Z' });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => ({ task: changed }));
    expect(await putFields(t.context, task, { status: 'completed', assignee_id: null })).toEqual(changed);
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ status: 'completed', assignee_id: null });
    expect(t.store.getState().tasks.tasks[TASK]).toEqual(changed);
    for (const bad of ['x', { task: { task_id: TASK } }, { task: row(t, { task_id: 'other' }) }]) {
      t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => bad);
      expect(await rejects(putFields(t.context, task, { urgency: 'low' }))).toBe('unavailable');
    }
  });

  it('writes nothing into the store when the hub answers after a sign-out', async () => {
    const t = await taskWorld();
    const task = row(t, { status: 'todo' });
    const changed = row(t, { status: 'completed', state: 'closed', state_at: '2026-11-21T12:00:01.000Z' });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      // a sign-out while the write runs
      t.store.reset();
      return { task: changed };
    });
    expect(await putFields(t.context, task, { status: 'completed' })).toEqual(changed);
    expect(t.store.getState().tasks.tasks[TASK]).toBeUndefined();
  });

  it('writes the full set of the sealed fields as a new task.meta and reloads the row', async () => {
    const t = await taskWorld();
    const task = row(t);
    t.client
      .on('POST /v1/events', () => ({ results: [{ id: 'm', scope_id: t.wg, scope_seq: 12 }] }))
      .on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
    expect(await writeMeta(t.context, task, { ...INPUT, githubOrg: '' })).toBe(12);
    const event = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    // an edit writes every field, "" clears
    expect(JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))))).toEqual({
      title: 'Look at invoices',
      description: 'Before Friday',
      github_org: '',
      github_repo: '',
    });
    expect(t.ingested.at(-1)).toEqual({
      org: t.org,
      scope: t.wg,
      items: [{ scope_seq: 12, received_at: null, event }],
    });
    expect(t.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(1);
    // a failed reload is not an error of the write
    t.client.on(`GET /v1/tasks/${TASK}`, () => 'broken');
    expect(await writeMeta(t.context, task, INPUT)).toBe(12);
    for (const bad of ['x', { results: [] }, { results: [{ scope_id: 'other', scope_seq: 1 }] }, { results: 'x' }]) {
      t.client.on('POST /v1/events', () => bad);
      expect(await rejects(writeMeta(t.context, task, INPUT))).toBe('unavailable');
    }
    expect(await rejects(writeMeta(t.context, row(t, { wg_id: 'unknown' }), INPUT))).toBe('forbidden');
  });

  it('neither reads its own task.meta nor reloads the row when the hub answers after a sign-out', async () => {
    const t = await taskWorld();
    const task = row(t);
    t.client
      .on('POST /v1/events', () => {
        // a sign-out while the task.meta is written
        t.store.reset();
        return { results: [{ id: 'm', scope_id: t.wg, scope_seq: 12 }] };
      })
      .on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
    expect(await writeMeta(t.context, task, INPUT)).toBe(12);
    expect(t.ingested).toEqual([]);
    expect(t.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(0);
    expect(t.store.getState().tasks.tasks[TASK]).toBeUndefined();
  });

  it('enters no page read after a sign-out and builds no edit on it (unauthorized)', async () => {
    const t = await taskWorld();
    const task = row(t);
    t.client
      .on(`GET /v1/scopes/${t.wg}/events`, () => {
        // a sign-out while the page is read
        t.store.reset();
        return { events: [{ scope_seq: 8, received_at: null, event: { header: { id: 'x' } } }], next_before: null };
      })
      .on('POST /v1/events', () => ({ results: [{ id: 'm', scope_id: t.wg, scope_seq: 12 }] }));
    expect(await rejects(readMeta(t.context, task))).toBe('unauthorized');
    expect(t.ingested).toEqual([]);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('builds no edit on the store when a sign-out comes while the last page enters it (unauthorized)', async () => {
    const t = await taskWorld();
    const task = row(t);
    let pages = 0;
    t.client
      .on(`GET /v1/scopes/${t.wg}/events`, () => {
        pages += 1;
        return { events: [], next_before: pages === 1 ? 9 : null };
      })
      .on('POST /v1/events', () => ({ results: [{ id: 'm', scope_id: t.wg, scope_seq: 12 }] }));
    t.context.ingest
      .mockImplementationOnce(async () => undefined)
      .mockImplementationOnce(async () => {
        // a sign-out while the second page enters the store
        t.store.reset();
      });
    expect(await rejects(readMeta(t.context, task))).toBe('unauthorized');
    expect(pages).toBe(2);
    expect(t.context.ingest).toHaveBeenCalledTimes(2);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('refuses with unauthorized, not as locked, when a sign-out comes while a page with a task.meta enters the store', async () => {
    const t = await taskWorld();
    const task = row(t);
    t.client
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({
        events: [{ scope_seq: 8, received_at: null, event: { header: { id: 'x' } } }],
        next_before: null,
      }))
      .on('POST /v1/events', () => ({ results: [{ id: 'm', scope_id: t.wg, scope_seq: 12 }] }));
    t.context.ingest.mockImplementationOnce(async () => {
      // a sign-out while the page enters the store: its newest event is not settled in the next person's store
      t.store.reset();
    });
    expect(await rejects(readMeta(t.context, task))).toBe('unauthorized');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it("reads the task's own task.meta until every field is named, then writes over the fields it read", async () => {
    const t = await taskWorld();
    const task = row(t);
    const targets: string[] = [];
    t.client
      .on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
        targets.push(target);
        return { events: [], next_before: targets.length < 3 ? 10 - targets.length : null };
      })
      .on('POST /v1/events', () => ({ results: [{ id: 'm', scope_id: t.wg, scope_seq: 12 }] }))
      .on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
    // a capture without the repository, then a device's title: the repository is never named, so the read goes to the
    // start (three pages); a broken body names nothing
    putEvents(t.store, t.wg, [
      entry(
        t,
        t.wg,
        1,
        { kind: 'task.meta', task: TASK },
        { title: 'Old', description: 'Keep me', github_org: 'acme' },
      ),
      entry(t, t.wg, 2, { kind: 'task.meta', task: TASK }, { title: 'Newer' }),
      entry(t, t.wg, 3, { kind: 'task.meta', task: TASK }, 'broken'),
    ]);
    expect(await readMeta(t.context, task)).toEqual({
      title: 'Newer',
      description: 'Keep me',
      github_org: 'acme',
      github_repo: '',
    });
    expect(targets).toHaveLength(3);
    expect(targets[0]).toContain(`task=${TASK}`);
    expect(targets[0]).toContain('kinds=task.meta');
    // every field named: one page is enough; the edit keeps the description it read
    putEvents(t.store, t.wg, [entry(t, t.wg, 4, { kind: 'task.meta', task: TASK }, { github_repo: 'acme/web' })]);
    targets.length = 0;
    expect(
      await editMeta(t.context, task, (meta) => ({
        title: 'Renamed',
        description: meta.description,
        githubOrg: meta.github_org,
        githubRepo: meta.github_repo,
      })),
    ).toBe(12);
    expect(targets).toHaveLength(1);
    const event = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    expect(JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))))).toEqual({
      title: 'Renamed',
      description: 'Keep me',
      github_org: 'acme',
      github_repo: 'acme/web',
    });
    // nothing changed: nothing written
    expect(
      await editMeta(t.context, task, (meta) => ({
        title: meta.title,
        description: meta.description,
        githubOrg: meta.github_org,
        githubRepo: meta.github_repo,
      })),
    ).toBeNull();
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    // two quick edits of one task: the second reads after the first was written
    const posted: number[] = [];
    const edit = (title: string) =>
      editMeta(t.context, task, (meta) => {
        posted.push(t.client.of('POST /v1/events').length);
        return { title, description: meta.description, githubOrg: meta.github_org, githubRepo: meta.github_repo };
      });
    await Promise.all([edit('One'), edit('Two')]);
    expect(posted).toEqual([1, 2]);
    expect(queuedKeys(t.store)).toBe(0);
  });

  it('starts from the empty fields of a task without task.meta, and writes nothing over unknown fields', async () => {
    const t = await taskWorld();
    const task = row(t);
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    const rename = (meta: { title: string; description: string; github_org: string; github_repo: string }) => ({
      title: 'Renamed',
      description: meta.description,
      githubOrg: meta.github_org,
      githubRepo: meta.github_repo,
    });
    // the read fails: nothing is written
    expect(await rejects(editMeta(t.context, task, rename))).toBe('unavailable');
    // no task.meta at all: the empty fields
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    expect(await readMeta(t.context, task)).toBe(EMPTY_META);
    expect(selectMetaLocked(task)(t.store.getState())).toBe(false);
    // the newest task.meta is locked: its fields are unknown
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 1, { kind: 'task.meta', task: TASK }, { title: 'Old', description: 'D' }),
      { ...entry(t, t.wg, 2, {}, null, 'locked'), header: { id: 'e2', kind: 'task.meta', task: TASK } },
    ]);
    expect(selectMetaLocked(task)(t.store.getState())).toBe(true);
    expect(await rejects(editMeta(t.context, task, rename))).toBe('meta_locked');
    expect(await rejects(editMeta(t.context, row(t, { wg_id: 'unknown' }), rename))).toBe('forbidden');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    expect(selectMetaLocked(row(t, { wg_id: 'unknown' }))(t.store.getState())).toBe(false);
  });

  it('refuses to build on a newest task.meta that did not verify (meta_locked)', async () => {
    const t = await taskWorld();
    const task = row(t);
    t.client
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({
        events: [{ scope_seq: 8, received_at: null, event: { header: { id: 'x' } } }],
        next_before: 3,
      }))
      .on('POST /v1/events', () => ({ results: [{ id: 'm', scope_id: t.wg, scope_seq: 12 }] }));
    // an older verified task.meta names every field, the newest one read from the hub failed its verification
    putEvents(t.store, t.wg, [
      entry(
        t,
        t.wg,
        2,
        { kind: 'task.meta', task: TASK },
        { title: 'Old', description: 'D', github_org: '', github_repo: '' },
      ),
      entry(t, t.wg, 8, { kind: 'task.meta', task: TASK }, null, 'unverifiable'),
    ]);
    expect(selectMetaLocked(task)(t.store.getState())).toBe(false);
    expect(await rejects(readMeta(t.context, task))).toBe('meta_locked');
    expect(await rejects(editMeta(t.context, task, () => ({ ...INPUT, title: 'Renamed' })))).toBe('meta_locked');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // once it verified, the edit reads it
    putEvents(t.store, t.wg, [entry(t, t.wg, 8, { kind: 'task.meta', task: TASK }, { title: 'New' })]);
    expect((await readMeta(t.context, task)).title).toBe('New');
  });

  it('keeps the current value of each field the form left as it showed it', () => {
    const shown = { title: 'T', description: '', github_org: '', github_repo: '' };
    const current = { title: 'T', description: 'Read later', github_org: 'acme', github_repo: 'acme/web' };
    expect(
      keepUnchanged(current, shown, { title: 'New', description: '', githubOrg: '', githubRepo: 'acme/app' }),
    ).toEqual({ title: 'New', description: 'Read later', githubOrg: 'acme', githubRepo: 'acme/app' });
  });

  it('starts the agent with the first prompt and reloads the row', async () => {
    const t = await taskWorld();
    const task = row(t);
    t.client
      .on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }))
      .on(`POST /v1/tasks/${TASK}/prompts`, () => ({ session_id: 's1', scope_seq: 4 }))
      .on(`GET /v1/tasks/${TASK}`, () => ({ task: { ...task, main_session_id: 's1' }, sessions: [] }));
    expect(await startAgent(t.context, task, 'Title\n\nText')).toBe('s1');
    expect(t.client.calls.map((call) => `${call.method} ${call.target}`).slice(0, 2)).toEqual([
      `GET /v1/workgroups/${t.wg}`,
      `POST /v1/tasks/${TASK}/prompts`,
    ]);
    expect(t.store.getState().tasks.tasks[TASK]!.main_session_id).toBe('s1');
    expect(t.store.getState().tasks.launches[TASK]!.sessionId).toBe('s1');
    t.client.on(`GET /v1/tasks/${TASK}`, () => 'broken');
    expect(await startAgent(t.context, task, 'again')).toBe('s1');
    expect(await rejects(startAgent(t.context, task, '   '))).toBe('request_invalid');
  });

  it('says the moment the start request goes out, and not for a start that fails before it', async () => {
    const t = await taskWorld();
    const task = row(t);
    const order: string[] = [];
    t.client
      .on(`GET /v1/workgroups/${t.wg}`, () => {
        order.push('device');
        return { devices: [{}] };
      })
      .on(`POST /v1/tasks/${TASK}/prompts`, () => {
        order.push('post');
        return { session_id: 's1', scope_seq: 4 };
      })
      .on(`GET /v1/tasks/${TASK}`, () => ({ task: { ...task, main_session_id: 's1' }, sessions: [] }));
    await startAgent(t.context, task, 'Title', undefined, () => {
      order.push('posting');
    });
    expect(order).toEqual(['device', 'posting', 'post']);
    // a prompt the hub would refuse fails before any request: nothing went out
    const posting = vi.fn();
    expect(await rejects(startAgent(t.context, task, '   ', undefined, posting))).toBe('request_invalid');
    expect(posting).not.toHaveBeenCalled();
  });

  it('awaits the check right before the start request, and sends nothing when it throws', async () => {
    const t = await taskWorld();
    const task = row(t);
    const order: string[] = [];
    t.client
      .on(`GET /v1/workgroups/${t.wg}`, () => {
        order.push('device');
        return { devices: [{}] };
      })
      .on(`POST /v1/tasks/${TASK}/prompts`, () => {
        order.push('post');
        return { session_id: 's1', scope_seq: 4 };
      })
      .on(`GET /v1/tasks/${TASK}`, () => ({ task: { ...task, main_session_id: 's1' }, sessions: [] }));
    const changed = new Error('changed');
    const check = async () => {
      await Promise.resolve();
      order.push('check');
      throw changed;
    };
    await expect(startAgent(t.context, task, 'Title', undefined, check)).rejects.toBe(changed);
    expect(order).toEqual(['device', 'check']);
    expect(t.client.of(`POST /v1/tasks/${TASK}/prompts`)).toEqual([]);
  });
});

describe('people', () => {
  it('lists the active users first, then the agents', async () => {
    const t = await taskWorld();
    const [carl, dora] = [await actor('carl'), await actor('dora')];
    await t.world.admitUser(t.ada, carl, 'member');
    await t.world.admitUser(t.ada, dora, 'member');
    const people = assignablePeople(t.world.state);
    expect(people.slice(0, 3).sort()).toEqual([t.ada.id, carl.id, dora.id].sort());
    expect(people).toEqual([...people].sort((a, b) => Number(a > b) - Number(a < b)));
    // a user's own-identity agent (ADR-082) and a removed member are no person of a task
    const state = t.world.state;
    const agent = { ...state.principals.get(carl.id)!, id: '0000-agent', kind: 'agent', parent: carl.id };
    const removed = { ...state.principals.get(dora.id)!, id: '0000-removed', removedSeq: 3 };
    const principals = new Map([...state.principals, [agent.id, agent], [removed.id, removed]]);
    expect(assignablePeople({ principals } as unknown as OrgState)).toEqual(people);
  });
});

describe('topics', () => {
  it('names each topic by its newest verified topic.profile, sorted by name', async () => {
    const t = await taskWorld();
    expect(selectTopics(t.org)(t.store.getState())).toEqual([]);
    const A = '0190f000-0000-7000-8000-0000000000c2';
    const B = '0190f000-0000-7000-8000-0000000000c3';
    putEvents(t.store, t.org, [
      entry(t, t.org, 1, { kind: 'topic.profile', ref: TOPIC }, { name: 'Billing' }),
      entry(t, t.org, 2, { kind: 'topic.profile', ref: A }, { name: 'Accounting' }),
      entry(t, t.org, 3, { kind: 'topic.profile', ref: TOPIC }, { name: 'Invoices' }),
      entry(t, t.org, 4, { kind: 'topic.profile', ref: B }, { name: 'Invoices' }),
      entry(t, t.org, 5, { kind: 'topic.profile', ref: A }, 'broken'),
      entry(t, t.org, 6, { kind: 'topic.profile', ref: A }, { name: 5 }),
      entry(t, t.org, 7, { kind: 'org.profile', ref: '' }, { name: 'Org' }),
      entry(t, t.org, 8, { kind: 'topic.profile', ref: B }, null, 'unverifiable'),
    ]);
    expect(selectTopics(t.org)(t.store.getState())).toEqual([
      { id: A, name: 'Accounting' },
      { id: TOPIC, name: 'Invoices' },
      { id: B, name: 'Invoices' },
    ]);
  });

  it('sorts topics by the raw name in code-point order, as the agent tool', async () => {
    const t = await taskWorld();
    const ids = ['c4', 'c5', 'c6', 'c7', 'c8'].map((end) => `0190f000-0000-7000-8000-0000000000${end}`);
    // the locale puts "b" before "C" and "é" before "f"; the code points put upper case first, U+FFFD before an astral
    // character (UTF-16 order would put it after)
    const names = ['b', 'C', '😀', '�', 'é'];
    putEvents(
      t.store,
      t.org,
      names.map((name, index) => entry(t, t.org, index + 1, { kind: 'topic.profile', ref: ids[index] }, { name })),
    );
    expect(selectTopics(t.org)(t.store.getState()).map((topic) => topic.name)).toEqual(['C', 'b', 'é', '�', '😀']);
  });

  it('checks topic names', () => {
    expect(topicName('  Billing ')).toBe('Billing');
    expect(topicName(' ')).toBeNull();
    expect(topicName('x'.repeat(101))).toBeNull();
    expect(topicName('a\nb')).toBeNull();
    // trimmed as the agent tool's strip(): U+0085 is white space, U+FEFF is not
    expect(topicName('\u0085Billing\u0085')).toBe('Billing');
    expect(topicName('\uFEFFBilling')).toBe('\uFEFFBilling');
    expect(topicName(' \uFEFF ')).toBe('\uFEFF');
    expect(topicName('\u0085 ')).toBeNull();
    // 100 characters beyond U+FFFF are 200 UTF-16 code units, and still a name
    expect(topicName('😀'.repeat(100))).toBe('😀'.repeat(100));
    expect(topicName('😀'.repeat(101))).toBeNull();
  });

  it('pulls the topics of the org once', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    await loadTopics(t.context, t.org);
    await loadTopics(t.context, t.org);
    const calls = t.client.of(`GET /v1/scopes/${t.org}/events`);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.target).toContain('kinds=topic.profile');
  });

  it('creates and renames a topic as any member, sealed under the org key', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 9 }] }));
    const id = await createTopic(t.context, t.org, ' Invoices ');
    const event = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event as {
      header: Record<string, unknown>;
    };
    expect(event.header).toMatchObject({
      kind: 'topic.profile',
      scope: ORG,
      scope_id: t.org,
      ref: id,
      wg: '',
      task: '',
      author: t.me.id,
    });
    const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    expect(JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))))).toEqual({
      name: 'Invoices',
    });
    expect(t.ingested.at(-1)!.items[0]!.scope_seq).toBe(9);
    // a rename reads the topic's newest profile first
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    expect(await createTopic(t.context, t.org, 'Renamed', TOPIC)).toBe(TOPIC);
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toContain('kinds=topic.profile');
  });

  it('refuses invalid names, missing rights or keys and malformed answers', async () => {
    const t = await taskWorld();
    expect(await rejects(createTopic(t.context, t.org, ''))).toBe('request_invalid');
    for (const bad of ['x', { results: [] }, { results: [{ scope_id: 'other', scope_seq: 1 }] }, { results: 1 }]) {
      t.client.on('POST /v1/events', () => bad);
      expect(await rejects(createTopic(t.context, t.org, 'Name'))).toBe('unavailable');
    }
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: new Map() } },
    }));
    expect(await rejects(createTopic(t.context, t.org, 'Name'))).toBe('epoch_stale');
    t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-0000000000ff' }));
    expect(await rejects(createTopic(t.context, t.org, 'Name'))).toBe('forbidden');
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    expect(await rejects(createTopic(t.context, t.org, 'Name'))).toBe('log_empty');
    blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: 3 });
    expect(await rejects(createTopic(t.context, t.org, 'Name'))).toBe('log_fork');
    t.store.update('me', (me) => ({ ...me, identity: null }));
    expect(await rejects(createTopic(t.context, t.org, 'Name'))).toBe('unauthorized');
  });
});
