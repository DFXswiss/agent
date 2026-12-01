// The review verdict on a linked pull request (KOR-51, ADR-094 section 4): the newest succeeded `review.verdict` of
// the task for the pull request's repository and number, with the head it was given on. Read from the task's decrypted
// operation events like the fix feedback (`fixed.ts`); the result the device returned names the outcome and the head,
// so a verdict the device refused counts as nothing. Whether the verdict still applies is the comparison of its head
// with the head GitHub reports now (`verdictApplies`).
import type { EventEntry } from '../store/slices/events';
import type { OperationRow } from '../store/slices/operations';
import type { StoreState } from '../store/store';
import type { PullRef } from './address';
import { sameRepo, succeededOperations } from './fixed';

export interface Verdict {
  readonly outcome: 'passed' | 'rejected';
  /** The head commit the verdict was given on. */
  readonly head: string;
  /** The rights profile of the reviewing session, null without one. */
  readonly profile: string | null;
  /** The device's time of the result. */
  readonly at: string;
}

const OUTCOMES: ReadonlySet<unknown> = new Set(['passed', 'rejected']);

/** The newest verdict on `ref` among the operation events of `task` (module comment), or null. */
export function reviewVerdict(
  entries: Iterable<EventEntry>,
  rows: Readonly<Record<string, OperationRow>>,
  task: string,
  ref: PullRef,
): Verdict | null {
  const verdicts: Verdict[] = [];
  for (const found of succeededOperations(entries, rows, task)) {
    const result = found.result;
    if (found.type !== 'review.verdict' || !sameRepo(result.repo, ref) || result.number !== ref.number) continue;
    if (!OUTCOMES.has(result.outcome) || typeof result.head_sha !== 'string') continue;
    verdicts.push({
      outcome: result.outcome as Verdict['outcome'],
      head: result.head_sha,
      profile: typeof result.profile === 'string' ? result.profile : null,
      at: found.at,
    });
  }
  return verdicts.sort((a, b) => Date.parse(b.at) - Date.parse(a.at))[0] ?? null;
}

/** Whether the verdict was given on the head GitHub reports now; null while that head is not read. */
export const verdictApplies = (verdict: Verdict, head: string | null): boolean | null =>
  head === null ? null : verdict.head.toLowerCase() === head.toLowerCase();

/** A memoized selector of the verdict on `ref` in `task` of workgroup `wg`. */
export function selectVerdict(wg: string, task: string, ref: PullRef) {
  let last: { scope: unknown; rows: unknown; verdict: Verdict | null } | null = null;
  return (state: StoreState): Verdict | null => {
    const scope = state.events[wg];
    const rows = state.operations.rows;
    if (last !== null && last.scope === scope && last.rows === rows) return last.verdict;
    const verdict = scope === undefined ? null : reviewVerdict(scope.entries.values(), rows, task, ref);
    last = { scope, rows, verdict };
    return verdict;
  };
}
