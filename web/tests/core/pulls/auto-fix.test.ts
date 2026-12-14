// Automatic resolution of merge conflicts of a linked pull request (ADR-1088 sections 7, 8, 10 and 13): the `auto_fix`
// of the link's pull request as the hub serves it in the link read and in the `pr_watch` frame, exactly of the form of
// `pr_link_auto_fix` (the fixtures are checked against the contract), the step's link, the setting sent per pull
// request by a person with the store following the hub's answer on every link of it, and nothing shown while the hub
// has the feature off - the browser decides none of it (E-58).
import { readFileSync } from 'node:fs';
import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { applyFrame } from '../../../src/core/net/frames';
import {
  AUTO_FIX_ORDER_STATES,
  AUTO_FIX_REASONS,
  AUTO_FIX_STATES,
  autoFixOn,
  autoFixShown,
  parseAutoFix,
  setAutoFix,
  stepUrl,
} from '../../../src/core/pulls/autoFix';
import { loadLinks } from '../../../src/core/pulls/links';
import { idOf, linkList, listKey, listPage, type PullLink, setPullAutoFix } from '../../../src/core/pulls/state';
import { createStore } from '../../../src/core/store';
import type { PlatformConfig } from '../../../src/core/config/check';
import { setConfig } from '../../../src/core/store/slices/config';
import { sealedRow } from './rows';
import { taskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const WGID = '0190f000-0000-7000-8000-0000000000c1';
const ORDER = '0190f000-0000-7000-8000-0000000000f1';
const PULL = '0190f000-0000-7000-8000-0000000000e1';
const INSTALL = 'https://github.com/apps/dfx-agent/installations/new/permissions?target_id=4711';
const FIX = {
  setting: 'on',
  effective: true,
  state: 'handed',
  reason: null,
  last_ordered_at: '2026-12-14T10:02:00.000Z',
  order: { id: ORDER, state: 'handed', at: '2026-12-14T10:02:00.000Z' },
  step: null,
};
const BLOCKED = {
  ...FIX,
  state: 'blocked',
  reason: 'fork_unwritable',
  order: null,
  step: { reason: 'fork_unwritable', url: INSTALL },
};

const contract = (path: string): object =>
  JSON.parse(readFileSync(new URL(`../../../../contracts/${path}`, import.meta.url), 'utf8')) as object;

/** `pr_link_auto_fix` of contracts/api/objects.json, the form every read, the frame and the setting's answer carry. */
function contractCheck() {
  const ajv = new Ajv2020({ strict: false });
  ajv.addSchema(contract('common.json'));
  ajv.addSchema(contract('api/objects.json'));
  return ajv.getSchema('https://agent.dfx.swiss/contracts/api/objects.json#/$defs/pr_link_auto_fix')!;
}

describe('the auto_fix of a pull request', () => {
  it('has fixtures of the contract’s form, and the parser takes exactly them', () => {
    const valid = contractCheck();
    const fixtures = [
      FIX,
      BLOCKED,
      { ...FIX, setting: 'off', effective: false, state: 'idle', last_ordered_at: null, order: null },
      { ...BLOCKED, reason: 'no_task', step: { reason: 'no_task', url: null } },
      ...AUTO_FIX_ORDER_STATES.map((state) => ({ ...FIX, order: { ...FIX.order, state } })),
      ...AUTO_FIX_REASONS.map((reason) => ({ ...BLOCKED, reason, step: { reason, url: null } })),
      ...AUTO_FIX_STATES.map((state) => ({ ...FIX, state })),
    ];
    for (const fixture of fixtures) {
      expect(valid(fixture), `${JSON.stringify(fixture)} ${JSON.stringify(valid.errors)}`).toBe(true);
      expect(parseAutoFix(fixture), JSON.stringify(fixture)).toBeTruthy();
    }
    // the contract refuses what the parser refuses
    const { step: _step, ...withoutStep } = FIX;
    for (const wrong of [withoutStep, { ...FIX, order: { ...FIX.order, state: 'refused' } }]) {
      expect(valid(wrong), JSON.stringify(wrong)).toBe(false);
      expect(parseAutoFix(wrong), JSON.stringify(wrong)).toBeUndefined();
    }
  });

  it('reads the hub’s answer and nothing else', () => {
    expect(parseAutoFix(FIX)).toEqual({
      setting: 'on',
      effective: true,
      state: 'handed',
      reason: null,
      lastOrderedAt: '2026-12-14T10:02:00.000Z',
      order: { id: ORDER, state: 'handed', at: '2026-12-14T10:02:00.000Z' },
      step: null,
    });
    expect(parseAutoFix(BLOCKED)).toMatchObject({
      state: 'blocked',
      reason: 'fork_unwritable',
      step: { reason: 'fork_unwritable', url: INSTALL },
    });
    expect(
      parseAutoFix({ ...FIX, setting: 'off', effective: false, state: 'idle', last_ordered_at: null, order: null }),
    ).toMatchObject({ setting: 'off', lastOrderedAt: null, order: null });
    expect(AUTO_FIX_ORDER_STATES).not.toContain('refused');
    expect(AUTO_FIX_REASONS).toEqual(expect.arrayContaining(['merge_unsupported', 'undelivered']));
    // absent or null: no auto-fix (a hub with the feature off)
    expect(parseAutoFix(undefined)).toBeNull();
    expect(parseAutoFix(null)).toBeNull();
    const { order: _dropped, ...withoutOrder } = FIX;
    const { step: _step, ...withoutStep } = FIX;
    for (const wrong of [
      'x',
      [],
      withoutOrder,
      withoutStep,
      { ...FIX, extra: 1 },
      { ...FIX, setting: 'inherit' },
      { ...FIX, effective: 'yes' },
      { ...FIX, state: 'merging' },
      { ...FIX, reason: 'because' },
      { ...FIX, last_ordered_at: 5 },
      { ...FIX, last_ordered_at: 'yesterday' },
      { ...FIX, order: 'x' },
      { ...FIX, order: { ...FIX.order, extra: 1 } },
      { ...FIX, order: { id: ORDER, state: 'handed' } },
      { ...FIX, order: { ...FIX.order, id: 'not-a-uuid' } },
      { ...FIX, order: { ...FIX.order, id: 5 } },
      { ...FIX, order: { ...FIX.order, state: 'done' } },
      { ...FIX, order: { ...FIX.order, state: 'refused' } },
      { ...FIX, order: { ...FIX.order, at: 'now' } },
      { ...FIX, step: 'x' },
      { ...FIX, step: { reason: 'fork_unwritable' } },
      { ...FIX, step: { reason: 'fork_unwritable', url: INSTALL, extra: 1 } },
      { ...FIX, step: { reason: 'because', url: null } },
      { ...FIX, step: { reason: 'fork_unwritable', url: 5 } },
      // the first version's sealed step
      { ...FIX, step: { task_id: TASK, sealed: 'abc' } },
    ]) {
      expect(parseAutoFix(wrong), JSON.stringify(wrong)).toBeUndefined();
    }
  });

  it('gives the step’s link only as an https link', () => {
    const blocked = parseAutoFix(BLOCKED)!;
    expect(stepUrl(blocked)).toBe(INSTALL);
    expect(stepUrl(parseAutoFix(FIX)!)).toBeNull();
    for (const url of [
      null,
      'http://github.com/apps/dfx-agent/installations/new',
      'javascript:alert(1)',
      '//github.com/apps/dfx-agent',
      'not a url',
    ]) {
      expect(stepUrl({ ...blocked, step: { reason: 'fork_unwritable', url } }), String(url)).toBeNull();
    }
  });

  it('keeps it and the pull request’s ID on the opened link; a malformed one shows no auto-fix but keeps the row', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    const other = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    const older = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Old', number: 9 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [
        { ...row, auto_fix: BLOCKED, pull_id: PULL },
        { ...other, auto_fix: { ...FIX, state: 'nonsense' }, pull_id: 'not-an-id' },
        older,
      ],
      next_cursor: null,
    }));
    await loadLinks(t.context, t.org, t.wg, TASK);
    const state = t.store.getState().pulls;
    const [first, second, third] = linkList(state, listKey(t.wg, TASK)).ids.map((id) => state.links[id]!);
    expect(first!.autoFix).toMatchObject({ setting: 'on', state: 'blocked', step: { url: INSTALL } });
    expect(first!.pullId).toBe(PULL);
    expect(second!.pull).toEqual({ repo: 'Org/Lib', number: 8 });
    expect(second).not.toHaveProperty('autoFix');
    expect(second).not.toHaveProperty('pullId');
    expect(third).not.toHaveProperty('autoFix');
    expect(third).not.toHaveProperty('pullId');
  });

  it('is shown only while the hub publishes the feature on', () => {
    const store = createStore();
    const link = { autoFix: parseAutoFix(FIX)! } as PullLink;
    expect(autoFixOn(store.getState())).toBe(false);
    setConfig(store, { features: { auto_fix_conflicts: true } } as unknown as PlatformConfig);
    expect(autoFixOn(store.getState())).toBe(true);
    expect(autoFixShown(true, link)).toBe(link.autoFix);
    expect(autoFixShown(false, link)).toBeNull();
    expect(autoFixShown(true, {} as PullLink)).toBeNull();
    setConfig(store, { features: { auto_fix_conflicts: 'true' } } as unknown as PlatformConfig);
    expect(autoFixOn(store.getState())).toBe(false);
  });
});

