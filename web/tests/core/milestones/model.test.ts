// The objects of milestones as the hub answers them (ADR-1049 section 7): the form checks of a milestone, a pull
// request, a task, an item and the counts, and the hub's ended states.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  checked,
  ended,
  isCounts,
  isMilestone,
  isMilestoneItem,
  isMilestonePr,
  isMilestoneTask,
  isMissing,
  PR_STATES,
  REASONS,
  STATES,
} from '../../../src/core/milestones/model';
import { AT, ITEM1, LINK1, M1, PR1, TASK } from './fixtures';

const ME = '0190f000-0000-7000-8000-0000000000aa';
const ORG = '0190f000-0000-7000-8000-0000000000ab';
const base = {
  id: M1,
  org_id: ORG,
  wg_id: null,
  responsible_id: ME,
  target: { day: '2026-12-20', time: null, zone: 'UTC' },
  due_at: AT,
  state: 'open',
  reasons: ['prs_open'],
  figures: {
    prs: { total: 1, merged: 0, open: 1, closed: 0, missing: 0 },
    items: { total: 0, done: 0 },
    tasks: { total: 0 },
  },
  reached_at: null,
  cancelled_at: null,
  cancelled_by: null,
  created_at: AT,
  created_by: ME,
  updated_at: AT,
};

describe('a milestone of the hub', () => {
  it('names the closed lists of section 3', () => {
    expect(STATES).toEqual(['open', 'at_risk', 'overdue', 'reached', 'cancelled']);
    expect(REASONS).toEqual(['due_soon', 'pr_closed', 'pr_missing', 'empty', 'prs_open', 'items_open']);
    expect(PR_STATES).toEqual(['open', 'merged', 'closed', 'missing']);
  });

  it('takes the form of the contracts, with or without a workgroup, a time, an end and what is missing', () => {
    expect(isMilestone(base)).toBe(true);
    const full = {
      ...base,
      wg_id: ME,
      target: { day: '2026-12-20', time: '14:00', zone: 'Europe/Zurich' },
      state: 'cancelled',
      reasons: [],
      cancelled_at: AT,
      cancelled_by: ME,
      reached_at: null,
    };
    expect(isMilestone(full)).toBe(true);
    expect(isMilestone({ ...base, state: 'reached', reached_at: AT })).toBe(true);
  });

  it('refuses every other form', () => {
    const wrong: Record<string, unknown>[] = [
      { id: 'x' },
      { org_id: null },
      { wg_id: 'x' },
      { responsible_id: null },
      { target: null },
      { target: { day: '', time: null, zone: 'UTC' } },
      { target: { day: '2026-12-20', time: 5, zone: 'UTC' } },
      { target: { day: '2026-12-20', time: null, zone: '' } },
      { due_at: null },
      { state: 'done' },
      { reasons: 'prs_open' },
      { reasons: ['late'] },
      { figures: null },
      { figures: { ...base.figures, prs: { total: 1 } } },
      { figures: { ...base.figures, items: { total: -1, done: 0 } } },
      { figures: { ...base.figures, tasks: { total: 1.5 } } },
      { reached_at: 5 },
      { cancelled_at: '' },
      { cancelled_by: 'x' },
      { created_at: 1 },
      { created_by: null },
      { updated_at: null },
    ];
    for (const change of wrong) expect(isMilestone({ ...base, ...change }), JSON.stringify(change)).toBe(false);
    expect(isMilestone(null)).toBe(false);
  });
});

describe('the rows of a milestone', () => {
  const pr = {
    id: PR1,
    wg_id: ORG,
    epoch: 1,
    tag: 't'.repeat(43),
    task_id: TASK,
    state: 'missing',
    added_at: AT,
    added_by: ME,
    session_id: null,
    link: null,
  };

  it('checks a pull request', () => {
    expect(isMilestonePr(pr)).toBe(true);
    expect(isMilestonePr({ ...pr, state: 'open', link: { sealed: null }, session_id: ME })).toBe(true);
    const wrong: Record<string, unknown>[] = [
      { id: null },
      { wg_id: null },
      { epoch: 0 },
      { epoch: 1.5 },
      { tag: '' },
      { task_id: 'x' },
      { state: 'draft' },
      { added_at: null },
      { added_by: null },
      { session_id: 'x' },
      { link: 'row' },
    ];
    for (const change of wrong) expect(isMilestonePr({ ...pr, ...change }), JSON.stringify(change)).toBe(false);
    expect(isMilestonePr(5)).toBe(false);
  });

  it('checks a task', () => {
    const task = { id: LINK1, task_id: TASK, added_at: AT, added_by: ME, session_id: ME };
    expect(isMilestoneTask(task)).toBe(true);
    for (const change of [{ id: 1 }, { task_id: null }, { added_at: '' }, { added_by: 'x' }, { session_id: 'x' }])
      expect(isMilestoneTask({ ...task, ...change })).toBe(false);
    expect(isMilestoneTask([])).toBe(false);
  });

  it('checks an item', () => {
    const item = { id: ITEM1, position: 1, done: true, done_at: AT, done_by: ME, created_at: AT, created_by: ME };
    expect(isMilestoneItem(item)).toBe(true);
    expect(isMilestoneItem({ ...item, done: false, done_at: null, done_by: null })).toBe(true);
    const wrong: Record<string, unknown>[] = [
      { id: null },
      { position: 0 },
      { position: 'one' },
      { done: 'yes' },
      { done_at: 5 },
      { done_by: 'x' },
      { created_at: null },
      { created_by: 'x' },
    ];
    for (const change of wrong) expect(isMilestoneItem({ ...item, ...change }), JSON.stringify(change)).toBe(false);
    expect(isMilestoneItem(undefined)).toBe(false);
  });

  it('checks what is missing', () => {
    expect(isMissing({ prs: [PR1], items: [ITEM1] })).toBe(true);
    expect(isMissing({ prs: [], items: [] })).toBe(true);
    expect(isMissing({ prs: ['x'], items: [] })).toBe(false);
    expect(isMissing({ prs: [], items: 'x' })).toBe(false);
    expect(isMissing(null)).toBe(false);
  });

  it('checks the counts', () => {
    expect(isCounts({ open: 1, at_risk: 0, overdue: 2, live: 3, ended: 0, all: 3 })).toBe(true);
    expect(isCounts({ open: 1, at_risk: 0 })).toBe(false);
    // the numbers of "Show all {n}" are the hub's too: an answer without them is of another form
    expect(isCounts({ open: 1, at_risk: 0, overdue: 2 })).toBe(false);
    expect(isCounts({ open: 1, at_risk: 0, overdue: 2, live: 3, ended: 0 })).toBe(false);
    expect(isCounts(null)).toBe(false);
  });
});

describe('checked and ended', () => {
  it('passes a value of the form and refuses another as unavailable', () => {
    expect(checked(base, isMilestone)).toBe(base);
    let failure: unknown = null;
    try {
      checked({}, isMilestone);
    } catch (error) {
      failure = error;
    }
    expect(failure).toBeInstanceOf(HubError);
    expect((failure as HubError).code).toBe('unavailable');
  });

  it('names reached and cancelled as ended', () => {
    expect(STATES.map((state) => ended({ state }))).toEqual([false, false, false, true, true]);
  });
});
