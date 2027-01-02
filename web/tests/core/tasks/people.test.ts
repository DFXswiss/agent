// U-WEB-ui-tasks (the dashboard by responsible person, 06-web.md section 5.1a): the hub's open tasks per person
// (`people=1` of the counters, every answer form), the responsible person of a row (the person wins; else the signed
// opener, an agent read as its user; a captured task without an agent has its opener; unknown while not read), the
// grouping's keys and order (the hub's people first, also without loaded rows; no group "without a person"), and
// "only open tasks" as a hub filter of the list.
import { describe, expect, it } from 'vitest';
import { CERT_VERSION_REPLACING, signCert } from '../../../src/core/crypto/agent';
import { HubError } from '../../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { setLog } from '../../../src/core/store/slices/orgs';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { filterKey, filterParams, matchesFilter, OPEN, OPEN_QUERY, withOpen } from '../../../src/core/tasks/filters';
import { groupKeys, groupRows, openRows, personGroups, ungrouped, UNKNOWN } from '../../../src/core/tasks/grouping';
import { titleList } from '../../../src/core/tasks/list';
import { pagesKey } from '../../../src/core/tasks/paged-list';
import {
  attributionOf as responsibleOf,
  awaitedOpeners,
  pullOpeners,
  loadPeopleCounts,
  parsePeople,
  peopleTarget,
  PERSON,
} from '../../../src/core/tasks/people';
import { setPage } from '../../../src/core/store/slices/pages';
import { countingOfError } from '../../../src/core/tasks/counts';
import { actor } from '../log/world';

const person = (id: string) => ({ kind: 'person', person: id });
const PENDING = { kind: 'pending' };
const UNRESOLVABLE = { kind: 'unresolvable' };
import { taskRow, taskWorld, type TaskWorld } from './world';

const P1 = '01900000-0000-7000-8000-000000000001';
const P2 = '01900000-0000-7000-8000-000000000002';
const P3 = '01900000-0000-7000-8000-000000000003';

const item = (person_id: string, open: number, active: number) => ({ person_id, open, active });
const ANSWER = { total: 3, people: { items: [item(P1, 2, 1), item(P2, 1, 0)], complete: true } };

const row = (t: TaskWorld, id: string, overrides: Record<string, unknown> = {}) =>
  taskRow(t, { task_id: id, wg_id: t.wg, ...overrides }) as TaskRow;

function meta(t: TaskWorld, seq: number, task: string, author: string): EventEntry {
  return {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `m${seq}` } },
    status: 'verified',
    code: null,
    header: { id: `m${seq}`, kind: 'task.meta', task, author, ts: '2026-12-12T00:00:00.000Z' },
    body: { title: `task ${task}` },
  };
}

