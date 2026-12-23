// U-WEB-topic-settings (ADR-906 sections 1 and 2; WM-19b): the reads and writes of a topic's settings - the answers of
// the topic's work state, a workflow's facts and the topic's types checked against their contracts, the key of
// `topic.key` as the reader sees it, a prefix taken by another topic, the body of a new prefix, and the changes of the
// list of types (offer, hide, move, add) with their bounds.
import { describe, expect, it } from 'vitest';
import { openEvent } from '../../../src/core/crypto/event';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { epochKey, ORG } from '../../../src/core/log/state';
import { TOPIC_KEY_KIND, TYPE_KIND, WORKFLOW_KIND } from '../../../src/core/work/names';
import {
  addable,
  applyAction,
  baseEntries,
  checkedPrefix,
  defaultEntries,
  nextKeyBody,
  offersLikeNoList,
  parseTopicTypes,
  parseTopicWork,
  parseWorkflowFacts,
  prefixHolders,
  putTopicTypes,
  readTopicSettingsNames,
  readTopicTypes,
  readTopicWork,
  readWorkflowFacts,
  topicKey,
  topicKeyBody,
  type TopicTypeEntry,
  TOPIC_TYPES_MAX,
  withAdded,
  withHidden,
  withMoved,
  writeTopicKey,
} from '../../../src/core/work/topic-settings';
import { type TaskWorld, taskWorld } from '../tasks/world';
import { putSealed, sealed } from './fixtures';
import workFixture from '../../../../contracts/fixtures/api/org-topic-work.response/valid/basic.json';
import typesFixture from '../../../../contracts/fixtures/api/org-topic-types.response/valid/basic.json';

const TOPIC = '0190f000-0000-7000-8000-0000000c0001';
const OTHER = '0190f000-0000-7000-8000-0000000c0002';
const THIRD = '0190f000-0000-7000-8000-0000000c0003';
const FLOW = '0190f000-0000-7000-8000-0000000d0001';
const A = '0190f000-0000-7000-8000-0000000a0001';
const B = '0190f000-0000-7000-8000-0000000a0002';
const USER = '0190f000-0000-7000-8000-0000000000aa';
const AT = '2026-12-23T08:00:00.000Z';

/** The body of the `index`th event the page sent, opened with the organization's key. */
async function opened(t: TaskWorld, index: number): Promise<unknown> {
  const event = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!.event;
  const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
  return JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
}

const work = (extra: Record<string, unknown> = {}) => ({ topic: { topic_id: TOPIC, workflow_id: FLOW, ...extra } });
const entry = (issueType: string, typeId: string | null = null, hidden = false): TopicTypeEntry => ({
  issueType,
  typeId,
  hidden,
});
const own = (id: string, archived = false) => ({
  id,
  level: 'standard' as const,
  icon: 'feature' as const,
  color: null,
  archived,
});

