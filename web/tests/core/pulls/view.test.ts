// What a pull-request row shows (KOR-48, ADR-084 sections 2, 3 and 5): state and conflict state from the device's read
// (conflict = `mergeable: false` alone, unknown never "no conflict", forks without the button), "Fix conflicts" only
// for writers, the fix feedback from the task's verified operation events, the instruction sent as the task's prompt,
// and the `pulls` slice.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, WG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { pullLabel } from '../../../src/core/pulls/address';
import { fixConflicts } from '../../../src/core/pulls/fix';
import { conflictsFixed, selectFixed } from '../../../src/core/pulls/fixed';
import { fixConflictsInstruction } from '../../../src/core/pulls/instruction';
import { reviewVerdict, selectVerdict, verdictApplies } from '../../../src/core/pulls/verdict';
import {
  canFix,
  displayOf,
  endedOf,
  levelCurrent,
  readsByItself,
  stateOf,
  storedOf,
} from '../../../src/core/pulls/view';
import type { PullWatch } from '../../../src/core/store/slices/pulls';
import type { PullState } from '../../../src/core/pulls/checks';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import type { OperationRow } from '../../../src/core/store/slices/operations';
import {
  addLink,
  linkList,
  listKey,
  lastState,
  listLoading,
  listPage,
  type PullLink,
  type PullStatus,
  pullStatus,
  removeLink,
  setStatuses,
} from '../../../src/core/pulls/state';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { createStore } from '../../../src/core/store';
import { applyFrame } from '../../../src/core/net/frames';
import { taskRow, taskWorld } from '../tasks/world';

const REF = { repo: 'Org/Repo', number: 4 };
const TASK = '0190f000-0000-7000-8000-000000000001';
const DEVICE = '0190f000-0000-7000-8000-0000000000d1';
const WGID = '0190f000-0000-7000-8000-0000000000c1';
const MERGE = 'c'.repeat(40);

const state = (extra: Partial<Record<string, unknown>> = {}): PullState =>
  ({
    repo: 'Org/Repo',
    number: 4,
    found: true,
    title: 'Fix it',
    state: 'open',
    draft: false,
    merged: false,
    mergeable: false,
    mergeable_state: 'dirty',
    head_ref: 'feature',
    head_sha: 'a'.repeat(40),
    head_repo: 'org/repo',
    base_ref: 'main',
    url: 'https://github.com/Org/Repo/pull/4',
    updated_at: '2026-11-24T12:00:00Z',
    ...extra,
  }) as PullState;

const ready = (extra: Partial<Record<string, unknown>> = {}) => ({
  status: 'ready' as const,
  state: state(extra),
  at: 1,
});

