// ADR-455 sections 2 and 3 (custom fields and the values of a task): the definitions reader and checks, the newest
// `topic.fields` per topic, the values reader and the newest `task.fields` per task, the fit of a value, the form
// input, the set helpers, the write of a full set, the bounded read of listed rows and the uniqueness check.
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, ORG, WG } from '../../../src/core/log/state';
import { eventsTarget, NEWEST, PAGE_MAX } from '../../../src/core/net/pages';
import { HubError } from '../../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { taskList, type TaskRow } from '../../../src/core/store/slices/tasks';
import {
  checkDefs,
  checkMove,
  cutCodePoints,
  checkUnique,
  defsComplete,
  duplicateTasks,
  folded,
  setComplete,
  editTaskFields,
  EMPTY_SET,
  readTaskFields,
  knownTaskFields,
  notUniqueTasks,
  readableOf,
  scanScopes,
  scanTopic,
  selectNotUnique,
  selectScanKey,
  topicScopes,
  selectFieldsLocked,
  type FieldDef,
  FIELDS_MAX,
  fieldsList,
  findHolders,
  inputValue,
  integerBound,
  isDate,
  LABELS_PER_TASK,
  loadFieldDefs,
  loadTaskFields,
  newField,
  newOption,
  OPTIONS_MAX,
  parseDefs,
  parseField,
  parseSet,
  sameSet,
  selectDefsByTopic,
  selectFieldDefs,
  selectTaskFields,
  type TaskFieldSet,
  TEXT_MAX,
  TOPIC_OPTIONS_MAX,
  uniqueText,
  VALUES_MAX,
  valueFits,
  mergeDefs,
  withLabelChanges,
  withLabels,
  withValue,
  writeFieldDefs,
  writeTaskFields,
} from '../../../src/core/tasks/fields';
import { filterKey } from '../../../src/core/tasks/filters';
import { loadTasks } from '../../../src/core/tasks/list';
import { readToStart } from '../../../src/core/tasks/org-events';
import { sendErrorCode } from '../../../src/core/tasks/send';
import { T0 } from '../log/world';
import { taskRow, type TaskWorld, taskWorld } from './world';

const TOPIC = '0190f000-0000-7000-8000-0000000000c1';
const TOPIC2 = '0190f000-0000-7000-8000-0000000000c2';

async function rejects(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return sendErrorCode(error);
  }
  throw new Error('expected a rejection');
}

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
    event: { header: { id: `${scope}-${seq}` } },
    status,
    code: status === 'verified' ? null : 'signature_invalid',
    header: status === 'verified' ? { id: `${scope}-${seq}`, author: t.me.id, ...header } : null,
    body: status === 'verified' ? body : null,
  };
}

const row = (t: TaskWorld, overrides: Record<string, unknown> = {}) =>
  taskRow(t, { state: 'idle', main_session_id: null, ...overrides }) as TaskRow;

/** A field, option or label ID (a UUIDv7, as the contract asks) for a short name, the same for the same name. */
const ids = new Map<string, string>();
const id = (name: string): string => {
  if (!ids.has(name)) ids.set(name, `0190f000-0000-7000-8000-${(0x900 + ids.size).toString(16).padStart(12, '0')}`);
  return ids.get(name)!;
};
const opts = (...names: string[]) => names.map((name) => ({ id: id(name), label: name.toUpperCase() }));

const INT: FieldDef = { id: id('f-int'), name: 'Points', type: 'integer', min: 1, max: 10 };
const SINGLE: FieldDef = {
  id: id('f-single'),
  name: 'Size',
  type: 'single',
  options: [...opts('s', 'm'), { id: id('xl'), label: 'XL', archived: true }],
};
const MULTI: FieldDef = {
  id: '245255f4-f32f-7af7-83ed-a08fef1daa2f',
  name: 'Areas',
  type: 'multi',
  options: [...opts('a', 'b'), { id: id('z'), label: 'Z', archived: true }],
};
const TEXT: FieldDef = { id: id('f-text'), name: 'Reference', type: 'text', unique: true };
const DATE: FieldDef = { id: id('f-date'), name: 'Due', type: 'date' };
const BOOL: FieldDef = { id: id('f-bool'), name: 'Billable', type: 'bool' };

