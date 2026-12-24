// The one line of state of the card "Merge by the hub" (ADR-1660) and whose approval a merge needs. The conditions
// themselves are the hub's tree (`tree.ts`).
import type { MergeTarget } from './api';
import { isLive, type MergeRequest } from './model';

/** Whether a person's approval is a condition of the merge that the card shows or takes: into `main` only. */
export const needsApproval = (target: Pick<MergeTarget, 'base'>): boolean => target.base.toLowerCase() === 'main';

/** Whether `request` is of exactly the head the card shows. */
export const ofHead = (request: MergeRequest | null, target: MergeTarget): request is MergeRequest =>
  request !== null && request.head_sha === target.headSha && request.base === target.base;

/** The line of state (`merge.line.<line>`). */
export type Line = 'merged' | 'closed' | 'queued' | 'running' | 'refused' | 'failed' | 'cancelled' | 'waits';

/** The one line of state of the card: the pull request's own state first, then the merge of exactly its head, else
 *  that the hub merges once every condition holds. An ended merge of an older head says nothing of this one. */
export function lineOf(target: MergeTarget, request: MergeRequest | null): Line {
  if (target.state !== 'open') return target.state;
  if (request !== null && (isLive(request) || ofHead(request, target))) return request.state;
  return 'waits';
}