describe('displayOf', () => {
  it('shows the state the platform keeps until a device read answers (PR-LIST-OPEN)', () => {
    const at = '2026-12-12T09:00:00.000Z';
    const url = 'https://github.com/Org/Repo/pull/4';
    const kept = (value: PullWatch['state'], current = true): PullWatch => ({ state: value, checkedAt: at, current });
    expect(displayOf(REF, null, null, kept('clean'))).toEqual({
      kind: 'kept',
      state: 'open',
      conflict: 'clean',
      current: true,
      at,
      url,
      failed: null,
    });
    expect(displayOf(REF, { status: 'checking' }, null, kept('conflict', false))).toMatchObject({
      kind: 'kept',
      conflict: 'conflict',
      current: false,
    });
    expect(displayOf(REF, null, null, kept('checking'))).toMatchObject({ state: 'open', conflict: 'checking' });
    for (const value of ['merged', 'closed'] as const)
      expect(displayOf(REF, null, null, kept(value))).toMatchObject({ kind: 'kept', state: value, conflict: null });
    expect(stateOf(displayOf(REF, null, null, kept('merged')))).toBe('merged');
    // a device read replaces it, a failed one leaves it with its code; the hub's outcome stands above both
    expect(displayOf(REF, ready(), null, kept('clean'))).toMatchObject({ kind: 'found', conflict: 'conflict' });
    expect(displayOf(REF, { status: 'failed', code: 'timeout' }, null, kept('clean'))).toMatchObject({
      kind: 'kept',
      conflict: 'clean',
      failed: 'timeout',
    });
    expect(displayOf(REF, null, { outcome: 'merged', at }, kept('clean'))).toMatchObject({ kind: 'ended' });
  });

  it('reads through a device by itself only what the hub does not keep as current, and a kept conflict', () => {
    const at = '2026-12-12T09:00:00.000Z';
    const kept = (value: PullWatch['state'], current: boolean): PullWatch => ({ state: value, checkedAt: at, current });
    expect(readsByItself(null, null)).toBe(true);
    expect(readsByItself(null, kept('clean', false))).toBe(true);
    expect(readsByItself(null, kept('conflict', true))).toBe(true);
    expect(readsByItself(null, kept('clean', true))).toBe(false);
    expect(readsByItself(null, kept('merged', true))).toBe(false);
    expect(readsByItself({ outcome: 'closed', at }, null)).toBe(false);
    expect(readsByItself({ outcome: 'closed', at }, kept('conflict', false))).toBe(false);
    // the hub has no row of a pull request whose state it does not know
    expect(readsByItself(null, null, { state: 'unknown', reason: 'not_core' })).toBe(false);
    expect(readsByItself(null, null, { state: 'open', at })).toBe(true);
    // a kept end of a link that is open again is no merge state; a kept merge state is one
    for (const value of ['merged', 'closed'] as const)
      expect(readsByItself(null, kept(value, true), { state: 'open', at })).toBe(true);
    expect(readsByItself(null, kept('clean', true), { state: 'open', at })).toBe(false);
  });

  it('says of a link exactly what the hub stored (PULLS-LINK-STATES)', () => {
    const at = '2026-12-12T09:00:00.000Z';
    const url = 'https://github.com/Org/Repo/pull/4';
    const link = { createdAt: 'linked', state: 'open' as const, stateReason: null };
    expect(storedOf({ ...link, openedAt: at })).toEqual({ state: 'open', at });
    expect(storedOf({ ...link, openedAt: null })).toEqual({ state: 'open', at: 'linked' });
    expect(storedOf({ createdAt: 'linked', state: 'ended', stateReason: 'merged' })).toBeNull();
    expect(storedOf({ createdAt: 'linked' })).toBeNull();
    const unknown = storedOf({ createdAt: 'linked', state: 'unknown', stateReason: 'read_failed' });
    expect(unknown).toEqual({ state: 'unknown', reason: 'read_failed' });
    // an unknown one says why; only a read that runs shows in its place, never its answer
    const shown = { kind: 'unknown', reason: 'read_failed', url };
    expect(displayOf(REF, null, null, null, unknown)).toEqual(shown);
    expect(displayOf(REF, { status: 'failed', code: 'no_row' }, null, null, unknown)).toEqual(shown);
    expect(stateOf(displayOf(REF, null, null, null, unknown))).toBe('unknown');
    expect(displayOf(REF, { status: 'checking' }, null, null, unknown)).toEqual({ kind: 'checking' });
    expect(displayOf(REF, ready(), null, null, unknown)).toEqual(shown);
    // an open one without a kept merge state is open, whatever became of a read
    const stored = { state: 'open', at } as const;
    const open = { kind: 'kept', state: 'open', conflict: null, current: true, at, url, failed: null };
    expect(displayOf(REF, null, null, null, stored)).toEqual(open);
    expect(displayOf(REF, { status: 'checking' }, null, null, stored)).toEqual({ ...open, current: false });
    expect(displayOf(REF, { status: 'failed', code: 'timeout' }, null, null, stored)).toEqual({
      ...open,
      failed: 'timeout',
    });
    // a kept state that still says merged or closed never contradicts it, a kept merge state says more
    const kept = (value: PullWatch['state']): PullWatch => ({ state: value, checkedAt: at, current: true });
    expect(displayOf(REF, null, null, kept('merged'), stored)).toEqual(open);
    expect(displayOf(REF, null, null, kept('closed'), stored)).toEqual(open);
    expect(displayOf(REF, null, null, kept('conflict'), stored)).toMatchObject({ conflict: 'conflict' });
    expect(displayOf(REF, ready(), null, null, stored)).toMatchObject({ kind: 'found' });
    // also over a superseded answer, which is none
    for (const value of ['merged', 'closed'] as const)
      expect(displayOf(REF, { ...ready(), superseded: true }, null, kept(value), stored)).toEqual(open);
  });

  it('lets no answered read say another state than the hub stored', () => {
    const at = '2026-12-12T09:00:00.000Z';
    const stored = { state: 'open', at } as const;
    const merged = ready({ state: 'closed', merged: true });
    const closed = ready({ state: 'closed' });
    const kept: PullWatch = { state: 'conflict', checkedAt: at, current: false };
    for (const read of [merged, closed]) {
      expect(displayOf(REF, read, null, null, stored)).toMatchObject({ kind: 'kept', state: 'open', current: true });
      // the merge state the hub keeps shows, and does not claim that a read runs
      const shown = { kind: 'kept', state: 'open', conflict: 'conflict' };
      expect(displayOf(REF, read, null, kept, stored)).toMatchObject({ ...shown, current: true });
      // a superseded answer is read again, so the row says so
      expect(displayOf(REF, { ...read, superseded: true }, null, kept, stored)).toMatchObject({
        ...shown,
        current: false,
      });
    }
    // an end is the hub's as well: a read of the other end does not replace it, one of the same end adds its details
    const ended = { outcome: 'closed' as const, at };
    expect(displayOf(REF, merged, ended)).toMatchObject({ kind: 'ended', state: 'closed', at });
    expect(displayOf(REF, closed, { outcome: 'merged', at })).toMatchObject({ kind: 'ended', state: 'merged' });
    expect(displayOf(REF, closed, ended)).toMatchObject({ kind: 'found', state: 'closed', title: 'Fix it' });
    // a hub that sends no stored state: the read is the newest word
    expect(displayOf(REF, merged)).toMatchObject({ kind: 'found', state: 'merged' });
  });

  it('shows what the hub stored of a link whose address does not open, without a link', () => {
    const at = '2026-12-12T09:00:00.000Z';
    expect(displayOf(null, null)).toEqual({ kind: 'unchecked' });
    expect(displayOf(null, null, null, null, { state: 'unknown', reason: 'not_core' })).toEqual({
      kind: 'unknown',
      reason: 'not_core',
      url: null,
    });
    expect(displayOf(null, null, { outcome: 'merged', at })).toEqual({ kind: 'ended', state: 'merged', at, url: null });
    // nothing reads it, so the row never says that it is being read
    const kept: PullWatch = { state: 'clean', checkedAt: at, current: false };
    expect(displayOf(null, null, null, kept, { state: 'open', at })).toMatchObject({
      kind: 'kept',
      conflict: 'clean',
      current: true,
      url: null,
    });
  });

  it('shows the states of the status', () => {
    expect(displayOf(REF, null)).toEqual({ kind: 'unchecked' });
    expect(displayOf(REF, { status: 'checking' })).toEqual({ kind: 'checking' });
    expect(displayOf(REF, { status: 'failed', code: 'timeout' })).toEqual({ kind: 'failed', code: 'timeout' });
    expect(displayOf(REF, ready())).toEqual({
      kind: 'found',
      state: 'open',
      conflict: 'conflict',
      fork: false,
      title: 'Fix it',
      headRef: 'feature',
      url: 'https://github.com/Org/Repo/pull/4',
      openedBy: null,
      migrations: null,
      reader: null,
    });
    // the hub's reader when it is not ok: the row is its last read (ADR-1316, REVIEW.md E-88)
    const reader = { state: 'throttled', reset_at: '2026-12-15T11:00:00.000Z' } as const;
    expect(displayOf(REF, ready({ reader }))).toMatchObject({ reader });
    expect(displayOf(REF, ready({ opened_by: 'acme-bot' }))).toMatchObject({ openedBy: 'acme-bot' });
    expect(displayOf(REF, ready({ opened_by: null }))).toMatchObject({ openedBy: null });
  });

  it('passes the migration check of an open pull request on (HOT-54), never of a closed one', () => {
    // the commit status `agent/migrations` of the head, from the hub's row (ADR-386, ADR-1316)
    for (const migrations of ['failed', 'passed', 'pending'] as const) {
      expect(displayOf(REF, ready({ migrations }))).toMatchObject({ migrations });
      expect(displayOf(REF, ready({ migrations, draft: true }))).toMatchObject({ migrations });
      expect(displayOf(REF, ready({ migrations, state: 'closed', merged: true }))).toMatchObject({ migrations: null });
    }
  });

  it('takes the conflict from mergeable alone and shows closed and merged pull requests by their state', () => {
    expect(displayOf(REF, ready({ draft: true, mergeable_state: 'draft' }))).toMatchObject({
      state: 'draft',
      conflict: 'conflict',
    });
    expect(displayOf(REF, ready({ mergeable: null }))).toMatchObject({ conflict: 'checking' });
    expect(displayOf(REF, ready({ mergeable: true, mergeable_state: 'dirty' }))).toMatchObject({ conflict: 'clean' });
    expect(displayOf(REF, ready({ state: 'closed', merged: true }))).toMatchObject({ state: 'merged', conflict: null });
    expect(displayOf(REF, ready({ state: 'closed' }))).toMatchObject({ state: 'closed', conflict: null });
  });

  it('marks forks and links GitHub with https only', () => {
    expect(displayOf(REF, ready({ head_repo: 'someone/repo' }))).toMatchObject({ fork: true });
    expect(displayOf(REF, ready({ head_repo: null }))).toMatchObject({ fork: true });
    expect(displayOf(REF, ready({ url: 'http://127.0.0.1:9/pull/4' }))).toMatchObject({
      url: 'https://github.com/Org/Repo/pull/4',
    });
  });

  it('offers "Fix conflicts" only for a conflict in the same repository to writers', () => {
    expect(canFix(displayOf(REF, ready()), true)).toBe(true);
    expect(canFix(displayOf(REF, ready()), false)).toBe(false);
    expect(canFix(displayOf(REF, ready({ head_repo: 'x/y' })), true)).toBe(false);
    expect(canFix(displayOf(REF, ready({ mergeable: null })), true)).toBe(false);
    expect(canFix(displayOf(REF, { status: 'checking' }), true)).toBe(false);
  });

  it("shows the hub's outcome of a link until a device read was asked for (PR-LINKS)", () => {
    const ended = { outcome: 'merged' as const, at: '2026-12-05T08:30:00.000Z' };
    const shown = displayOf(REF, null, ended);
    expect(shown).toEqual({
      kind: 'ended',
      state: 'merged',
      at: '2026-12-05T08:30:00.000Z',
      url: 'https://github.com/Org/Repo/pull/4',
    });
    expect(stateOf(shown)).toBe('merged');
    expect(canFix(shown, true)).toBe(false);
    // "Check again" asked a device: it shows while it runs and when it found the end as well
    expect(displayOf(REF, { status: 'checking' }, ended)).toEqual({ kind: 'checking' });
    expect(displayOf(REF, ready({ state: 'closed', merged: true }), ended)).toMatchObject({
      kind: 'found',
      state: 'merged',
    });
    // an earlier read that still saw it open or a failed read (also one the hub could not answer) never hide the
    // hub's outcome
    expect(stateOf(displayOf(REF, ready(), ended))).toBe('merged');
    expect(stateOf(displayOf(REF, { status: 'failed', code: 'timeout' }, ended))).toBe('merged');
    expect(stateOf(displayOf(REF, { status: 'failed', code: 'no_row' }, ended))).toBe('merged');
    expect(stateOf(displayOf(REF, ready()))).toBe('open');
    expect(stateOf(displayOf(REF, null))).toBe('unchecked');
    expect(endedOf({ outcome: null, outcomeAt: null })).toBeNull();
    expect(endedOf({ outcome: 'closed', outcomeAt: 'at' })).toEqual({ outcome: 'closed', at: 'at' });
  });

  it('shows a link the hub stores as ended as merged or closed, also before its outcome is booked', () => {
    const none = { outcome: null, outcomeAt: null };
    expect(endedOf({ ...none, state: 'open', stateReason: null })).toBeNull();
    const merged = endedOf({ ...none, state: 'ended', stateReason: 'merged' });
    expect(merged).toEqual({ outcome: 'merged', at: null });
    // the conflict the hub kept from before the merge neither shows nor makes the row read it
    const kept: PullWatch = { state: 'conflict', checkedAt: '2026-12-12T09:00:00.000Z', current: true };
    expect(displayOf(REF, null, merged, kept)).toMatchObject({ kind: 'ended', state: 'merged', at: null });
    expect(readsByItself(merged, kept)).toBe(false);
  });

  it("lets the hub's stored state win over an outcome a device reported before", () => {
    const closed = { outcome: 'closed' as const, outcomeAt: 'at' };
    // opened again, or not known any more: no end, and the row says what the hub stores
    const open = { ...closed, createdAt: 'linked', state: 'open' as const, stateReason: null };
    expect(endedOf(open)).toBeNull();
    expect(displayOf(REF, null, endedOf(open), null, storedOf(open))).toMatchObject({ kind: 'kept', state: 'open' });
    expect(endedOf({ ...closed, state: 'unknown', stateReason: 'read_failed' })).toBeNull();
    // the same end has the time of the outcome; a merge the hub knows of a link reported closed has none
    expect(endedOf({ ...closed, state: 'ended', stateReason: 'closed' })).toEqual({ outcome: 'closed', at: 'at' });
    expect(endedOf({ ...closed, state: 'ended', stateReason: 'merged' })).toEqual({ outcome: 'merged', at: null });
  });
});