describe('definitions', () => {
  it('reads an integer bound only in the form INTEGER_BOUND, as the agent tool', () => {
    expect(integerBound('')).toBeUndefined();
    expect(integerBound('12')).toBe(12);
    expect(integerBound('-5')).toBe(-5);
    expect(integerBound('+7')).toBe(7);
    // the tool's `_bound` refuses the same texts (`test_customfields.py`): also `1_000`, `1.0` and other digits
    const refused = ['1e3', '0x10', ' 12 ', '1.5', '1.0', '1_000', '\u0661\u0662', '\uff11\uff12', '-', '12a'];
    for (const text of [...refused, '99999999999999999999']) {
      expect(integerBound(text)).toBeNull();
    }
  });

  it('reads field definitions and leaves malformed ones out', () => {
    expect(parseField(INT)).toEqual(INT);
    expect(parseField({ ...INT, min: undefined, max: undefined })).toEqual({
      id: id('f-int'),
      name: 'Points',
      type: 'integer',
    });
    expect(parseField({ ...DATE, min: 1, max: 2, unique: true, options: [] })).toEqual(DATE);
    expect(parseField(TEXT)).toEqual(TEXT);
    expect(parseField({ ...TEXT, unique: false })).toEqual({ id: id('f-text'), name: 'Reference', type: 'text' });
    expect(parseField({ ...BOOL, archived: true })).toEqual({ ...BOOL, archived: true });
    expect(parseField({ ...BOOL, archived: false })).toEqual(BOOL);
    expect(
      parseField({
        ...MULTI,
        options: [
          { id: id('a'), label: 'A', archived: false },
          { id: id('z'), label: 'Z', archived: true },
          'x',
          { id: 1, label: 'B' },
          { id: id('c'), label: 2 },
          { id: id('d'), label: 'D', archived: 'no' },
        ],
      }),
    ).toEqual({
      ...MULTI,
      options: [
        { id: id('a'), label: 'A' },
        { id: id('z'), label: 'Z', archived: true },
      ],
    });
    const bad = [
      'x',
      { ...INT, id: 1 },
      { ...INT, name: null },
      { ...INT, type: 'float' },
      { ...INT, min: 1.5 },
      { ...INT, max: '3' },
      { ...TEXT, unique: 'yes' },
      { ...BOOL, archived: 1 },
      { ...SINGLE, options: undefined },
      { ...MULTI, options: id('a') },
    ];
    for (const value of bad) expect(parseField(value)).toBeNull();
    expect(parseDefs('x')).toEqual([]);
    expect(parseDefs({ fields: 'x' })).toEqual([]);
    expect(parseDefs({ fields: [INT, 'x', DATE] })).toEqual([INT, DATE]);
  });

  it('takes the definitions of each topic from its newest verified topic.fields', async () => {
    const t = await taskWorld();
    expect(selectDefsByTopic(t.org)(t.store.getState()).size).toBe(0);
    expect(selectFieldDefs(t.org, TOPIC)(t.store.getState())).toEqual([]);
    putEvents(t.store, t.org, [
      entry(t, t.org, 1, { kind: 'topic.fields', ref: TOPIC }, { fields: [INT] }),
      entry(t, t.org, 2, { kind: 'topic.fields', ref: TOPIC }, { fields: [INT, DATE] }),
      entry(t, t.org, 3, { kind: 'topic.fields', ref: TOPIC2 }, 'broken'),
      entry(t, t.org, 4, { kind: 'topic.fields', ref: TOPIC2 }, null, 'unverifiable'),
    ]);
    const state = t.store.getState();
    expect(selectFieldDefs(t.org, TOPIC)(state)).toEqual([INT, DATE]);
    expect(selectFieldDefs(t.org, TOPIC2)(state)).toEqual([]);
    expect(selectFieldDefs(t.org, 'unknown')(state)).toEqual([]);
    expect(selectDefsByTopic(t.org)(state)).toBe(selectDefsByTopic(t.org)(state));
  });

  it('pulls the definitions of the org once', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    await loadFieldDefs(t.context, t.org);
    await loadFieldDefs(t.context, t.org);
    const calls = t.client.of(`GET /v1/scopes/${t.org}/events`);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.target).toContain('kinds=topic.fields');
    // no page bound: the definitions count as read to the start
    expect(readToStart(t.store.getState(), t.org, 'topic.fields')).toBe(true);
  });

  it('checks and trims the definitions as written', () => {
    expect(
      checkDefs([
        { ...INT, name: ' Points ', options: opts('x') } as FieldDef,
        { id: id('f-int2'), name: 'Count', type: 'integer' },
        {
          ...SINGLE,
          options: [
            { id: id('s'), label: ' Small ', archived: false },
            { id: id('xl'), label: 'XL', archived: true },
          ],
        },
        { id: '245255f4-f32f-7af7-83ed-a08fef1daa2f', name: 'Areas', type: 'multi' },
        TEXT,
        { id: id('f-text2'), name: 'Note', type: 'text', unique: false, min: 3 } as FieldDef,
        { ...DATE, archived: true },
        { ...BOOL, unique: true },
      ]),
    ).toEqual([
      INT,
      { id: id('f-int2'), name: 'Count', type: 'integer' },
      {
        ...SINGLE,
        options: [
          { id: id('s'), label: 'Small' },
          { id: id('xl'), label: 'XL', archived: true },
        ],
      },
      { id: '245255f4-f32f-7af7-83ed-a08fef1daa2f', name: 'Areas', type: 'multi', options: [] },
      TEXT,
      { id: id('f-text2'), name: 'Note', type: 'text' },
      { ...DATE, archived: true },
      BOOL,
    ]);
    expect(checkDefs([{ ...INT, min: 5, max: 5 }])).toEqual([{ ...INT, min: 5, max: 5 }]);
    const many = (count: number) =>
      Array.from({ length: count }, (_, index) => ({ ...BOOL, id: id(`f${index}`), name: `F${index}` }));
    expect(checkDefs(many(FIELDS_MAX))).toHaveLength(FIELDS_MAX);
    const options = (count: number) =>
      Array.from({ length: count }, (_, index) => ({ id: id(`o${index}`), label: `Option ${index}` }));
    expect(checkDefs([{ ...MULTI, options: options(OPTIONS_MAX) }])[0]!.options).toHaveLength(OPTIONS_MAX);
    // at most TOPIC_OPTIONS_MAX options in all fields together (the agent tool's `options_too_many`)
    const choices = (count: number) =>
      Array.from({ length: count }, (_, index) => ({
        ...MULTI,
        id: id(`c${index}`),
        name: `C${index}`,
        options: options(OPTIONS_MAX),
      }));
    const full = choices(TOPIC_OPTIONS_MAX / OPTIONS_MAX);
    expect(checkDefs(full)).toHaveLength(full.length);
    expect(() => checkDefs([...full, { ...SINGLE, id: id('extra'), name: 'Extra', options: options(1) }])).toThrow(
      'options_too_many',
    );
    const invalid: (readonly FieldDef[])[] = [
      many(FIELDS_MAX + 1),
      [{ ...BOOL, id: '' }],
      [BOOL, { ...DATE, id: BOOL.id }],
      [{ ...BOOL, name: '  ' }],
      [{ ...BOOL, name: 'x'.repeat(61) }],
      [{ ...BOOL, name: 'a\nb' }],
      [BOOL, { ...DATE, name: ' billable ' }],
      [{ ...BOOL, type: 'float' as never }],
      [{ ...INT, min: 1.5 }],
      [{ ...INT, max: Number.NaN }],
      [{ ...INT, min: 6, max: 5 }],
      [{ ...SINGLE, options: [{ id: '', label: 'A' }] }],
      [{ ...SINGLE, options: [{ id: id('a'), label: ' ' }] }],
      [{ ...SINGLE, options: [{ id: id('a'), label: 'x'.repeat(61) }] }],
      [{ ...SINGLE, options: [{ id: id('a'), label: 'A\rB' }] }],
      [
        {
          ...SINGLE,
          options: [
            { id: id('a'), label: 'A' },
            { id: id('a'), label: 'B' },
          ],
        },
      ],
      [{ ...MULTI, options: options(OPTIONS_MAX + 1) }],
      // two equal option labels in one field (any case, after trimming)
      [
        {
          ...SINGLE,
          options: [
            { id: id('a'), label: 'High' },
            { id: id('b'), label: ' high ' },
          ],
        },
      ],
    ];
    for (const defs of invalid) expect(() => checkDefs(defs)).toThrow('request_invalid');
  });

  /** The body of the `index`th written event (opened with the org key). */
  const writtenDefs = async (t: TaskWorld, index: number) => {
    const event = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    return JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
  };

  it('writes the full set of definitions of a topic as any member', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 5 }] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    await writeFieldDefs(t.context, t.org, TOPIC, [], [{ ...INT, name: ' Points ' }, BOOL]);
    // the topic's newest definitions were read first (`kinds=topic.fields&ref=<topic>`, newest first)
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toBe(
      eventsTarget(t.org, { kinds: ['topic.fields'], ref: TOPIC }, { before: NEWEST }, PAGE_MAX),
    );
    const event = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event as {
      header: Record<string, unknown>;
    };
    expect(event.header).toMatchObject({ kind: 'topic.fields', ref: TOPIC, scope: ORG });
    const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    expect(JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))))).toEqual({
      fields: [INT, BOOL],
    });
    expect(await rejects(writeFieldDefs(t.context, t.org, TOPIC, [], [{ ...INT, name: '' }]))).toBe('request_invalid');
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('keeps the type of a stored field and never removes one', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 5 }] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.org, [entry(t, t.org, 1, { kind: 'topic.fields', ref: TOPIC }, { fields: [INT, TEXT] })]);
    // a type change of a stored field and a stored field left out change nothing of it
    await writeFieldDefs(t.context, t.org, TOPIC, [INT, TEXT], [{ ...INT, type: 'text' }]);
    expect(await writtenDefs(t, 0)).toEqual({ fields: [INT, TEXT] });
    // renamed, archived and with a new field: written
    await writeFieldDefs(
      t.context,
      t.org,
      TOPIC,
      [INT, TEXT],
      [{ ...INT, name: 'Story points' }, { ...TEXT, archived: true }, BOOL],
    );
    expect(await writtenDefs(t, 1)).toEqual({
      fields: [{ ...INT, name: 'Story points' }, { ...TEXT, archived: true }, BOOL],
    });
    // a property taken away by the user (the range) is taken away
    const { max: _max, ...open } = INT;
    await writeFieldDefs(t.context, t.org, TOPIC, [INT, TEXT], [open, TEXT]);
    expect(await writtenDefs(t, 2)).toEqual({ fields: [open, TEXT] });
  });

  it('keeps every stored option of a field (an option is archived, never removed)', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 5 }] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.org, [entry(t, t.org, 1, { kind: 'topic.fields', ref: TOPIC }, { fields: [SINGLE] })]);
    const without = SINGLE.options!.filter((option) => option.id !== id('m'));
    await writeFieldDefs(t.context, t.org, TOPIC, [SINGLE], [{ ...SINGLE, options: without }]);
    expect(await writtenDefs(t, 0)).toEqual({ fields: [SINGLE] });
    // an archived, a renamed and a new option: written
    const kept = SINGLE.options!.map((option) => (option.id === id('m') ? { ...option, archived: true } : option));
    const draft = { ...SINGLE, options: [...kept, { id: id('l'), label: 'Large' }] };
    await writeFieldDefs(t.context, t.org, TOPIC, [SINGLE], [draft]);
    expect(await writtenDefs(t, 1)).toEqual({ fields: [draft] });
  });

  it("applies only the user's change to the topic's newest definitions read from the hub", async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 9 }] }));
    // the store holds an older version; the hub's newest one (a second page) added TEXT
    putEvents(t.store, t.org, [entry(t, t.org, 1, { kind: 'topic.fields', ref: TOPIC }, { fields: [INT] })]);
    const targets: string[] = [];
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      targets.push(target);
      if (targets.length === 1) {
        // an empty newest page of the topic that leads further back: read on
        return { events: [], next_before: 8 };
      }
      putEvents(t.store, t.org, [entry(t, t.org, 7, { kind: 'topic.fields', ref: TOPIC }, { fields: [INT, TEXT] })]);
      return { events: [{ scope_seq: 7, received_at: null, event: { header: { ref: TOPIC } } }], next_before: 3 };
    });
    // the dialog started from INT alone and added BOOL: TEXT, added meanwhile, stays
    await writeFieldDefs(t.context, t.org, TOPIC, [INT], [INT, BOOL]);
    expect(targets).toEqual([
      eventsTarget(t.org, { kinds: ['topic.fields'], ref: TOPIC }, { before: NEWEST }, PAGE_MAX),
      eventsTarget(t.org, { kinds: ['topic.fields'], ref: TOPIC }, { before: 8 }, PAGE_MAX),
    ]);
    expect(await writtenDefs(t, 0)).toEqual({ fields: [INT, TEXT, BOOL] });
    // a failed read refuses: nothing is written over definitions it does not know
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await rejects(writeFieldDefs(t.context, t.org, TOPIC, [INT], [INT, TEXT, BOOL]))).toBe('unavailable');
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('keeps a change someone else saved meanwhile, by field and option ID', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 9 }] }));
    // the user's dialog started from INT and SINGLE; meanwhile someone renamed INT and the option "s" and added "xs"
    const theirs: FieldDef[] = [
      { ...INT, name: 'Effort' },
      {
        ...SINGLE,
        options: [{ id: id('s'), label: 'Small' }, ...SINGLE.options!.slice(1), { id: id('xs'), label: 'XS' }],
      },
    ];
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      putEvents(t.store, t.org, [entry(t, t.org, 5, { kind: 'topic.fields', ref: TOPIC }, { fields: theirs })]);
      return { events: [{ scope_seq: 5, received_at: null, event: { header: { ref: TOPIC } } }], next_before: null };
    });
    // the user changed the range of INT, archived the option "m" and added the option "l"
    const mine: FieldDef[] = [
      { ...INT, max: 20 },
      {
        ...SINGLE,
        options: [
          ...SINGLE.options!.map((option) => (option.id === id('m') ? { ...option, archived: true } : option)),
          { id: id('l'), label: 'L' },
        ],
      },
    ];
    await writeFieldDefs(t.context, t.org, TOPIC, [INT, SINGLE], mine);
    expect(await writtenDefs(t, 0)).toEqual({
      fields: [
        { ...INT, name: 'Effort', max: 20 },
        {
          ...SINGLE,
          options: [
            { id: id('s'), label: 'Small' },
            { id: id('m'), label: 'M', archived: true },
            { id: id('xl'), label: 'XL', archived: true },
            { id: id('xs'), label: 'XS' },
            { id: id('l'), label: 'L' },
          ],
        },
      ],
    });
    // a field the user did not touch is written as the newest version has it
    expect(mergeDefs(theirs, [INT, SINGLE], [INT, SINGLE])).toEqual(theirs);
    // a dialog that knew the field without options (another type) changes no option of it
    const plain: FieldDef = { id: SINGLE.id, name: 'Size', type: 'text' };
    expect(mergeDefs([SINGLE], [plain], [{ ...plain, name: 'Sizes' }])).toEqual([{ ...SINGLE, name: 'Sizes' }]);
  });

  it('knows whether a topic.fields body is read completely', () => {
    expect(defsComplete({ fields: [INT, SINGLE, MULTI, TEXT, DATE, { ...BOOL, archived: true }] })).toBe(true);
    expect(
      defsComplete({
        fields: [{ ...INT, min: undefined }],
      }),
    ).toBe(true);
    // `unique` only on a text field, also `false` (the agent tool's `unique_invalid`)
    expect(defsComplete({ fields: [{ ...BOOL, unique: false }] })).toBe(false);
    expect(defsComplete({ fields: [{ ...MULTI, options: [] }] })).toBe(true);
    const incomplete: unknown[] = [
      'x',
      { fields: 'x' },
      { fields: [INT, 'x'] },
      { fields: [{ ...INT, type: 'url' }] }, // a type of a newer client
      { fields: [{ ...INT, name: null }] },
      { fields: [{ ...INT, name: 'x'.repeat(61) }] }, // a name beyond the contract's 60 characters
      { fields: [{ ...INT, color: 'red' }] }, // a key of a newer client
      { fields: [INT], more: true },
      { fields: [{ ...INT, id: 'f-int' }] }, // an ID that is no UUIDv7
      { fields: [{ ...SINGLE, options: [{ id: id('s'), label: 'S', note: 'x' }] }] },
      { fields: [{ ...SINGLE, options: [{ id: id('s'), label: 'x'.repeat(61) }] }] },
      { fields: [{ ...INT, min: null }] },
      { fields: [{ ...DATE, min: 1 }] },
      { fields: [{ ...DATE, max: 1 }] },
      { fields: [{ ...BOOL, unique: true }] },
      { fields: [{ ...TEXT, options: [] }] },
      { fields: [{ ...SINGLE, options: [...SINGLE.options!, 'x'] }] },
      { fields: [{ ...SINGLE, options: [{ id: 'q', label: 'Q', archived: 'no' }] }] },
      { fields: [{ ...SINGLE, options: [{ id: 1, label: 'Q' }] }] },
    ];
    for (const body of incomplete) expect([body, defsComplete(body)]).toEqual([body, false]);
  });

  it('refuses to write over newest definitions it cannot read completely', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 5 }] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    // a newer client's field (a type this one does not know) next to a known one: written without it, it would be gone
    const newer = { fields: [INT, { id: id('f-url'), name: 'Link', type: 'url' }] };
    putEvents(t.store, t.org, [entry(t, t.org, 1, { kind: 'topic.fields', ref: TOPIC }, newer)]);
    // never shown in part: the newest complete version names the fields (the agent tool's rule) - none here
    expect(selectFieldDefs(t.org, TOPIC)(t.store.getState())).toEqual([]);
    expect(await rejects(writeFieldDefs(t.context, t.org, TOPIC, [INT], [INT, BOOL]))).toBe('definitions_locked');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // a newest version read completely is written on again
    putEvents(t.store, t.org, [entry(t, t.org, 2, { kind: 'topic.fields', ref: TOPIC }, { fields: [INT] })]);
    await writeFieldDefs(t.context, t.org, TOPIC, [INT], [INT, BOOL]);
    expect(await writtenDefs(t, 0)).toEqual({ fields: [INT, BOOL] });
  });

  it('says the hub does not support it yet when the hub refuses the kind', async () => {
    const t = await taskWorld({ member: true });
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/events', () => {
      throw new HubError('kind_not_allowed', 403);
    });
    expect(await rejects(writeFieldDefs(t.context, t.org, TOPIC, [], [INT]))).toBe('ticketing_unsupported');
    const u = await taskWorld();
    u.client.on('POST /v1/events', () => {
      throw new HubError('kind_not_allowed', 403);
    });
    expect(await rejects(writeTaskFields(u.context, row(u), EMPTY_SET))).toBe('ticketing_unsupported');
    // any other refusal stays what it is
    u.client.on('POST /v1/events', () => {
      throw new HubError('forbidden', 403);
    });
    expect(await rejects(writeTaskFields(u.context, row(u), EMPTY_SET))).toBe('forbidden');
  });

  it('creates new fields and options with new IDs', () => {
    expect(newField(T0, 'Size', 'single')).toMatchObject({ name: 'Size', type: 'single', options: [] });
    expect(newField(T0, 'Areas', 'multi').options).toEqual([]);
    const plain = newField(T0, 'Due', 'date');
    expect(plain).toEqual({ id: plain.id, name: 'Due', type: 'date' });
    expect(plain.id).toMatch(/^[0-9a-f-]{36}$/);
    const option = newOption(T0, 'Small');
    expect(option).toEqual({ id: option.id, label: 'Small' });
  });
});

