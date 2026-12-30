// The age, the responsible person and the hub's figures of the linked pull requests of a workgroup
// (contracts/changes/PR-AGE-RESPONSIBLE.md): the person rule (the link's own person, else the task's), the filter
// "Responsible", the figures of a list answer and where the store keeps them.
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { isLinkRow, parseCounts, parseStalePeople, refreshCounts, setAssignee } from '../../../src/core/pulls/links';
import { byAge } from '../../../src/core/pulls/order';
import { linkPerson, matchesPerson, readPeople, selectLinkPeople } from '../../../src/core/pulls/person';
import { watchQuery } from '../../../src/core/pulls/queries';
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
const ROW = {
  sealed: null,
  task_id: TASK,
  session_id: TASK,
  linked_by: null,
  created_at: '2026-12-14T08:00:00Z',
  outcome: null,
  outcome_at: null,
};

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
    // the links of an unknown state and the merged ones with something pending stand beside the open ones
    // (PULLS-LINK-STATES): as the hub sent them, all of them or none
    const reasons = { not_core: 40, not_tied: 20, not_read_yet: 5, read_failed: 4 };
    const whole = { ...counts, unknown: 69, unknown_reasons: reasons, obligation: 7 };
    expect(parseCounts(whole)).toEqual({ ...counts, unknown: 69, unknownReasons: reasons, obligation: 7 });
    for (const extra of [
      { unknown: undefined },
      { obligation: undefined },
      { unknown_reasons: undefined },
      { unknown: -1 },
      { obligation: '7' },
      { unknown_reasons: 5 },
      { unknown_reasons: { ...reasons, not_tied: undefined } },
      { unknown_reasons: { ...reasons, read_failed: 0.5 } },
    ]) {
      expect(parseCounts({ ...whole, ...extra })).toBeUndefined();
    }
  });

  it('refuses a row whose person or age is of another form', () => {
    const row = ROW;
    expect(isLinkRow({ ...row, assignee_id: null, stale: false })).toBe(true);
    expect(isLinkRow({ ...row, assignee_id: P1, stale: true })).toBe(true);
    expect(isLinkRow({ ...row, assignee_id: 'someone' })).toBe(false);
    expect(isLinkRow({ ...row, stale: 'yes' })).toBe(false);
  });

  it('keeps the figures of the first page with the list and sets a person only on a loaded link', async () => {
    const t = await taskWorld();
    const key = listKey('wg', null);
    const counts = { open: 2, conflict: 0, untold: 0, waiting: 0, stale: 1 };
    const stalePeople = [{ person: P1, count: 1 }];
    const list = () => linkList(t.store.getState().pulls, key);
    listPage(t.store, key, [link('a')], 'c1', true, { counts, stalePeople });
    expect([list().counts, list().stalePeople]).toEqual([counts, stalePeople]);
    // a further page keeps them
    listPage(t.store, key, [link('b')], null, false);
    expect([list().counts, list().stalePeople]).toEqual([counts, stalePeople]);
    // a hub with the feature off sends the figures alone
    listPage(t.store, key, [link('a')], null, true, { counts, stalePeople: null });
    expect(list().counts).toEqual(counts);
    expect(list()).not.toHaveProperty('stalePeople');
    // a first page of an older hub has none
    listPage(t.store, key, [link('a')], null, true);
    expect(list()).not.toHaveProperty('counts');
    listPage(t.store, key, [link('b')], null, false);
    expect(list()).not.toHaveProperty('counts');
    expect(list()).not.toHaveProperty('stalePeople');
    // the person of a loaded link; a link no longer loaded stays out
    const before = t.store.getState().pulls;
    setLinkAssignee(t.store, link('gone'), P1, null);
    expect(t.store.getState().pulls).toBe(before);
    setLinkAssignee(t.store, link('a'), P1, P1);
    expect(t.store.getState().pulls.links['wg 1 a']).toMatchObject({ assigneeId: P1, personId: P1 });
    // back to the task's person: the hub names it (PR-STALE-BY-PERSON), an older hub does not
    setLinkAssignee(t.store, link('a'), null, TASK);
    expect(t.store.getState().pulls.links['wg 1 a']).not.toHaveProperty('assigneeId');
    expect(t.store.getState().pulls.links['wg 1 a']!.personId).toBe(TASK);
    setLinkAssignee(t.store, link('a'), null, null);
    expect(t.store.getState().pulls.links['wg 1 a']).not.toHaveProperty('personId');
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
    listPage(t.store, key, [], null, true, { counts: first, stalePeople: [{ person: P1, count: 2 }] });
    await refreshCounts(t.context, t.org, t.wg);
    expect(figures()).toEqual(second);
    // the old ones per person are read anew with them: the answer has none (the feature was switched off)
    expect(linkList(t.store.getState().pulls, key)).not.toHaveProperty('stalePeople');
    expect(new URLSearchParams(asked[0]!.split('?')[1]).get('limit')).toBe('1');
    answer = { items: [], next_cursor: null, counts: second, stale_people: [{ person_id: P1, count: 1 }] };
    await refreshCounts(t.context, t.org, t.wg);
    expect(linkList(t.store.getState().pulls, key).stalePeople).toEqual([{ person: P1, count: 1 }]);
    // an answer without figures, or a failed read, keeps the ones the list has
    answer = { items: [], next_cursor: null };
    await refreshCounts(t.context, t.org, t.wg);
    answer = new HubError('unavailable', 503);
    await refreshCounts(t.context, t.org, t.wg);
    expect(figures()).toEqual(second);
    expect(linkList(t.store.getState().pulls, key).stalePeople).toEqual([{ person: P1, count: 1 }]);
    // a list not loaded takes no figures
    const before = t.store.getState().pulls;
    setListCounts(t.store, listKey('other', null), { counts: first, stalePeople: null });
    expect(t.store.getState().pulls).toBe(before);
  });

  it('keeps the figures it reads anew out of the store when they come after a sign-out', async () => {
    const t = await taskWorld();
    const key = listKey(t.wg, null);
    const first = { open: 5, conflict: 1, untold: 1, waiting: 1, stale: 2 };
    const second = { open: 4, conflict: 1, untold: 1, waiting: 1, stale: 1 };
    listPage(t.store, key, [], null, true, { counts: first, stalePeople: null });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      // a sign-out while the figures are read; the next person's store holds the same list
      t.store.reset();
      listPage(t.store, key, [], null, true, { counts: first, stalePeople: null });
      return { items: [], next_cursor: null, counts: second };
    });
    await refreshCounts(t.context, t.org, t.wg);
    expect(linkList(t.store.getState().pulls, key).counts).toEqual(first);
  });

  it("returns without storing the hub's person or reading the figures when the answer comes after a sign-out", async () => {
    const t = await taskWorld();
    const key = listKey(t.wg, null);
    const own = link('a', { wg: t.wg, personId: TASK });
    const figures = {
      counts: { open: 1, conflict: 0, untold: 0, waiting: 0, stale: 1 },
      stalePeople: [{ person: TASK, count: 1 }],
    };
    listPage(t.store, key, [own], null, true, figures);
    t.client.on(`PUT /v1/workgroups/${t.wg}/pr-links/1/a/assignee`, () => {
      // a sign-out while the person is set; the next person's store holds the same link
      t.store.reset();
      listPage(t.store, key, [own], null, true, figures);
      return { assignee_id: P1, person_id: P1 };
    });
    let reads = 0;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      reads += 1;
      return { items: [], next_cursor: null, counts: figures.counts };
    });
    await expect(setAssignee(t.context, t.org, own, P1)).resolves.toBeUndefined();
    expect(t.store.getState().pulls.links[`${t.wg} 1 a`]).toEqual(own);
    expect(reads).toBe(0);
  });

  it('reads the lists on the screen again after a change of the person, not after a sign-out during the figures', async () => {
    const t = await taskWorld();
    const own = link('a', { wg: t.wg, personId: TASK });
    const counts = { open: 1, conflict: 0, untold: 0, waiting: 0, stale: 1 };
    listPage(t.store, listKey(t.wg, null), [own], null, true, { counts, stalePeople: [{ person: TASK, count: 1 }] });
    t.client.on(`PUT /v1/workgroups/${t.wg}/pr-links/1/a/assignee`, () => ({ assignee_id: P1, person_id: P1 }));
    let signOut = false;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      if (signOut) t.store.reset();
      return { items: [], next_cursor: null, counts, stale_people: [{ person_id: P1, count: 1 }] };
    });
    const shown = vi.fn(async () => undefined);
    watchQuery(t.store, t.wg, shown);
    await setAssignee(t.context, t.org, own, P1);
    expect(shown).toHaveBeenCalledTimes(1);
    signOut = true;
    await setAssignee(t.context, t.org, own, P1);
    expect(shown).toHaveBeenCalledTimes(1);
  });

  it("reads the hub's old pull requests per person and refuses another form", () => {
    const P2 = '0190f000-0000-7000-8000-0000000000e2';
    expect(parseStalePeople(undefined)).toBeNull();
    expect(parseStalePeople([])).toEqual([]);
    // in the hub's order, which the client keeps
    expect(
      parseStalePeople([
        { person_id: P2, count: 1 },
        { person_id: P1, count: 3 },
      ]),
    ).toEqual([
      { person: P2, count: 1 },
      { person: P1, count: 3 },
    ]);
    for (const wrong of [
      null,
      { person_id: P1, count: 1 },
      [{ person_id: P1, count: 0 }],
      [{ person_id: P1, count: 1.5 }],
      [{ person_id: 'someone', count: 1 }],
      [{ count: 1 }],
      ['x'],
      [
        { person_id: P1, count: 1 },
        { person_id: P1, count: 2 },
      ],
    ]) {
      expect(parseStalePeople(wrong), JSON.stringify(wrong)).toBeUndefined();
    }
  });

  it("takes the hub's person of a link from the answer of a change and reads the figures anew only with a breakdown", async () => {
    const t = await taskWorld();
    const key = listKey(t.wg, null);
    const own = link('a', { wg: t.wg, personId: TASK });
    listPage(t.store, key, [own], null, true, {
      counts: { open: 1, conflict: 0, untold: 0, waiting: 0, stale: 1 },
      stalePeople: [{ person: TASK, count: 1 }],
    });
    let put: unknown = { assignee_id: P1, person_id: P1 };
    t.client.on(`PUT /v1/workgroups/${t.wg}/pr-links/1/a/assignee`, () => put);
    const people = [{ person_id: P1, count: 1 }];
    let reads = 0;
    let sent: Record<string, unknown> = { stale_people: people };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      reads += 1;
      return {
        items: [],
        next_cursor: null,
        counts: { open: 1, conflict: 0, untold: 0, waiting: 0, stale: 1 },
        ...sent,
      };
    });
    await setAssignee(t.context, t.org, own, P1);
    expect(t.store.getState().pulls.links[`${t.wg} 1 a`]).toMatchObject({ assigneeId: P1, personId: P1 });
    expect(linkList(t.store.getState().pulls, key).stalePeople).toEqual([{ person: P1, count: 1 }]);
    expect(reads).toBe(1);
    // the hub switched the feature off: the answer carries no breakdown, so the list has none and a further change
    // of a person reads nothing more (develop's requests: the counts do not change with a person)
    sent = {};
    await setAssignee(t.context, t.org, own, P1);
    expect(reads).toBe(2);
    expect(linkList(t.store.getState().pulls, key)).not.toHaveProperty('stalePeople');
    // an older hub names no person: the row drops the one it had, and no figure is read
    put = { assignee_id: null };
    await setAssignee(t.context, t.org, own, null);
    expect(t.store.getState().pulls.links[`${t.wg} 1 a`]).not.toHaveProperty('personId');
    expect(reads).toBe(2);
    put = { assignee_id: null, person_id: 'someone' };
    await expect(setAssignee(t.context, t.org, own, null)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it("takes the hub's person of a row before every rule of its own and reads nothing for it", async () => {
    const t = await taskWorld();
    const hub = link('hub', { wg: t.wg, personId: P1, assigneeId: TASK });
    expect(linkPerson(t.store.getState(), hub)).toEqual({ kind: 'person', person: P1 });
    const asked: string[] = [];
    t.client.on(`GET /v1/tasks/${TASK}`, (_body, target) => {
      asked.push(target);
      throw new HubError('not_found', 404);
    });
    await readPeople(t.context, [hub, link('own', { assigneeId: P1 })]);
    expect(asked).toEqual([]);
    expect(isLinkRow({ ...ROW, person_id: P1 })).toBe(true);
    expect(isLinkRow({ ...ROW, person_id: null })).toBe(false);
    expect(isLinkRow({ ...ROW, person_id: 'someone' })).toBe(false);
  });

  it('orders the oldest first and keeps equal times as they are', () => {
    const older = link('older', { createdAt: '2026-12-13T08:00:00Z' });
    const newer = link('newer');
    expect(byAge(older, newer)).toBe(-1);
    expect(byAge(newer, older)).toBe(1);
    expect(byAge(newer, link('same'))).toBe(0);
  });
});
