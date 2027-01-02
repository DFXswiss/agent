// Pull-request links (KOR-48, ADR-084 section 1): rows of the hub checked and opened with the workgroup key of their
// epoch (legacy rows, missing keys, bodies bound to another task, origin or pull request), the paged lists of a
// workgroup and of a task, the hub's outcome on every row (PR-LINKS), the lookup under every held epoch, linking under
// the current epoch and unlinking a person's link – against the core task world with real keys and sealed bodies.
import { describe, expect, it, vi } from 'vitest';
import { prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../../../src/core/crypto/context';
import { Secret } from '../../../src/core/crypto/secret';
import { epochKey, WG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  beginRead,
  findLinks,
  heldEpochs,
  isLinkRow,
  LinkError,
  linkErrorCode,
  linkPull,
  loadLinks,
  openLink,
  originOf,
  unlinkPull,
} from '../../../src/core/pulls/links';
import { parseUntold, UNKNOWN_REASONS, UNTOLD_REASONS } from '../../../src/core/store/slices/pulls';
import { addKeys } from '../../../src/core/store/slices/orgs';
import { linkList, listKey, listPage, type PullLink } from '../../../src/core/pulls/state';
import { createStore } from '../../../src/core/store/store';
import { taskWorld, type TaskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
const SESSION = '0190f000-0000-7000-8000-0000000000a1';
const AT = '2026-11-24T12:00:00.000Z';
const REF = { repo: 'Example-Org/Repo', number: 17 };

const keyOf = (t: TaskWorld, epoch = 1): Secret => t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, epoch))!;

interface RowOptions {
  readonly ref?: { repo: string; number: number };
  readonly task?: string;
  readonly session?: string | null;
  readonly linkedBy?: string | null;
  readonly epoch?: number;
  readonly key?: Secret;
  /** Seal for another task than the row names. */
  readonly sealTask?: string;
  /** What the hub knows became of it (PR-LINKS), at `ENDED`. */
  readonly outcome?: 'merged' | 'closed';
}

const ENDED = '2026-12-05T08:30:00.000Z';
const OPEN = { outcome: null, outcome_at: null };

/** A hub row with a body sealed like the device or a person seals it. */
async function row(t: TaskWorld, options: RowOptions = {}) {
  const ref = options.ref ?? REF;
  const epoch = options.epoch ?? 1;
  const key = options.key ?? keyOf(t, epoch);
  const task = options.task ?? TASK;
  const session = options.session === undefined ? SESSION : options.session;
  const linkedBy = options.linkedBy ?? null;
  const tag = await prLinkTag(await prLinkKey(key), ref.repo, ref.number);
  const origin = linkedBy !== null ? `user:${linkedBy}` : `device:${session}`;
  const sealed = await sealPrLink(await prLinkBodyKey(key), {
    wgId: t.wg,
    epoch,
    tag,
    taskId: options.sealTask ?? task,
    origin,
    repo: ref.repo,
    number: ref.number,
  });
  return {
    epoch,
    tag,
    sealed,
    task_id: task,
    session_id: linkedBy === null ? session : null,
    linked_by: linkedBy,
    created_at: AT,
    outcome: options.outcome ?? null,
    outcome_at: options.outcome === undefined ? null : ENDED,
  };
}

const listRoute = (t: TaskWorld) => `GET /v1/workgroups/${t.wg}/pr-links`;