describe('the answers of a topic', () => {
  it('reads the workflow and the start of the keys, and refuses an answer out of form', () => {
    expect(parseTopicWork(work(), TOPIC)).toEqual({ workflow: FLOW, keys: null });
    expect(parseTopicWork(work({ workflow_id: null, keys: null }), TOPIC)).toEqual({ workflow: null, keys: null });
    expect(parseTopicWork(work({ keys: { started_by: USER, started_at: AT, adopted: 3 } }), TOPIC)).toEqual({
      workflow: FLOW,
      keys: { startedBy: USER, startedAt: AT, adopted: 3 },
    });
    const fixture = workFixture as { topic: { topic_id: string } };
    expect(parseTopicWork(fixture, fixture.topic.topic_id)).not.toBeNull();
    for (const body of [
      null,
      { topic: 'no' },
      work({ topic_id: OTHER }),
      work({ workflow_id: 7 }),
      work({ keys: 'no' }),
      work({ keys: { started_by: 7, started_at: AT, adopted: 0 } }),
      work({ keys: { started_by: USER, started_at: '', adopted: 0 } }),
      work({ keys: { started_by: USER, started_at: AT, adopted: -1 } }),
      work({ keys: { started_by: USER, started_at: AT, adopted: 1.5 } }),
    ]) {
      expect(parseTopicWork(body, TOPIC)).toBeNull();
    }
  });

  it('reads the facts of a workflow and refuses an answer out of form', () => {
    const flow = (extra: Record<string, unknown> = {}) => ({
      workflow: { workflow_id: FLOW, live_statuses: 5, live_transitions: 9, archived_at: null, ...extra },
    });
    expect(parseWorkflowFacts(flow(), FLOW)).toEqual({
      id: FLOW,
      liveStatuses: 5,
      liveTransitions: 9,
      archived: false,
    });
    expect(parseWorkflowFacts(flow({ archived_at: AT }), FLOW)?.archived).toBe(true);
    for (const body of [
      null,
      flow({ workflow_id: OTHER }),
      flow({ live_statuses: 'x' }),
      flow({ live_transitions: 1.5 }),
      flow({ archived_at: 3 }),
    ]) {
      expect(parseWorkflowFacts(body, FLOW)).toBeNull();
    }
  });

  it('reads the list of types, hidden ones marked, and refuses an answer out of form', () => {
    const types = (items: unknown[], listed = true) => ({
      topic: { topic_id: TOPIC, listed, types: items, offered: 1, hidden: 0 },
    });
    expect(
      parseTopicTypes(
        types([
          { issue_type: 'story', type_id: null, hidden: false },
          { issue_type: 'custom', type_id: A, hidden: true },
        ]),
        TOPIC,
      ),
    ).toEqual({ listed: true, entries: [entry('story'), entry('custom', A, true)] });
    expect(parseTopicTypes(types([], false), TOPIC)).toEqual({ listed: false, entries: [] });
    const fixture = typesFixture as { topic: { topic_id: string } };
    expect(parseTopicTypes(fixture, fixture.topic.topic_id)).not.toBeNull();
    for (const body of [
      null,
      { topic: { topic_id: OTHER, listed: true, types: [] } },
      { topic: { topic_id: TOPIC, listed: 'yes', types: [] } },
      { topic: { topic_id: TOPIC, listed: true, types: 'no' } },
      types(Array.from({ length: TOPIC_TYPES_MAX + 1 }, () => ({ issue_type: 'task', type_id: null, hidden: false }))),
      types(['no']),
      types([{ issue_type: 'nope', type_id: null, hidden: false }]),
      types([{ issue_type: 'task', type_id: null, hidden: 'no' }]),
      types([{ issue_type: 'custom', type_id: null, hidden: false }]),
      types([{ issue_type: 'task', type_id: A, hidden: false }]),
    ]) {
      expect(parseTopicTypes(body, TOPIC)).toBeNull();
    }
  });
});

