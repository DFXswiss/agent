// Auto-merge of a linked pull request and of a workgroup (ADR-695 section 10, contracts/changes/ADR-695.md): the
// link's `auto_merge` as the hub serves it (and a row with a malformed one refused), the setting of a link with its
// extra conditions and the store following the hub's answer, the form's fields as conditions, and the workgroup's
// switch with its merge account – the browser computes none of the hub's decisions (E-58).
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  AUTO_MERGE_CLASS_REASONS,
  AUTO_MERGE_NEXT,
  AUTO_MERGE_REASONS,
  conditionsBody,
  conditionsOf,
  hasNextStep,
  inputOf,
  isAutoMergeField,
  parseAutoMerge,
  parseAutoMergeHeld,
  releaseCommand,
  setAutoMerge,
} from '../../../src/core/pulls/autoMerge';
import { isLinkRow, loadLinks } from '../../../src/core/pulls/links';
import { idOf, listKey, linkList, listPage, setLinkAutoMerge, type PullLink } from '../../../src/core/pulls/state';
import { RequestError } from '../../../src/core/requests/client';
import { loadAutoMerge, parseRelease, setAutoMerge as setRelease } from '../../../src/core/wg-settings/autoMerge';
import { sealedRow } from './rows';
import { taskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const IDENTITY = '0190f000-0000-7000-8000-0000000000e1';
const MERGE = {
  setting: 'on',
  conditions: null,
  effective: true,
  state: 'waiting',
  reason: 'checks',
  refusals: 0,
  updated_at: '2026-12-11T10:00:00.000Z',
};
const THROTTLED = {
  code: 'rate_limited',
  status: 403,
  message: 'API rate limit exceeded for installation ID 1.',
  at: '2026-12-15T18:30:30.000Z',
  remaining: 0,
  reset_at: '2026-12-15T19:13:01.000Z',
};

describe('the link’s auto_merge', () => {
  it('reads why the hub has no facts of the head (ADR-1316 P5)', () => {
    expect(parseAutoMerge({ ...MERGE, reason: 'read_throttled', detail: THROTTLED })!.detail).toEqual({
      code: 'rate_limited',
      status: 403,
      message: 'API rate limit exceeded for installation ID 1.',
      at: '2026-12-15T18:30:30.000Z',
      remaining: 0,
      resetAt: '2026-12-15T19:13:01.000Z',
    });
    expect(
      parseAutoMerge({ ...MERGE, reason: 'not_read_yet', detail: { reconcile_seconds: 60, source: 'hub' } })!.detail,
    ).toEqual({ reconcileSeconds: 60, source: 'hub' });
    expect(parseAutoMerge({ ...MERGE, reason: 'not_tied', detail: {} })!.detail).toEqual({});
    // absent with every other reason (contracts/changes/ADR-695.md, rollout): read as no detail
    expect(parseAutoMerge(MERGE)!.detail).toBeNull();
    for (const wrong of [
      { ...MERGE, detail: null },
      { ...MERGE, detail: 'x' },
      { ...MERGE, detail: { body: 'x' } },
      { ...MERGE, detail: { source: 'person' } },
      { ...MERGE, detail: { code: 'Bad Code' } },
      { ...MERGE, detail: { status: 99 } },
      { ...MERGE, detail: { message: '\u0000' } },
      { ...MERGE, detail: { at: 'soon' } },
      { ...MERGE, detail: { remaining: -1 } },
      { ...MERGE, detail: { reset_at: 5 } },
      { ...MERGE, detail: { reconcile_seconds: 61 } },
    ]) {
      expect(parseAutoMerge(wrong), JSON.stringify(wrong)).toBeNull();
    }
  });

  it('reads the hub’s answer and nothing else', () => {
    expect(parseAutoMerge(MERGE)).toEqual({
      setting: 'on',
      conditions: null,
      effective: true,
      state: 'waiting',
      reason: 'checks',
      classReason: null,
      detail: null,
      refusals: 0,
      updatedAt: '2026-12-11T10:00:00.000Z',
    });
    const conditions = { github_approvals: 2, checks: ['lint', 'unit tests'], quiet_minutes: 30 };
    expect(parseAutoMerge({ ...MERGE, conditions, state: null, reason: null, updated_at: null })).toMatchObject({
      conditions: { githubApprovals: 2, checks: ['lint', 'unit tests'], quietMinutes: 30 },
      state: null,
      reason: null,
      updatedAt: null,
    });
    expect(parseAutoMerge({ ...MERGE, conditions: {} })!.conditions).toEqual({});
    for (const reason of AUTO_MERGE_REASONS) expect(parseAutoMerge({ ...MERGE, reason })).not.toBeNull();
    const { reason: _dropped, ...withoutReason } = MERGE;
    for (const wrong of [
      null,
      'x',
      withoutReason,
      { ...MERGE, extra: 1 },
      { ...MERGE, setting: 'auto' },
      { ...MERGE, conditions: 'x' },
      { ...MERGE, conditions: { other: 1 } },
      { ...MERGE, conditions: { github_approvals: 11 } },
      { ...MERGE, conditions: { quiet_minutes: 1441 } },
      { ...MERGE, conditions: { checks: 'lint' } },
      { ...MERGE, conditions: { checks: Array.from({ length: 21 }, (_, n) => `c${n}`) } },
      { ...MERGE, conditions: { checks: [' lint'] } },
      { ...MERGE, effective: 1 },
      { ...MERGE, state: 'done' },
      { ...MERGE, reason: 'because' },
      { ...MERGE, refusals: -1 },
      { ...MERGE, refusals: 1.5 },
      { ...MERGE, updated_at: 5 },
    ]) {
      expect(parseAutoMerge(wrong), JSON.stringify(wrong)).toBeNull();
    }
    expect(isAutoMergeField(undefined)).toBe(true);
    expect(isAutoMergeField(null)).toBe(true);
    expect(isAutoMergeField(MERGE)).toBe(true);
    expect(isAutoMergeField({ ...MERGE, state: 'x' })).toBe(false);
  });

  it('reads why a head is in no class only while it waits not_eligible (ADR-1276)', () => {
    const waiting = { ...MERGE, reason: 'not_eligible' };
    for (const classReason of AUTO_MERGE_CLASS_REASONS) {
      expect(parseAutoMerge({ ...waiting, class_reason: classReason })!.classReason).toBe(classReason);
    }
    // a hub before ADR-1276 sends no field; a null or a reason beside another reason shows none
    expect(parseAutoMerge(waiting)!.classReason).toBeNull();
    expect(parseAutoMerge({ ...waiting, class_reason: null })!.classReason).toBeNull();
    expect(parseAutoMerge({ ...MERGE, class_reason: 'no_class' })!.classReason).toBeNull();
    for (const wrong of ['because', 1, true, 'not_eligible']) {
      expect(parseAutoMerge({ ...waiting, class_reason: wrong }), String(wrong)).toBeNull();
    }
    expect(isAutoMergeField({ ...waiting, class_reason: 'no_class' })).toBe(true);
    // the person's merge order that covers the link (ADR-1433): kept as it is, anything else is out of form
    const order = '0193002d-0000-7000-8000-000000000071';
    expect(parseAutoMerge({ ...MERGE, merge_order: order })!.mergeOrder).toBe(order);
    expect(parseAutoMerge(MERGE)!.mergeOrder).toBeUndefined();
    for (const wrong of ['x', null, 7]) {
      expect(parseAutoMerge({ ...MERGE, merge_order: wrong }), String(wrong)).toBeNull();
    }
  });

  it('names a next step only while the hub waits or has stopped, for a reason of the list', () => {
    for (const reason of AUTO_MERGE_NEXT) {
      expect(AUTO_MERGE_REASONS as readonly string[]).toContain(reason);
      expect(hasNextStep({ state: 'waiting', reason }), reason).toBe(true);
      expect(hasNextStep({ state: 'stopped', reason }), reason).toBe(true);
      expect(hasNextStep({ state: 'merging', reason }), reason).toBe(false);
      expect(hasNextStep({ state: null, reason }), reason).toBe(false);
    }
    // whatever may hold a draft alone names its step
    expect(hasNextStep({ state: 'waiting', reason: 'merge_method' })).toBe(true);
    for (const reason of ['not_admin', 'refused', null]) expect(hasNextStep({ state: 'waiting', reason })).toBe(false);
  });

  it('keeps it on the opened link and refuses a row with a malformed one', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    expect(isLinkRow({ ...row, auto_merge: { ...MERGE, reason: 'because' } })).toBe(false);
    expect(isLinkRow({ ...row, auto_merge: MERGE })).toBe(true);
    const other = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [
        { ...row, auto_merge: MERGE },
        { ...other, auto_merge: null },
      ],
      next_cursor: null,
    }));
    await loadLinks(t.context, t.org, t.wg, TASK);
    const state = t.store.getState().pulls;
    const [first, second] = linkList(state, listKey(t.wg, TASK)).ids.map((id) => state.links[id]!);
    expect(first!.autoMerge).toMatchObject({ setting: 'on', state: 'waiting', reason: 'checks' });
    expect(second).not.toHaveProperty('autoMerge');
  });
});