describe('isLinkRow', () => {
  it('accepts the rows of the contracts and refuses the form without the outcome', () => {
    const base = { task_id: TASK, session_id: SESSION, linked_by: null, sealed: null, created_at: AT, ...OPEN };
    expect(isLinkRow({ ...base, epoch: 1, tag: 'x' })).toBe(true);
    expect(isLinkRow({ task_id: TASK, session_id: SESSION, created_at: AT, ...OPEN })).toBe(true);
    expect(isLinkRow({ ...base, session_id: null, linked_by: TASK, sealed: 's' })).toBe(true);
    expect(isLinkRow({ ...base, outcome: 'merged', outcome_at: ENDED })).toBe(true);
    expect(isLinkRow({ ...base, outcome: 'closed', outcome_at: ENDED })).toBe(true);
    // the kept state (`watch`, ADR-608): absent, null or a `pr_watch` (PR-LIST-OPEN)
    const kept = { state: 'conflict', checked_at: AT, conflict_since: AT, told_at: null, current: false };
    expect(isLinkRow({ ...base, watch: null })).toBe(true);
    expect(isLinkRow({ ...base, watch: kept })).toBe(true);
    for (const watch of [5, { ...kept, state: 'dirty' }, { ...kept, state: 1 }, { ...kept, checked_at: 1 }]) {
      expect(isLinkRow({ ...base, watch })).toBe(false);
    }
    expect(isLinkRow({ ...base, watch: { ...kept, current: 'yes' } })).toBe(false);
    // the bound (`untold`, ADR-608 amendment of 2026-12-12): absent, null or a `pr_untold` with a reason of the list
    // and the hub's basis of `since`
    expect(isLinkRow({ ...base, untold: null })).toBe(true);
    for (const reason of UNTOLD_REASONS) {
      expect(isLinkRow({ ...base, untold: { since: AT, basis: 'conflict', reason } })).toBe(true);
    }
    for (const basis of ['read', 'linked']) {
      expect(isLinkRow({ ...base, untold: { since: AT, basis, reason: 'unread' } })).toBe(true);
    }
    const shown = { since: AT, basis: 'conflict', reason: 'keeper' };
    for (const untold of [
      5,
      { since: AT },
      { since: AT, reason: 'keeper' }, // the form before `basis`
      { ...shown, since: 1 },
      { ...shown, reason: 'nonsense' },
      { ...shown, reason: 7 },
      { ...shown, basis: 'never' },
    ]) {
      expect(isLinkRow({ ...base, untold })).toBe(false);
    }
    // what the merge of the link left open (ADR-1153): absent, null or a `pr_link_obligation`
    expect(isLinkRow({ ...base, obligation: null })).toBe(true);
    for (const state of ['review', 'fix', 'met']) {
      expect(isLinkRow({ ...base, obligation: { state, opened_at: AT, fix: null } })).toBe(true);
    }
    for (const obligation of [5, { state: 'waived', opened_at: AT, fix: null }, { state: 'fix', opened_at: 1 }]) {
      expect(isLinkRow({ ...base, obligation })).toBe(false);
    }
    // what the hub holds of the pull request (PULLS-LINK-STATES): a state with a reason of its own, or neither
    expect(isLinkRow({ ...base, state: 'open', state_reason: null, opened_at: AT, opened_known: false })).toBe(true);
    expect(isLinkRow({ ...base, state: 'ended', state_reason: 'merged', opened_at: null })).toBe(true);
    for (const reason of UNKNOWN_REASONS) {
      expect(isLinkRow({ ...base, state: 'unknown', state_reason: reason })).toBe(true);
    }
    for (const fields of [
      { state: 'open', state_reason: 'merged' },
      { state: 'open' },
      { state: 'ended', state_reason: null },
      { state: 'unknown', state_reason: null },
      { state: 'unknown', state_reason: 'weather' },
      { state: 'lost', state_reason: null },
      { state: 'toString', state_reason: null },
      { state: 1, state_reason: null },
      { state_reason: 'merged' },
      { opened_at: 5 },
      { opened_known: 'yes' },
      { opened_known: null },
      // the hub names a fork or nothing (PR-LINK-FORK)
      { fork: false },
      { fork: 'yes' },
    ]) {
      expect(isLinkRow({ ...base, ...fields })).toBe(false);
    }
    // a task's list marks a closed task's link the task watches (ADR-608, adopted links)
    expect(isLinkRow({ ...base, watching_task_id: OTHER })).toBe(true);
    expect(isLinkRow({ ...base, watching_task_id: 'task' })).toBe(false);
    for (const bad of [
      null,
      { task_id: TASK, session_id: SESSION, linked_by: null, sealed: null, created_at: AT },
      { ...base, outcome: undefined },
      { ...base, outcome: 'open', outcome_at: ENDED },
      { ...base, outcome: 'merged', outcome_at: null },
      { ...base, outcome: null, outcome_at: ENDED },
      { ...base, outcome: 'merged', outcome_at: 5 },
      { ...base, epoch: 0 },
      { ...base, epoch: 1.5 },
      { ...base, tag: 3 },
      { ...base, sealed: 5 },
      { ...base, task_id: 'task' },
      { ...base, session_id: 'x' },
      { ...base, linked_by: 'x' },
      { ...base, linked_by: TASK },
      { ...base, session_id: null },
      { ...base, created_at: 1 },
    ]) {
      expect(isLinkRow(bad)).toBe(false);
    }
  });

  it('names the origin of the body', () => {
    expect(originOf({ session_id: SESSION, linked_by: null })).toBe(`device:${SESSION}`);
    expect(originOf({ session_id: null, linked_by: TASK })).toBe(`user:${TASK}`);
  });
});

