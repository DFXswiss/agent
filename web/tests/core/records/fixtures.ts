// Hub answers of the records of a pull request and the to-dos of a task (docs/platform/pull-request-records.md,
// "Shapes") for the core and UI tests: rows as the routes of the contract serve them, and their sealed texts as events
// of the workgroup written with the client's own sealing primitives. The routes are not merged yet; these answers are
// the contract shape the web client is built against.
import { uuid7 } from '../../../src/core/encoding/ids';
import { bodyJson } from '../../../src/core/encoding/json';
import { formatTime } from '../../../src/core/encoding/time';
import { newHeader, sealEvent } from '../../../src/core/crypto/event';
import { epochKey, WG } from '../../../src/core/log/state';
import { orgEntry } from '../../../src/core/store/slices/orgs';
import { PULL_RECORD } from '../../../src/core/records/sealed';
import type { TaskWorld } from '../tasks/world';

export const TASK = '0190f000-0000-7000-8000-000000000001';
export const TASK2 = '0190f000-0000-7000-8000-000000000002';
export const SESSION = '0190f000-0000-7000-8000-0000000000a1';
export const R1 = '0190f000-0000-7000-8000-0000000000d1';
export const R2 = '0190f000-0000-7000-8000-0000000000d2';
export const R3 = '0190f000-0000-7000-8000-0000000000d3';
export const R4 = '0190f000-0000-7000-8000-0000000000d4';
export const TODO1 = '0190f000-0000-7000-8000-0000000000b1';
export const TODO2 = '0190f000-0000-7000-8000-0000000000b2';
export const TODO3 = '0190f000-0000-7000-8000-0000000000b3';
export const HEAD = 'a'.repeat(40);
export const OLD = 'b'.repeat(40);
export const AT = '2026-12-23T10:00:00.000Z';
export const REPO = 'DFXswiss/agent';
export const NUMBER = 2292;

/** A sealed event of `kind` with `ref` in the workgroup `wg`, authored by the user of `t` (a session's event reads the
 *  same in the browser: the author is checked against the verified log). */
export async function sealed(t: TaskWorld, kind: string, ref: string, body: unknown, wg: string = t.wg) {
  const entry = orgEntry(t.store.getState().orgs, t.org);
  const log = entry.log!;
  const epoch = log.state.epoch(WG, wg);
  const key = entry.keys.get(epochKey(WG, wg, epoch))!;
  const header = newHeader({
    id: uuid7(t.clock.now),
    org: t.org,
    scope: WG,
    scope_id: wg,
    wg,
    epoch,
    author: t.me.id,
    kind,
    ts: formatTime(t.clock.now),
    lh: log.head.seq,
    ref,
  });
  return sealEvent(key, header, bodyJson(body), t.me.identity.sig.privateKey);
}

/** A review record as the hub serves it. */
export function reviewRecord(
  id: string,
  run: 1 | 2,
  counts: Record<string, number>,
  overrides: Record<string, unknown> = {},
) {
  return {
    id,
    number: NUMBER,
    kind: 'review',
    head_sha: HEAD,
    session_id: SESSION,
    task_id: TASK,
    at: AT,
    review: {
      run,
      passes: 2,
      models: ['model-a', 'model-b'],
      counts: { merge_blocker: 0, task_todo: 0, hint: 0, ...counts },
    },
    ...overrides,
  };
}

/** A record of another kind as the hub serves it (a record of the hub without a session). */
export function otherRecord(id: string, kind: string, overrides: Record<string, unknown> = {}) {
  const hub = kind === 'closing' || kind === 'notice';
  return {
    id,
    number: NUMBER,
    kind,
    head_sha: HEAD,
    session_id: hub ? null : SESSION,
    task_id: hub ? null : TASK,
    at: AT,
    review: null,
    ...overrides,
  };
}

/** The sealed half of a record: its summary and its findings' words. */
export const recordText = (t: TaskWorld, record: string, summary: string, findings: readonly unknown[] = []) =>
  sealed(t, PULL_RECORD, record, { summary, findings });

/** The hub's row of the pull request with what the records add. */
export function pullAnswer(extra: Record<string, unknown> = {}) {
  return {
    repo: REPO,
    number: NUMBER,
    base: 'develop',
    head_sha: HEAD,
    state: 'open',
    draft: true,
    read_at: AT,
    ...extra,
  };
}

/** A to-do as the hub serves it (`open` unless named). */
export function todoRow(id: string, position: number, overrides: Record<string, unknown> = {}) {
  return {
    id,
    task_id: TASK,
    position,
    origin: 'person',
    record_id: null,
    finding_position: null,
    pull: null,
    session_id: null,
    created_by: null,
    created_at: AT,
    state: 'open',
    state_at: AT,
    done: null,
    dropped_by: null,
    ...overrides,
  };
}

/** A review's to-do left by the pull request of the fixtures. */
export const reviewTodo = (id: string, position: number, overrides: Record<string, unknown> = {}) =>
  todoRow(id, position, {
    origin: 'review',
    record_id: R1,
    finding_position: 2,
    pull: { repo: REPO, number: NUMBER },
    session_id: SESSION,
    ...overrides,
  });