describe('values', () => {
  it('reads the set of a task.fields body and leaves malformed parts out', () => {
    expect(parseSet('x')).toBe(EMPTY_SET);
    expect(parseSet({})).toEqual(EMPTY_SET);
    expect(parseSet({ values: 'x', labels: 'x' })).toEqual(EMPTY_SET);
    expect(
      parseSet({
        values: {
          [id('a')]: 1,
          [id('b')]: 'x',
          [id('c')]: true,
          [id('d')]: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'],
          [id('e')]: 1.5,
          [id('f')]: [1],
          [id('g')]: {},
          [id('h')]: null,
        },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', 2],
      }),
    ).toEqual({
      values: { [id('a')]: 1, [id('b')]: 'x', [id('c')]: true, [id('d')]: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'] },
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
    });
  });

  it('knows whether a task.fields body is read completely', () => {
    expect(
      setComplete({
        values: { [id('a')]: 1, [id('b')]: 'x', [id('c')]: true, [id('d')]: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'] },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
    ).toBe(true);
    expect(setComplete({ values: {}, labels: [] })).toBe(true);
    const incomplete: unknown[] = [
      'x',
      {},
      { values: {} },
      { labels: [] },
      { values: 'x', labels: [] },
      { values: {}, labels: 'x' },
      { values: { [id('a')]: 1.5 }, labels: [] },
      { values: { [id('a')]: null }, labels: [] },
      { values: { [id('a')]: {} }, labels: [] }, // a value of a newer client
      { values: { [id('a')]: [1] }, labels: [] },
      { values: { [id('a')]: 'a\nb' }, labels: [] }, // a text beyond the contract's one line
      { values: { a: 1 }, labels: [] }, // a key that is no field ID
      { values: { [id('a')]: ['o1'] }, labels: [] }, // an option that is no UUIDv7
      { values: {}, labels: [], note: 'x' }, // a key of a newer client
      { values: {}, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', 2] },
    ];
    for (const body of incomplete) expect([body, setComplete(body)]).toEqual([body, false]);
    // at most VALUES_MAX values
    const values = (count: number) =>
      Object.fromEntries(Array.from({ length: count }, (_, index) => [id(`n${index}`), index]));
    expect(setComplete({ values: values(VALUES_MAX), labels: [] })).toBe(true);
    expect(setComplete({ values: values(VALUES_MAX + 1), labels: [] })).toBe(false);
  });

  it('treats a newest task.fields it cannot read completely as locked and never writes over it', async () => {
    const t = await taskWorld();
    const held = '0190f000-0000-7000-8000-0000000000b9';
    const task = row(t, { task_id: held });
    const set = (body: unknown, seq: number) => entry(t, t.wg, seq, { kind: 'task.fields', task: held }, body);
    // a newer client's value (an object) next to a known one: written without it, it would be gone
    putEvents(t.store, t.wg, [
      set({ values: { [id('a')]: 1 }, labels: [] }, 1),
      set({ values: { [id('a')]: 2, [id('b')]: {} }, labels: [] }, 2),
    ]);
    const state = t.store.getState();
    expect(selectTaskFields(t.wg, task.task_id)(state)).toBeNull();
    expect(selectFieldsLocked(t.wg, task.task_id)(state)).toBe(true);
    expect(knownTaskFields(state, task)).toBeNull();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    expect(await rejects(editTaskFields(t.context, task, (found) => withValue(found, id('a'), 3)))).toBe(
      'fields_locked',
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('takes the set of each task from its newest verified task.fields', async () => {
    const t = await taskWorld();
    expect(selectTaskFields(t.wg, 't1')(t.store.getState())).toBeNull();
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 2, { kind: 'task.fields', task: 't1' }, { values: { [id('a')]: 2 }, labels: [] }),
      entry(
        t,
        t.wg,
        1,
        { kind: 'task.fields', task: 't1' },
        { values: { [id('a')]: 1 }, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] },
      ),
      entry(t, t.wg, 3, { kind: 'task.fields', task: 't1' }, null, 'unverifiable'),
      entry(t, t.wg, 4, { kind: 'task.meta', task: 't2' }, { title: 'x' }),
    ]);
    expect(selectTaskFields(t.wg, 't1')(t.store.getState())).toEqual({ values: { [id('a')]: 2 }, labels: [] });
    expect(selectTaskFields(t.wg, 't2')(t.store.getState())).toBeNull();
  });

  it('checks calendar dates', () => {
    expect(isDate('2026-02-28')).toBe(true);
    expect(isDate('2028-02-29')).toBe(true);
    expect(isDate('2026-02-29')).toBe(false);
    expect(isDate('2026-13-01')).toBe(false);
    // the years 0001-9999, as the agent tool's `date.fromisoformat`; no year 0000
    expect(isDate('0050-01-01')).toBe(true);
    expect(isDate('0001-01-01')).toBe(true);
    expect(isDate('0000-01-01')).toBe(false);
    expect(isDate('0004-02-29')).toBe(true);
    expect(isDate('0100-02-29')).toBe(false);
    expect(isDate('2026-1-01')).toBe(false);
    expect(isDate('tomorrow')).toBe(false);
  });

  it('knows whether a value fits its definition', () => {
    const fits = [
      [INT, 5, true],
      [INT, 0, false],
      [INT, 11, false],
      [INT, 2.5, false],
      [INT, '5', false],
      [{ id: 'i', name: 'I', type: 'integer' }, -1e9, true],
      [SINGLE, id('s'), true],
      [SINGLE, id('xl'), true],
      [SINGLE, 'q', false],
      [SINGLE, [id('s')], false],
      [{ id: id('s'), name: 'S', type: 'single' }, id('s'), false],
      [MULTI, [id('a'), id('z')], true],
      [MULTI, [id('a'), id('a')], true],
      [MULTI, ['q'], false],
      [MULTI, id('a'), false],
      [TEXT, 'Ref 1', true],
      [TEXT, 'x'.repeat(TEXT_MAX), true],
      [TEXT, 'x'.repeat(TEXT_MAX + 1), false],
      [TEXT, 'a\nb', false],
      [TEXT, 1, false],
      [DATE, '2026-12-01', true],
      [DATE, '2026-12-32', false],
      [DATE, true, false],
      [BOOL, false, true],
      [BOOL, 'true', false],
    ] as const;
    for (const [def, value, expected] of fits)
      expect([def.id, value, valueFits(def as FieldDef, value)]).toEqual([def.id, value, expected]);
  });

  it('reads the form input of each type', () => {
    expect(inputValue(INT, ' +7 ')).toBe(7);
    expect(inputValue({ id: 'i', name: 'I', type: 'integer' }, '-12')).toBe(-12);
    expect(inputValue(INT, ' ')).toBeNull();
    expect(inputValue(SINGLE, id('m'))).toBe(id('m'));
    expect(inputValue(MULTI, [id('b'), id('a')])).toEqual([id('b'), id('a')]);
    // an option named twice is taken once (the agent tool's `--field`)
    expect(inputValue(MULTI, [id('b'), id('a'), id('b')])).toEqual([id('b'), id('a')]);
    expect(inputValue(MULTI, [])).toBeNull();
    expect(inputValue(TEXT, ' Ref 1 ')).toBe('Ref 1');
    expect(inputValue(TEXT, 'x'.repeat(TEXT_MAX))).toBe('x'.repeat(TEXT_MAX));
    expect(inputValue(DATE, '2026-12-01')).toBe('2026-12-01');
    expect(inputValue(BOOL, 'true')).toBe(true);
    expect(inputValue(BOOL, 'false')).toBe(false);
    // an archived option only stays where the task already holds it
    expect(inputValue(SINGLE, id('xl'), id('xl'))).toBe(id('xl'));
    expect(inputValue(MULTI, [id('a'), id('z')], [id('z')])).toEqual([id('a'), id('z')]);
    const invalid: [FieldDef, string | readonly string[], (string | readonly string[])?][] = [
      [INT, '5.5'],
      [INT, 'five'],
      [INT, '11'],
      [BOOL, 'yes'],
      [SINGLE, 'q'],
      [SINGLE, id('xl')],
      [SINGLE, id('xl'), id('s')],
      [SINGLE, [id('s')]],
      [MULTI, id('a')],
      [MULTI, ['q']],
      [MULTI, [id('z')]],
      [MULTI, [id('z')], [id('a')]],
      [{ id: id('m'), name: 'M', type: 'multi' }, [id('a')]],
      [TEXT, 'x'.repeat(TEXT_MAX + 1)],
      [DATE, '2026-02-30'],
    ];
    for (const [def, raw, previous] of invalid) {
      expect(() => inputValue(def, raw, previous)).toThrow('request_invalid');
    }
    // a multi field keeps an archived option held as a single value as well
    expect(inputValue(MULTI, [id('z')], id('z'))).toEqual([id('z')]);
  });

  it('clears the value of an archived field but refuses a new one', () => {
    for (const def of [INT, TEXT, SINGLE, BOOL].map((item) => ({ ...item, archived: true }))) {
      expect(inputValue(def, '  ')).toBeNull();
      expect(() => inputValue(def, def.type === 'single' ? id('s') : def.type === 'bool' ? 'true' : '5')).toThrow(
        'request_invalid',
      );
    }
    const multi = { ...MULTI, archived: true };
    expect(inputValue(multi, [])).toBeNull();
    expect(() => inputValue(multi, [id('a')])).toThrow('request_invalid');
  });

  it('replaces values and labels and compares sets', () => {
    const set: TaskFieldSet = {
      values: { [id('a')]: 1, [id('b')]: [id('x')] },
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
    };
    expect(withValue(set, id('a'), 2)).toEqual({
      values: { [id('b')]: [id('x')], [id('a')]: 2 },
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
    });
    expect(withValue(set, id('a'), null)).toEqual({
      values: { [id('b')]: [id('x')] },
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
    });
    expect(
      withLabels(set, [
        '8a1cee43-6cba-7c14-889a-1883c9d886fc',
        '2804bad6-fe94-7a55-8f18-b2b37e300919',
        '8a1cee43-6cba-7c14-889a-1883c9d886fc',
      ]),
    ).toEqual({
      values: set.values,
      labels: ['8a1cee43-6cba-7c14-889a-1883c9d886fc', '2804bad6-fe94-7a55-8f18-b2b37e300919'],
    });
    expect(
      sameSet(set, {
        values: { [id('b')]: [id('x')], [id('a')]: 1 },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
    ).toBe(true);
    expect(sameSet(set, { values: { [id('a')]: 1 }, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] })).toBe(false);
    expect(
      sameSet(set, {
        values: { [id('a')]: 1, [id('b')]: [id('y')] },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
    ).toBe(false);
    expect(
      sameSet(set, {
        values: { [id('a')]: 1, [id('b')]: [id('x')] },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'],
      }),
    ).toBe(false);
    expect(uniqueText('  Ref A ')).toBe('ref a');
    // one rule of case in both clients (ADR-455 section 2): trimmed, `toLowerCase()`, no locale and no case folding
    expect(folded(' STRASSE ')).toBe('strasse');
    expect(folded('straße')).not.toBe(folded('STRASSE'));
    expect(folded('İ')).toBe('i̇'); // as the agent tool's `'İ'.lower()`, in every locale
    expect([
      ...duplicateTasks([
        ['t1', 'straße'],
        ['t2', 'STRASSE'],
        ['t3', ' Straße '],
      ]),
    ]).toEqual(['t1', 't3']);
    expect(() =>
      checkDefs([
        { ...BOOL, name: 'Straße' },
        { ...DATE, name: 'STRASSE' },
      ]),
    ).not.toThrow();
  });
});

describe('writeTaskFields', () => {
  it('seals the full set as a task.fields of the task and reads it into the store', async () => {
    const t = await taskWorld();
    const task = row(t);
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 21 }] }));
    const set: TaskFieldSet = {
      values: { [id('a')]: 3, [id('b')]: 'Ref', [id('c')]: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'] },
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
    };
    expect(await writeTaskFields(t.context, task, set)).toBe(21);
    const event = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event as {
      header: Record<string, unknown>;
    };
    expect(event.header).toMatchObject({ kind: 'task.fields', task: task.task_id, scope: WG, scope_id: t.wg });
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    expect(JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))))).toEqual(set);
    expect(t.ingested).toEqual([{ org: t.org, scope: t.wg, items: [{ scope_seq: 21, received_at: null, event }] }]);
  });

  it('refuses without rights, invalid sets and malformed answers', async () => {
    const t = await taskWorld();
    const task = row(t);
    const labels = Array.from({ length: LABELS_PER_TASK }, (_, index) => id(`l${index}`));
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 1 }] }));
    expect(await writeTaskFields(t.context, task, { values: {}, labels })).toBe(1);
    expect(await rejects(writeTaskFields(t.context, row(t, { wg_id: 'unknown' }), EMPTY_SET))).toBe('forbidden');
    // each refusal names its cause
    const TOO_MANY_VALUES = Object.fromEntries(
      Array.from({ length: VALUES_MAX + 1 }, (_, index) => [id(`v${index}`), index]),
    );
    const invalid: [TaskFieldSet, string][] = [
      [{ values: {}, labels: [...labels, 'one more'] }, 'labels_too_many'],
      // more than VALUES_MAX values (also of fields of other topics), as the agent tool refuses them before writing
      [{ values: TOO_MANY_VALUES, labels: [] }, 'values_too_many'],
      [
        { values: {}, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', '2804bad6-fe94-7a55-8f18-b2b37e300919'] },
        'request_invalid',
      ],
      [{ values: { [id('a')]: '' }, labels: [] }, 'text_invalid'],
      [{ values: { [id('a')]: 'x'.repeat(TEXT_MAX + 1) }, labels: [] }, 'text_invalid'],
      [{ values: { [id('a')]: 'two\nlines' }, labels: [] }, 'text_invalid'],
      // every ID of the contract is a UUIDv7: a field, an option and a label ID
      [{ values: { a: 1 }, labels: [] }, 'request_invalid'],
      [{ values: { [id('a')]: ['o1'] }, labels: [] }, 'request_invalid'],
      [{ values: {}, labels: ['l1'] }, 'request_invalid'],
    ];
    for (const [set, code] of invalid) expect(await rejects(writeTaskFields(t.context, task, set))).toBe(code);
    // exactly VALUES_MAX values and a text of exactly TEXT_MAX characters are written
    const MOST_VALUES = Object.fromEntries(Array.from({ length: VALUES_MAX }, (_, index) => [id(`v${index}`), index]));
    expect(await writeTaskFields(t.context, task, { values: MOST_VALUES, labels: [] })).toBe(1);
    expect(await writeTaskFields(t.context, task, { values: { [id('a')]: 'x'.repeat(TEXT_MAX) }, labels: [] })).toBe(1);
    for (const bad of [
      'x',
      { results: 'x' },
      { results: [] },
      { results: [{ scope_id: 'other', scope_seq: 1 }] },
      { results: [{ scope_id: t.wg, scope_seq: 'x' }] },
    ]) {
      t.client.on('POST /v1/events', () => bad);
      expect(await rejects(writeTaskFields(t.context, task, EMPTY_SET))).toBe('unavailable');
    }
  });

  it('reads the written set into no store when the hub answers after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', () => {
      // a sign-out while the set is sent
      t.store.reset();
      return { results: [{ id: 'x', scope_id: t.wg, scope_seq: 21 }] };
    });
    expect(await writeTaskFields(t.context, row(t), EMPTY_SET)).toBe(21);
    expect(t.ingested).toEqual([]);
  });
});