describe('openLink', () => {
  it('opens a device link and a person link', async () => {
    const t = await taskWorld();
    const device = await row(t);
    expect(await openLink(t.store, t.org, t.wg, 1, device.tag, device)).toEqual({
      wg: t.wg,
      epoch: 1,
      tag: device.tag,
      taskId: TASK,
      sessionId: SESSION,
      linkedBy: null,
      createdAt: AT,
      pull: REF,
      code: null,
      outcome: null,
      outcomeAt: null,
    });
    const merged = await row(t, { outcome: 'merged' });
    expect(await openLink(t.store, t.org, t.wg, 1, merged.tag, merged)).toMatchObject({
      outcome: 'merged',
      outcomeAt: ENDED,
      pull: REF,
    });
    // the hub's `untold` (ADR-608, the bound) is kept as the hub sent it; null or absent keeps none
    const untold = { since: AT, basis: 'linked', reason: 'device_away' };
    expect(await openLink(t.store, t.org, t.wg, 1, device.tag, { ...device, untold })).toMatchObject({ untold });
    expect(await openLink(t.store, t.org, t.wg, 1, device.tag, { ...device, untold: null })).not.toHaveProperty(
      'untold',
    );
    // ADR-1316 P3: the hub's reason `reader` with its reader's cause, kept as the hub sent it (`read`, `resetAt`)
    const reader = {
      since: AT,
      basis: 'read',
      reason: 'reader',
      read: { source: 'hub', code: 'timeout', reset_at: AT },
    };
    expect(await openLink(t.store, t.org, t.wg, 1, device.tag, { ...device, untold: reader })).toMatchObject({
      untold: { since: AT, basis: 'read', reason: 'reader', read: { source: 'hub', code: 'timeout', resetAt: AT } },
    });
    expect(parseUntold({ ...reader, read: { source: 'hub', repository: 'x' } })).toBeUndefined();
    expect(parseUntold({ ...reader, read: null })).toBeUndefined();
    expect(parseUntold({ ...reader, reason: 'unknown' })).toBeUndefined();
    expect(parseUntold(untold)).toEqual(untold);
    // the hub's obligation of the merge (ADR-1153) is kept as the hub sent it; null or absent keeps none
    const obligation = { state: 'review', opened_at: AT, fix: null };
    expect(await openLink(t.store, t.org, t.wg, 1, merged.tag, { ...merged, obligation })).toMatchObject({
      obligation: { state: 'review', openedAt: AT },
    });
    expect(await openLink(t.store, t.org, t.wg, 1, merged.tag, { ...merged, obligation: null })).not.toHaveProperty(
      'obligation',
    );
    // the stored state with its reason and GitHub's opening time (PULLS-LINK-STATES)
    const told = { ...device, state: 'unknown' as const, state_reason: 'not_tied', opened_at: AT, opened_known: false };
    expect(await openLink(t.store, t.org, t.wg, 1, device.tag, told)).toMatchObject({
      state: 'unknown',
      stateReason: 'not_tied',
      openedAt: AT,
      openedKnown: false,
    });
    // a branch in a fork (PR-LINK-FORK)
    const forked = { ...device, state: 'open' as const, state_reason: null, fork: true as const };
    expect(isLinkRow(forked)).toBe(true);
    expect(await openLink(t.store, t.org, t.wg, 1, device.tag, forked)).toMatchObject({ fork: true });
    expect(await openLink(t.store, t.org, t.wg, 1, device.tag, told)).not.toHaveProperty('fork');
    const person = await row(t, { linkedBy: t.me.id });
    const { session_id: _unused, ...withoutSession } = person;
    const opened = await openLink(t.store, t.org, t.wg, 1, person.tag, withoutSession as never);
    expect(opened).toMatchObject({ sessionId: null, linkedBy: t.me.id, pull: REF });
  });

  it('keeps the metadata of a link whose details are unavailable', async () => {
    const t = await taskWorld();
    const device = await row(t);
    const legacy = await openLink(t.store, t.org, t.wg, 1, device.tag, { ...device, sealed: null });
    expect(legacy).toMatchObject({ taskId: TASK, pull: null, code: 'legacy' });
    const { sealed: _gone, ...older } = device;
    expect(await openLink(t.store, t.org, t.wg, 1, device.tag, older as never)).toMatchObject({ code: 'legacy' });
    expect(await openLink(t.store, t.org, t.wg, 9, device.tag, device)).toMatchObject({ code: 'epoch_stale' });
    // a hub that moves a body to another task, turns a device link into a person's or swaps the tag
    const moved = await row(t, { sealTask: OTHER });
    expect(await openLink(t.store, t.org, t.wg, 1, moved.tag, moved)).toMatchObject({ code: 'decrypt_failed' });
    const turned = { ...device, session_id: null, linked_by: t.me.id };
    expect(await openLink(t.store, t.org, t.wg, 1, device.tag, turned)).toMatchObject({ code: 'decrypt_failed' });
    expect(await openLink(t.store, t.org, t.wg, 1, 'A'.repeat(43), device)).toMatchObject({ pull: null });
  });
});