describe('what holds the auto-merge of a link (contracts/changes/PR-LINK-HELD.md)', () => {
  const AT = '2027-01-02T00:51:00.000Z';
  const OFF = { kind: 'off', link: 'own', by: IDENTITY, at: AT, via: 'person', task_id: TASK, reason: 'guard' };
  const CLOSED = { kind: 'task_closed', at: AT, reason: null };
  const RELEASE = { kind: 'rules_release', head_sha: 'a'.repeat(40) };

  it('reads who set it off, a closed task and the head to release', () => {
    expect(parseAutoMergeHeld(OFF)).toEqual({
      kind: 'off',
      link: 'own',
      by: IDENTITY,
      at: AT,
      via: 'person',
      taskId: TASK,
      reason: 'guard',
    });
    expect(parseAutoMergeHeld({ ...OFF, link: 'other', via: 'session', reason: null })).toMatchObject({
      link: 'other',
      via: 'session',
      reason: null,
    });
    expect(parseAutoMergeHeld({ ...OFF, link: 'other_workgroup', via: null, task_id: null })).toMatchObject({
      link: 'other_workgroup',
      via: null,
      taskId: null,
    });
    // a support person is not told who set a link of another workgroup
    expect(parseAutoMergeHeld({ ...OFF, link: 'other_workgroup', by: null, task_id: null })).toMatchObject({
      link: 'other_workgroup',
      by: null,
    });
    expect(parseAutoMergeHeld(CLOSED)).toEqual({ kind: 'task_closed', at: AT, reason: null });
    expect(parseAutoMergeHeld(RELEASE)).toEqual({ kind: 'rules_release', headSha: 'a'.repeat(40) });
  });

  it('reads nothing from a form it does not know', () => {
    const { by: _by, ...withoutPerson } = OFF;
    for (const wrong of [
      undefined,
      null,
      'off',
      {},
      { kind: 1 },
      { kind: 'toString' },
      { ...OFF, kind: 'frozen' },
      { ...OFF, extra: 1 },
      withoutPerson,
      { ...OFF, by: 'Ada' },
      { ...OFF, by: 5 },
      { ...OFF, by: null },
      { ...OFF, link: 'other', by: null },
      { ...OFF, at: 'soon' },
      { ...OFF, at: null },
      { ...OFF, via: 'agent' },
      { ...OFF, link: 'x' },
      { ...OFF, task_id: null },
      { ...OFF, task_id: 'x' },
      { ...OFF, link: 'other_workgroup' },
      { ...OFF, reason: 'because' },
      { ...CLOSED, reason: 'because' },
      { ...RELEASE, head_sha: 'a'.repeat(39) },
      { ...RELEASE, head_sha: null },
    ]) {
      expect(parseAutoMergeHeld(wrong), JSON.stringify(wrong)).toBeNull();
    }
  });

  it('names the command that releases exactly one head', () => {
    expect(releaseCommand({ repo: 'Org/App', number: 7 }, 'a'.repeat(40))).toBe(
      `agent-platform pr release-rules --repo Org/App --pr 7 --head ${'a'.repeat(40)}`,
    );
  });

  it('keeps it on the opened link, leaves an unknown form out with the row kept, and drops it on a new setting', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    const other = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    const off = { ...MERGE, setting: 'off', effective: false, state: null, reason: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [
        { ...row, auto_merge: off, auto_merge_held: OFF },
        { ...other, auto_merge: off, auto_merge_held: { ...OFF, kind: 'frozen' } },
      ],
      next_cursor: null,
    }));
    await loadLinks(t.context, t.org, t.wg, TASK);
    const state = t.store.getState().pulls;
    const [first, second] = linkList(state, listKey(t.wg, TASK)).ids.map((id) => state.links[id]!);
    expect(first!.autoMergeHeld).toMatchObject({ kind: 'off', by: IDENTITY });
    expect(second!.autoMerge).toMatchObject({ setting: 'off' });
    expect(second).not.toHaveProperty('autoMergeHeld');
    // the answer to a new setting says nothing of who held it before
    setLinkAutoMerge(t.store, first!, parseAutoMerge(MERGE)!);
    expect(t.store.getState().pulls.links[idOf(first!)]).not.toHaveProperty('autoMergeHeld');
  });
});