let seq = 0;

/** The verified `operation.params` and `operation.result` events of one operation. */
function operation(
  id: string,
  type: string,
  params: Record<string, unknown>,
  result: Record<string, unknown> | null,
  options: { ts?: string; task?: string; author?: string } = {},
): EventEntry[] {
  const header = (kind: string) => ({
    id: `e${++seq}`,
    kind,
    ref: id,
    task: options.task ?? TASK,
    author: options.author ?? DEVICE,
    ts: options.ts ?? '2026-11-24T12:00:00.000Z',
  });
  const entry = (kind: string, body: unknown): EventEntry => ({
    org: 'org',
    scopeId: WGID,
    scopeSeq: ++seq,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: header(kind),
    body,
  });
  return [
    entry('operation.params', { operation_id: id, type, params }),
    entry(
      'operation.result',
      result === null
        ? { operation_id: id, status: 'failed', error: { code: 'non_fast_forward' } }
        : { operation_id: id, status: 'succeeded', result },
    ),
  ];
}

const commit = (id: string, sha: string, extra: Record<string, unknown> = {}, ts?: string) =>
  operation(
    id,
    'github.commit',
    { repo: 'org/repo', branch: 'feature', message: 'm', merge: true, ...extra },
    {
      commit_sha: sha,
    },
    { ...(ts !== undefined && { ts }) },
  );