describe('loadLinks', () => {
  it('loads the first page and the next page of a workgroup', async () => {
    const t = await taskWorld();
    const first = await row(t);
    const second = await row(t, { ref: { repo: 'a/b', number: 2 }, task: OTHER });
    const targets: string[] = [];
    t.client.on(listRoute(t), (_body, target) => {
      targets.push(target);
      return target.includes('cursor=')
        ? { items: [second, first], next_cursor: null }
        : { items: [first], next_cursor: 'c1' };
    });
    await loadLinks(t.context, t.org, t.wg, null);
    const key = listKey(t.wg, null);
    expect(linkList(t.store.getState().pulls, key)).toMatchObject({ status: 'ready', nextCursor: 'c1' });
    await loadLinks(t.context, t.org, t.wg, null, true);
    const list = linkList(t.store.getState().pulls, key);
    expect(list.ids).toHaveLength(2);
    expect(list.nextCursor).toBeNull();
    // the workgroup's list asks the hub for the open links alone (PR-LIST-OPEN)
    expect(targets).toEqual([
      `/v1/workgroups/${t.wg}/pr-links?state=open&limit=100`,
      `/v1/workgroups/${t.wg}/pr-links?state=open&cursor=c1&limit=100`,
    ]);
    // no further page, and never a second load of a list that is loading
    await loadLinks(t.context, t.org, t.wg, null, true);
    await loadLinks(t.context, t.org, t.wg, OTHER, true);
    expect(targets).toHaveLength(2);
  });

  it('reads as many pages again as the list holds and shows them at once', async () => {
    const t = await taskWorld();
    const [first, second] = [await row(t), await row(t, { ref: { repo: 'a/b', number: 2 } })];
    const key = listKey(t.wg, null);
    const list = () => linkList(t.store.getState().pulls, key);
    const held = await openLink(t.store, t.org, t.wg, 1, first.tag, first);
    // two pages of rows, as a reader further down has them
    const rows = Array.from({ length: 150 }, (_, index) => ({ ...held, tag: `t${index}` }));
    listPage(t.store, key, rows, 'c2', true);
    const asked: (string | null)[] = [];
    t.client.on(listRoute(t), (_body, target) => {
      const cursor = new URLSearchParams(target.split('?')[1]).get('cursor');
      asked.push(cursor);
      return cursor === null ? { items: [first], next_cursor: 'c1' } : { items: [second], next_cursor: 'c2' };
    });
    const lengths = new Set<number>();
    const forget = t.store.subscribe(() => lengths.add(list().ids.length));
    await loadLinks(t.context, t.org, t.wg, null, false, { again: true });
    forget();
    expect(asked).toEqual([null, 'c1']);
    expect([...lengths]).toEqual([150, 2]);
    expect(list()).toMatchObject({ status: 'ready', nextCursor: 'c2' });
    // a list not read yet has its first page
    await loadLinks(t.context, t.org, t.wg, TASK, false, { again: true });
    expect(asked).toEqual([null, 'c1', null]);
  });

  it('leaves out the rows of other tasks in a task list and records failures', async () => {
    const t = await taskWorld();
    const own = await row(t);
    const foreign = await row(t, { task: OTHER, ref: { repo: 'a/b', number: 3 } });
    t.client.on(listRoute(t), (_body, target) => {
      expect(target).toContain(`task=${TASK}`);
      return { items: [own, foreign], next_cursor: null };
    });
    await loadLinks(t.context, t.org, t.wg, TASK);
    const key = listKey(t.wg, TASK);
    expect(linkList(t.store.getState().pulls, key).ids).toHaveLength(1);
    // a closed task's link the hub marks as watched by this task stays (ADR-608, adopted links), one marked for another
    // task does not
    const watched = { ...foreign, watching_task_id: TASK };
    const elsewhere = await row(t, { task: OTHER, ref: { repo: 'a/b', number: 4 } });
    t.client.on(listRoute(t), () => ({
      items: [own, watched, { ...elsewhere, watching_task_id: OTHER }],
      next_cursor: null,
    }));
    await loadLinks(t.context, t.org, t.wg, TASK);
    const ids = linkList(t.store.getState().pulls, key).ids;
    expect(ids.map((id) => t.store.getState().pulls.links[id]!.taskId)).toEqual([TASK, OTHER]);
    expect(t.store.getState().pulls.links[ids[1]!]!.pull).toEqual({ repo: 'a/b', number: 3 }); // bound to its own task
    for (const answer of [
      { items: 'x', next_cursor: null },
      { items: [{ ...own, epoch: undefined }], next_cursor: null },
      { items: [{ ...own, tag: undefined }], next_cursor: null },
      { items: [], next_cursor: 5 },
      null,
    ]) {
      t.client.on(listRoute(t), () => answer);
      await loadLinks(t.context, t.org, t.wg, TASK);
      expect(linkList(t.store.getState().pulls, key)).toMatchObject({ status: 'error', code: 'unavailable' });
    }
  });

  it('lets only the newest read of a list write it, whichever answer comes last', async () => {
    const t = await taskWorld();
    const own = await row(t);
    const key = listKey(t.wg, null);
    // each read waits for the test to answer it, in the order the test chooses
    const answers: { resolve: (value: unknown) => void; reject: (error: unknown) => void }[] = [];
    t.client.on(listRoute(t), () => new Promise((resolve, reject) => answers.push({ resolve, reject })));
    const asked = async (count: number) => {
      await vi.waitFor(() => expect(answers).toHaveLength(count));
    };
    // an older read that answers rows after a newer one failed: the list keeps the newer failure
    const older = loadLinks(t.context, t.org, t.wg, null);
    await asked(1);
    const newer = loadLinks(t.context, t.org, t.wg, null);
    await asked(2);
    answers[1]!.reject(new HubError('unavailable', 503));
    await newer;
    expect(linkList(t.store.getState().pulls, key)).toMatchObject({ status: 'error', code: 'unavailable' });
    answers[0]!.resolve({ items: [own], next_cursor: null });
    await older;
    expect(linkList(t.store.getState().pulls, key)).toMatchObject({ status: 'error', code: 'unavailable', ids: [] });
    // an older read that fails after a newer one answered rows: the list keeps the newer rows
    const failing = loadLinks(t.context, t.org, t.wg, null);
    await asked(3);
    const answering = loadLinks(t.context, t.org, t.wg, null);
    await asked(4);
    answers[3]!.resolve({ items: [own], next_cursor: 'c1' });
    await answering;
    answers[2]!.reject(new HubError('forbidden', 403));
    await failing;
    expect(linkList(t.store.getState().pulls, key)).toMatchObject({ status: 'ready', nextCursor: 'c1' });
    expect(linkList(t.store.getState().pulls, key).ids).toHaveLength(1);
    // a next page a new first read overtook adds nothing to the new first page
    const next = loadLinks(t.context, t.org, t.wg, null, true);
    await asked(5);
    const first = loadLinks(t.context, t.org, t.wg, null);
    await asked(6);
    answers[5]!.resolve({ items: [], next_cursor: null });
    await first;
    answers[4]!.resolve({ items: [await row(t, { ref: { repo: 'a/b', number: 2 } })], next_cursor: null });
    await next;
    expect(linkList(t.store.getState().pulls, key)).toMatchObject({ status: 'ready', ids: [], nextCursor: null });
  });

  it('writes nothing after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(listRoute(t), () => {
      t.store.reset();
      return { items: [], next_cursor: null };
    });
    await loadLinks(t.context, t.org, t.wg, null);
    expect(t.store.getState().pulls.lists).toEqual({});
    t.client.on(listRoute(t), () => {
      t.store.reset();
      throw new HubError('forbidden', 403);
    });
    await loadLinks(t.context, t.org, t.wg, null);
    expect(t.store.getState().pulls.lists).toEqual({});
  });
});