describe('the reads and writes of a topic', () => {
  it('reads the topic, its workflow and its types, and refuses an answer out of form', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/work`, () => work());
    t.client.on(`GET /v1/orgs/${t.org}/workflows/${FLOW}`, () => ({
      workflow: { workflow_id: FLOW, live_statuses: 3, live_transitions: 0, archived_at: null },
    }));
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({
      topic: { topic_id: TOPIC, listed: false, types: [], offered: 5, hidden: 0 },
    }));
    expect(await readTopicWork(t.context, t.org, TOPIC)).toEqual({ workflow: FLOW, keys: null });
    expect((await readWorkflowFacts(t.context, t.org, FLOW)).liveStatuses).toBe(3);
    expect(await readTopicTypes(t.context, t.org, TOPIC)).toEqual({ listed: false, entries: [] });
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/work`, () => ({}));
    t.client.on(`GET /v1/orgs/${t.org}/workflows/${FLOW}`, () => ({}));
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({}));
    await expect(readTopicWork(t.context, t.org, TOPIC)).rejects.toMatchObject({ code: 'unavailable' });
    await expect(readWorkflowFacts(t.context, t.org, FLOW)).rejects.toMatchObject({ code: 'unavailable' });
    await expect(readTopicTypes(t.context, t.org, TOPIC)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('stores the list of types with every entry named and reads the stored list back', async () => {
    const t = await taskWorld();
    t.client.on(`PUT /v1/orgs/${t.org}/topics/${TOPIC}/types`, (body) => ({
      topic: {
        topic_id: TOPIC,
        listed: true,
        types: (body as { types: unknown[] }).types,
        offered: 1,
        hidden: 1,
      },
    }));
    const stored = await putTopicTypes(t.context, t.org, TOPIC, [entry('task'), entry('custom', A, true)]);
    expect(stored).toEqual({ listed: true, entries: [entry('task'), entry('custom', A, true)] });
    expect(t.client.of(`PUT /v1/orgs/${t.org}/topics/${TOPIC}/types`)[0]!.body).toEqual({
      types: [
        { issue_type: 'task', type_id: null, hidden: false },
        { issue_type: 'custom', type_id: A, hidden: true },
      ],
    });
    t.client.on(`PUT /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({ topic: null }));
    await expect(putTopicTypes(t.context, t.org, TOPIC, [entry('task')])).rejects.toMatchObject({
      code: 'unavailable',
    });
  });

  it('reads the names of the workflows and of the own types to the start', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    await readTopicSettingsNames(t.context, t.org);
    const targets = t.client.of(`GET /v1/scopes/${t.org}/events`).map((call) => call.target);
    expect(targets.some((target) => target.includes(`kinds=${WORKFLOW_KIND}`))).toBe(true);
    expect(targets.some((target) => target.includes(`kinds=${TYPE_KIND}`))).toBe(true);
  });

  it('seals a prefix after reading the newest key of the topic, and refuses while that key is locked', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 900 }] }));
    putSealed(t.store, t.org, [sealed(t.org, 1, TOPIC_KEY_KIND, TOPIC, { key: 'PAY', former_keys: [] })]);
    await writeTopicKey(t.context, t.org, TOPIC, 'BILL');
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toContain(`ref=${TOPIC}`);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    // a topic without a key yet takes its first one
    await writeTopicKey(t.context, t.org, OTHER, 'WEB');
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
    const locked = sealed(t.org, 5, TOPIC_KEY_KIND, THIRD, null, 'locked');
    (locked.event as { header: Record<string, unknown> }).header.ref = THIRD;
    putSealed(t.store, t.org, [locked]);
    await expect(writeTopicKey(t.context, t.org, THIRD, 'OPS')).rejects.toMatchObject({ code: 'locked' });
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
  });
});

describe('the key of a topic', () => {
  it('says a prefix with its former ones, a locked key and none', async () => {
    const t = await taskWorld();
    expect(topicKey(undefined, TOPIC)).toEqual({ kind: 'none' });
    const locked = sealed(t.org, 4, TOPIC_KEY_KIND, OTHER, null, 'locked');
    (locked.event as { header: Record<string, unknown> }).header.ref = OTHER;
    putSealed(t.store, t.org, [
      sealed(t.org, 1, TOPIC_KEY_KIND, TOPIC, { key: 'PAY', former_keys: [] }),
      sealed(t.org, 2, TOPIC_KEY_KIND, TOPIC, { key: 'BILL', former_keys: ['PAY'] }),
      sealed(t.org, 3, TOPIC_KEY_KIND, THIRD, { key: 'bad', former_keys: [] }),
      locked,
    ]);
    const scope = t.store.getState().events[t.org];
    expect(topicKey(scope, TOPIC)).toEqual({ kind: 'set', key: 'BILL', former: ['PAY'] });
    expect(topicKey(scope, OTHER)).toEqual({ kind: 'locked' });
    // a body out of its contract is no prefix
    expect(topicKey(scope, THIRD)).toEqual({ kind: 'none' });
    // the prefixes other topics hold or held
    expect(prefixHolders(scope, OTHER, 'PAY')).toEqual([TOPIC]);
    expect(prefixHolders(scope, OTHER, 'BILL')).toEqual([TOPIC]);
    expect(prefixHolders(scope, TOPIC, 'BILL')).toEqual([]);
    expect(prefixHolders(scope, OTHER, 'NEW')).toEqual([]);
    expect(prefixHolders(undefined, OTHER, 'PAY')).toEqual([]);
  });

  it('keeps the newest body in form, as the agent tool and the sidebar read it, and writes the next key on it', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 900 }] }));
    const locked = sealed(t.org, 5, TOPIC_KEY_KIND, THIRD, null, 'locked');
    (locked.event as { header: Record<string, unknown> }).header.ref = THIRD;
    putSealed(t.store, t.org, [
      sealed(t.org, 1, TOPIC_KEY_KIND, TOPIC, { key: 'PAY', former_keys: ['OLD'] }),
      // a member sealed a newer body out of form: it is no prefix, so the one before it stays
      sealed(t.org, 2, TOPIC_KEY_KIND, TOPIC, { key: 'bad', former_keys: [] }),
      sealed(t.org, 3, TOPIC_KEY_KIND, OTHER, { key: 'WEB', former_keys: [] }),
      // former prefixes that repeat do not fit either (`taskkeys.fits`)
      sealed(t.org, 4, TOPIC_KEY_KIND, OTHER, { key: 'WEB', former_keys: ['DUP', 'DUP'] }),
      locked,
      // a body out of form after a locked one leaves the key locked
      sealed(t.org, 6, TOPIC_KEY_KIND, THIRD, { key: 'bad', former_keys: [] }),
    ]);
    const scope = t.store.getState().events[t.org];
    expect(topicKey(scope, TOPIC)).toEqual({ kind: 'set', key: 'PAY', former: ['OLD'] });
    expect(topicKey(scope, OTHER)).toEqual({ kind: 'set', key: 'WEB', former: [] });
    expect(topicKey(scope, THIRD)).toEqual({ kind: 'locked' });
    expect(prefixHolders(scope, OTHER, 'PAY')).toEqual([TOPIC]);
    expect(prefixHolders(scope, OTHER, 'OLD')).toEqual([TOPIC]);
    expect(prefixHolders(scope, TOPIC, 'DUP')).toEqual([]);
    // the next key keeps the prefix and the former ones, as the agent tool writes it
    await writeTopicKey(t.context, t.org, TOPIC, 'NEW');
    expect(await opened(t, 0)).toEqual({ key: 'NEW', former_keys: ['PAY', 'OLD'] });
    await expect(writeTopicKey(t.context, t.org, THIRD, 'OPS')).rejects.toMatchObject({ code: 'locked' });
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('takes a body only in its contract', () => {
    expect(topicKeyBody({ key: 'PAY', former_keys: ['OLD'] })).toEqual({ key: 'PAY', former: ['OLD'] });
    for (const body of [
      null,
      { key: 'PAY' },
      { key: 'PAY', former_keys: [], extra: 1 },
      { key: 7, former_keys: [] },
      { key: 'pay', former_keys: [] },
      { key: 'PAY', former_keys: 'no' },
      { key: 'PAY', former_keys: Array.from({ length: 11 }, (_, index) => `A${index}`) },
      { key: 'PAY', former_keys: ['PAY'] },
      { key: 'PAY', former_keys: ['bad'] },
      { key: 'PAY', former_keys: ['OLD', 'OLD'] },
    ]) {
      expect(topicKeyBody(body)).toBeNull();
    }
  });

  it('takes a prefix in upper case: a letter, then up to nine letters or digits', () => {
    expect(checkedPrefix('  pay ')).toBe('PAY');
    expect(checkedPrefix('Web2')).toBe('WEB2');
    expect(checkedPrefix('A123456789')).toBe('A123456789');
    for (const text of ['', '2PAY', 'PAY-1', 'A1234567890', 'PA Y']) expect(checkedPrefix(text)).toBeNull();
  });

  it('keeps the old prefix as the newest former one, a prefix taken back leaves the former ones, ten at most', () => {
    expect(nextKeyBody(null, 'PAY')).toEqual({ key: 'PAY', former_keys: [] });
    expect(nextKeyBody({ key: 'PAY', former: [] }, 'BILL')).toEqual({ key: 'BILL', former_keys: ['PAY'] });
    expect(nextKeyBody({ key: 'BILL', former: ['PAY'] }, 'PAY')).toEqual({ key: 'PAY', former_keys: ['BILL'] });
    expect(nextKeyBody({ key: 'PAY', former: ['OLD'] }, 'PAY')).toEqual({ key: 'PAY', former_keys: ['OLD'] });
    const many = Array.from({ length: 10 }, (_, index) => `F${index}`);
    expect(nextKeyBody({ key: 'NOW', former: many }, 'NEXT').former_keys).toEqual(['NOW', ...many.slice(0, 9)]);
  });
});

describe('the list of types of a topic', () => {
  const owns = [own(A), own(B, true)];

  it('offers the built-in types and the live own types without a list, and starts a change from it', () => {
    expect(defaultEntries(owns)).toEqual([
      entry('epic'),
      entry('story'),
      entry('task'),
      entry('bug'),
      entry('subtask'),
      entry('custom', A),
    ]);
    expect(baseEntries({ listed: false, entries: [] }, owns)).toHaveLength(6);
    const listed = { listed: true, entries: [entry('task')] };
    expect(baseEntries(listed, owns)).toBe(listed.entries);
  });

  it('hides and offers an entry, never the last offered one', () => {
    const list = [entry('task'), entry('custom', A)];
    expect(withHidden(list, entry('task'), true, owns)).toEqual([entry('task', null, true), entry('custom', A)]);
    expect(withHidden([entry('task', null, true), entry('custom', A)], entry('custom', A), true, owns)).toBeNull();
    expect(withHidden([entry('task', null, true)], entry('task', null, true), false, owns)).toEqual([entry('task')]);
  });

  it('counts only an offered entry that is built-in or a live own type, as the hub does', () => {
    // B is archived: a list that offers only it offers like no list - every type (`store.offered`)
    const list = [entry('task'), entry('custom', B), entry('bug', null, true)];
    expect(withHidden(list, entry('task'), true, owns)).toBeNull();
    expect(withHidden([...list, entry('custom', A)], entry('task'), true, owns)).toEqual([
      entry('task', null, true),
      entry('custom', B),
      entry('bug', null, true),
      entry('custom', A),
    ]);
    // an own type the organization's list does not name is no live one either
    expect(withHidden([entry('task'), entry('custom', 'gone')], entry('task'), true, owns)).toBeNull();
    // offering is never refused
    expect(withHidden([entry('task', null, true), entry('custom', B)], entry('task', null, true), false, owns)).toEqual(
      [entry('task'), entry('custom', B)],
    );
    expect(offersLikeNoList({ listed: true, entries: [entry('task', null, true), entry('custom', B)] }, owns)).toBe(
      true,
    );
    expect(offersLikeNoList({ listed: true, entries: [entry('task'), entry('custom', B)] }, owns)).toBe(false);
    expect(offersLikeNoList({ listed: false, entries: [] }, owns)).toBe(false);
  });

  it('moves an entry one step, never out of the list', () => {
    const list = [entry('task'), entry('bug'), entry('story')];
    expect(withMoved(list, entry('bug'), -1)).toEqual([entry('bug'), entry('task'), entry('story')]);
    expect(withMoved(list, entry('bug'), 1)).toEqual([entry('task'), entry('story'), entry('bug')]);
    expect(withMoved(list, entry('task'), -1)).toBeNull();
    expect(withMoved(list, entry('story'), 1)).toBeNull();
    expect(withMoved(list, entry('epic'), 1)).toBeNull();
  });

  it('applies an action by its type to the list as it is now, and refuses one that no longer applies', () => {
    const list = [entry('task'), entry('bug', null, true), entry('custom', B)];
    expect(applyAction(list, { kind: 'hide', entry: entry('task') }, owns)).toEqual({ kind: 'last' });
    expect(applyAction(list, { kind: 'offer', entry: entry('bug', null, true) }, owns)).toEqual({
      kind: 'apply',
      entries: [entry('task'), entry('bug'), entry('custom', B)],
      place: 2,
    });
    expect(applyAction(list, { kind: 'move', entry: entry('custom', B), by: -1 }, owns)).toEqual({
      kind: 'apply',
      entries: [entry('task'), entry('custom', B), entry('bug', null, true)],
      place: 2,
    });
    expect(applyAction(list, { kind: 'add', entry: entry('custom', A) }, owns)).toEqual({
      kind: 'apply',
      entries: [...list, entry('custom', A)],
      place: 4,
    });
    for (const action of [
      { kind: 'hide', entry: entry('bug') },
      { kind: 'offer', entry: entry('task', null, true) },
      { kind: 'hide', entry: entry('epic') },
      { kind: 'move', entry: entry('task'), by: -1 },
      { kind: 'add', entry: entry('task') },
      // an own type archived since is no longer added
      { kind: 'add', entry: entry('custom', B) },
    ] as const) {
      expect(applyAction(list, action, owns)).toEqual({ kind: 'changed' });
    }
    const full = Array.from({ length: TOPIC_TYPES_MAX }, (_, index) => entry('custom', `id-${index}`));
    expect(applyAction(full, { kind: 'add', entry: entry('epic') }, owns)).toEqual({ kind: 'changed' });
  });

  it('adds a type the list does not name yet, offered, never beyond the bound or twice', () => {
    const list = [entry('task')];
    expect(addable(list, owns)).toEqual([
      entry('epic'),
      entry('story'),
      entry('bug'),
      entry('subtask'),
      entry('custom', A),
    ]);
    expect(withAdded(list, entry('custom', A, true))).toEqual([entry('task'), entry('custom', A)]);
    expect(withAdded(list, entry('task'))).toBeNull();
    const full = Array.from({ length: TOPIC_TYPES_MAX }, (_, index) => entry('custom', `id-${index}`));
    expect(withAdded(full, entry('epic'))).toBeNull();
  });
});