const push = (id: string, sha: unknown, extra: Record<string, unknown> = {}, ts?: string, result = true) =>
  operation(
    id,
    'github.push',
    { repo: 'Org/Repo', branch: 'feature', commit_sha: 'x', ...extra },
    result ? { branch: (extra.branch as string | undefined) ?? 'feature', sha, url: 'https://github.com/x' } : null,
    { ...(ts !== undefined && { ts }) },
  );

describe('conflictsFixed', () => {
  it('finds the newest push of a merge commit to the head branch', () => {
    const entries = [
      ...commit('c1', MERGE),
      ...push('p1', MERGE, {}, '2026-11-24T12:01:00.000Z'),
      ...commit('c2', 'd'.repeat(40)),
      ...push('p2', 'd'.repeat(40), {}, '2026-11-24T12:05:00.000Z'),
      ...push('p0', MERGE, {}, '2026-11-24T11:00:00.000Z'),
    ];
    expect(conflictsFixed(entries, {}, TASK, REF, 'feature')).toEqual({
      commit: 'd'.repeat(40),
      at: '2026-11-24T12:05:00.000Z',
    });
  });

  it('counts no ordinary commit, other repositories or branches, failures and foreign events', () => {
    const unverifiable: EventEntry = { ...commit('c9', MERGE)[0]!, status: 'unverifiable', code: 'signature_invalid' };
    const entries = [
      ...commit('c1', MERGE, { merge: undefined }),
      ...push('p1', MERGE),
      ...commit('c2', 'e'.repeat(40), { repo: 'other/repo' }),
      ...push('p2', 'e'.repeat(40)),
      ...commit('c3', 'f'.repeat(40)),
      ...push('p3', 'f'.repeat(40), { branch: 'other' }),
      ...push('p4', 'f'.repeat(40), {}, undefined, false),
      ...push('p5', 7),
      ...operation('c4', 'github.commit', { repo: 'org/repo', merge: true }, { commit_sha: 5 }),
      ...commit('c5', '1'.repeat(40), {}, undefined).map((entry) => ({
        ...entry,
        header: { ...entry.header!, task: 'other-task' },
      })),
      ...push('p6', '1'.repeat(40)),
      ...commit('c6', '2'.repeat(40)).map((entry) => ({ ...entry, header: { ...entry.header!, ref: 5 } })),
      ...push('p7', '2'.repeat(40)),
      unverifiable,
      { ...push('p8', MERGE)[0]!, header: { ...push('p8', MERGE)[0]!.header!, kind: 'prompt' } },
      ...operation('x1', 'github.push', { repo: 5 }, { branch: 'feature', sha: MERGE }),
      push('p9', MERGE)[1]!,
      commit('c7', MERGE)[0]!,
    ];
    expect(conflictsFixed(entries, {}, TASK, REF, 'feature')).toBeNull();
  });

  it("needs the row's type to match the parameters when the row is known", () => {
    const entries = [...commit('c1', MERGE), ...push('p1', MERGE)];
    const row = { operation_id: 'p1', type: 'github.comment', task_id: TASK, device_id: DEVICE } as OperationRow;
    expect(conflictsFixed(entries, { p1: row }, TASK, REF, 'feature')).toBeNull();
    expect(conflictsFixed(entries, { p1: { ...row, type: 'github.push' } }, TASK, REF, 'feature')).not.toBeNull();
  });

  it('is read by a memoized selector', () => {
    const store = createStore();
    const none = selectFixed(WGID, TASK, REF, null);
    expect(none(store.getState())).toBeNull();
    const select = selectFixed(WGID, TASK, REF, 'feature');
    expect(select(store.getState())).toBeNull();
    putEvents(store, WGID, [...commit('c1', MERGE), ...push('p1', MERGE)]);
    const first = select(store.getState());
    expect(first).toMatchObject({ commit: MERGE });
    expect(select(store.getState())).toBe(first);
  });
});

const HEAD = 'a'.repeat(40);

const verdict = (
  id: string,
  outcome: unknown,
  extra: Record<string, unknown> = {},
  ts?: string,
  result: Record<string, unknown> | null = {},
) =>
  operation(
    id,
    'review.verdict',
    { repo: 'Org/Repo', number: 4, head_sha: HEAD, outcome, summary: 's' },
    result === null
      ? null
      : {
          verdict_id: `v-${id}`,
          repo: 'org/repo',
          number: 4,
          head_sha: HEAD,
          outcome,
          profile: 'review',
          ...extra,
          ...result,
        },
    { ...(ts !== undefined && { ts }) },
  );