describe('the numbers of the reads of a store', () => {
  it('numbers each read after the one that began last, however many lists the store read', () => {
    // review 2 of DFXswiss/agent#5260: the next number was the highest one over every list the store ever read, all of
    // them handed to one call as its arguments - work that grew with every list, and past the most arguments of a call
    const store = createStore();
    const lists = 300_000;
    const first = beginRead(store, 'list 0');
    expect(first.number).toBe(1);
    let last = first;
    for (let list = 1; list < lists; list += 1) last = beginRead(store, `list ${list}`);
    expect(last.number).toBe(lists);
    // a list read again takes the next number, and each list keeps its own newest read
    const again = beginRead(store, 'list 0');
    expect(again.number).toBe(lists + 1);
    expect([first.newest(), again.newest(), last.newest()]).toEqual([false, true, true]);
  });

  it('lets a read replace a link no read brought', async () => {
    const t = await taskWorld();
    const key = listKey(t.wg, null);
    t.client.on(listRoute(t), async () => ({ items: [await row(t)], next_cursor: null }));
    await loadLinks(t.context, t.org, t.wg, null);
    const [id] = linkList(t.store.getState().pulls, key).ids;
    const link = t.store.getState().pulls.links[id!]!;
    t.store.reset();
    // added by hand, as after linking it: no number stands for it
    listPage(t.store, key, [link], null, true);
    listPage(
      t.store,
      key,
      [{ ...link, createdAt: 'newer' } as unknown as PullLink],
      null,
      true,
      { counts: null, stalePeople: null },
      1,
    );
    expect(t.store.getState().pulls.links[id!]).toMatchObject({ createdAt: 'newer' });
  });

  it('holds no read of before a sign-out, and counts on after it', async () => {
    const store = createStore();
    const before = [beginRead(store, 'list'), beginRead(store, 'other')];
    expect(before.map((read) => read.newest())).toEqual([true, true]);
    store.reset();
    // the first read after it drops the lists of before: none of their reads is the newest one of a list any more
    const after = beginRead(store, 'other');
    expect(before.map((read) => read.newest())).toEqual([false, false]);
    expect(after.newest()).toBe(true);
    // the numbers go on, so a read of the new sign-in is never taken for an older one
    expect(after.number).toBe(3);
    // and a list read after it is the hub's answer to that read
    const t = await taskWorld();
    const key = listKey(t.wg, null);
    const answer = { items: [await row(t)], next_cursor: null };
    t.client.on(listRoute(t), () => answer);
    await loadLinks(t.context, t.org, t.wg, null);
    const shown = linkList(t.store.getState().pulls, key).ids;
    expect(shown).toHaveLength(1);
    t.store.reset();
    await loadLinks(t.context, t.org, t.wg, null);
    expect(linkList(t.store.getState().pulls, key)).toMatchObject({ status: 'ready', ids: shown });
  });
});

