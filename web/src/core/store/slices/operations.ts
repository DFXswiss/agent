// Slice `operations` (06-web.md sections 5.2 and 5.4, 03-api.md sections 4.7 and 5): operation rows as the hub reports
// them (`GET /v1/tasks/{task}/operations`, `GET /v1/operations/{id}`, live `operation` frames), the transitions of
// operations whose detail was loaded. Rows carry metadata only: type, state, error code, the duplicate's original and
// the IDs of the encrypted `operation.params`/`operation.result` events.
//
// A row never goes back: rows carry no version, so a row whose state ranks below the stored one (a list answer
// overtaken by a frame) is ignored (`received` < decided < `executing` < final). Neither does what the hub's retention
// removed (ADR-3022): the live frame `contents_removed` names it right after the removal, and an answer the hub gave
// before it, which does not name it yet, takes nothing back.
import { parseTime } from '../../encoding/time';
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

/** `operation_row` of the contracts (`contracts/api/objects.json`). */
export interface OperationRow {
  readonly operation_id: string;
  readonly org_id: string;
  readonly wg_id: string;
  readonly task_id: string;
  readonly session_id: string;
  readonly device_id: string;
  readonly actor_id: string;
  readonly type: string;
  readonly state: string;
  readonly error_code: string | null;
  readonly retryable: boolean;
  readonly duplicate_of: string | null;
  readonly attempt: number;
  readonly params_event_id: string | null;
  readonly result_event_id: string | null;
  readonly created_at: string;
  readonly decided_at: string | null;
  readonly started_at: string | null;
  readonly finished_at: string | null;
  /** The GitHub identity the operation acted with (ADR-078 section 6); absent or null otherwise. */
  readonly github_identity?: string | null;
  /** The human whose instruction the operation followed (ADR-078 section 2); absent or null for older runners. */
  readonly triggered_by?: string | null;
  /**
   * The central executor the hub routed the operation to (ADR-538 section 4, step P1): it writes the
   * `operation.result` event; absent or null when the session's device (`device_id`) executes it.
   */
  readonly executor_id?: string | null;
  /**
   * Which contents of the operation the hub's retention removed (ADR-3022 point 7), as the hub says it in its answers
   * and in the live frame `contents_removed`; null for none, absent in live `operation` frames.
   */
  readonly expired_contents?: ExpiredContents | null;
}

/** `expired_contents` of an operation row: the contents that are gone and when they were removed. */
export interface ExpiredContents {
  readonly removed_at: string;
  readonly parts: readonly ('params' | 'result')[];
}

/** `operation_transition`: `by_id` is the device, null for the hub's decision. */
export interface OperationTransition {
  readonly seq: number;
  readonly state: string;
  readonly error_code: string | null;
  readonly at: string;
  readonly by_id: string | null;
}

export interface OperationsState {
  readonly rows: Readonly<Record<string, OperationRow>>;
  readonly transitions: Readonly<Record<string, readonly OperationTransition[]>>;
  /**
   * Counts the live channel's `hello` and `resync` frames: every (re)connect or resync may have lost `operation`
   * frames, so the operation lists are pulled again for each value (push is a hint, pull is the truth).
   */
  readonly round: number;
  /** Per task and session the time up to which its tool and read records are no longer stored, as the hub names it. */
  readonly expiredBefore: Readonly<Record<string, string>>;
}

declare module '../store' {
  interface StoreState {
    operations: OperationsState;
  }
}

export const slice: Slice<'operations'> = {
  name: 'operations',
  initial: () => ({ rows: {}, transitions: {}, round: 0, expiredBefore: {} }),
};

const RANK: Readonly<Record<string, number>> = {
  received: 0,
  accepted: 1,
  duplicate: 1,
  denied: 1,
  rejected: 1,
  executing: 2,
  succeeded: 3,
  failed: 3,
  expired: 3,
};

/** Final states: nothing follows. */
export const FINAL_STATES: ReadonlySet<string> = new Set([
  'succeeded',
  'failed',
  'expired',
  'duplicate',
  'denied',
  'rejected',
]);

const ID_FIELDS = [
  'operation_id',
  'org_id',
  'wg_id',
  'task_id',
  'session_id',
  'device_id',
  'actor_id',
  'type',
  'state',
];
const NULLABLE_TEXT = [
  'error_code',
  'duplicate_of',
  'params_event_id',
  'result_event_id',
  'decided_at',
  'started_at',
  'finished_at',
];

export function isOperationRow(value: unknown): value is OperationRow {
  return (
    isRecord(value) &&
    ID_FIELDS.every((field) => typeof value[field] === 'string') &&
    NULLABLE_TEXT.every((field) => value[field] === null || typeof value[field] === 'string') &&
    (value.executor_id === undefined || value.executor_id === null || typeof value.executor_id === 'string') &&
    isExpired(value.expired_contents) &&
    typeof value.retryable === 'boolean' &&
    Number.isSafeInteger(value.attempt) &&
    typeof value.created_at === 'string' &&
    Object.hasOwn(RANK, value.state as string)
  );
}