describe('reading the set of a task before an edit', () => {
  const T1 = '0190f000-0000-7000-8000-0000000000b1';
  const T2 = '0190f000-0000-7000-8000-0000000000b2';
  const locked = (t: TaskWorld, seq: number, task: string): EventEntry => ({
    ...entry(t, t.wg, seq, {}, null),
    status: 'locked',
    code: 'key_missing',
    header: { id: `${t.wg}-${seq}`, author: t.me.id, kind: 'task.fields', task },
  });
  const opened = async (t: TaskWorld, index: number) => {
    const event = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    return JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
  };

  it("reads the task's own task.fields newest first until one is found, then writes the changed full set", async () => {
    const t = await taskWorld();
    const task = row(t, { task_id: T1 });
    const targets: string[] = [];
    t.client
      .on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
        targets.push(target);
        // an empty newest page, then the page with the task's newest set
        return targets.length === 1
          ? { events: [], next_before: 9 }
          : { events: [{ scope_seq: 8, received_at: null, event: { header: { id: 'x' } } }], next_before: 3 };
      })
      .on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 21 }] }));
    // the set the hub holds (the test reader only records what it reads)
    putEvents(t.store, t.wg, [
      entry(
        t,
        t.wg,
        8,
        { kind: 'task.fields', task: T1 },
        { values: { [id('a')]: 1, [id('b')]: 'x' }, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] },
      ),
    ]);
    expect(await editTaskFields(t.context, task, (set) => withValue(set, id('a'), 2))).toBe(21);
    const query = { kinds: ['task.fields'], task: T1 };
    expect(targets).toEqual([
      eventsTarget(t.wg, query, { before: NEWEST }, PAGE_MAX),
      eventsTarget(t.wg, query, { before: 9 }, PAGE_MAX),
    ]);
    expect(await opened(t, 0)).toEqual({
      values: { [id('b')]: 'x', [id('a')]: 2 },
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
    });
  });

  it('reads to the start of a task without a set and starts from the empty set', async () => {
    const t = await taskWorld();
    let calls = 0;
    t.client
      .on(`GET /v1/scopes/${t.wg}/events`, () => {
        calls += 1;
        return { events: [], next_before: calls < 3 ? 10 - calls : null };
      })
      .on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 1 }] }));
    expect(await readTaskFields(t.context, row(t, { task_id: T2 }))).toBe(EMPTY_SET);
    expect(calls).toBe(3);
    await editTaskFields(t.context, row(t, { task_id: T2 }), (set) =>
      withLabels(set, ['2804bad6-fe94-7a55-8f18-b2b37e300919']),
    );
    expect(await opened(t, 0)).toEqual({ values: {}, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] });
  });

  it('reads nothing into the store and refuses when the hub answers after a sign-out', async () => {
    const t = await taskWorld();
    let pages: unknown = null;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      // a sign-out while the set is read: the task has none (read to the start)
      t.store.reset();
      pages = t.store.getState().pages;
      return { events: [], next_before: null };
    });
    expect(await rejects(readTaskFields(t.context, row(t, { task_id: T2 })))).toBe('unauthorized');
    expect(t.store.getState().pages).toBe(pages);
    expect(t.ingested).toEqual([]);
  });

  it('marks nothing and refuses when a sign-out comes while the last page enters the store', async () => {
    const t = await taskWorld();
    let pages: unknown = null;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    t.context.ingest.mockImplementationOnce(async () => {
      // a sign-out while the last page is read in: the task has none (read to the start)
      t.store.reset();
      pages = t.store.getState().pages;
    });
    expect(await rejects(readTaskFields(t.context, row(t, { task_id: T2 })))).toBe('unauthorized');
    expect(t.context.ingest).toHaveBeenCalledTimes(1);
    expect(t.store.getState().pages).toBe(pages);
  });

  it('refuses with unauthorized, not as locked, when a sign-out comes while a page with a set enters the store', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({
      events: [{ scope_seq: 8, received_at: null, event: { header: { id: 'x' } } }],
      next_before: null,
    }));
    t.context.ingest.mockImplementationOnce(async () => {
      // a sign-out while the page enters the store: its newest event is not settled in the next person's store
      t.store.reset();
    });
    expect(await rejects(readTaskFields(t.context, row(t, { task_id: T2 })))).toBe('unauthorized');
  });

  it('runs the edits of one task one at a time, each on a fresh read, and applies only label changes', async () => {
    const t = await taskWorld();
    const task = row(t, { task_id: T1 });
    const order: string[] = [];
    let seq = 10;
    // the hub's newest set of T1 (what an own read finds; the test reader only records, so the store gets it here)
    const hubHolds = (set: unknown) => {
      seq += 1;
      putEvents(t.store, t.wg, [entry(t, t.wg, seq, { kind: 'task.fields', task: T1 }, set)]);
    };
    hubHolds({ values: { [id('a')]: 1 }, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] });
    t.client
      .on(`GET /v1/scopes/${t.wg}/events`, () => {
        order.push('read');
        return { events: [{ scope_seq: seq, received_at: null, event: { header: { id: 'x' } } }], next_before: 1 };
      })
      .on('POST /v1/events', async (body) => {
        order.push('write');
        await new Promise((resolve) => setTimeout(resolve, 5));
        const event = (body as { events: { event: unknown }[] }).events[0]!.event;
        const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
        hubHolds(JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig)))));
        return { results: [{ id: 'x', scope_id: t.wg, scope_seq: seq }] };
      });
    // two quick edits: a value and a label; the second reads after the first was written
    const first = editTaskFields(t.context, task, (set) => withValue(set, id('a'), 2));
    const second = editTaskFields(t.context, task, (set) =>
      withLabelChanges(
        set,
        ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
        ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'],
      ),
    );
    await Promise.all([first, second]);
    expect(order).toEqual(['read', 'write', 'read', 'write']);
    expect(await opened(t, 1)).toEqual({
      values: { [id('a')]: 2 },
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'],
    });
    // someone else added l3 meanwhile: removing l1 in a picker that started from [l1, l2] keeps l3
    hubHolds({
      values: { [id('a')]: 2 },
      labels: [
        '2804bad6-fe94-7a55-8f18-b2b37e300919',
        '8a1cee43-6cba-7c14-889a-1883c9d886fc',
        '10dacdcc-fe87-77dc-8064-d57442e6fa7a',
      ],
    });
    await editTaskFields(t.context, task, (set) =>
      withLabelChanges(
        set,
        ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'],
        ['8a1cee43-6cba-7c14-889a-1883c9d886fc'],
      ),
    );
    expect(await opened(t, 2)).toEqual({
      values: { [id('a')]: 2 },
      labels: ['8a1cee43-6cba-7c14-889a-1883c9d886fc', '10dacdcc-fe87-77dc-8064-d57442e6fa7a'],
    });
    // a failed edit does not stop the next one
    const failing = editTaskFields(t.context, task, () => {
      throw new Error('boom');
    });
    const next = editTaskFields(t.context, task, (set) => withValue(set, id('a'), 3));
    await expect(failing).rejects.toThrow('boom');
    await next;
    expect(await opened(t, 3)).toEqual({
      values: { [id('a')]: 3 },
      labels: ['8a1cee43-6cba-7c14-889a-1883c9d886fc', '10dacdcc-fe87-77dc-8064-d57442e6fa7a'],
    });
  });

  it('writes nothing over unknown values: a failed read, a locked newest set, no right', async () => {
    const t = await taskWorld();
    const task = row(t, { task_id: T1 });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await rejects(editTaskFields(t.context, task, (set) => set))).toBe('unavailable');
    // the newest set cannot be opened: locked, the older verified one no longer counts
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 1, { kind: 'task.fields', task: T1 }, { values: { [id('a')]: 1 }, labels: [] }),
      locked(t, 2, T1),
    ]);
    const state = t.store.getState();
    expect(selectFieldsLocked(t.wg, T1)(state)).toBe(true);
    expect(selectTaskFields(t.wg, T1)(state)).toBeNull();
    expect(selectFieldsLocked(t.wg, T2)(state)).toBe(false);
    expect(selectFieldsLocked('unknown', T1)(state)).toBe(false);
    expect(await rejects(editTaskFields(t.context, task, (set) => set))).toBe('fields_locked');
    expect(await rejects(editTaskFields(t.context, row(t, { wg_id: 'unknown' }), (set) => set))).toBe('forbidden');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // a newer verified set opens it again
    putEvents(t.store, t.wg, [entry(t, t.wg, 3, { kind: 'task.fields', task: T1 }, { values: {}, labels: [] })]);
    expect(selectFieldsLocked(t.wg, T1)(t.store.getState())).toBe(false);
    expect(selectTaskFields(t.wg, T1)(t.store.getState())).toEqual({ values: {}, labels: [] });
  });
});

