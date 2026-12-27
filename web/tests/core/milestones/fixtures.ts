// Hub answers of milestones (ADR-1049 section 7) for the core and UI tests: a milestone as the hub serves it, its pull
// requests with link rows sealed like a device or a person seals them, its tasks and checklist items, and the sealed
// title, goal and item texts written with the client's own sealing (`core/milestones/sealed.ts`).
import { sealItem, sealProfile, textScope } from '../../../src/core/milestones/sealed';
import { sealedRow } from '../pulls/rows';
import type { TaskWorld } from '../tasks/world';

export const M1 = '0190f000-0000-7000-8000-0000000000e1';
export const M2 = '0190f000-0000-7000-8000-0000000000e2';
export const TASK = '0190f000-0000-7000-8000-000000000001';
export const TASK2 = '0190f000-0000-7000-8000-000000000002';
export const PR1 = '0190f000-0000-7000-8000-0000000000f1';
export const PR2 = '0190f000-0000-7000-8000-0000000000f2';
export const LINK1 = '0190f000-0000-7000-8000-0000000000c1';
export const ITEM1 = '0190f000-0000-7000-8000-0000000000b1';
export const ITEM2 = '0190f000-0000-7000-8000-0000000000b2';
export const AT = '2026-12-12T10:00:00.000Z';

/** A milestone of the organization of `t` as the hub serves it. */
export function milestoneRow(t: Pick<TaskWorld, 'org' | 'me'>, overrides: Record<string, unknown> = {}) {
  return {
    id: M1,
    org_id: t.org,
    wg_id: null,
    responsible_id: t.me.id,
    target: { day: '2026-12-20', time: null, zone: 'Europe/Zurich' },
    due_at: '2026-12-20T23:00:00.000Z',
    state: 'open',
    reasons: ['prs_open'],
    figures: {
      prs: { total: 2, merged: 1, open: 1, closed: 0, missing: 0 },
      items: { total: 2, done: 1 },
      tasks: { total: 1 },
    },
    reached_at: null,
    cancelled_at: null,
    cancelled_by: null,
    created_at: AT,
    created_by: t.me.id,
    updated_at: AT,
    ...overrides,
  };
}

/** The sealed profile of `milestone` in the scope of `wg` (null: the organization's). */
export function profileEvent(t: TaskWorld, milestone: string, title: string, goal: string, wg: string | null = null) {
  return sealProfile(t.context, t.org, textScope(t.org, wg), milestone, { title, goal });
}

/** The sealed text of a checklist item. */
export function itemEvent(t: TaskWorld, item: string, text: string, wg: string | null = null) {
  return sealItem(t.context, t.org, textScope(t.org, wg), item, text);
}

/** A pull request of a milestone with its link row (state `open` unless named). */
export async function prRow(t: TaskWorld, id: string, number: number, overrides: Record<string, unknown> = {}) {
  const link = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number } });
  return {
    id,
    wg_id: t.wg,
    epoch: link.epoch,
    tag: link.tag,
    task_id: TASK,
    state: 'open',
    added_at: AT,
    added_by: t.me.id,
    session_id: null,
    link,
    ...overrides,
  };
}

export const taskLink = (t: Pick<TaskWorld, 'me'>, task = TASK, id = LINK1) => ({
  id,
  task_id: task,
  added_at: AT,
  added_by: t.me.id,
  session_id: null,
});

export const itemRow = (t: Pick<TaskWorld, 'me'>, id: string, position: number, done: boolean) => ({
  id,
  position,
  done,
  done_at: done ? AT : null,
  done_by: done ? t.me.id : null,
  created_at: AT,
  created_by: t.me.id,
});

/** The answer of `GET …/milestones/{milestone}?limit=` with two pull requests, one task and two items. */
export async function showAnswer(t: TaskWorld, overrides: Record<string, unknown> = {}) {
  const milestone = milestoneRow(t, overrides);
  return {
    milestone,
    prs: [await prRow(t, PR2, 8), await prRow(t, PR1, 7, { state: 'merged' })],
    tasks: [taskLink(t)],
    items: [itemRow(t, ITEM1, 1, true), itemRow(t, ITEM2, 2, false)],
    hidden: { prs: 0, tasks: 0 },
    missing: { prs: [PR2], items: [ITEM2] },
    missing_items: [itemRow(t, ITEM2, 2, false)],
    totals: { prs: 2, tasks: 1, items: 2, missing_prs: 1, missing_items: 1 },
    profiles: { [milestone.id]: await profileEvent(t, milestone.id, 'Staff login', 'Hardware keys only') },
    item_texts: {
      [ITEM1]: await itemEvent(t, ITEM1, 'Rotate the keys'),
      [ITEM2]: await itemEvent(t, ITEM2, 'Tell the team'),
    },
  };
}

/** The answer of `GET …/milestones` with the given milestones (their profiles sealed). */
export async function listAnswer(
  t: TaskWorld,
  rows: readonly ReturnType<typeof milestoneRow>[],
  extra: Record<string, unknown> = {},
) {
  const profiles: Record<string, unknown> = {};
  for (const row of rows) profiles[row.id] = await profileEvent(t, row.id, `Title ${row.id.slice(-2)}`, 'Goal');
  return {
    items: rows,
    counts: { open: 2, at_risk: 1, overdue: 0, live: 3, ended: 1, all: 4 },
    next_cursor: null,
    profiles,
    ...extra,
  };
}