describe('the hub figures per person', () => {
  it('asks the counters of the same scope with people=1', () => {
    expect(peopleTarget(['o'], null)).toBe('/v1/orgs/o/tasks/counts?people=1');
    expect(peopleTarget(['o'], 'status=todo', ['w'])).toBe('/v1/orgs/o/tasks/counts?status=todo&wg=w&people=1');
    expect(peopleTarget(['a', 'b'], null, [], ['c'])).toBe('/v1/me/tasks/counts?exclude_org=c&people=1');
    expect(peopleTarget(['a', 'b'], null, ['w1', 'w2'])).toBe('/v1/me/tasks/counts?wg=w1&wg=w2&people=1');
    // "only open tasks" travels as the hub's query of the open statuses
    const open = new URLSearchParams(peopleTarget(['o'], withOpen(null, true)).split('?')[1]);
    expect([open.get('query'), open.get('people')]).toEqual([OPEN_QUERY, '1']);
  });

  it('reads the people in the hub order and whether they are all', async () => {
    const asked: string[] = [];
    const context = { client: { request: async (_method: string, target: string) => (asked.push(target), ANSWER) } };
    const found = await loadPeopleCounts(context as never, ['o'], null);
    expect(asked).toEqual(['/v1/orgs/o/tasks/counts?people=1']);
    expect(found.order).toEqual([P1, P2]);
    expect(found.counts.get(P1)).toEqual({ open: 2, active: 1 });
    expect(found.complete).toBe(true);
    const more = { people: { items: [], complete: false } };
    expect(parsePeople(more)).toEqual({ order: [], counts: new Map(), complete: false });
  });

  it('takes no answer of another form - also no entry without a person - as figures', async () => {
    const bad: unknown[] = [
      null,
      'x',
      { total: 1 },
      { people: null },
      { people: { items: {}, complete: true } },
      { people: { items: [], complete: 'yes' } },
      { people: { items: [null], complete: true } },
      { people: { items: [{ open: 1, active: 0 }], complete: true } },
      { people: { items: [{ person_id: null, open: 1, active: 0 }], complete: true } },
      { people: { items: [item('none', 1, 0)], complete: true } },
      { people: { items: [item(P1, 0, 0)], complete: true } },
      { people: { items: [item(P1, 1, -1)], complete: true } },
      { people: { items: [item(P1, 1, 2)], complete: true } },
      { people: { items: [item(P1, 1.5, 0)], complete: true } },
      { people: { items: [item(P1, 1, 0), item(P1, 2, 0)], complete: true } },
    ];
    for (const body of bad) {
      expect(parsePeople(body)).toBeNull();
      const context = { client: { request: async () => body } };
      await expect(loadPeopleCounts(context as never, ['o'], null)).rejects.toBeInstanceOf(HubError);
    }
  });

  it('names a counting answer as such and never as figures per person (KEPT-COUNTS)', async () => {
    const context = { client: { request: async () => ({ counting: { reason: 'marked' } }) } };
    const failed = await loadPeopleCounts(context as never, ['o'], null).catch((error) => error);
    expect(countingOfError(failed)).toBe('marked');
  });

  it('reads the task states of DFX Work per person, none from an older hub (DFX-WORK-STATES)', () => {
    const states = { merge: 1, waiting: 1, working: 1, pending: 0, unknown: 0, noagent: 0, done: 0 };
    const found = parsePeople({ people: { items: [{ ...item(P1, 4, 1), by_work_state: states }], complete: true } });
    expect(found?.counts.get(P1)).toEqual({ open: 4, active: 1, byWorkState: states });
    // an older hub names none: the entry has no states, never derived ones
    expect('byWorkState' in parsePeople(ANSWER)!.counts.get(P1)!).toBe(false);
    // whether the hub counts them is the answer's form: an entry's states, or the counters' own `by_work_state` also
    // when nobody has an open task
    expect(found?.workStates).toBe(true);
    expect(parsePeople(ANSWER)!.workStates).toBeUndefined();
    const nobody = { by_work_state: states, people: { items: [], complete: true } };
    expect(parsePeople(nobody)).toEqual({ order: [], counts: new Map(), complete: true, workStates: true });
    // a hub from before a wait or an unknown state names none of them: they count 0
    const before = { ...states, pending: undefined, unknown: undefined };
    const older = { people: { items: [{ ...item(P1, 4, 1), by_work_state: before }], complete: true } };
    expect(parsePeople(older)?.counts.get(P1)).toEqual({ open: 4, active: 1, byWorkState: states });
    for (const bad of [
      { ...states, done: undefined },
      { ...states, no_agent: 0, noagent: undefined },
      { ...states, merge: -1 },
      { ...states, merge: 1.5 },
      // more tasks in the states than the person's open ones
      { ...states, noagent: 2 },
      'x',
      null,
    ]) {
      expect(
        parsePeople({ people: { items: [{ ...item(P1, 4, 1), by_work_state: bad }], complete: true } }),
      ).toBeNull();
    }
  });
});

describe('the responsible person of a row', () => {
  it('is the person, else the signed opener read as a person; unknown until both are read', async () => {
    const t = await taskWorld({ member: true });
    const state = () => t.store.getState();
    // a captured task nobody started: its opener; the person wins over the opener
    putEvents(t.store, t.wg, [meta(t, 1, 'captured', t.me.id), meta(t, 2, 'assigned', t.me.id)]);
    expect(responsibleOf(state(), row(t, 'captured'))).toEqual(person(t.me.id));
    expect(responsibleOf(state(), row(t, 'assigned', { assignee_id: t.ada.id }))).toEqual(person(t.ada.id));
    // an opener that is an agent counts for its user (ADR-082)
    const bot = await actor('people bot');
    const pub = bot.identity.public();
    const cert = await signCert(
      t.me.identity.sig.privateKey,
      { agent: bot.id, pub, user: t.me.id, gen: 1 },
      CERT_VERSION_REPLACING,
    );
    t.world.add(bot);
    await t.world.batch(bot, [{ type: 'agent_add', subject: bot.id, user: t.me.id, pub, gen: 1, cert }], {
      keys: t.world.ring(t.ada.id),
    });
    setLog(t.store, t.org, t.world.log!);
    putEvents(t.store, t.wg, [meta(t, 3, 'by-agent', bot.id)]);
    expect(responsibleOf(state(), row(t, 'by-agent'))).toEqual(person(t.me.id));
    // a person that is an agent counts for its user too
    expect(responsibleOf(state(), row(t, 'captured', { assignee_id: bot.id }))).toEqual(person(t.me.id));
    // the opener not read yet: no person yet (never a group "without a person")
    expect(responsibleOf(state(), row(t, 'unread'))).toEqual(PENDING);
    expect(groupKeys(state(), row(t, 'unread'), PERSON)).toEqual([UNKNOWN]);
    expect(groupKeys(state(), row(t, 'by-agent'), PERSON)).toEqual([t.me.id]);
  });

  it('is unknown while the organization log is not verified', async () => {
    const t = await taskWorld({ member: true });
    const orphan = row(t, 'x', { org_id: 'another-org', assignee_id: P1 });
    expect(responsibleOf(t.store.getState(), orphan)).toEqual(PENDING);
  });
});