describe('loadTaskFields', () => {
  it('reads the task.fields pages of rows without a set, bounded per call', async () => {
    const t = await taskWorld();
    expect(fieldsList(t.org, t.wg)).toEqual({ org: t.org, scope: t.wg, query: { kinds: ['task.fields'] } });
    const targets: string[] = [];
    const own: string[] = [];
    let before = 100;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
      // the own read of a task still unknown after the bounded pages fails here: it stays unknown
      if (target.includes('task=')) {
        own.push(target);
        throw new HubError('unavailable', 503);
      }
      targets.push(target);
      before -= 1;
      return { events: [], next_before: before };
    });
    const rows = [row(t, { task_id: 't1' }), row(t, { task_id: 't2' })];
    putEvents(t.store, t.wg, [entry(t, t.wg, 1, { kind: 'task.fields', task: 't1' }, { values: {}, labels: [] })]);
    await loadTaskFields(t.context, rows);
    expect(targets).toHaveLength(10);
    expect(targets[0]).toBe(eventsTarget(t.wg, { kinds: ['task.fields'] }, { before: NEWEST }, PAGE_MAX));
    expect(own).toEqual([eventsTarget(t.wg, { kinds: ['task.fields'], task: 't2' }, { before: NEWEST }, PAGE_MAX)]);
    expect(knownTaskFields(t.store.getState(), rows[1]!)).toBeNull();
    targets.length = 0;
    await loadTaskFields(t.context, rows, 2);
    expect(targets).toEqual([
      eventsTarget(t.wg, { kinds: ['task.fields'] }, { before: 90 }, PAGE_MAX),
      eventsTarget(t.wg, { kinds: ['task.fields'] }, { before: 89 }, PAGE_MAX),
    ]);
    targets.length = 0;
    await loadTaskFields(t.context, [rows[0]!]);
    expect(targets).toEqual([]);
  });

  it('knows a task without any task.fields as empty once its workgroup was read to the start', async () => {
    const t = await taskWorld();
    const [plain, held, sealed] = [row(t, { task_id: 't1' }), row(t, { task_id: 't2' }), row(t, { task_id: 't3' })];
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 1, { kind: 'task.fields', task: 't2' }, { values: { [id('a')]: 1 }, labels: [] }),
      {
        ...entry(t, t.wg, 2, {}, null),
        status: 'locked',
        code: 'key_missing',
        header: { id: `${t.wg}-2`, author: t.me.id, kind: 'task.fields', task: 't3' },
      },
    ]);
    // not read to the start yet: a task without a set is unknown, not empty
    expect(knownTaskFields(t.store.getState(), plain)).toBeNull();
    expect(knownTaskFields(t.store.getState(), held)).toEqual({ values: { [id('a')]: 1 }, labels: [] });
    expect(knownTaskFields(t.store.getState(), sealed)).toBeNull();
    let pages = 0;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      pages += 1;
      return { events: [], next_before: pages < 2 ? 50 : null };
    });
    await loadTaskFields(t.context, [plain, held, sealed]);
    expect(pages).toBe(2);
    // read to the start: no task.fields is the empty set; a locked newest one stays unknown
    expect(knownTaskFields(t.store.getState(), plain)).toBe(EMPTY_SET);
    expect(knownTaskFields(t.store.getState(), sealed)).toBeNull();
    // nothing is read again
    await loadTaskFields(t.context, [plain, sealed]);
    expect(pages).toBe(2);
  });

  it('reads each row still unknown after the bounded pages on its own, 8 at a time, never twice at once', async () => {
    const t = await taskWorld();
    const rows = Array.from({ length: 10 }, (_, index) => row(t, { task_id: `t${index}` }));
    let running = 0;
    let most = 0;
    const own: string[] = [];
    t.client.on(`GET /v1/scopes/${t.wg}/events`, async (_body, target) => {
      // the workgroup's pages go on beyond the bound
      if (!target.includes('task=')) return { events: [], next_before: 5 };
      own.push(target);
      running += 1;
      most = Math.max(most, running);
      await new Promise((resolve) => setTimeout(resolve, 5));
      running -= 1;
      const task = new URLSearchParams(target.split('?')[1]).get('task')!;
      // t0 holds a set (the test reader only records: the store gets it here); the others have none
      if (task === 't0') {
        putEvents(t.store, t.wg, [
          entry(
            t,
            t.wg,
            3,
            { kind: 'task.fields', task },
            { values: {}, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] },
          ),
        ]);
        return { events: [{ scope_seq: 3, received_at: null, event: { header: { id: 'x' } } }], next_before: 2 };
      }
      return { events: [], next_before: null };
    });
    await Promise.all([loadTaskFields(t.context, rows, 1), loadTaskFields(t.context, rows, 1)]);
    // every row once, at most 8 at a time, although two calls asked for them
    expect(own).toHaveLength(10);
    expect(most).toBe(8);
    const state = t.store.getState();
    expect(knownTaskFields(state, rows[0]!)).toEqual({ values: {}, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] });
    for (const item of rows.slice(1)) expect(knownTaskFields(state, item)).toBe(EMPTY_SET);
    // known now: nothing is read on its own again
    await loadTaskFields(t.context, rows, 1);
    expect(own).toHaveLength(10);
  });

  it('reads no row on its own while the workgroup list could not be read', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    await loadTaskFields(t.context, [row(t, { task_id: 't1' })]);
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(1);
  });
});