describe('the auto_fix of a pr_watch frame', () => {
  const link = (tag: string): PullLink => ({
    wg: WGID,
    epoch: 1,
    tag,
    taskId: TASK,
    sessionId: null,
    linkedBy: TASK,
    createdAt: '2026-12-14T09:00:00.000Z',
    pull: { repo: 'Org/Repo', number: 4 },
    code: null,
    outcome: null,
    outcomeAt: null,
  });
  const watch = { state: 'conflict', checked_at: '2026-12-14T10:00:00.000Z', current: true };
  const frame = { wg_id: WGID, epoch: 1, tag: 'a', watch };
  const id = `${WGID} 1 a`;

  it('sets, keeps and clears the link’s auto-fix with the frame', () => {
    const store = createStore();
    listPage(store, listKey(WGID, null), [link('a')], null, true);
    applyFrame(store, 'pr_watch', { ...frame, auto_fix: FIX }, 0);
    expect(store.getState().pulls.links[id]!.autoFix).toMatchObject({ state: 'handed' });
    // a frame without the field (a hub with the feature off) leaves it as it is
    applyFrame(store, 'pr_watch', { ...frame, watch: { ...watch, checked_at: '2026-12-14T10:01:00.000Z' } }, 0);
    expect(store.getState().pulls.links[id]!.autoFix).toMatchObject({ state: 'handed' });
    expect(store.getState().pulls.links[id]!.watch!.checkedAt).toBe('2026-12-14T10:01:00.000Z');
    applyFrame(store, 'pr_watch', { ...frame, auto_fix: BLOCKED }, 0);
    expect(store.getState().pulls.links[id]!.autoFix!.step).toEqual({ reason: 'fork_unwritable', url: INSTALL });
    // a malformed one refuses the frame as a whole; so does one of the first version without `step`
    const before = store.getState().pulls;
    applyFrame(store, 'pr_watch', { ...frame, watch: null, auto_fix: { ...FIX, state: 'nonsense' } }, 0);
    const { step: _step, ...withoutStep } = FIX;
    applyFrame(store, 'pr_watch', { ...frame, watch: null, auto_fix: withoutStep }, 0);
    expect(store.getState().pulls).toBe(before);
    // null clears it
    applyFrame(store, 'pr_watch', { ...frame, auto_fix: null }, 0);
    expect('autoFix' in store.getState().pulls.links[id]!).toBe(false);
    // a frame without the field leaves a link without one without it
    applyFrame(store, 'pr_watch', frame, 0);
    expect('autoFix' in store.getState().pulls.links[id]!).toBe(false);
  });
});

