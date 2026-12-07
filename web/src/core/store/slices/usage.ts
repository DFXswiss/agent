// Slice `usage` (ADR-010): the usage counter of every session as the hub reports it (`GET /v1/tasks/{task}` lists
// `usage` per session – `loadTask` of `core/tasks/send.ts` hands them to `putTaskUsage`, so the task is read once; a
// `session` frame carries the counter after each `usage` outbox item, HUB-14), shown per session (the tab "Sessions",
// the quotas), and the task totals of the chat's usage strip (`byTask`) as the hub computes them: `usage` of the same
// task answer and `task_usage` of the same frame (`agent_hub.consumption.totals.usage_totals`). The web sums nothing and
// reads nothing more for the strip. A counter or totals older than the stored ones (`updated_at`) are ignored (frames
// and answers may cross).
//
// The slice also exports `frames` (the `session` frame, `core/net/frames.ts`).
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export const COST_BASES = ['provider', 'list_price', 'subscription_equivalent'] as const;
export type CostBasis = (typeof COST_BASES)[number];

/** `usage` of the contracts (02-data-model.md section 2.8). */
export interface SessionUsage {
  readonly requests: number;
  readonly input_tokens: number;
  readonly output_tokens: number;
  readonly cache_read_tokens: number;
  readonly cache_write_tokens: number;
  readonly thinking_tokens: number;
  readonly cost_micro_usd: number;
  readonly cost_basis: CostBasis;
  readonly context_used_tokens: number;
  readonly context_window_tokens: number;
  readonly last_provider: string | null;
  readonly updated_at: string;
}

export interface UsageEntry {
  readonly task: string;
  readonly usage: SessionUsage;
}

/** `task_usage` of the contracts: the task totals of the usage strip, as the hub sends them. */
export interface TaskUsage {
  readonly inputTokens: number;
  readonly outputTokens: number;
  readonly cacheTokens: number;
  readonly valueMicroUsd: number;
  /** Sorted by the hub; empty before the task's first counter. */
  readonly valueBases: readonly CostBasis[];
  /** The main session's share of its context window (0…1), null when the hub does not know it. */
  readonly contextShare: number | null;
  /** The task's newest counter, null before the first one. */
  readonly updatedAt: string | null;
}

export interface UsageState {
  readonly bySession: Readonly<Record<string, UsageEntry>>;
  readonly byTask: Readonly<Record<string, TaskUsage>>;
}

declare module '../store' {
  interface StoreState {
    usage: UsageState;
  }
}

export const slice: Slice<'usage'> = { name: 'usage', initial: () => ({ bySession: {}, byTask: {} }) };

const COUNTS = [
  'requests',
  'input_tokens',
  'output_tokens',
  'cache_read_tokens',
  'cache_write_tokens',
  'thinking_tokens',
  'cost_micro_usd',
  'context_used_tokens',
  'context_window_tokens',
] as const;

const isCount = (value: unknown): boolean => Number.isSafeInteger(value) && (value as number) >= 0;

export function isSessionUsage(value: unknown): value is SessionUsage {
  return (
    isRecord(value) &&
    COUNTS.every((field) => isCount(value[field])) &&
    (COST_BASES as readonly unknown[]).includes(value.cost_basis) &&
    (value.last_provider === null || typeof value.last_provider === 'string') &&
    typeof value.updated_at === 'string' &&
    Number.isFinite(Date.parse(value.updated_at))
  );
}

/** Stores the counter of `session` (of `task`) unless the stored one is newer. */
export function putUsage(store: Store, task: string, session: string, usage: SessionUsage): void {
  store.update('usage', (state) => {
    const known = state.bySession[session];
    if (known !== undefined && Date.parse(known.usage.updated_at) > Date.parse(usage.updated_at)) return state;
    return { ...state, bySession: { ...state.bySession, [session]: { task, usage } } };
  });
}

const isTime = (value: unknown): value is string => typeof value === 'string' && Number.isFinite(Date.parse(value));

/** The totals of a `task_usage` object, or null when it is malformed (then nothing is stored). */
export function taskUsageOf(value: unknown): TaskUsage | null {
  if (!isRecord(value)) return null;
  const counts = ['input_tokens', 'output_tokens', 'cache_tokens', 'value_micro_usd'].map((name) => value[name]);
  const bases = value.value_bases;
  const share = value.context_share;
  const updated = value.updated_at;
  if (
    !counts.every(isCount) ||
    !Array.isArray(bases) ||
    !bases.every((basis) => (COST_BASES as readonly unknown[]).includes(basis)) ||
    !(share === null || (typeof share === 'number' && Number.isFinite(share) && share >= 0)) ||
    !(updated === null || isTime(updated))
  )
    return null;
  const [inputTokens, outputTokens, cacheTokens, valueMicroUsd] = counts as number[];
  return {
    inputTokens: inputTokens!,
    outputTokens: outputTokens!,
    cacheTokens: cacheTokens!,
    valueMicroUsd: valueMicroUsd!,
    valueBases: bases as CostBasis[],
    contextShare: share,
    updatedAt: updated,
  };
}

/** Stores the totals of `task` (a malformed object is ignored) unless the stored ones are of a newer counter. */
export function putTaskTotals(store: Store, task: string, value: unknown): void {
  const totals = taskUsageOf(value);
  if (totals === null) return;
  store.update('usage', (state) => {
    const known = state.byTask[task]?.updatedAt ?? null;
    const next = totals.updatedAt;
    if (known !== null && (next === null || Date.parse(known) > Date.parse(next))) return state;
    return { ...state, byTask: { ...state.byTask, [task]: totals } };
  });
}

const sessionIds = (value: unknown): { session: string; task: string } | null =>
  isRecord(value) && typeof value.session_id === 'string' && typeof value.task_id === 'string'
    ? { session: value.session_id, task: value.task_id }
    : null;

/** The counters of the `sessions` items of `GET /v1/tasks/{task}` (malformed items and other tasks are skipped). */
export function putTaskUsage(store: Store, task: string, sessions: readonly unknown[]): void {
  for (const item of sessions) {
    const ids = isRecord(item) ? sessionIds(item.session) : null;
    if (ids === null || ids.task !== task || !isSessionUsage((item as Record<string, unknown>).usage)) continue;
    putUsage(store, task, ids.session, (item as Record<string, unknown>).usage as SessionUsage);
  }
}

/** The frames this slice applies (`core/net/frames.ts`): `session` with a usage counter and the task's totals. */
export const frames: Readonly<Record<string, (store: Store, data: unknown) => void>> = {
  session: (store, data) => {
    if (!isRecord(data)) return;
    const ids = sessionIds(data.session);
    if (ids === null) return;
    if (isSessionUsage(data.usage)) putUsage(store, ids.task, ids.session, data.usage);
    if (data.task_usage !== undefined) putTaskTotals(store, ids.task, data.task_usage);
  },
};
