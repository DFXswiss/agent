// How the current main session of a task got its context (ADR-072 sections 5 and 7, KOR-33): the hub reports on
// every `session_row` `context_restore` ("restored", "fallback" or null) and `context_reason`: with "fallback" why a new
// AI took over, with "restored" whether the workspace came back only partly (`workspace_partial`) or not at all
// because it was too large (`workspace_omitted`), or that it continued on the new version of the workgroup VM with all
// its files (`golden_switch`, ADR-093), or - since a checkpoint holds no workspace, the hub stores no copies of code
// (ADR-072 addendum 2026-12-12) - that the code comes back from git (`workspace_from_git`) or that changes git did not
// hold are lost (`workspace_unsaved`); the conversation itself is complete in each. Older hubs send neither
// field, so anything missing or malformed means "nothing to show". A fallback reason the client does not know is
// shown with the generic text, an unknown reason of a restore as a full restore.
import { isRecord } from '../registry';
import type { SessionEntry } from '../store/slices/tasks';

export const CONTEXT_REASONS = [
  'context_missing',
  'context_invalid',
  'context_unavailable',
  'version_incompatible',
  'restore_failed',
  'model_family_changed',
  'context_overflow',
] as const;

export type ContextReason = (typeof CONTEXT_REASONS)[number] | 'unknown';

/** What came back of the workspace with a restored conversation; `golden_switch`: all of it, after the session's VM
 * was switched to the new version of the workgroup VM while the session was paused (ADR-093 section 4); `from_git`:
 * nothing - the session checks its repositories out from git again, which held all of it; `unsaved`: the same, but
 * changes git did not hold are lost (ADR-072 addendum 2026-12-12). */
export type RestoredWorkspace = 'full' | 'partial' | 'omitted' | 'golden_switch' | 'from_git' | 'unsaved';

export type ContextResume =
  | { readonly kind: 'restored'; readonly workspace: RestoredWorkspace }
  | { readonly kind: 'fallback'; readonly reason: ContextReason };

const KNOWN: ReadonlySet<string> = new Set(CONTEXT_REASONS);
const WORKSPACE: ReadonlyMap<unknown, RestoredWorkspace> = new Map([
  ['workspace_partial', 'partial'],
  ['workspace_omitted', 'omitted'],
  ['golden_switch', 'golden_switch'],
  ['workspace_from_git', 'from_git'],
  ['workspace_unsaved', 'unsaved'],
]);

/** The resume outcome of a session row, or null when the row reports none. */
export function contextResume(entry: SessionEntry | null | undefined): ContextResume | null {
  const raw: unknown = entry?.row;
  const row: Readonly<Record<string, unknown>> = isRecord(raw) ? raw : {};
  if (row.context_restore === 'restored')
    return { kind: 'restored', workspace: WORKSPACE.get(row.context_reason) ?? 'full' };
  if (row.context_restore !== 'fallback') return null;
  const reason =
    typeof row.context_reason === 'string' && KNOWN.has(row.context_reason) ? row.context_reason : 'unknown';
  return { kind: 'fallback', reason: reason as ContextReason };
}
