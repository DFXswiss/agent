// The age, the responsible person and the hub's figures of the linked pull requests of a workgroup
// (contracts/changes/PR-AGE-RESPONSIBLE.md): the person rule (the link's own person, else the task's), the filter
// "Responsible", the figures of a list answer and where the store keeps them.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { isLinkRow, parseCounts, refreshCounts } from '../../../src/core/pulls/links';
import { byAge } from '../../../src/core/pulls/order';
import { linkPerson, matchesPerson, selectLinkPeople } from '../../../src/core/pulls/person';
import {
  linkList,
  listKey,
  listPage,
  type PullLink,
  setLinkAssignee,
  setListCounts,
} from '../../../src/core/pulls/state';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { taskRow, taskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const P1 = '0190f000-0000-7000-8000-0000000000e1';

function link(tag: string, extra: Partial<PullLink> = {}): PullLink {
  return {
    wg: 'wg',
    epoch: 1,
    tag,
    taskId: TASK,
    sessionId: 'session',
    linkedBy: null,
    createdAt: '2026-12-14T08:00:00Z',
    pull: { repo: 'o/r', number: 1 },
    code: null,
    outcome: null,
    outcomeAt: null,
    ...extra,
  };
}

describe('the responsible person of a link', () => {
  it("takes the link's own person, else the task's, and waits for a task row not read yet", async () => {
    const t = await taskWorld();
    const own = link('own', { assigneeId: P1 });
    const follows = link('follows', { wg: t.wg });
    expect(linkPerson(t.store.getState(), own)).toEqual({ kind: 'person', person: P1 });
    expect(linkPerson(t.store.getState(), follows)).toEqual({ kind: 'pending' });
    putTasks(t.store, [taskRow(t, { task_id: TASK, assignee_id: t.me.id }) as TaskRow]);
    expect(linkPerson(t.store.getState(), follows)).toEqual({ kind: 'person', person: t.me.id });
    // one selector: the same map while no link changed its person
    const select = selectLinkPeople([own, follows]);
    const first = select(t.store.getState());
    expect(select(t.store.getState())).toBe(first);
    expect([...first.values()].map((found) => (found.kind === 'person' ? found.person : found.kind))).toEqual([
      P1,
      t.me.id,
    ]);
    putTasks(t.store, [taskRow(t, { task_id: TASK, assignee_id: P1 }) as TaskRow]);
    expect(select(t.store.getState())).not.toBe(first);
  });

  it('filters mine, nobody and one person; a person not read yet passes only no filter', () => {
    const person = { kind: 'person' as const, person: P1 };
    const pending = { kind: 'pending' as const };
    const nobody = { kind: 'unresolvable' as const };
    expect(matchesPerson(pending, undefined, null)).toBe(true);
    expect(matchesPerson(pending, '', null)).toBe(true);
    expect(matchesPerson(pending, 'mine', P1)).toBe(false);
    expect(matchesPerson(pending, 'nobody', P1)).toBe(false);
    expect(matchesPerson(nobody, 'nobody', P1)).toBe(true);
    expect(matchesPerson(person, 'nobody', P1)).toBe(false);
    expect(matchesPerson(person, 'mine', P1)).toBe(true);
    expect(matchesPerson(person, 'mine', null)).toBe(false);
    expect(matchesPerson(person, 'mine', TASK)).toBe(false);
    expect(matchesPerson(person, P1, null)).toBe(true);
    expect(matchesPerson(person, TASK, null)).toBe(false);
  });
});

describe('the figures and the store', () => {
  it("reads the hub's figures and refuses another form", () => {
    const counts = { open: 3, conflict: 1, untold: 0, waiting: 2, stale: 3 };
    expect(parseCounts(undefined)).toBeNull();
    expect(parseCounts(counts)).toEqual(counts);
    expect(parseCounts(null)).toBeUndefined();
    expect(parseCounts([1, 2])).toBeUndefined();
    expect(parseCounts({ ...counts, stale: -1 })).toBeUndefined();
    expect(parseCounts({ ...counts, waiting: 1.5 })).toBeUndefined();
    expect(parseCounts({ ...counts, open: undefined })).toBeUndefined();
    // a figure is a part of the open ones
    expect(parseCounts({ ...counts, stale: 4 })).toBeUndefined();
  });

  it('refuses a row whose person or age is of another form', () => {
    const row = {
      sealed: null,
      task_id: TASK,
      session_id: TASK,
      linked_by: null,
      created_at: '2026-12-14T08:00:00Z',
      outcome: null,
      outcome_at: null,
    };
    expect(isLinkRow({ ...row, assignee_id: null, stale: false })).toBe(true);
    expect(isLinkRow({ ...row, assignee_id: P1, stale: true })).toBe(true);
    expect(isLinkRow({ ...row, assignee_id: 'someone' })).toBe(false);
    expect(isLinkRow({ ...row, stale: 'yes' })).toBe(false);
  });

  it('keeps the figures of the first page with the list and sets a person only on a loaded link', async () => {
    const t = await taskWorld();
    const key = listKey('wg', null);
    const counts = { open: 2, conflict: 0, untold: 0, waiting: 0, stale: 1 };
    listPage(t.store, key, [link('a')], 'c1', true, counts);
    expect(linkList(t.store.getState().pulls, key).counts).toEqual(counts);
    // a further page keeps them
    listPage(t.store, key, [link('b')], null, false);
    expect(linkList(t.store.getState().pulls, key).counts).toEqual(counts);
    // a first page of an older hub has none
    listPage(t.store, key, [link('a')], null, true);
    expect(linkList(t.store.getState().pulls, key).counts).toBeUndefined();
    listPage(t.store, key, [link('b')], null, false);
    expect(linkList(t.store.getState().pulls, key).counts).toBeUndefined();
    // the person of a loaded link; a link no longer loaded stays out
    const before = t.store.getState().pulls;
    setLinkAssignee(t.store, link('gone'), P1);
    expect(t.store.getState().pulls).toBe(before);
    setLinkAssignee(t.store, link('a'), P1);
    expect(t.store.getState().pulls.links['wg 1 a']!.assigneeId).toBe(P1);
    setLinkAssignee(t.store, link('a'), null);
    expect(t.store.getState().pulls.links['wg 1 a']).not.toHaveProperty('assigneeId');
  });

  it("reads the hub's figures anew, never for a list without them, and keeps them when a read fails", async () => {
    // Review 1: after a link or an unlink the figures are the hub's again (the client computes none)
    const t = await taskWorld();
    const key = listKey(t.wg, null);
    const first = { open: 5, conflict: 1, untold: 1, waiting: 1, stale: 2 };
    const second = { open: 4, conflict: 1, untold: 1, waiting: 1, stale: 1 };
    let answer: unknown = { items: [], next_cursor: null, counts: second };
    const asked: string[] = [];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      asked.push(target);
      if (answer instanceof Error) throw answer;
      return answer;
    });
    const figures = () => linkList(t.store.getState().pulls, key).counts;
    // no list, or a list of a hub without figures: nothing is read
    await refreshCounts(t.context, t.org, t.wg);
    listPage(t.store, key, [], null, true);
    await refreshCounts(t.context, t.org, t.wg);
    expect(asked).toEqual([]);
    listPage(t.store, key, [], null, true, first);
    await refreshCounts(t.context, t.org, t.wg);
    expect(figures()).toEqual(second);
    expect(new URLSearchParams(asked[0]!.split('?')[1]).get('limit')).toBe('1');
    // an answer without figures, or a failed read, keeps the ones the list has
    answer = { items: [], next_cursor: null };
    await refreshCounts(t.context, t.org, t.wg);
    answer = new HubError('unavailable', 503);
    await refreshCounts(t.context, t.org, t.wg);
    expect(figures()).toEqual(second);
    // a list not loaded takes no figures
    const before = t.store.getState().pulls;
    setListCounts(t.store, listKey('other', null), first);
    expect(t.store.getState().pulls).toBe(before);
  });

  it('orders the oldest first and keeps equal times as they are', () => {
    const older = link('older', { createdAt: '2026-12-13T08:00:00Z' });
    const newer = link('newer');
    expect(byAge(older, newer)).toBe(-1);
    expect(byAge(newer, older)).toBe(1);
    expect(byAge(newer, link('same'))).toBe(0);
  });
});