describe('setting a link’s auto-merge', () => {
  it('sends the setting with the conditions and stores the hub’s answer', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [row], next_cursor: null }));
    await loadLinks(t.context, t.org, t.wg, TASK);
    const link = Object.values(t.store.getState().pulls.links)[0]!;
    const route = `PUT /v1/workgroups/${t.wg}/pr-links/1/${encodeURIComponent(row.tag)}/auto-merge`;
    t.client.on(route, (body) => ({ ...MERGE, conditions: (body as { conditions: unknown }).conditions }));
    const answer = await setAutoMerge(t.context, link, 'on', { githubApprovals: 1, checks: ['lint'] });
    expect(t.client.of(route)[0]!.body).toEqual({
      setting: 'on',
      conditions: { github_approvals: 1, checks: ['lint'] },
    });
    expect(answer.conditions).toEqual({ githubApprovals: 1, checks: ['lint'] });
    expect(t.store.getState().pulls.links[idOf(link)]!.autoMerge).toEqual(answer);
    t.client.on(route, () => ({ ...MERGE, state: 'x' }));
    await expect(setAutoMerge(t.context, link, 'off', {})).rejects.toBeInstanceOf(HubError);
  });

  it('returns the hub’s answer but stores nothing when it comes after a sign-out', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [row], next_cursor: null }));
    await loadLinks(t.context, t.org, t.wg, TASK);
    const link = Object.values(t.store.getState().pulls.links)[0]!;
    t.client.on(`PUT /v1/workgroups/${t.wg}/pr-links/1/${encodeURIComponent(row.tag)}/auto-merge`, () => {
      // a sign-out while the setting is sent; the next person's store holds the same link
      t.store.reset();
      listPage(t.store, listKey(t.wg, TASK), [link], null, true);
      return MERGE;
    });
    expect(await setAutoMerge(t.context, link, 'on', {})).toMatchObject({ setting: 'on', state: 'waiting' });
    expect(t.store.getState().pulls.links[idOf(link)]).toEqual(link);
  });

  it('leaves a link that is no longer loaded out of the store', async () => {
    const t = await taskWorld();
    const link = { wg: t.wg, epoch: 1, tag: 'gone' } as PullLink;
    const before = t.store.getState().pulls;
    setLinkAutoMerge(t.store, link, parseAutoMerge(MERGE)!);
    expect(t.store.getState().pulls).toBe(before);
  });

  it('turns the form’s fields into conditions or names the field out of range', () => {
    expect(conditionsOf({ approvals: '', checks: '', quietMinutes: '' })).toEqual({ ok: true, conditions: {} });
    expect(conditionsOf({ approvals: ' 2 ', checks: 'lint\nunit, lint\n\n', quietMinutes: '1440' })).toEqual({
      ok: true,
      conditions: { githubApprovals: 2, checks: ['lint', 'unit'], quietMinutes: 1440 },
    });
    for (const approvals of ['11', 'x', '-1', '1.5']) {
      expect(conditionsOf({ approvals, checks: '', quietMinutes: '' })).toEqual({ ok: false, field: 'approvals' });
    }
    const many = Array.from({ length: 21 }, (_, n) => `c${n}`).join('\n');
    expect(conditionsOf({ approvals: '', checks: many, quietMinutes: '' })).toEqual({ ok: false, field: 'checks' });
    expect(conditionsOf({ approvals: '', checks: 'x'.repeat(201), quietMinutes: '' })).toEqual({
      ok: false,
      field: 'checks',
    });
    expect(conditionsOf({ approvals: '', checks: '', quietMinutes: '1441' })).toEqual({
      ok: false,
      field: 'quietMinutes',
    });
    expect(inputOf(null)).toEqual({ approvals: '', checks: '', quietMinutes: '' });
    expect(inputOf({ githubApprovals: 0, checks: ['a', 'b'], quietMinutes: 5 })).toEqual({
      approvals: '0',
      checks: 'a\nb',
      quietMinutes: '5',
    });
    expect(conditionsBody({})).toEqual({});
    expect(conditionsBody({ githubApprovals: 0, checks: [], quietMinutes: 0 })).toEqual({
      github_approvals: 0,
      checks: [],
      quiet_minutes: 0,
    });
  });
});