describe('findLinks', () => {
  it('looks the pull request up under every held epoch, newest first', async () => {
    const t = await taskWorld();
    const second = Secret.of(new Uint8Array(32).fill(9));
    addKeys(t.store, t.org, new Map([[epochKey(WG, t.wg, 2), second]]));
    addKeys(t.store, t.org, new Map([[epochKey(WG, 'other-wg', 5), second]]));
    expect(heldEpochs(t.store, t.org, t.wg)).toEqual([2, 1]);
    const old = await row(t, { task: OTHER });
    const seen: string[] = [];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${old.tag}`, () => ({
      task_id: OTHER,
      session_id: SESSION,
      created_at: AT,
      sealed: old.sealed,
      ...OPEN,
    }));
    const original = t.client.request.bind(t.client);
    t.client.request = async (method, target, options) => {
      seen.push(target);
      return original(method, target, options);
    };
    const found = await findLinks(t.context, t.org, t.wg, REF);
    expect(found).toHaveLength(1);
    expect(found[0]).toMatchObject({ epoch: 1, taskId: OTHER, pull: REF });
    expect(seen.map((target) => target.split('/')[5])).toEqual(['2', '1']);
  });

  it('passes other hub errors on and refuses malformed rows', async () => {
    const t = await taskWorld();
    const tag = await prLinkTag(await prLinkKey(keyOf(t)), REF.repo, REF.number);
    const route = `GET /v1/workgroups/${t.wg}/pr-links/1/${tag}`;
    t.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    await expect(findLinks(t.context, t.org, t.wg, REF)).rejects.toMatchObject({ code: 'forbidden' });
    t.client.on(route, () => {
      throw new Error('network');
    });
    await expect(findLinks(t.context, t.org, t.wg, REF)).rejects.toThrow('network');
    t.client.on(route, () => ({ task_id: 'x' }));
    await expect(findLinks(t.context, t.org, t.wg, REF)).rejects.toMatchObject({ code: 'unavailable' });
  });
});

describe('linkPull', () => {
  it('links a pull request under the current epoch with a body the browser opens again', async () => {
    const t = await taskWorld();
    const tag = await prLinkTag(await prLinkKey(keyOf(t)), REF.repo, REF.number);
    t.client.on(listRoute(t), () => ({ items: [], next_cursor: null }));
    await loadLinks(t.context, t.org, t.wg, null);
    await loadLinks(t.context, t.org, t.wg, TASK);
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-links`, (body) => {
      const sent = body as { epoch: number; tag: string; sealed: string; task_id: string };
      expect(sent).toMatchObject({ epoch: 1, tag, task_id: TASK });
      return {
        created: true,
        link: { ...sent, session_id: null, linked_by: t.me.id, created_at: AT, ...OPEN },
      };
    });
    const outcome = await linkPull(t.context, t.org, t.wg, TASK, REF);
    expect(outcome).toMatchObject({ status: 'created', link: { pull: REF, linkedBy: t.me.id } });
    const state = t.store.getState().pulls;
    expect(linkList(state, listKey(t.wg, null)).ids).toHaveLength(1);
    expect(linkList(state, listKey(t.wg, TASK)).ids).toHaveLength(1);
    expect(state.lists[listKey(t.wg, OTHER)]).toBeUndefined();
  });

  it('shows a pull request linked already and changes nothing', async () => {
    const t = await taskWorld();
    const existing = await row(t, { task: OTHER });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${existing.tag}`, () => existing);
    const outcome = await linkPull(t.context, t.org, t.wg, TASK, REF);
    expect(outcome).toMatchObject({ status: 'exists', links: [{ taskId: OTHER }] });
    expect(t.client.of(`POST /v1/workgroups/${t.wg}/pr-links`)).toHaveLength(0);
  });

  it('takes the answer for a tag linked meanwhile', async () => {
    const t = await taskWorld();
    const meanwhile = await row(t, { task: OTHER });
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-links`, () => ({ created: false, link: meanwhile }));
    const outcome = await linkPull(t.context, t.org, t.wg, TASK, REF);
    expect(outcome).toMatchObject({ status: 'exists', links: [{ taskId: OTHER, pull: REF }] });
    expect(t.store.getState().pulls.links).toEqual({});
  });

  it('refuses without write access, a missing key and a malformed answer', async () => {
    const t = await taskWorld();
    await expect(linkPull(t.context, t.org, 'other-wg', TASK, REF)).rejects.toMatchObject({ code: 'forbidden' });
    await expect(linkPull(t.context, 'other-org', t.wg, TASK, REF)).rejects.toBeInstanceOf(LinkError);
    t.store.update('me', (me) => ({ ...me, userId: null }));
    await expect(linkPull(t.context, t.org, t.wg, TASK, REF)).rejects.toMatchObject({ code: 'forbidden' });
    const u = await taskWorld();
    u.client.on(`POST /v1/workgroups/${u.wg}/pr-links`, () => ({ created: 'yes' }));
    await expect(linkPull(u.context, u.org, u.wg, TASK, REF)).rejects.toMatchObject({ code: 'unavailable' });
    u.client.on(`POST /v1/workgroups/${u.wg}/pr-links`, () => null);
    await expect(linkPull(u.context, u.org, u.wg, TASK, REF)).rejects.toMatchObject({ code: 'unavailable' });
    u.client.on(`POST /v1/workgroups/${u.wg}/pr-links`, () => ({ created: true, link: { task_id: TASK } }));
    await expect(linkPull(u.context, u.org, u.wg, TASK, REF)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('asks the log job once for the current key, then refuses with epoch_stale', async () => {
    const t = await taskWorld();
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: new Map() } },
    }));
    await expect(linkPull(t.context, t.org, t.wg, TASK, REF)).rejects.toMatchObject({ code: 'epoch_stale' });
    expect(t.context.refreshLog).toHaveBeenCalledTimes(1);
    t.context.refreshLog.mockImplementation(async () => {
      addKeys(t.store, t.org, new Map([[epochKey(WG, t.wg, 1), keyOf(t)]]));
      return true;
    });
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-links`, (body) => ({
      created: true,
      link: { ...(body as object), session_id: null, linked_by: t.me.id, created_at: AT, ...OPEN },
    }));
    expect(await linkPull(t.context, t.org, t.wg, TASK, REF)).toMatchObject({ status: 'created' });
  });

  it('returns the created link but adds no row and reads no figures when the answer comes after a sign-out', async () => {
    const t = await taskWorld();
    const counts = { open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0 };
    const lists = () => {
      listPage(t.store, listKey(t.wg, null), [], null, true, { counts, stalePeople: null });
      listPage(t.store, listKey(t.wg, TASK), [], null, true);
    };
    lists();
    let reads = 0;
    t.client.on(listRoute(t), () => {
      reads += 1;
      return { items: [], next_cursor: null, counts: { ...counts, open: 1 } };
    });
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-links`, (body) => {
      // a sign-out while the link is created; the next person's store holds the same lists
      t.store.reset();
      lists();
      return {
        created: true,
        link: { ...(body as object), session_id: null, linked_by: t.me.id, created_at: AT, ...OPEN },
      };
    });
    expect(await linkPull(t.context, t.org, t.wg, TASK, REF)).toMatchObject({ status: 'created' });
    const state = t.store.getState().pulls;
    expect(state.links).toEqual({});
    expect(linkList(state, listKey(t.wg, null))).toMatchObject({ ids: [], counts });
    expect(linkList(state, listKey(t.wg, TASK)).ids).toEqual([]);
    expect(reads).toBe(0);
  });
});

