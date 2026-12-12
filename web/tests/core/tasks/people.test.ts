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
import { groupKeys, groupRows, personGroups, UNKNOWN } from '../../../src/core/tasks/grouping';
import { loadPeopleCounts, parsePeople, peopleTarget, PERSON, responsibleOf } from '../../../src/core/tasks/people';
import { actor } from '../log/world';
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
});

describe('the responsible person of a row', () => {
  it('is the person, else the signed opener read as a person; unknown until both are read', async () => {
    const t = await taskWorld({ member: true });
    const state = () => t.store.getState();
    // a captured task nobody started: its opener; the person wins over the opener
    putEvents(t.store, t.wg, [meta(t, 1, 'captured', t.me.id), meta(t, 2, 'assigned', t.me.id)]);
    expect(responsibleOf(state(), row(t, 'captured'))).toBe(t.me.id);
    expect(responsibleOf(state(), row(t, 'assigned', { assignee_id: t.ada.id }))).toBe(t.ada.id);
    // an opener that is an agent counts for its user (the rule of "only mine", ADR-082)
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
    expect(responsibleOf(state(), row(t, 'by-agent'))).toBe(t.me.id);
    // a person that is an agent counts for its user too
    expect(responsibleOf(state(), row(t, 'captured', { assignee_id: bot.id }))).toBe(t.me.id);
    // the opener not read yet: no person yet (never a group "without a person")
    expect(responsibleOf(state(), row(t, 'unread'))).toBeNull();
    expect(groupKeys(state(), row(t, 'unread'), PERSON)).toEqual([UNKNOWN]);
    expect(groupKeys(state(), row(t, 'by-agent'), PERSON)).toEqual([t.me.id]);
  });

  it('is unknown while the organization log is not verified', async () => {
    const t = await taskWorld({ member: true });
    const orphan = row(t, 'x', { org_id: 'another-org', assignee_id: P1 });
    expect(responsibleOf(t.store.getState(), orphan)).toBeNull();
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
