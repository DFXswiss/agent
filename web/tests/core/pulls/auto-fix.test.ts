// Automatic resolution of merge conflicts of a linked pull request (ADR-1088 sections 7 and 10): the link's `auto_fix`
// as the hub serves it in the link read and in the `pr_watch` frame, the setting sent by a person with the store
// following the hub's answer, and nothing shown while the hub has the feature off - the browser decides none of it
// (E-58).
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
} from '../../../src/core/pulls/autoFix';
import { loadLinks } from '../../../src/core/pulls/links';
import { idOf, linkList, listKey, listPage, type PullLink, setLinkAutoFix } from '../../../src/core/pulls/state';
import { createStore } from '../../../src/core/store';
import type { PlatformConfig } from '../../../src/core/config/check';
import { setConfig } from '../../../src/core/store/slices/config';
import { sealedRow } from './rows';
import { taskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const WGID = '0190f000-0000-7000-8000-0000000000c1';
const ORDER = '0190f000-0000-7000-8000-0000000000f1';
const FIX = {
  setting: 'on',
  effective: true,
  state: 'handed',
  reason: null,
  last_ordered_at: '2026-12-14T10:02:00.000Z',
  order: { id: ORDER, state: 'handed', at: '2026-12-14T10:02:00.000Z' },
};

describe('the link’s auto_fix', () => {
  it('reads the hub’s answer and nothing else', () => {
    expect(parseAutoFix(FIX)).toEqual({
      setting: 'on',
      effective: true,
      state: 'handed',
      reason: null,
      lastOrderedAt: '2026-12-14T10:02:00.000Z',
      order: { id: ORDER, state: 'handed', at: '2026-12-14T10:02:00.000Z' },
    });
    expect(
      parseAutoFix({ ...FIX, setting: 'off', effective: false, state: 'idle', last_ordered_at: null, order: null }),
    ).toMatchObject({ setting: 'off', lastOrderedAt: null, order: null });
    for (const state of AUTO_FIX_STATES) expect(parseAutoFix({ ...FIX, state })).not.toBeNull();
    for (const reason of AUTO_FIX_REASONS) {
      expect(parseAutoFix({ ...FIX, state: 'blocked', reason })).toMatchObject({ state: 'blocked', reason });
    }
    for (const state of AUTO_FIX_ORDER_STATES) {
      expect(parseAutoFix({ ...FIX, order: { ...FIX.order, state } })!.order!.state).toBe(state);
    }
    // absent or null: no auto-fix (a hub with the feature off)
    expect(parseAutoFix(undefined)).toBeNull();
    expect(parseAutoFix(null)).toBeNull();
    const { order: _dropped, ...withoutOrder } = FIX;
    for (const wrong of [
      'x',
      [],
      withoutOrder,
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
      { ...FIX, order: { ...FIX.order, at: 'now' } },
    ]) {
      expect(parseAutoFix(wrong), JSON.stringify(wrong)).toBeUndefined();
    }
  });

  it('keeps it on the opened link, and a malformed one shows no auto-fix but keeps the row', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    const other = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    const older = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Old', number: 9 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [{ ...row, auto_fix: FIX }, { ...other, auto_fix: { ...FIX, state: 'nonsense' } }, older],
      next_cursor: null,
    }));
    await loadLinks(t.context, t.org, t.wg, TASK);
    const state = t.store.getState().pulls;
    const [first, second, third] = linkList(state, listKey(t.wg, TASK)).ids.map((id) => state.links[id]!);
    expect(first!.autoFix).toMatchObject({ setting: 'on', state: 'handed' });
    expect(second!.pull).toEqual({ repo: 'Org/Lib', number: 8 });
    expect(second).not.toHaveProperty('autoFix');
    expect(third).not.toHaveProperty('autoFix');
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
    applyFrame(store, 'pr_watch', { ...frame, auto_fix: { ...FIX, state: 'taken' } }, 0);
    expect(store.getState().pulls.links[id]!.autoFix!.state).toBe('taken');
    // a malformed one refuses the frame as a whole
    const before = store.getState().pulls;
    applyFrame(store, 'pr_watch', { ...frame, watch: null, auto_fix: { ...FIX, state: 'nonsense' } }, 0);
    expect(store.getState().pulls).toBe(before);
    // null clears it
    applyFrame(store, 'pr_watch', { ...frame, auto_fix: null }, 0);
    expect('autoFix' in store.getState().pulls.links[id]!).toBe(false);
    // a frame without the field leaves a link without one without it
    applyFrame(store, 'pr_watch', frame, 0);
    expect('autoFix' in store.getState().pulls.links[id]!).toBe(false);
  });
});

describe('setting a link’s auto-fix', () => {
  it('sends the setting and stores the hub’s answer', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [{ ...row, auto_fix: FIX }],
      next_cursor: null,
    }));
    await loadLinks(t.context, t.org, t.wg, TASK);
    const link = Object.values(t.store.getState().pulls.links)[0]!;
    const route = `PUT /v1/workgroups/${t.wg}/pr-links/1/${encodeURIComponent(row.tag)}/auto-fix`;
    t.client.on(route, (body) => ({ ...FIX, setting: (body as { setting: string }).setting, effective: false }));
    const answer = await setAutoFix(t.context, link, 'off');
    expect(t.client.of(route)[0]!.body).toEqual({ setting: 'off' });
    expect(answer).toMatchObject({ setting: 'off', effective: false });
    expect(t.store.getState().pulls.links[idOf(link)]!.autoFix).toEqual(answer);
    for (const wrong of [{ ...FIX, state: 'x' }, null]) {
      t.client.on(route, () => wrong);
      await expect(setAutoFix(t.context, link, 'on')).rejects.toBeInstanceOf(HubError);
    }
    expect(t.store.getState().pulls.links[idOf(link)]!.autoFix).toEqual(answer);
  });

  it('leaves a link that is no longer loaded out of the store', async () => {
    const t = await taskWorld();
    const before = t.store.getState().pulls;
    setLinkAutoFix(t.store, { wg: t.wg, epoch: 1, tag: 'gone' } as PullLink, parseAutoFix(FIX)!);
    expect(t.store.getState().pulls).toBe(before);
  });
});