describe('findHolders', () => {
  const page = (rows: unknown[], next: string | null) => ({ tasks: rows, next_before: next });

  it('finds the tasks of the topic holding the value in every readable workgroup, except the task itself', async () => {
    const t = await taskWorld();
    const wg2 = '0190f000-0000-7000-8000-0000000000d2';
    const key = filterKey({ topic: TOPIC });
    const rows = {
      t1: row(t, { task_id: 't1', topic_id: TOPIC }),
      t2: row(t, { task_id: 't2', topic_id: TOPIC }),
      t3: row(t, { task_id: 't3', topic_id: TOPIC }),
      t4: row(t, { task_id: 't4', topic_id: TOPIC, wg_id: wg2 }),
    };
    t.client
      .on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
        expect(target).toContain(`topic=${TOPIC}`);
        return target.includes('before=') ? page([rows.t3], null) : page([rows.t1, rows.t2], 'c1');
      })
      .on(`GET /v1/workgroups/${wg2}/tasks`, () => page([rows.t4], null))
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }))
      .on(`GET /v1/scopes/${wg2}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 1, { kind: 'task.fields', task: 't1' }, { values: { [id('ref')]: ' ABC-1 ' }, labels: [] }),
      entry(t, t.wg, 2, { kind: 'task.fields', task: 't2' }, { values: { [id('ref')]: 'abc-1' }, labels: [] }),
      entry(t, t.wg, 3, { kind: 'task.fields', task: 't3' }, { values: { [id('ref')]: 5 }, labels: [] }),
    ]);
    putEvents(t.store, wg2, [
      entry(t, wg2, 1, { kind: 'task.fields', task: 't4' }, { values: { [id('ref')]: 'Abc-1' }, labels: [] }),
    ]);
    const query = { wgs: [t.wg, wg2], topic: TOPIC, field: id('ref'), value: 'abc-1 ', task: 't2' };
    expect(await findHolders(t.context, query)).toEqual({ tasks: ['t1', 't4'], complete: true });
    expect([...taskList(t.store.getState().tasks, t.wg, key).ids].sort()).toEqual(['t1', 't2', 't3']);
    // the lists are read already: no new task pages
    const calls = t.client.calls.length;
    expect(await findHolders(t.context, { ...query, task: null, value: 'other' })).toEqual({
      tasks: [],
      complete: true,
    });
    expect(t.client.calls.slice(calls).filter((call) => call.target.includes('/tasks'))).toEqual([]);
  });

  it('is incomplete when a list fails or stops early, and reads every page to the end', async () => {
    const t = await taskWorld();
    const query = { wgs: [t.wg], topic: TOPIC, field: id('ref'), value: 'x', task: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await findHolders(t.context, query)).toEqual({ tasks: [], complete: false });

    const u = await taskWorld();
    // a further page that brings no rows but a further cursor reads on, to the end (complete)
    u.client.on(`GET /v1/workgroups/${u.wg}/tasks`, (_body, target) => {
      if (target.includes('before=c2')) return page([], null);
      return target.includes('before=') ? page([], 'c2') : page([row(u, { task_id: 't1' })], 'c1');
    });
    u.client.on(`GET /v1/scopes/${u.wg}/events`, () => ({ events: [], next_before: null }));
    expect(await findHolders(u.context, { ...query, wgs: [u.wg] })).toEqual({ tasks: [], complete: true });
    expect(u.client.of(`GET /v1/workgroups/${u.wg}/tasks`)).toHaveLength(3);

    // a further page that fails, or one that does not move the cursor, ends the reading (incomplete)
    for (const next of ['fail', 'same'] as const) {
      const w = await taskWorld();
      w.client.on(`GET /v1/workgroups/${w.wg}/tasks`, (_body, target) => {
        if (!target.includes('before=')) return page([row(w, { task_id: 't1' })], 'c1');
        if (next === 'fail') throw new HubError('unavailable', 503);
        return page([], 'c1');
      });
      w.client.on(`GET /v1/scopes/${w.wg}/events`, () => ({ events: [], next_before: null }));
      expect(await findHolders(w.context, { ...query, wgs: [w.wg] })).toEqual({ tasks: [], complete: false });
      expect(w.client.of(`GET /v1/workgroups/${w.wg}/tasks`)).toHaveLength(2);
    }

    const v = await taskWorld();
    let count = 0;
    // no cut-off: 150 pages (7500 tasks at the hub's page size) are read to the end, the holder on the last one found
    v.client.on(`GET /v1/workgroups/${v.wg}/tasks`, () => {
      count += 1;
      return page([row(v, { task_id: `t${count}`, topic_id: TOPIC })], count < 150 ? `c${count}` : null);
    });
    v.client.on(`GET /v1/scopes/${v.wg}/events`, () => ({ events: [], next_before: null }));
    putEvents(v.store, v.wg, [
      entry(v, v.wg, 1, { kind: 'task.fields', task: 't150' }, { values: { [id('ref')]: 'X' }, labels: [] }),
    ]);
    expect(await findHolders(v.context, { ...query, wgs: [v.wg] })).toEqual({ tasks: ['t150'], complete: true });
    expect(count).toBe(150);
  });

  it('waits for a load of the same list that runs already instead of counting the list as unread', async () => {
    const t = await taskWorld();
    const key = filterKey({ topic: TOPIC });
    const pending: (() => void)[] = [];
    t.client
      .on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
        // the first page answers late; the second at once
        const answer = target.includes('before=')
          ? page([row(t, { task_id: 't2', topic_id: TOPIC })], null)
          : page([row(t, { task_id: 't1', topic_id: TOPIC })], 'c1');
        return target.includes('before=') ? answer : new Promise((resolve) => pending.push(() => resolve(answer)));
      })
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 1, { kind: 'task.fields', task: 't2' }, { values: { [id('ref')]: 'X' }, labels: [] }),
    ]);
    // the table's own load of the topic list runs when the check starts
    const running = loadTasks(t.context, t.wg, key);
    expect(taskList(t.store.getState().tasks, t.wg, key).status).toBe('loading');
    // two checks at once: the second waits for the next page the first one reads
    const query = { wgs: [t.wg], topic: TOPIC, field: id('ref'), value: 'x', task: null };
    const found = [findHolders(t.context, query), findHolders(t.context, query)];
    await new Promise((resolve) => setTimeout(resolve, 5));
    pending.forEach((answer) => answer());
    await running;
    expect(await Promise.all(found)).toEqual([
      { tasks: ['t2'], complete: true },
      { tasks: ['t2'], complete: true },
    ]);
    // the first page was asked for once only (the running load), the second once by the first check
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(2);
  });

  it('waits between two pages for a further page that another check reads meanwhile', async () => {
    const t = await taskWorld();
    const pending: (() => void)[] = [];
    t.client
      .on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
        const answer = target.includes('before=')
          ? page([row(t, { task_id: 't2', topic_id: TOPIC })], null)
          : page([row(t, { task_id: 't1', topic_id: TOPIC })], 'c1');
        return new Promise((resolve) => pending.push(() => resolve(answer)));
      })
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 1, { kind: 'task.fields', task: 't2' }, { values: { [id('ref')]: 'X' }, labels: [] }),
    ]);
    // the first check reads the first page itself; the second waits for it, then reads the next page while the first
    // check is still between its own read and the next page: the first waits for that page instead of reading it again
    const query = { wgs: [t.wg], topic: TOPIC, field: id('ref'), value: 'x', task: null };
    const found = [findHolders(t.context, query), findHolders(t.context, query)];
    for (let answered = 0; answered < 2; answered += 1) {
      await vi.waitFor(() => expect(pending.length).toBeGreaterThan(0));
      pending.shift()!();
    }
    expect(await Promise.all(found)).toEqual([
      { tasks: ['t2'], complete: true },
      { tasks: ['t2'], complete: true },
    ]);
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(2);
  });

  it('names the tasks "not unique" over every task of the topic, per unique field', async () => {
    const t = await taskWorld();
    const unique: FieldDef = { id: id('ref'), name: 'Ref', type: 'text', unique: true };
    const plain: FieldDef = { id: id('note'), name: 'Note', type: 'text' };
    t.client
      .on(`GET /v1/workgroups/${t.wg}/tasks`, () =>
        page(
          ['t1', 't2', 't3', 't4'].map((id) => row(t, { task_id: id, topic_id: TOPIC })),
          null,
        ),
      )
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.wg, [
      entry(
        t,
        t.wg,
        1,
        { kind: 'task.fields', task: 't1' },
        { values: { [id('ref')]: 'A-1', [id('note')]: 'x' }, labels: [] },
      ),
      entry(
        t,
        t.wg,
        2,
        { kind: 'task.fields', task: 't2' },
        { values: { [id('ref')]: ' a-1 ', [id('note')]: 'x' }, labels: [] },
      ),
      entry(t, t.wg, 3, { kind: 'task.fields', task: 't3' }, { values: { [id('ref')]: 'B-1' }, labels: [] }),
    ]);
    // the topics of rows: each once, rows without a topic left out
    const rows = [row(t, { task_id: 't1', topic_id: TOPIC }), row(t, { task_id: 'x' }), row(t, { topic_id: TOPIC })];
    const scopes = topicScopes(rows);
    expect(scopes).toEqual([{ org: t.org, topic: TOPIC }]);
    expect(readableOf(t.store.getState(), t.org)).toContain(t.wg);
    expect(readableOf(t.store.getState(), 'unknown-org')).toEqual([]);
    const select = selectNotUnique(scopes);
    // without the topic's definitions: no unique field, nothing to scan
    expect(select(t.store.getState())).toEqual({ found: new Map(), unchecked: 0 });
    expect(selectScanKey(scopes)(t.store.getState())).toBe('');
    expect(await scanScopes(t.context, '')).toBe(true);
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(0);
    putEvents(t.store, t.org, [entry(t, t.org, 1, { kind: 'topic.fields', ref: TOPIC }, { fields: [unique, plain] })]);
    const scanKey = selectScanKey(scopes)(t.store.getState());
    expect(scanKey).toBe(`${t.org}|${TOPIC}|${readableOf(t.store.getState(), t.org).join(',')}`);
    // nothing read yet: no task of the topic is known
    expect([...select(t.store.getState()).found.get(id('ref'))!]).toEqual([]);
    // every task of the topic and every set of them read: complete
    expect(await scanScopes(t.context, scanKey)).toBe(true);
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)[0]!.target).toContain(`topic=${TOPIC}`);
    const answer = select(t.store.getState());
    const found = answer.found;
    expect([...found.keys()]).toEqual([id('ref')]);
    expect([...found.get(id('ref'))!].sort()).toEqual(['t1', 't2']);
    expect([...notUniqueTasks(found)].sort()).toEqual(['t1', 't2']);
    expect(answer.unchecked).toBe(0);
    // the same answer while the found tasks are the same
    putEvents(t.store, t.wg, [entry(t, t.wg, 4, { kind: 'task.fields', task: 't4' }, { values: {}, labels: [] })]);
    expect(select(t.store.getState())).toBe(answer);
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 5, { kind: 'task.fields', task: 't3' }, { values: { [id('ref')]: 'A-1' }, labels: [] }),
    ]);
    expect([...select(t.store.getState()).found.get(id('ref'))!].sort()).toEqual(['t1', 't2', 't3']);
    // a locked newest set is unknown, never "no value": it holds nothing here and is counted
    putEvents(t.store, t.wg, [
      {
        ...entry(t, t.wg, 6, {}, null),
        status: 'locked',
        code: 'key_missing',
        header: { id: `${t.wg}-6`, author: t.me.id, kind: 'task.fields', task: 't1' },
      },
    ]);
    const locked = select(t.store.getState());
    expect([...locked.found.get(id('ref'))!].sort()).toEqual(['t2', 't3']);
    expect(locked.unchecked).toBe(1);
    // a scan key without workgroups scans nothing
    const before = t.client.calls.length;
    expect(await scanScopes(t.context, `${t.org}|${TOPIC}|`)).toBe(true);
    expect(t.client.calls.slice(before)).toEqual([]);
  });

  it('is incomplete, never "no holder", when the sets of the tasks cannot be read', async () => {
    const t = await taskWorld();
    t.client
      .on(`GET /v1/workgroups/${t.wg}/tasks`, () => page([row(t, { task_id: 't1', topic_id: TOPIC })], null))
      .on(`GET /v1/scopes/${t.wg}/events`, () => {
        throw new HubError('unavailable', 503);
      });
    // the list was read to the end, but no `task.fields` page or own read answered: the set of t1 is unknown
    expect(await scanScopes(t.context, `${t.org}|${TOPIC}|${t.wg}`)).toBe(false);
    expect(taskList(t.store.getState().tasks, t.wg, filterKey({ topic: TOPIC })).status).toBe('ready');
  });

  it('stops a scan: no further read after the stop, also not after a wait for another load', async () => {
    const t = await taskWorld();
    const key = filterKey({ topic: TOPIC });
    let answer: (value: unknown) => void = () => undefined;
    t.client
      .on(`GET /v1/workgroups/${t.wg}/tasks`, () => new Promise((resolve) => (answer = resolve)))
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    // the table's own load of the topic list runs: the scan waits for it, and is stopped meanwhile
    const running = loadTasks(t.context, t.wg, key);
    const stop = new AbortController();
    const scan = scanScopes(t.context, `${t.org}|${TOPIC}|${t.wg}`, stop.signal);
    await new Promise((resolve) => setTimeout(resolve, 5));
    stop.abort();
    expect(await scan).toBe(false);
    // the load answers with a further page: nobody reads it, and no `task.fields` were read
    answer(page([row(t, { task_id: 't1', topic_id: TOPIC })], 'c1'));
    await running;
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(1);
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(0);
    // a scan stopped before it starts reads nothing
    expect(await scanScopes(t.context, `${t.org}|${TOPIC}|${t.wg}`, stop.signal)).toBe(false);
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(1);
    // a scan stopped while its own page is read ends there: no further page, an incomplete scan
    const u = await taskWorld();
    const halt = new AbortController();
    u.client
      .on(`GET /v1/workgroups/${u.wg}/tasks`, () => {
        halt.abort();
        return page([row(u, { task_id: 't1', topic_id: TOPIC })], 'c1');
      })
      .on(`GET /v1/scopes/${u.wg}/events`, () => ({ events: [], next_before: null }));
    expect(await scanTopic(u.context, [u.wg], TOPIC, halt.signal)).toMatchObject({ complete: false });
    expect(u.client.of(`GET /v1/workgroups/${u.wg}/tasks`)).toHaveLength(1);
    expect(u.client.of(`GET /v1/scopes/${u.wg}/events`)).toHaveLength(0);
  });

  it('never rejects a scan: a failing hub leaves it incomplete', async () => {
    const t = await taskWorld();
    t.client
      .on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
        throw new HubError('unavailable', 503);
      })
      .on(`GET /v1/scopes/${t.wg}/events`, () => {
        throw new HubError('unavailable', 503);
      });
    await expect(scanScopes(t.context, `${t.org}|${TOPIC}|${t.wg}`)).resolves.toBe(false);
    expect(taskList(t.store.getState().tasks, t.wg, filterKey({ topic: TOPIC })).status).toBe('error');
  });

  it("is incomplete when a holder's set is locked or its workgroup's sets could not be read", async () => {
    const lockedSet = (t: TaskWorld, seq: number, task: string): EventEntry => ({
      ...entry(t, t.wg, seq, {}, null),
      status: 'locked',
      code: 'key_missing',
      header: { id: `${t.wg}-${seq}`, author: t.me.id, kind: 'task.fields', task },
    });
    const query = { topic: TOPIC, field: id('ref'), value: 'x', task: 't0' };
    const t = await taskWorld();
    t.client
      .on(`GET /v1/workgroups/${t.wg}/tasks`, () =>
        page([row(t, { task_id: 't0', topic_id: TOPIC }), row(t, { task_id: 't1', topic_id: TOPIC })], null),
      )
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 1, { kind: 'task.fields', task: 't1' }, { values: { [id('ref')]: 'x' }, labels: [] }),
      lockedSet(t, 2, 't1'),
    ]);
    // t1's newest set is locked: its value is unknown, so the check is not complete (the older 'x' no longer counts)
    expect(await findHolders(t.context, { ...query, wgs: [t.wg] })).toEqual({ tasks: [], complete: false });
    // the task itself may be locked: only the other tasks count
    expect(await findHolders(t.context, { ...query, task: 't1', wgs: [t.wg] })).toEqual({ tasks: [], complete: true });

    const u = await taskWorld();
    u.client
      .on(`GET /v1/workgroups/${u.wg}/tasks`, () => page([row(u, { task_id: 't1', topic_id: TOPIC })], null))
      .on(`GET /v1/scopes/${u.wg}/events`, () => {
        throw new HubError('unavailable', 503);
      });
    // the task.fields pages failed: t1's set is unknown
    expect(await findHolders(u.context, { ...query, wgs: [u.wg] })).toEqual({ tasks: [], complete: false });
    // read to the end without a set: t1 holds no value, the check is complete
    u.client.on(`GET /v1/scopes/${u.wg}/events`, () => ({ events: [], next_before: null }));
    expect(await findHolders(u.context, { ...query, wgs: [u.wg] })).toEqual({ tasks: [], complete: true });
  });

  it('refuses a held value and, when the scan could not finish, any value (checkUnique)', async () => {
    const t = await taskWorld();
    t.client
      .on(`GET /v1/workgroups/${t.wg}/tasks`, () => page([row(t, { task_id: 't1', topic_id: TOPIC })], null))
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 1, { kind: 'task.fields', task: 't1' }, { values: { [id('ref')]: 'SEC-001' }, labels: [] }),
    ]);
    const query = { wgs: [t.wg], topic: TOPIC, field: id('ref'), value: 'sec-001', task: null };
    expect(await rejects(checkUnique(t.context, query))).toBe('duplicate');
    await expect(checkUnique(t.context, { ...query, value: 'SEC-002' })).resolves.toBeUndefined();
    // the holder itself may keep its value
    await expect(checkUnique(t.context, { ...query, task: 't1' })).resolves.toBeUndefined();
    const u = await taskWorld();
    u.client.on(`GET /v1/workgroups/${u.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await rejects(checkUnique(u.context, { ...query, wgs: [u.wg] }))).toBe('unique_unchecked');
  });

  it('checks the unique texts of a task moved into another topic, as the agent tool (checkMove)', async () => {
    const t = await taskWorld();
    const unique: FieldDef = { id: id('ref'), name: 'Ref', type: 'text', unique: true };
    t.client
      .on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }))
      .on(`GET /v1/workgroups/${t.wg}/tasks`, () => page([row(t, { task_id: 't1', topic_id: TOPIC })], null))
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.org, [
      entry(t, t.org, 1, { kind: 'topic.fields', ref: TOPIC }, { fields: [unique] }),
      entry(
        t,
        t.org,
        2,
        { kind: 'topic.fields', ref: TOPIC2 },
        { fields: [{ id: id('note'), name: 'Note', type: 'text' }] },
      ),
    ]);
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 1, { kind: 'task.fields', task: 't1' }, { values: { [id('ref')]: 'SEC-001' }, labels: [] }),
      entry(t, t.wg, 2, { kind: 'task.fields', task: 't2' }, { values: { [id('ref')]: ' sec-001' }, labels: [] }),
    ]);
    const moving = row(t, { task_id: 't2', topic_id: TOPIC2 });
    // t1 of the target topic holds the text
    expect(await rejects(checkMove(t.context, moving, TOPIC))).toBe('duplicate');
    // nothing to check: out of every topic, into the same topic, into a topic without a unique field
    await expect(checkMove(t.context, moving, null)).resolves.toBeUndefined();
    await expect(checkMove(t.context, moving, TOPIC2)).resolves.toBeUndefined();
    await expect(checkMove(t.context, moving, '0190f000-0000-7000-8000-0000000000c9')).resolves.toBeUndefined();
    const outside = row(t, { task_id: 't2', topic_id: null });
    await expect(checkMove(t.context, outside, TOPIC2)).resolves.toBeUndefined();
    // another text, or none: it moves
    putEvents(t.store, t.wg, [
      entry(
        t,
        t.wg,
        3,
        { kind: 'task.fields', task: 't2' },
        { values: { [id('ref')]: 'SEC-002', [id('note')]: 'x' }, labels: [] },
      ),
    ]);
    await expect(checkMove(t.context, moving, TOPIC)).resolves.toBeUndefined();
    putEvents(t.store, t.wg, [entry(t, t.wg, 4, { kind: 'task.fields', task: 't2' }, { values: {}, labels: [] })]);
    await expect(checkMove(t.context, moving, TOPIC)).resolves.toBeUndefined();
    // its values cannot be opened: they cannot be checked against a topic with a unique field (only there)
    putEvents(t.store, t.wg, [
      {
        ...entry(t, t.wg, 5, {}, null),
        status: 'locked',
        code: 'key_missing',
        header: { id: `${t.wg}-5`, author: t.me.id, kind: 'task.fields', task: 't2' },
      },
    ]);
    expect(await rejects(checkMove(t.context, moving, TOPIC))).toBe('unique_unchecked');
    await expect(checkMove(t.context, outside, TOPIC2)).resolves.toBeUndefined();
    // a failed read is passed on
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await rejects(checkMove(t.context, moving, TOPIC))).toBe('unavailable');
  });

  it('cannot check a move into a topic whose newest definitions it cannot read whole (checkMove)', async () => {
    const t = await taskWorld();
    const moving = row(t, { task_id: 't2', topic_id: TOPIC2 });
    const unique: FieldDef = { id: id('ref'), name: 'Ref', type: 'text', unique: true };
    let answer: () => unknown = () => ({ events: [], next_before: null });
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => answer());
    // an org without any definitions read: no unique field, it moves
    await expect(checkMove(t.context, moving, TOPIC)).resolves.toBeUndefined();
    // the newest definitions read from the hub did not verify: unknown, so the move cannot be checked
    putEvents(t.store, t.org, [
      { ...entry(t, t.org, 3, { kind: 'topic.fields', ref: TOPIC }, { fields: [unique] }), status: 'unverifiable' },
    ]);
    answer = () => ({
      events: [{ scope_seq: 3, received_at: null, event: { header: { kind: 'topic.fields', ref: TOPIC } } }],
      next_before: null,
    });
    expect(await rejects(checkMove(t.context, moving, TOPIC))).toBe('unique_unchecked');
    // the newest definitions are verified but outside the contract (a key of a newer client): they may hold a unique
    // field this client cannot see
    answer = () => ({ events: [], next_before: null });
    putEvents(t.store, t.org, [
      entry(t, t.org, 4, { kind: 'topic.fields', ref: TOPIC }, { fields: [unique], layout: 'wide' }),
    ]);
    expect(await rejects(checkMove(t.context, moving, TOPIC))).toBe('unique_unchecked');
    // any other failure to read is passed on
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    expect(await rejects(checkMove(t.context, moving, TOPIC))).toBe('unavailable');
  });

  it('refuses to build on a newest set of a task that did not verify (fields_locked)', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({
      events: [{ scope_seq: 8, received_at: null, event: { header: { id: 'x' } } }],
      next_before: 3,
    }));
    putEvents(t.store, t.wg, [
      {
        ...entry(t, t.wg, 8, { kind: 'task.fields', task: 't1' }, { values: {}, labels: [] }),
        status: 'unverifiable',
      },
    ]);
    expect(await rejects(readTaskFields(t.context, row(t, { task_id: 't1' })))).toBe('fields_locked');
    expect(t.client.of('POST /v1/events')).toEqual([]);
  });

  it('names the tasks of a list holding one value (a race of two writers)', () => {
    expect([
      ...duplicateTasks([
        ['t1', ' SEC-001'],
        ['t2', 'sec-001 '],
        ['t3', 'SEC-002'],
        ['t4', ''],
        ['t5', '  '],
        ['t6', 7],
        ['t7', null],
        ['t8', 'SEC-002 '],
        ['t9', 'SEC-003'],
      ]),
    ]).toEqual(['t1', 't2', 't3', 't8']);
    expect(duplicateTasks([]).size).toBe(0);
  });
});