describe('unlinkPull', () => {
  const link = (t: TaskWorld, linkedBy: string | null): PullLink => ({
    wg: t.wg,
    epoch: 1,
    tag: 'tag_1',
    taskId: TASK,
    sessionId: linkedBy === null ? SESSION : null,
    linkedBy,
    createdAt: AT,
    pull: REF,
    code: null,
    outcome: null,
    outcomeAt: null,
  });

  it("removes a person's link (404 counts as done) and refuses a device's", async () => {
    const t = await taskWorld();
    const route = `DELETE /v1/workgroups/${t.wg}/pr-links/1/tag_1`;
    t.client.on(route, () => ({ deleted: true }));
    t.client.on(listRoute(t), () => ({ items: [], next_cursor: null }));
    await loadLinks(t.context, t.org, t.wg, null);
    const own = link(t, t.me.id);
    t.store.update('pulls', (state) => ({
      ...state,
      links: { [`${t.wg} 1 tag_1`]: own },
      lists: {
        ...state.lists,
        [listKey(t.wg, null)]: { ...state.lists[listKey(t.wg, null)]!, ids: [`${t.wg} 1 tag_1`] },
      },
    }));
    await unlinkPull(t.context, own);
    expect(t.store.getState().pulls.links).toEqual({});
    expect(linkList(t.store.getState().pulls, listKey(t.wg, null)).ids).toEqual([]);
    t.client.on(route, () => {
      throw new HubError('not_found', 404);
    });
    await unlinkPull(t.context, own);
    t.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    await expect(unlinkPull(t.context, own)).rejects.toMatchObject({ code: 'forbidden' });
    t.client.on(route, () => {
      throw new Error('network');
    });
    await expect(unlinkPull(t.context, own)).rejects.toThrow('network');
    const refused = await unlinkPull(t.context, link(t, null)).catch((error: unknown) => error);
    expect(linkErrorCode(refused)).toBe('id_conflict');
    expect(linkErrorCode(new HubError('forbidden', 403))).toBe('forbidden');
  });

  it('removes nothing from the store when the answer comes after a sign-out', async () => {
    const t = await taskWorld();
    const own = link(t, t.me.id);
    t.client.on(`DELETE /v1/workgroups/${t.wg}/pr-links/1/tag_1`, () => {
      // a sign-out while the link is removed; the next person's store holds the same link
      t.store.reset();
      listPage(t.store, listKey(t.wg, null), [own], null, true);
      return { deleted: true };
    });
    await expect(unlinkPull(t.context, own)).resolves.toBeUndefined();
    expect(t.store.getState().pulls.links[`${t.wg} 1 tag_1`]).toEqual(own);
    expect(linkList(t.store.getState().pulls, listKey(t.wg, null)).ids).toEqual([`${t.wg} 1 tag_1`]);
  });
});