describe('the workgroup’s switch', () => {
  it('reads and sets the switch with its merge account', async () => {
    const t = await taskWorld();
    const none = { enabled: false, identity_id: null, set_by: null, set_at: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/auto-merge`, () => none);
    expect(await loadAutoMerge(t.context, t.wg)).toEqual({
      enabled: false,
      identityId: null,
      setBy: null,
      setAt: null,
    });
    t.client.on(`PUT /v1/workgroups/${t.wg}/auto-merge`, (body) => ({
      ...(body as object),
      set_by: t.me.id,
      set_at: '2026-12-11T10:00:00.000Z',
    }));
    expect(await setRelease(t.context, t.wg, true, IDENTITY)).toEqual({
      enabled: true,
      identityId: IDENTITY,
      setBy: t.me.id,
      setAt: '2026-12-11T10:00:00.000Z',
    });
    expect(t.client.of(`PUT /v1/workgroups/${t.wg}/auto-merge`)[0]!.body).toEqual({
      enabled: true,
      identity_id: IDENTITY,
    });
  });

  it('refuses an answer outside the contract', () => {
    for (const wrong of [
      null,
      { enabled: 'yes', identity_id: null, set_by: null, set_at: null },
      { enabled: true, identity_id: 1, set_by: null, set_at: null },
      { enabled: true, identity_id: null, set_by: 1, set_at: null },
      { enabled: true, identity_id: null, set_by: null, set_at: 1 },
    ]) {
      expect(() => parseRelease(wrong)).toThrow(RequestError);
    }
  });
});