/** The contents of an operation the retention can remove. */
const isPart = (part: unknown): part is 'params' | 'result' => part === 'params' || part === 'result';

/** Whether `value` is a time in the hub's form, which sorts as text and can be shown. */
function isTime(value: unknown): value is string {
  try {
    parseTime(value);
    return true;
  } catch {
    return false;
  }
}

const isExpired = (value: unknown): boolean =>
  value === undefined ||
  value === null ||
  (isRecord(value) && isTime(value.removed_at) && Array.isArray(value.parts) && value.parts.every(isPart));

export function isOperationTransition(value: unknown): value is OperationTransition {
  return (
    isRecord(value) &&
    Number.isSafeInteger(value.seq) &&
    typeof value.state === 'string' &&
    (value.error_code === null || typeof value.error_code === 'string') &&
    typeof value.at === 'string' &&
    (value.by_id === null || typeof value.by_id === 'string')
  );
}

/** What either of two statements about the same operation names as removed, with the later time; null for nothing. */
function allGone(
  known: ExpiredContents | null | undefined,
  told: ExpiredContents | null | undefined,
): ExpiredContents | null {
  if (!known) return told ?? null;
  if (!told) return known;
  return {
    removed_at: known.removed_at > told.removed_at ? known.removed_at : told.removed_at,
    parts: (['params', 'result'] as const).filter((part) => known.parts.includes(part) || told.parts.includes(part)),
  };
}

/** Stores rows (module comment: never backwards). */
export function putOperations(store: Store, rows: readonly OperationRow[]): void {
  if (rows.length === 0) return;
  store.update('operations', (state) => {
    let changed = false;
    const next = { ...state.rows };
    for (const row of rows) {
      const known = next[row.operation_id];
      if (known !== undefined && RANK[known.state]! > RANK[row.state]!) continue;
      const gone = allGone(known?.expired_contents, row.expired_contents);
      next[row.operation_id] = gone === null ? row : { ...row, expired_contents: gone };
      changed = true;
    }
    return changed ? { ...state, rows: next } : state;
  });
}

/** Stores the time up to which the records of the task or session `id` are gone (`contents_expired_before` of its
 *  answer, or the live frame); null, what is no time and an earlier time than the known one change nothing. */
export function putExpiredBefore(store: Store, id: string, value: unknown): void {
  if (!isTime(value)) return;
  store.update('operations', (state) =>
    (state.expiredBefore[id] ?? '') >= value
      ? state
      : { ...state, expiredBefore: { ...state.expiredBefore, [id]: value } },
  );
}

/** The live frame `contents_removed` (03-api.md section 5): each entry names a task or session whose tool records the
 *  hub removed, or an operation whose contents it removed; of an operation the store does not hold, the answer that
 *  brings it says so itself. */
function putRemoved(store: Store, data: unknown): void {
  if (!isRecord(data) || !Array.isArray(data.removed)) return;
  for (const entry of data.removed) {
    if (!isRecord(entry) || typeof entry.id !== 'string' || !Array.isArray(entry.parts)) continue;
    const { id, at, parts } = entry;
    if (parts.includes('tool')) putExpiredBefore(store, id, at);
    else if (isTime(at) && parts.every(isPart)) {
      const row = store.getState().operations.rows[id];
      if (row !== undefined) putOperations(store, [{ ...row, expired_contents: { removed_at: at, parts } }]);
    }
  }
}

/** Stores the transitions of an operation (ascending by `seq`, one per `seq`). */
export function putTransitions(store: Store, operation: string, transitions: readonly OperationTransition[]): void {
  const unique = new Map(transitions.map((item) => [item.seq, item]));
  const sorted = [...unique.values()].sort((a, b) => a.seq - b.seq);
  store.update('operations', (state) => ({ ...state, transitions: { ...state.transitions, [operation]: sorted } }));
}

/** Newest first: `created_at`, then the operation ID (UUIDv7, stable tie-breaker). */
export const newestFirst = (a: OperationRow, b: OperationRow): number =>
  Number(a.created_at < b.created_at) - Number(a.created_at > b.created_at) ||
  Number(a.operation_id < b.operation_id) - Number(a.operation_id > b.operation_id);

export const frames = {
  operation: (store: Store, data: unknown) => {
    if (isOperationRow(data)) putOperations(store, [data]);
  },
  contents_removed: putRemoved,
  hello: (store: Store) => store.update('operations', (state) => ({ ...state, round: state.round + 1 })),
  // a resync without reconnect may also have lost `operation` frames (KOR-05)
  resync: (store: Store) => store.update('operations', (state) => ({ ...state, round: state.round + 1 })),
};