describe('limits beyond U+FFFF', () => {
  const smile = '\u{1F600}';

  it('cuts a typed text by code points, never inside a character', () => {
    expect(cutCodePoints(smile.repeat(61), 60)).toBe(smile.repeat(60));
    expect(cutCodePoints(`a${smile}b`, 2)).toBe(`a${smile}`);
    const kept = 'kept';
    expect(cutCodePoints(kept, 60)).toBe(kept);
  });

  it('counts code points in a field name and an option label (60)', () => {
    expect(checkDefs([{ ...BOOL, name: smile.repeat(60) }])[0]!.name).toBe(smile.repeat(60));
    expect(() => checkDefs([{ ...BOOL, name: smile.repeat(61) }])).toThrow('request_invalid');
    const label = (text: string) => [{ ...SINGLE, options: [{ id: id('a'), label: text }] }];
    expect(checkDefs(label(smile.repeat(60)))[0]!.options![0]!.label).toBe(smile.repeat(60));
    expect(() => checkDefs(label(smile.repeat(61)))).toThrow('request_invalid');
  });

  it('counts code points in a text value (TEXT_MAX)', () => {
    expect(valueFits(TEXT, smile.repeat(TEXT_MAX))).toBe(true);
    expect(valueFits(TEXT, smile.repeat(TEXT_MAX + 1))).toBe(false);
  });
});