describe('setting a pull request’s auto-fix', () => {
  it('sends the setting per pull request and stores the hub’s answer on every link of it', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    // a second link the hub maps to the same pull request (in the hub's real data: another workgroup or epoch)
    const again = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 70 } });
    const other = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [
        { ...row, auto_fix: FIX, pull_id: PULL },
        { ...again, auto_fix: FIX, pull_id: PULL },
        { ...other, auto_fix: FIX, pull_id: ORDER },
      ],
      next_cursor: null,
    }));
    await loadLinks(t.context, t.org, t.wg, TASK);
    const links = () =>
      linkList(t.store.getState().pulls, listKey(t.wg, TASK)).ids.map((id) => t.store.getState().pulls.links[id]!);
    const route = `PUT /v1/orgs/${t.org}/pulls/${PULL}/auto-fix`;
    t.client.on(route, (body) => ({ ...FIX, setting: (body as { setting: string }).setting, effective: false }));
    const answer = await setAutoFix(t.context, t.org, PULL, 'off');
    expect(t.client.of(route)[0]!.body).toEqual({ setting: 'off' });
    expect(answer).toMatchObject({ setting: 'off', effective: false });
    const [first, second, third] = links();
    expect(first!.autoFix).toEqual(answer);
    expect(second!.autoFix).toEqual(answer);
    // another pull request keeps its own
    expect(third!.autoFix).toMatchObject({ setting: 'on' });
    for (const wrong of [{ ...FIX, state: 'x' }, withoutStepOf(FIX), null]) {
      t.client.on(route, () => wrong);
      await expect(setAutoFix(t.context, t.org, PULL, 'on')).rejects.toBeInstanceOf(HubError);
    }
    expect(links()[0]!.autoFix).toEqual(answer);
    expect(idOf(first!)).not.toBe(idOf(second!));
  });

  it('changes nothing when no held link names the pull request', async () => {
    const t = await taskWorld();
    const before = t.store.getState().pulls;
    setPullAutoFix(t.store, PULL, parseAutoFix(FIX)!);
    expect(t.store.getState().pulls).toBe(before);
  });
});

function withoutStepOf(value: typeof FIX): Omit<typeof FIX, 'step'> {
  const { step: _step, ...rest } = value;
  return rest;
}
