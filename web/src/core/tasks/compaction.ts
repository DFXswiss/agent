// Whether the sessions of a task compact their conversation earlier than their agent program does by itself
// (ADR-5798, 06-web.md section 8.6). The choice is made when the task is opened and stays with it: on, unless the person
// switches it off (`compactionField`, the field `early_compaction` of `POST /v1/tasks`, sent only as `false`). The hub
// alone decides what applies: `taskCompaction` reads its answer on the task row - the stored choice, and for the main
// session whether it compacts earlier, at how many tokens, or why not.
import { isRecord } from '../registry';
import type { TaskRow } from '../store/slices/tasks';

/** Why the main session does not compact earlier: the three kinds of orchestrator, an agent program without a setting
 *  for it, the choice, the model's window. */
export const COMPACTION_REASONS = ['hosted', 'handling', 'mode', 'program', 'choice', 'window'] as const;
export type CompactionReason = (typeof COMPACTION_REASONS)[number];

export interface Compaction {
  /** The choice stored with the task, which its subagents follow. */
  readonly chosen: boolean;
  /** At how many tokens the main session compacts; null: where its agent program does by itself. */
  readonly tokens: number | null;
  /** Why it does not compact earlier; null while it does, and for a reason this client does not know. */
  readonly reason: CompactionReason | null;
}

/** The agent program has no setting for an earlier compaction (the hub's `compaction.SETTINGS`), so the choice has no
 *  effect; the form says so before the task exists, the task row says it with the reason `program`. */
export const withoutSetting = (program: string | undefined): boolean => program === 'antigravity-cli';

/** The field of a new task's request: only a switched-off choice is named, on is the hub's default. */
export const compactionField = (early: boolean): { readonly early_compaction?: false } =>
  early ? {} : { early_compaction: false };

/** The hub's answer on the row; null for a row of an older hub. */
export function taskCompaction(row: TaskRow): Compaction | null {
  const found = row.compaction;
  if (!isRecord(found) || typeof found.chosen !== 'boolean') return null;
  const reason = COMPACTION_REASONS.find((name) => name === found.reason) ?? null;
  const tokens = Number.isSafeInteger(found.tokens) ? (found.tokens as number) : null;
  return { chosen: found.chosen, tokens, reason };
}

/** The main session is an orchestrator: it never compacts earlier, whatever was chosen. */
export const orchestratorReason = (reason: CompactionReason | null): boolean =>
  reason === 'hosted' || reason === 'handling' || reason === 'mode';
