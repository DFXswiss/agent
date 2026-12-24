// What the card "Merge by the hub" says of a pull request (ADR-1660): the conditions of its merge and one line of state.
//
// Nothing is judged here. A condition is met or open exactly as the hub's stored decision of the head says it
// (`decision.blockers`, ADR-1869): each condition names the hub's rules it stands for and is open when the decision
// names one of them; a blocker no condition stands for is a row of its own, so none is left out. Without a decision of
// the head, or with one that did not judge it, every condition is "not judged yet", never met.
import type { Decision } from '../records/model';
import type { MergeTarget } from './api';
import { isLive, type MergeRequest } from './model';

export type ConditionState = 'met' | 'open' | 'unknown';

export interface Condition {
  /** The words of the condition (`merge.condition.<id>`), or `blocker` for a blocker of its own (`code`). */
  readonly id: string;
  readonly state: ConditionState;
  readonly code: string | null;
}

const CHECKS = ['checks', 'checks_without_ci', 'migrations'];
const SHARED = [
  { id: 'finished', codes: ['draft', 'draft_hold'] },
  { id: 'conflict', codes: ['not_mergeable'] },
  { id: 'freeze', codes: ['frozen'] },
];
const FEATURE = [
  { id: 'review1', codes: ['review1'] },
  { id: 'review2', codes: ['review2'] },
  { id: 'merge_blockers', codes: ['merge_blockers'] },
  { id: 'checks', codes: CHECKS },
  ...SHARED,
];
const RELEASE = [{ id: 'checks_release', codes: [...CHECKS, 'release_gate'] }, ...SHARED];

/** The blockers of a decision that did not judge the rules of the head. */
const UNJUDGED = ['facts', 'facts_pending', 'stage', 'assessment_failed', 'decision_contradictory'];

/** Whether a person's approval is a condition of the merge: into `main` only. */
export const needsApproval = (target: Pick<MergeTarget, 'base'>): boolean => target.base.toLowerCase() === 'main';

/** Whether `request` is of exactly the head the card shows. */
export const ofHead = (request: MergeRequest | null, target: MergeTarget): request is MergeRequest =>
  request !== null && request.head_sha === target.headSha && request.base === target.base;

/** The conditions of the merge of `target`, in the order of the card (module comment). A person's approval of a
 *  release into `main` is given once a request of a person for exactly this head waits, runs or merged. */
export function conditionsOf(target: MergeTarget, request: MergeRequest | null): readonly Condition[] {
  const { decision } = target;
  const judged = decision !== null && !decision.blockers.some((code) => UNJUDGED.includes(code));
  const blockers = new Set(decision?.blockers ?? []);
  const rows: Condition[] = (target.release ? RELEASE : FEATURE).map(({ id, codes }) => ({
    id,
    // a named blocker is open also where the rest was not judged (the merge freeze)
    state: codes.filter((code) => blockers.delete(code)).length ? 'open' : judged ? 'met' : 'unknown',
    code: null,
  }));
  if (needsApproval(target)) {
    const given =
      ofHead(request, target) &&
      (request.origin === 'api' || request.origin === 'release') &&
      (isLive(request) || request.state === 'merged');
    rows.push({ id: 'approval', state: given ? 'met' : 'open', code: null });
  }
  return [...rows, ...[...blockers].map((code): Condition => ({ id: 'blocker', state: 'open', code }))];
}

/** The line of state (`merge.line.<line>`). `not_yet`: every rule of the pull request holds and the hub still does not
 *  merge it by itself (the decision's verdict `person`), so the card never says that it will. */
export type Line =
  'merged' | 'closed' | 'queued' | 'running' | 'refused' | 'failed' | 'cancelled' | 'not_yet' | 'waits';

const willNotByItself = (decision: Decision | null, target: MergeTarget): boolean =>
  decision !== null && decision.verdict === 'person' && !needsApproval(target);

/** The one line of state of the card: the pull request's own state first, then the merge of exactly its head, else
 *  that the hub merges once every condition holds. An ended merge of an older head says nothing of this one. */
export function lineOf(target: MergeTarget, request: MergeRequest | null): Line {
  if (target.state !== 'open') return target.state;
  if (request !== null && (isLive(request) || ofHead(request, target))) return request.state;
  return willNotByItself(target.decision, target) ? 'not_yet' : 'waits';
}