describe('a row whose opener can never be known', () => {
  it('is reported apart from one not read yet and stands in no group', async () => {
    const t = await taskWorld();
    const state = () => t.store.getState();
    // a device of the workgroup: a member of the verified log that is no person
    const [dev1] = t.devices;
    await t.world.batch(t.me, [
      { type: 'device_assign', device: dev1!.id, wg: t.wg, platform_seq: t.platform.seqs.get(dev1!.id)! },
    ]);
    setLog(t.store, t.org, t.world.log!);
    // the task.meta is read: its author is no member of the log, or only a device wrote one
    putEvents(t.store, t.wg, [meta(t, 1, 'stranger', P3), meta(t, 2, 'device', dev1!.id)]);
    expect(responsibleOf(state(), row(t, 'stranger'))).toEqual(UNRESOLVABLE);
    expect(groupKeys(state(), row(t, 'stranger'), PERSON)).toEqual([]);
    // only a device wrote it (a task a person request captured) and nobody is its person: its owner, the person the
    // hub counts it for (Review 2 decision) - an owner the log does not know leaves it unresolvable
    expect(responsibleOf(state(), row(t, 'device', { assignee_id: null }))).toEqual(person(t.me.id));
    expect(groupKeys(state(), row(t, 'device'), PERSON)).toEqual([t.me.id]);
    expect(responsibleOf(state(), row(t, 'device', { owner_id: P2 }))).toEqual(UNRESOLVABLE);
    expect(groupKeys(state(), row(t, 'device', { owner_id: P2 }), PERSON)).toEqual([]);
    // a device first and then an author the log does not know: never
    putEvents(t.store, t.wg, [meta(t, 4, 'device', P3)]);
    expect(responsibleOf(state(), row(t, 'device'))).toEqual(UNRESOLVABLE);
    putEvents(t.store, t.wg, [meta(t, 5, 'device-only', dev1!.id)]);
    // an owner that is an agent counts for its user
    const bot = await actor('device owner bot');
    const pub = bot.identity.public();
    const cert = await signCert(
      t.me.identity.sig.privateKey,
      { agent: bot.id, pub, user: t.me.id, gen: 1 },
      CERT_VERSION_REPLACING,
    );
    t.world.add(bot);
    await t.world.batch(bot, [{ type: 'agent_add', subject: bot.id, user: t.me.id, pub, gen: 1, cert }], {
      keys: t.world.ring(t.me.id),
    });
    setLog(t.store, t.org, t.world.log!);
    expect(responsibleOf(state(), row(t, 'device-only', { owner_id: bot.id }))).toEqual(person(t.me.id));
    // a person given to the task still names it
    expect(responsibleOf(state(), row(t, 'device', { assignee_id: P1 }))).toEqual(person(P1));
    // nothing read of it yet: not read yet, "Loading …"
    expect(responsibleOf(state(), row(t, 'unread'))).toEqual(PENDING);
    expect(groupKeys(state(), row(t, 'unread'), PERSON)).toEqual([UNKNOWN]);
    // its title event is unverifiable: never readable
    putEvents(t.store, t.wg, [
      { ...meta(t, 3, 'broken', t.me.id), status: 'unverifiable', code: 'sig_invalid', header: null, body: null },
    ]);
    expect(responsibleOf(state(), row(t, 'broken', { title_event_id: 'm3' }))).toEqual(UNRESOLVABLE);
    // every title page of the workgroup read, and still no task.meta: never; an older page left: not yet
    const key = pagesKey(titleList(t.org, t.wg));
    setPage(t.store, key, { status: 'ready', before: 7 });
    expect(responsibleOf(state(), row(t, 'unread'))).toEqual(PENDING);
    setPage(t.store, key, { status: 'loading', before: null });
    expect(responsibleOf(state(), row(t, 'unread'))).toEqual(PENDING);
    setPage(t.store, key, { status: 'ready', before: null });
    expect(responsibleOf(state(), row(t, 'unread'))).toEqual(UNRESOLVABLE);
    // ... unless the row names a title event the store does not hold yet: its task.meta may come after the row (or a
    // dropped live channel lost it) - not read yet, and read on its own (`task=`)
    const late = row(t, 'late', { title_event_id: 'm9' });
    expect(responsibleOf(state(), late)).toEqual(PENDING);
    expect(groupKeys(state(), late, PERSON)).toEqual([UNKNOWN]);
    expect(awaitedOpeners(state(), [late, row(t, 'unread'), row(t, 'stranger')]).map((found) => found.task_id)).toEqual(
      ['late'],
    );
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    await pullOpeners(t.context, [late, row(t, 'unread')]);
    const pulled = t.client.of(`GET /v1/scopes/${t.wg}/events`).map((call) => call.target);
    expect(pulled).toHaveLength(1);
    expect(new URLSearchParams(pulled[0]!.split('?')[1]).get('task')).toBe('late');
    // a failed pull leaves it waiting for the next one
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(pullOpeners(t.context, [late])).resolves.toBeUndefined();
    expect(responsibleOf(state(), late)).toEqual(PENDING);
    // the event arrives: its author is the person
    putEvents(t.store, t.wg, [meta(t, 9, 'late', t.me.id)]);
    expect(responsibleOf(state(), late)).toEqual(person(t.me.id));
    expect(awaitedOpeners(state(), [late])).toEqual([]);
    // the pages not read to the start: nothing to read on its own (`titles` goes on)
    setPage(t.store, key, { status: 'ready', before: 3 });
    expect(awaitedOpeners(state(), [row(t, 'late2', { title_event_id: 'm10' })])).toEqual([]);
    setPage(t.store, key, { status: 'ready', before: null });
    // the screen names such rows: they are the rows without a group
    const rows = [row(t, 'stranger'), row(t, 'unread'), row(t, 'device', { assignee_id: P1 })];
    expect(ungrouped(rows, (found) => groupKeys(state(), found, PERSON)).map((found) => found.task_id)).toEqual([
      'stranger',
      'unread',
    ]);
  });
});