describe('reviewVerdict', () => {
  it('finds the newest verdict on the pull request with its head and profile', () => {
    const entries = [
      ...verdict('v1', 'rejected', {}, '2026-11-24T12:01:00.000Z'),
      ...verdict('v2', 'passed', { head_sha: 'b'.repeat(40), profile: null }, '2026-11-24T12:05:00.000Z'),
      ...verdict('v0', 'passed', {}, '2026-11-24T11:00:00.000Z'),
    ];
    expect(reviewVerdict(entries, {}, TASK, REF)).toEqual({
      outcome: 'passed',
      head: 'b'.repeat(40),
      profile: null,
      at: '2026-11-24T12:05:00.000Z',
    });
    expect(reviewVerdict(verdict('v1', 'rejected'), {}, TASK, REF)).toMatchObject({
      outcome: 'rejected',
      head: HEAD,
      profile: 'review',
    });
  });

  it('counts no other repository, number, type, outcome or head, no refused verdict and no other task', () => {
    const entries = [
      ...verdict('v1', 'passed', { repo: 'other/repo' }),
      ...verdict('v2', 'passed', { number: 5 }),
      ...verdict('v3', 'maybe'),
      ...verdict('v4', 'passed', { head_sha: 7 }),
      ...verdict('v5', 'passed', {}, undefined, null),
      ...verdict('v6', 'passed').map((entry) => ({ ...entry, header: { ...entry.header!, task: 'other-task' } })),
      ...push('p1', MERGE),
    ];
    expect(reviewVerdict(entries, {}, TASK, REF)).toBeNull();
  });

  it('applies to the head GitHub reports now, and to nothing before a head is read', () => {
    const found = reviewVerdict(verdict('v1', 'passed'), {}, TASK, REF)!;
    expect(verdictApplies(found, HEAD.toUpperCase())).toBe(true);
    expect(verdictApplies(found, 'b'.repeat(40))).toBe(false);
    expect(verdictApplies(found, null)).toBeNull();
  });

  it('is read by a memoized selector', () => {
    const store = createStore();
    const select = selectVerdict(WGID, TASK, REF);
    expect(select(store.getState())).toBeNull();
    putEvents(store, WGID, verdict('v1', 'passed'));
    const first = select(store.getState());
    expect(first).toMatchObject({ outcome: 'passed' });
    expect(select(store.getState())).toBe(first);
  });
});

