// The hub calls of milestones (ADR-1049 section 7) against the scriptable client: the list with its counts and opened
// titles, one milestone with its opened link rows and item texts, every write with its route and body, the lookup of a
// pasted pull request and the code of a refusal.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  addItem,
  cancelMilestone,
  createMilestone,
  editMilestone,
  findPullLinks,
  linkPr,
  linkTask,
  listMilestones,
  milestoneErrorCode,
  PAGE_LIMIT,
  removeItem,
  listItems,
  listPrs,
  listTasks,
  readEveryPr,
  showMilestone,
  tickItem,
  unlinkPr,
  unlinkTask,
} from '../../../src/core/milestones/api';
import { openItem, openProfile, textScope } from '../../../src/core/milestones/sealed';
import { SendError } from '../../../src/core/tasks/send';
import { sealedRow } from '../pulls/rows';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { ITEM1, ITEM2, LINK1, listAnswer, M1, M2, milestoneRow, PR1, PR2, showAnswer, TASK } from './fixtures';

const list = (t: TaskWorld) => `/v1/orgs/${t.org}/milestones`;
const one = (t: TaskWorld, id = M1) => `${list(t)}/${id}`;

async function failure(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return (error as HubError).code;
  }
  return 'resolved';
}

describe('the list', () => {
  it('asks for the open milestones by default and opens their titles', async () => {
    const t = await taskWorld();
    const rows = [milestoneRow(t), milestoneRow(t, { id: M2, wg_id: t.wg, state: 'at_risk' })];
    const answer = await listAnswer(t, rows);
    t.client.on(`GET ${list(t)}`, () => answer);
    const page = await listMilestones(t.context, t.org);
    expect(t.client.calls[0]!.target).toBe(`${list(t)}?state=open&limit=${PAGE_LIMIT}`);
    expect(page.counts).toEqual({ open: 2, at_risk: 1, overdue: 0, live: 3, ended: 1, all: 4 });
    expect(page.nextCursor).toBeNull();
    // the second one is a milestone of the workgroup: its profile sealed in the org scope does not open there
    expect(page.items.map((item) => [item.milestone.id, item.profile?.title ?? null])).toEqual([
      [M1, 'Title e1'],
      [M2, null],
    ]);
  });

  it('names the state, workgroup, task, size and cursor it is asked for', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${list(t)}`, () => ({
      items: [],
      counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 },
      next_cursor: 'c2',
    }));
    const page = await listMilestones(t.context, t.org, {
      state: 'ended',
      wg: t.wg,
      task: TASK,
      limit: 1,
      cursor: 'c1',
    });
    expect(t.client.calls[0]!.target).toBe(`${list(t)}?state=ended&wg=${t.wg}&task=${TASK}&limit=1&cursor=c1`);
    expect(page).toEqual({
      items: [],
      counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 },
      nextCursor: 'c2',
    });
    await listMilestones(t.context, t.org, { cursor: null });
    expect(t.client.calls[1]!.target).toBe(`${list(t)}?state=open&limit=${PAGE_LIMIT}`);
  });

  it('refuses an answer of another form', async () => {
    const t = await taskWorld();
    const good = await listAnswer(t, [milestoneRow(t)]);
    const wrong: unknown[] = [
      null,
      { ...good, items: 'x' },
      { ...good, items: [{}] },
      { ...good, counts: null },
      { ...good, next_cursor: 5 },
    ];
    for (const answer of wrong) {
      t.client.on(`GET ${list(t)}`, () => answer);
      expect(await failure(listMilestones(t.context, t.org))).toBe('unavailable');
    }
  });
});

describe('one milestone', () => {
  it('opens the profile, the link rows and the item texts', async () => {
    const t = await taskWorld();
    const answer = await showAnswer(t);
    t.client.on(`GET ${one(t)}`, () => answer);
    const detail = await showMilestone(t.context, t.org, M1);
    expect(detail.profile).toEqual({ title: 'Staff login', goal: 'Hardware keys only' });
    expect(detail.prs.map((row) => [row.pr.id, row.pr.state, row.link?.pull])).toEqual([
      [PR2, 'open', { repo: 'Org/App', number: 8 }],
      [PR1, 'merged', { repo: 'Org/App', number: 7 }],
    ]);
    expect(detail.tasks.map((task) => task.task_id)).toEqual([TASK]);
    expect(detail.items.map((row) => [row.item.id, row.text])).toEqual([
      [ITEM1, 'Rotate the keys'],
      [ITEM2, 'Tell the team'],
    ]);
    expect(detail.hidden).toEqual({ prs: 0, tasks: 0 });
    // what is missing as rows, the texts opened, and the hub's numbers
    expect(detail.missing.prs).toEqual([detail.prs[0]]);
    expect(detail.missing.items.map((row) => [row.item.id, row.text])).toEqual([[ITEM2, 'Tell the team']]);
    expect(detail.total).toEqual({ prs: 2, tasks: 1, items: 2, missingPrs: 1, missingItems: 1 });
    expect(t.client.calls.map((call) => call.target)).toEqual([`${one(t)}?limit=10`]);
  });

  it('keeps a missing link row as such and leaves unread texts null', async () => {
    const t = await taskWorld();
    const answer = await showAnswer(t);
    const missing = { ...answer.prs[0]!, state: 'missing', link: null };
    t.client.on(`GET ${one(t)}`, () => ({ ...answer, prs: [missing], profiles: undefined, item_texts: undefined }));
    const detail = await showMilestone(t.context, t.org, M1);
    expect(detail.prs[0]).toEqual({ pr: missing, link: null });
    expect(detail.profile).toBeNull();
    expect(detail.items.map((row) => row.text)).toEqual([null, null]);
  });

  it('refuses an answer of another form, of another milestone or with a malformed link row', async () => {
    const t = await taskWorld();
    const good = await showAnswer(t);
    const wrong: unknown[] = [
      null,
      { ...good, milestone: {} },
      { ...good, milestone: milestoneRow(t, { id: M2 }) },
      { ...good, prs: null },
      { ...good, prs: [{}] },
      { ...good, tasks: null },
      { ...good, tasks: [{}] },
      { ...good, items: null },
      { ...good, items: [{}] },
      { ...good, hidden: null },
      { ...good, hidden: { prs: 'x', tasks: 0 } },
      { ...good, hidden: { prs: 0, tasks: null } },
      { ...good, missing: undefined },
      { ...good, missing: { prs: ['x'], items: [] } },
      { ...good, missing_items: undefined },
      { ...good, missing_items: [{}] },
      { ...good, totals: undefined },
      { ...good, prs: [{ ...good.prs[0]!, link: { task_id: 'x' } }] },
    ];
    for (const answer of wrong) {
      t.client.on(`GET ${one(t)}`, () => answer);
      expect(await failure(showMilestone(t.context, t.org, M1))).toBe('unavailable');
    }
  });
});

describe('the lists of one milestone', () => {
  it('reads a page of each with the rows opened', async () => {
    const t = await taskWorld();
    const answer = await showAnswer(t);
    t.client.on(`GET ${one(t)}/prs`, () => ({ prs: answer.prs, next_cursor: 'c1', total: 2 }));
    t.client.on(`GET ${one(t)}/tasks`, () => ({ tasks: answer.tasks, next_cursor: null, total: 1 }));
    t.client.on(`GET ${one(t)}/items`, () => ({
      items: answer.items,
      next_cursor: null,
      total: 2,
      item_texts: answer.item_texts,
    }));
    const prs = await listPrs(t.context, t.org, M1);
    expect(prs.rows.map((row) => row.link?.pull?.number)).toEqual([8, 7]);
    expect(prs.nextBefore).toBe('c1');
    expect((await listTasks(t.context, t.org, M1)).rows.map((row) => row.task_id)).toEqual([TASK]);
    const items = await listItems(t.context, t.org, { id: M1, wg_id: null }, { cursor: 'c 2' });
    expect(items.rows.map((row) => row.text)).toEqual(['Rotate the keys', 'Tell the team']);
    expect(t.client.calls.map((call) => call.target)).toEqual([
      `${one(t)}/prs?limit=${PAGE_LIMIT}`,
      `${one(t)}/tasks?limit=${PAGE_LIMIT}`,
      `${one(t)}/items?limit=${PAGE_LIMIT}&cursor=c+2`,
    ]);
  });

  it('ends the missing pull requests at the first merged one, and reads every open item at once', async () => {
    const t = await taskWorld();
    const answer = await showAnswer(t);
    t.client.on(`GET ${one(t)}/prs`, (_body, target) =>
      target.includes('cursor=c1')
        ? { prs: answer.prs, next_cursor: 'c2', total: 3 }
        : { prs: [answer.prs[0]], next_cursor: 'c1', total: 3 },
    );
    const first = await listPrs(t.context, t.org, M1, { missing: true });
    expect([first.rows.length, first.nextBefore]).toEqual([1, 'c1']);
    const last = await listPrs(t.context, t.org, M1, { missing: true, cursor: 'c1' });
    expect([last.rows.map((row) => row.pr.id), last.nextBefore]).toEqual([[PR2], null]);
    t.client.on(`GET ${one(t)}`, () => answer);
    const items = await listItems(t.context, t.org, { id: M1, wg_id: null }, { missing: true });
    expect([items.rows.map((row) => row.text), items.nextBefore]).toEqual([['Tell the team'], null]);
    expect(t.client.calls.at(-1)!.target).toBe(`${one(t)}?limit=${PAGE_LIMIT}`);
  });

  it('reads every pull request page after page', async () => {
    const t = await taskWorld();
    const answer = await showAnswer(t);
    t.client.on(`GET ${one(t)}/prs`, (_body, target) =>
      target.includes('cursor=c1')
        ? { prs: [answer.prs[1]], next_cursor: null, total: 2 }
        : { prs: [answer.prs[0]], next_cursor: 'c1', total: 2 },
    );
    expect((await readEveryPr(t.context, t.org, M1)).map((row) => row.pr.id)).toEqual([PR2, PR1]);
  });

  it('refuses an answer of another form', async () => {
    const t = await taskWorld();
    for (const answer of [null, { next_cursor: null }, { tasks: [{}], next_cursor: null }, { tasks: [] }]) {
      t.client.on(`GET ${one(t)}/tasks`, () => answer);
      expect(await failure(listTasks(t.context, t.org, M1))).toBe('unavailable');
    }
  });
});

describe('the writes', () => {
  const draft = (t: TaskWorld, wgId: string | null, time: string | null) => ({
    wgId,
    responsibleId: t.me.id,
    target: { day: '2026-12-20', time, zone: 'UTC' },
    profile: { title: 'Staff login', goal: 'Hardware keys only' },
  });

  it('creates a milestone of the organization with its sealed profile, without a time', async () => {
    const t = await taskWorld();
    t.client.on(`POST ${list(t)}`, (body) => ({ milestone: milestoneRow(t, { id: (body as { id: string }).id }) }));
    const id = await createMilestone(t.context, t.org, draft(t, null, null));
    const body = t.client.calls[0]!.body as Record<string, unknown>;
    expect(body.id).toBe(id);
    expect(body).not.toHaveProperty('wg_id');
    expect(body.target).toEqual({ day: '2026-12-20', zone: 'UTC' });
    expect(body.responsible_id).toBe(t.me.id);
    expect(await openProfile(t.store, t.org, textScope(t.org, null), id, body.event)).toEqual({
      title: 'Staff login',
      goal: 'Hardware keys only',
    });
  });

  it('creates a milestone of a workgroup with a time, and refuses an answer without a milestone', async () => {
    const t = await taskWorld();
    t.client.on(`POST ${list(t)}`, () => ({ milestone: milestoneRow(t) }));
    const id = await createMilestone(t.context, t.org, draft(t, t.wg, '14:00'));
    const body = t.client.calls[0]!.body as Record<string, unknown>;
    expect(body.wg_id).toBe(t.wg);
    expect(body.target).toEqual({ day: '2026-12-20', time: '14:00', zone: 'UTC' });
    expect(await openProfile(t.store, t.org, textScope(t.org, t.wg), id, body.event)).not.toBeNull();
    t.client.on(`POST ${list(t)}`, () => ({}));
    expect(await failure(createMilestone(t.context, t.org, draft(t, null, null)))).toBe('unavailable');
    t.client.on(`POST ${list(t)}`, () => null);
    expect(await failure(createMilestone(t.context, t.org, draft(t, null, null)))).toBe('unavailable');
  });

  it('edits only what is named: a target without a time clears it, a profile is sealed anew', async () => {
    const t = await taskWorld();
    const row = milestoneRow(t);
    t.client.on(`PUT ${one(t)}`, () => ({ milestone: row }));
    expect(await editMilestone(t.context, t.org, row, {})).toEqual(row);
    expect(t.client.calls[0]!.body).toEqual({});
    await editMilestone(t.context, t.org, row, {
      target: { day: '2026-12-21', time: null, zone: 'UTC' },
      responsibleId: t.ada.id,
      profile: { title: 'New', goal: 'Goal' },
    });
    const body = t.client.calls[1]!.body as Record<string, unknown>;
    expect(body.target).toEqual({ day: '2026-12-21', time: null, zone: 'UTC' });
    expect(body.responsible_id).toBe(t.ada.id);
    expect(await openProfile(t.store, t.org, textScope(t.org, null), M1, body.event)).toEqual({
      title: 'New',
      goal: 'Goal',
    });
  });

  it('cancels, links and unlinks, adds, ticks and removes on their routes', async () => {
    const t = await taskWorld();
    const row = milestoneRow(t);
    const answer = () => ({ milestone: row });
    for (const route of [
      `POST ${one(t)}/cancel`,
      `POST ${one(t)}/prs`,
      `POST ${one(t)}/prs/${PR1}/end`,
      `POST ${one(t)}/tasks`,
      `POST ${one(t)}/tasks/${LINK1}/end`,
      `POST ${one(t)}/items`,
      `PUT ${one(t)}/items/${ITEM1}/done`,
      `POST ${one(t)}/items/${ITEM1}/end`,
    ])
      t.client.on(route, answer);
    const link = { wg: t.wg, epoch: 1, tag: 'tag' } as never;
    expect(await cancelMilestone(t.context, t.org, M1)).toEqual(row);
    await linkPr(t.context, t.org, M1, link);
    await unlinkPr(t.context, t.org, M1, PR1);
    await linkTask(t.context, t.org, M1, TASK);
    await unlinkTask(t.context, t.org, M1, LINK1);
    await addItem(t.context, t.org, row, 'Rotate the keys');
    await tickItem(t.context, t.org, M1, ITEM1, true);
    await removeItem(t.context, t.org, M1, ITEM1);
    const bodies = t.client.calls.map((call) => call.body);
    expect(bodies[0]).toEqual({});
    expect(bodies[1]).toEqual({ wg_id: t.wg, epoch: 1, tag: 'tag' });
    expect(bodies[2]).toEqual({});
    expect(bodies[3]).toEqual({ task_id: TASK });
    expect(bodies[4]).toEqual({});
    const added = bodies[5] as { id: string; event: unknown };
    expect(await openItem(t.store, t.org, textScope(t.org, null), added.id, added.event)).toBe('Rotate the keys');
    expect(bodies[6]).toEqual({ done: true });
    expect(bodies[7]).toEqual({});
  });
});

describe('the lookup of a pasted pull request and the codes', () => {
  it('finds the link rows in the named workgroups, in their order', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${encodeURIComponent(row.tag)}`, () => row);
    const found = await findPullLinks(t.context, t.org, [t.wg, 'unread-wg'], { repo: 'Org/App', number: 7 });
    expect(found.map((link) => [link.wg, link.taskId, link.pull])).toEqual([
      [t.wg, TASK, { repo: 'Org/App', number: 7 }],
    ]);
    expect(await findPullLinks(t.context, t.org, [], { repo: 'Org/App', number: 7 })).toEqual([]);
  });

  it('names a refusal of an ended milestone and passes every other code on', () => {
    expect(milestoneErrorCode(new HubError('conflict', 409, { reason: 'milestone_ended' }))).toBe('milestone_ended');
    expect(milestoneErrorCode(new HubError('conflict', 409, { reason: 'other' }))).toBe('conflict');
    expect(milestoneErrorCode(new HubError('conflict', 409, null))).toBe('conflict');
    expect(milestoneErrorCode(new HubError('quota_exceeded', 413))).toBe('quota_exceeded');
    expect(milestoneErrorCode(new SendError('epoch_stale'))).toBe('epoch_stale');
    expect(milestoneErrorCode(new Error('x'))).toBe('unavailable');
  });
});