describe('the open rows of a group', () => {
  it('count only the rows that are not completed', async () => {
    const t = await taskWorld();
    const rows = [
      row(t, 'a', { status: 'todo' }),
      row(t, 'b', { status: 'inProgress' }),
      row(t, 'c', { status: 'completed', state: 'closed' }),
    ];
    expect(openRows(rows)).toBe(2);
    expect(openRows([])).toBe(0);
  });
});

describe('the groups by person', () => {
  const people = {
    order: [P2, P1],
    counts: new Map([
      [P2, { open: 5, active: 1 }],
      [P1, { open: 1, active: 0 }],
    ]),
  };

  it('follow the hub: its people first (also without loaded rows), then the other rows by name, unknown last', () => {
    const rows = [
      { id: 'a', key: P1 },
      { id: 'b', key: P3 },
      { id: 'c', key: UNKNOWN },
    ];
    const names: Record<string, string> = { [P1]: 'Ada', [P2]: 'Bob', [P3]: 'Cy', [UNKNOWN]: 'Loading' };
    const groups = groupRows(
      rows,
      PERSON,
      (found) => [found.key],
      (key) => names[key]!,
    );
    expect(groups.map((group) => group.key)).toEqual([P1, P3, UNKNOWN]);
    const ordered = personGroups(groups, { ...people, complete: true });
    expect(ordered.map((group) => [group.key, group.rows.map((found) => found.id)])).toEqual([
      [P2, []],
      [P1, ['a']],
      [P3, ['b']],
      [UNKNOWN, ['c']],
    ]);
    // without the hub's figures (not read, or failed) the groups of the rows as they are
    expect(personGroups(groups, null)).toEqual(groups);
    expect(personGroups(groups, null)).not.toBe(groups);
    expect(personGroups(groups, null, true)).toEqual(groups);
    // a filter of the browser narrows the rows: a person of the hub without a row that passes is no group
    const narrowed = personGroups(groups, { ...people, complete: true }, true);
    expect(narrowed.map((group) => group.key)).toEqual([P1, P3, UNKNOWN]);
  });
});

describe('only open tasks', () => {
  it('is a hub filter of the list: the query of the open statuses, and a row that is not completed', async () => {
    const t = await taskWorld();
    const key = withOpen('status=todo', true);
    expect(key).toBe('status=todo&open=1');
    expect(withOpen('status=todo', false)).toBe('status=todo');
    expect(withOpen(null, true)).toBe(filterKey({ open: OPEN }));
    const params = new URLSearchParams();
    filterParams(withOpen(null, true), params);
    expect([...params]).toEqual([['query', OPEN_QUERY]]);
    expect(JSON.parse(OPEN_QUERY)).toEqual({ where: { field: 'status', op: 'in', values: ['todo', 'inProgress'] } });
    const open = withOpen(null, true);
    expect(matchesFilter(open, row(t, 'a', { status: 'todo' }))).toBe(true);
    expect(matchesFilter(open, row(t, 'b', { status: 'inProgress' }))).toBe(true);
    expect(matchesFilter(open, row(t, 'c', { status: 'completed', state: 'closed' }))).toBe(false);
    expect(matchesFilter(null, row(t, 'c', { status: 'completed', state: 'closed' }))).toBe(true);
  });
});