describe('fixConflicts', () => {
  it("sends the instruction as the task's next prompt, loading the task first when it is not known", async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: TASK }) as TaskRow;
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => ({ session_id: 's1', scope_seq: 3 }));
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-involvement`, () => ({ created: true, involvement: {} }));
    const place = { org: t.org, wg: t.wg };
    expect(await fixConflicts(t.context, TASK, REF, place)).toBe('s1');
    expect(t.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(1);
    putTasks(t.store, [row]);
    await fixConflicts(t.context, TASK, REF, place);
    expect(t.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(1);
    // each request is recorded as the task's `asked` involvement (ADR-650)
    expect(t.client.of(`POST /v1/workgroups/${t.wg}/pr-involvement`)).toHaveLength(2);
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    const sig = b64uDecode(t.me.identity.public().sig);
    for (const call of t.client.of(`POST /v1/tasks/${TASK}/prompts`)) {
      const opened = JSON.parse(fromUtf8(await openEvent(key, (call.body as { event: never }).event, sig)));
      expect(opened.text).toBe(fixConflictsInstruction(REF));
    }
    expect(t.store.getState().followups.failed).toEqual([]);
  });

  it('names a refused record of the request, and the next attempt sends the same row', async () => {
    // red on the old state: the refusal was `false`, which nobody read
    const t = await taskWorld();
    const route = `POST /v1/workgroups/${t.wg}/pr-involvement`;
    putTasks(t.store, [taskRow(t, { task_id: TASK }) as TaskRow]);
    t.client
      .on(`POST /v1/tasks/${TASK}/prompts`, () => ({ session_id: 's1', scope_seq: 3 }))
      .on(route, () => {
        throw new HubError('forbidden', 403);
      });
    expect(await fixConflicts(t.context, TASK, REF, { org: t.org, wg: t.wg })).toBe('s1');
    const failed = () => t.store.getState().followups.failed;
    expect(failed()).toMatchObject([{ kind: 'ask', about: pullLabel(REF), code: 'forbidden' }]);
    t.client.on(route, () => ({ created: true, involvement: {} }));
    await failed()[0]!.again();
    expect(failed()).toEqual([]);
    const [first, second] = t.client.of(route).map((call) => (call.body as { id: string }).id);
    expect(second).toBe(first);
    // the instruction itself went out once
    expect(t.client.of(`POST /v1/tasks/${TASK}/prompts`)).toHaveLength(1);
  });
});

describe('slice pulls', () => {
  const link = (tag: string, task = TASK): PullLink => ({
    wg: WGID,
    epoch: 1,
    tag,
    taskId: task,
    sessionId: null,
    linkedBy: 'u',
    createdAt: 'x',
    pull: REF,
    code: null,
    outcome: null,
    outcomeAt: null,
  });

  it('keeps lists, links and statuses', () => {
    const store = createStore();
    const key = listKey(WGID, null);
    expect(linkList(store.getState().pulls, key)).toMatchObject({ ids: [], status: 'loading' });
    listPage(store, key, [link('a')], 'c', true);
    listPage(store, key, [link('a'), link('b')], null, false);
    expect(linkList(store.getState().pulls, key).ids).toEqual([`${WGID} 1 a`, `${WGID} 1 b`]);
    addLink(store, link('b'));
    expect(linkList(store.getState().pulls, key).ids).toEqual([`${WGID} 1 b`, `${WGID} 1 a`]);
    removeLink(store, link('a'));
    expect(linkList(store.getState().pulls, key).ids).toEqual([`${WGID} 1 b`]);
    const before = store.getState().pulls;
    setStatuses(store, WGID, []);
    expect(store.getState().pulls).toBe(before);
    setStatuses(store, WGID, [['org/repo#4', { status: 'checking' }]]);
    expect(pullStatus(store.getState().pulls, WGID, 'org/repo#4')).toEqual({ status: 'checking' });
    expect(pullStatus(store.getState().pulls, WGID, 'org/repo#5')).toBeNull();
    // a new read keeps the last checked state
    setStatuses(store, WGID, [['org/repo#4', ready()]]);
    setStatuses(store, WGID, [['org/repo#4', { status: 'checking' }]]);
    setStatuses(store, WGID, [['org/repo#4', { status: 'failed', code: 'timeout' }]]);
    const kept = pullStatus(store.getState().pulls, WGID, 'org/repo#4');
    expect(kept).toEqual({ status: 'failed', code: 'timeout', last: state() });
    expect(lastState(kept)).toEqual(state());
    expect(lastState(ready())).toEqual(state());
    expect(lastState(null)).toBeNull();
    expect(lastState({ status: 'checking' })).toBeNull();
  });

  it('marks an answered read as superseded when the stored state of its link changed', () => {
    const store = createStore();
    const key = listKey(WGID, null);
    const read = () => pullStatus(store.getState().pulls, WGID, 'org/repo#4');
    const list = (state: Partial<PullLink>) => listPage(store, key, [{ ...link('a'), ...state }], null, true);
    const answer = () => setStatuses(store, WGID, [['org/repo#4', ready()]]);
    list({ state: 'open', stateReason: null });
    answer();
    // the same state again: the answer stays
    list({ state: 'open', stateReason: null });
    expect(read()).toEqual(ready());
    list({ state: 'unknown', stateReason: 'read_failed' });
    expect(read()).toMatchObject({ status: 'ready', superseded: true });
    // another reason of the same state counts too
    answer();
    list({ state: 'unknown', stateReason: 'not_core' });
    expect(read()).toMatchObject({ status: 'ready', superseded: true });
  });

  it('shows a link that was closed and opened again as open, although the kept end stays', () => {
    const store = createStore();
    const at = '2026-12-12T09:00:00.000Z';
    const watch: PullWatch = { state: 'closed', checkedAt: at, current: true };
    const list = (state: Partial<PullLink>) =>
      listPage(store, listKey(WGID, null), [{ ...link('a'), watch, openedAt: at, ...state }], null, true);
    const shown = () => {
      const { pulls } = store.getState();
      const held = pulls.links[`${WGID} 1 a`]!;
      const read = pullStatus(pulls, WGID, 'org/repo#4');
      return stateOf(displayOf(REF, read, endedOf(held), held.watch ?? null, storedOf(held)));
    };
    list({ state: 'open', stateReason: null, watch: { ...watch, state: 'clean' } });
    setStatuses(store, WGID, [['org/repo#4', ready()]]);
    expect(shown()).toBe('open');
    // a device reported the end: the hub keeps the time of its last check
    list({ state: 'ended', stateReason: 'closed' });
    expect(shown()).toBe('closed');
    list({ state: 'open', stateReason: null });
    expect(shown()).toBe('open');
  });

  describe('the three sources of a state', () => {
    const id = `${WGID} 1 a`;
    const LOADED = '2026-12-12T09:00:00.000Z';
    const LATER = '2026-12-12T10:00:00.000Z';
    const LAST = '2026-12-12T11:00:00.000Z';
    const STORED = {
      open: { state: 'open', stateReason: null },
      merged: { state: 'ended', stateReason: 'merged' },
      closed: { state: 'ended', stateReason: 'closed' },
      unknown: { state: 'unknown', stateReason: 'read_failed' },
    } as const;
    const MERGED = { state: 'closed', merged: true };
    const load = (store: ReturnType<typeof createStore>, stored: Partial<PullLink>, watch?: PullWatch) =>
      listPage(
        store,
        listKey(WGID, null),
        [{ ...link('a'), openedAt: LOADED, ...stored, ...(watch && { watch }) }],
        null,
        true,
      );
    const send = (store: ReturnType<typeof createStore>, value: PullWatch['state'], at = LATER) =>
      applyFrame(
        store,
        'pr_watch',
        { wg_id: WGID, epoch: 1, tag: 'a', watch: { state: value, checked_at: at, current: true } },
        0,
      );
    const sources = (store: ReturnType<typeof createStore>) => {
      const { pulls } = store.getState();
      const held = pulls.links[id]!;
      return [endedOf(held), held.watch ?? null, storedOf(held)] as const;
    };
    const display = (store: ReturnType<typeof createStore>) =>
      displayOf(REF, pullStatus(store.getState().pulls, WGID, 'org/repo#4'), ...sources(store));
    const shown = (store: ReturnType<typeof createStore>) => stateOf(display(store));

    // every cell of one rule: the stored state of the loaded row wins, except an end a frame brought after the load
    const KEPT = [null, 'clean', 'conflict', 'merged', 'closed'] as const;
    const LIVE = [null, 'merged', 'closed', 'reopened'] as const;
    // an open answer says `checking`, which no kept state here does
    const ANSWERS = { open: ready({ mergeable: null }), merged: ready(MERGED), closed: ready({ state: 'closed' }) };
    const READS: Record<string, PullStatus | null> = {
      none: null,
      checking: { status: 'checking' },
      failed: { status: 'failed', code: 'timeout' },
    };
    for (const [found, answer] of Object.entries(ANSWERS)) {
      READS[`ready ${found}`] = answer;
      READS[`superseded ${found}`] = { ...answer, superseded: true };
    }
    const CELLS = KEPT.flatMap((kept) =>
      LIVE.flatMap((live) => Object.entries(READS).map(([read, status]) => ({ kept, live, read, status }))),
    );
    it.each(['open', 'merged', 'closed', 'unknown'] as const)('shows a link stored as %s by the rule', (stored) => {
      expect(CELLS).toHaveLength(180);
      for (const { kept, live, read, status } of CELLS) {
        const store = createStore();
        load(store, STORED[stored], kept === null ? undefined : { state: kept, checkedAt: LOADED, current: true });
        if (live === 'reopened') {
          send(store, 'closed');
          send(store, 'clean', LAST);
        } else if (live !== null) send(store, live);
        if (status !== null) setStatuses(store, WGID, [['org/repo#4', status]]);
        // a merge is final: no later end replaces a stored one
        const end = live === 'reopened' || (stored === 'merged' && live === 'closed') ? null : live;
        // a read that runs says so in place of an end or an unknown state, and names no other state
        const runs = read === 'checking' && stored !== 'open' && (end === null || end === stored);
        const state = runs ? 'checking' : (end ?? stored);
        const merge = live === 'reopened' ? 'clean' : kept === 'clean' || kept === 'conflict' ? kept : null;
        const conflict = state !== 'open' ? null : read === 'ready open' ? 'checking' : merge;
        const cell = `kept ${kept}, live ${live}, read ${read}`;
        const found = display(store);
        expect(stateOf(found), cell).toBe(state);
        expect('conflict' in found ? found.conflict : null, cell).toBe(conflict);
        const reads = stored === 'open' && end === null && merge !== 'clean';
        expect(readsByItself(...sources(store)), cell).toBe(reads);
      }
    });

    it.each(['clean', 'conflict', 'closed'] as const)(
      'shows a merge that a read found before the hub stored it as merged beside a kept %s',
      (kept) => {
        const store = createStore();
        const watch: PullWatch = { state: kept, checkedAt: LOADED, current: true };
        load(store, STORED.open, watch);
        setStatuses(store, WGID, [['org/repo#4', ready(MERGED)]]);
        // the hub leaves the kept state alone when a device reported the end, also in every later read of the list
        for (let read = 0; read < 2; read += 1) {
          load(store, STORED.merged, watch);
          expect(display(store)).toMatchObject({ kind: 'ended', state: 'merged' });
        }
      },
    );

    it.each(['merged', 'closed'] as const)(
      'shows a live %s at once over an answered read until the next row',
      (end) => {
        const store = createStore();
        const clean: PullWatch = { state: 'clean', checkedAt: LOADED, current: true };
        const again = () => {
          load(store, STORED.open, clean);
          setStatuses(store, WGID, [['org/repo#4', ready()]]);
          expect(shown(store)).toBe('open');
        };
        again();
        send(store, end);
        expect(shown(store)).toBe(end);
        // the same end sent again stays live
        send(store, end);
        expect(shown(store)).toBe(end);
        // the hub's next row holds it open with that end beside it: opened again, also when the frame is sent once more
        load(store, STORED.open, { state: end, checkedAt: LATER, current: true });
        expect(shown(store)).toBe('open');
        send(store, end);
        expect(shown(store)).toBe('open');
        // an end reported with the time of the last check is one as well, and a merge state after it takes it back
        again();
        send(store, end, LOADED);
        expect(shown(store)).toBe(end);
        send(store, 'clean', LATER);
        expect(shown(store)).toBe('open');
      },
    );

    // closed, opened again, and the frame of the close once more, late: review 2 of DFXswiss/agent#4630 found the late
    // one taken as the newest word, so the pull request showed as closed until the page was loaded again
    describe('a frame of an older kept state that arrives late', () => {
      const clean: PullWatch = { state: 'clean', checkedAt: LOADED, current: true };
      const reopened: PullWatch = { state: 'clean', checkedAt: LAST, current: true };
      const kept = (store: ReturnType<typeof createStore>) => store.getState().pulls.links[id]!.watch;

      it.each(['a frame', 'a row of the list'] as const)('never closes a pull request %s opened again', (by) => {
        const store = createStore();
        load(store, STORED.open, clean);
        send(store, 'closed');
        expect(shown(store)).toBe('closed');
        if (by === 'a frame') send(store, 'clean', LAST);
        else load(store, STORED.open, reopened);
        expect(shown(store)).toBe('open');
        const before = store.getState().pulls;
        send(store, 'closed');
        expect(store.getState().pulls).toBe(before);
        expect(kept(store)).toEqual(reopened);
        expect(shown(store)).toBe('open');
      });

      it.each(['merged', 'closed', 'conflict', 'checking', 'clean'] as const)(
        'drops a late %s with its untold and its fork, and takes a newer one',
        (state) => {
          const store = createStore();
          load(store, STORED.open, reopened);
          const untold = { since: LATER, basis: 'conflict', reason: 'keeper' };
          const frame = (at: string) => ({
            wg_id: WGID,
            epoch: 1,
            tag: 'a',
            watch: { state, checked_at: at, current: true },
            untold,
            fork: true,
          });
          const before = store.getState().pulls;
          applyFrame(store, 'pr_watch', frame(LATER), 0);
          expect(store.getState().pulls).toBe(before);
          // the same state of the same time and a newer one still arrive
          for (const at of [LAST, '2026-12-12T12:00:00.000Z']) {
            applyFrame(store, 'pr_watch', frame(at), 0);
            expect(kept(store)).toMatchObject({ state, checkedAt: at });
            expect(store.getState().pulls.links[id]!.untold).toEqual(untold);
          }
        },
      );

      it('takes a frame without a kept state, which names no time, and one whose time does not read', () => {
        const store = createStore();
        load(store, STORED.open, reopened);
        send(store, 'conflict', 'yesterday');
        expect(kept(store)).toMatchObject({ state: 'conflict', checkedAt: 'yesterday' });
        send(store, 'clean', LOADED);
        expect(kept(store)).toMatchObject({ state: 'clean', checkedAt: LOADED });
        applyFrame(store, 'pr_watch', { wg_id: WGID, epoch: 1, tag: 'a', watch: null, untold: null }, 0);
        expect(kept(store)).toBeUndefined();
      });
    });

    // the frame arrives before the read of the list, while it runs, or while the first one runs; the row it brings
    // names an older check, the same one, a later one or none: the stored row stands in every case
    it.each(['before', 'during', 'the first'] as const)(
      'takes a row as the hub answered it over a frame that arrived (%s)',
      (arrives) => {
        const reading = listKey(WGID, null);
        for (const at of [LOADED, LATER, LAST, null]) {
          for (const frame of ['merged', 'closed', 'conflict', null] as const) {
            const store = createStore();
            const watch: PullWatch | undefined =
              at === null ? undefined : { state: 'clean', checkedAt: at, current: true };
            const says = () =>
              frame === null
                ? applyFrame(store, 'pr_watch', { wg_id: WGID, epoch: 1, tag: 'a', watch: null, untold: null }, 0)
                : send(store, frame);
            if (arrives !== 'the first') load(store, STORED.open, watch);
            if (arrives === 'before') says();
            listLoading(store, reading);
            if (arrives !== 'before') says();
            load(store, STORED.open, watch);
            expect(store.getState().pulls.links[id]?.watch, `${at} ${frame}`).toEqual(watch);
            expect(shown(store), `${at} ${frame}`).toBe('open');
          }
        }
      },
    );

    it('keeps the code of a failed read beside a live end', () => {
      const store = createStore();
      load(store, STORED.open);
      send(store, 'merged');
      expect(displayOf(REF, { status: 'failed', code: 'timeout' }, ...sources(store))).toMatchObject({
        kind: 'kept',
        state: 'merged',
        current: true,
        failed: 'timeout',
      });
    });
  });

  it('takes the kept state of a pr_watch frame for a link it holds, and nothing else (PR-LIST-OPEN)', () => {
    const store = createStore();
    listPage(store, listKey(WGID, null), [link('a')], null, true);
    const id = `${WGID} 1 a`;
    const watch = {
      state: 'conflict',
      checked_at: '2026-12-12T10:00:00.000Z',
      conflict_since: null,
      told_at: null,
      current: true,
    };
    const frame = { wg_id: WGID, epoch: 1, tag: 'a', watch };
    expect(applyFrame(store, 'pr_watch', frame, 0)).toBe(1);
    expect(store.getState().pulls.links[id]!.watch).toEqual({
      state: 'conflict',
      checkedAt: '2026-12-12T10:00:00.000Z',
      current: true,
    });
    // malformed frames, and a link the browser does not hold, change nothing
    const before = store.getState().pulls;
    for (const bad of [
      null,
      { ...frame, wg_id: 5 },
      { ...frame, tag: 5 },
      { ...frame, epoch: 1.5 },
      { ...frame, watch: { ...watch, state: 'dirty' } },
      { ...frame, watch: { ...watch, checked_at: 5 } },
      { ...frame, watch: { ...watch, current: 'yes' } },
      { ...frame, watch: 'x' },
    ]) {
      applyFrame(store, 'pr_watch', bad, 0);
    }
    expect(store.getState().pulls).toBe(before);
    applyFrame(store, 'pr_watch', { ...frame, tag: 'b' }, 0);
    expect(store.getState().pulls).toBe(before);
    // no report any more: the row has no kept state
    applyFrame(store, 'pr_watch', { ...frame, watch: null }, 0);
    expect('watch' in store.getState().pulls.links[id]!).toBe(false);
  });

  it('marks a link as from a fork by a pr_watch frame that says so, and keeps it by one that does not', () => {
    const store = createStore();
    listPage(store, listKey(WGID, null), [link('a')], null, true);
    const shown = () => store.getState().pulls.links[`${WGID} 1 a`]!;
    const frame = { wg_id: WGID, epoch: 1, tag: 'a', watch: null, untold: null };
    applyFrame(store, 'pr_watch', frame, 0);
    expect('fork' in shown()).toBe(false);
    applyFrame(store, 'pr_watch', { ...frame, fork: 'yes' }, 0);
    expect('fork' in shown()).toBe(false);
    applyFrame(store, 'pr_watch', { ...frame, fork: true }, 0);
    expect(shown().fork).toBe(true);
    applyFrame(store, 'pr_watch', frame, 0);
    expect(shown().fork).toBe(true);
    // an ended pull request needs no checks any more: the hint goes with the frame that ends it
    const watch = { state: 'merged', checked_at: '2026-12-31T10:00:00.000Z', conflict_since: null, told_at: null };
    applyFrame(store, 'pr_watch', { ...frame, watch: { ...watch, current: true } }, 0);
    expect(shown().watch?.state).toBe('merged');
    expect('fork' in shown()).toBe(false);
  });

  it('takes the fork of a row as the hub answered it over a frame that said it while the list was read', () => {
    // review 1 of DFXswiss/agent#4630 asked for the case of a frame with `fork: true` during a read of the list; the
    // rule the merge settled on is the one of every part of a row: the row of the read stands, and the hub's frame
    // `pr_links`, which follows the commit that stored the mark, begins the read that brings it
    const store = createStore();
    const key = listKey(WGID, null);
    const shown = () => store.getState().pulls.links[`${WGID} 1 a`]!;
    listPage(store, key, [link('a')], null, true);
    listLoading(store, key);
    applyFrame(store, 'pr_watch', { wg_id: WGID, epoch: 1, tag: 'a', watch: null, untold: null, fork: true }, 0);
    // shown at once, while the read runs
    expect(shown().fork).toBe(true);
    // the read began before the hub stored the mark, so its row has none
    listPage(store, key, [link('a')], null, true);
    expect('fork' in shown()).toBe(false);
    // the read the frame `pr_links` began answers the stored mark
    listPage(store, key, [{ ...link('a'), fork: true }], null, true);
    expect(shown().fork).toBe(true);
  });

  it('sets and clears the untold of a link from the pr_watch frame (ADR-608, the bound)', () => {
    // review 1 of the bound, round 2, defect 1: the frame carried only `watch`, so a told link kept its old reason
    const store = createStore();
    listPage(store, listKey(WGID, null), [link('a')], null, true);
    const id = `${WGID} 1 a`;
    const watch = { state: 'conflict', checked_at: '2026-12-12T10:00:00.000Z', conflict_since: null, told_at: null };
    const untold = { since: '2026-12-12T10:00:00.000Z', basis: 'conflict', reason: 'keeper' };
    const frame = { wg_id: WGID, epoch: 1, tag: 'a', watch: { ...watch, current: true } };
    applyFrame(store, 'pr_watch', { ...frame, untold }, 0); // the bound passed while the page is open
    expect(store.getState().pulls.links[id]!.untold).toEqual(untold);
    const before = store.getState().pulls;
    for (const bad of [{ ...untold, basis: 'never' }, { ...untold, reason: 'nonsense' }, 'x']) {
      applyFrame(store, 'pr_watch', { ...frame, untold: bad }, 0);
    }
    expect(store.getState().pulls).toBe(before);
    applyFrame(store, 'pr_watch', { ...frame, untold: null }, 0); // told: the reason goes, the state stays
    expect(store.getState().pulls.links[id]).toMatchObject({ watch: { state: 'conflict' } });
    expect('untold' in store.getState().pulls.links[id]!).toBe(false);
    applyFrame(store, 'pr_watch', { ...frame, untold }, 0);
    applyFrame(store, 'pr_watch', frame, 0); // a frame without it clears it as well
    expect('untold' in store.getState().pulls.links[id]!).toBe(false);
  });
});

describe('levelCurrent', () => {
  it('marks only the shown workgroup', () => {
    expect(levelCurrent('a', 'a')).toBe('page');
    expect(levelCurrent('b', 'a')).toBeUndefined();
  });
});
