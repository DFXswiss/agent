// The one state of a task card on the start page (06-web.md section 4.0, "One state per card"). The hub derives the
// state word of every attention record (`agent_state`, contracts/changes/ATTENTION-STATE.md) and the words of its
// "since" line (`since_kind`); the client shows them in its own words (`attention.state.*`, `attention.since.*`) and
// derives neither. The same word stands on the cards of the start page, in the head of a task and in its tab "Details"
// (06-web.md sections 4.0, 5.2b); the rows of the task lists show the hub's situation word with its status mark instead
// (06-web.md section 5.1a, `StatusMark.tsx`).
//
// Next to the state word the card shows the reason in plain words (`reason-text.ts`) only where it says more than the
// word (`agentDetail`): "Frage an dich" needs no "The agent has a question" beside it, "Failed" needs the cause.
import type { AgentState, AttentionRow } from '../store/slices/attention';
import { REASONS } from './view';

export { AGENT_STATES, type AgentState } from '../store/slices/attention';

/** Reasons whose words say no more than the state word of their category. */
const PLAIN: ReadonlySet<string> = new Set([
  'question',
  'assigned',
  'merge',
  'idle',
  'unstarted',
  'closed',
  'working',
  'starting',
]);

/**
 * Whether the card shows the reason's words next to the state word: a known reason of its category that says more
 * than the word; never on a closed task.
 */
export function agentDetail(
  attention: Pick<AttentionRow, 'category' | 'reason'> | null,
  state: AgentState,
): attention is Pick<AttentionRow, 'category' | 'reason'> {
  if (attention === null || state === 'closed' || PLAIN.has(attention.reason)) return false;
  // an older hub's `working/quota_wait` names when it continues like `blocked/quota_wait`
  if (attention.reason === 'quota_wait') return true;
  const reasons = (REASONS as Readonly<Record<string, readonly string[]>>)[attention.category];
  return reasons !== undefined && reasons.includes(attention.reason);
}
