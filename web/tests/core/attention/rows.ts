// Attention records for the tests of the situation view (KOR-39). The fields the hub derives on every record
// (contracts/changes/ATTENTION-STATE.md) are test data here, written out per category and reason as the hub sends them
// (`contracts/fixtures/api/orgs-attention.response/valid/agent-states.json` proves the hub's values); a test that needs
// another value overrides it.
import type { AttentionRow } from '../../../src/core/store/slices/attention';

export const at = (minute: number) => `2026-11-21T12:${String(minute).padStart(2, '0')}:00.000Z`;

type Served = Pick<AttentionRow, 'agent_state' | 'since_kind' | 'overview' | 'situation' | 'next_action'>;

const served = (
  agent_state: Served['agent_state'],
  since_kind: Served['since_kind'],
  overview: Served['overview'],
  situation: Served['situation'],
  next_action: Served['next_action'] = null,
): Served => ({ agent_state, since_kind, overview, situation, next_action });

/** The hub's values of every other reason of a category. */
const CATEGORY: Readonly<Record<string, Served>> = {
  needs_decision: served('question', 'needs_decision', 'waiting', 'decision'),
  blocked: served('failed', 'blocked', 'no_agent', 'stuck'),
  working: served('working', 'working', 'working', 'working'),
  pending: served('waits', 'waits', 'pending', 'pending'),
  unknown: served('unknown', 'unknown', 'unknown', 'unknown'),
  done: served('result', 'done', 'no_agent', 'result'),
};
/** The hub's values of the records that differ from their category's. */
const PAIRS: Readonly<Record<string, Served>> = {
  'needs_decision/question': served('question', 'needs_decision', 'waiting', 'answer', 'answer'),
  'needs_decision/approval': served('question', 'needs_decision', 'waiting', 'answer', 'approve'),
  'needs_decision/connection_missing': served('question', 'needs_decision', 'waiting', 'decision', 'connect'),
  'needs_decision/device_missing': served('question', 'needs_decision', 'waiting', 'decision', 'assign'),
  'needs_decision/credit_empty': served('question', 'needs_decision', 'waiting', 'decision', 'continue'),
  'needs_decision/quota_choice': served('question', 'needs_decision', 'waiting', 'decision', 'consent'),
  'needs_decision/assigned': served('assigned', 'needs_decision', 'waiting', 'person'),
  'needs_decision/merge': served('merge', 'needs_decision', 'waiting', 'merge'),
  'blocked/model_access_missing': served('failed', 'blocked', 'no_agent', 'stuck', 'model'),
  'blocked/session_failed': served('failed', 'blocked', 'no_agent', 'stuck', 'retry'),
  'blocked/guest_error': served('failed', 'blocked', 'no_agent', 'stuck', 'retry'),
  'blocked/device_unreachable': served('failed', 'blocked', 'no_agent', 'stuck', 'retry'),
  'blocked/no_capacity': served('failed', 'blocked', 'no_agent', 'stuck', 'retry'),
  'blocked/vm_set_aside': served('failed', 'blocked', 'no_agent', 'stuck', 'retry'),
  'blocked/pulls_unheard': served('unknown', 'unknown', 'no_agent', 'stuck'),
  'blocked/quota_wait': served('paused', 'paused', 'no_agent', 'paused'),
  'blocked/github_wait': served('paused', 'paused', 'no_agent', 'paused'),
  'blocked/model_retry': served('paused', 'paused', 'no_agent', 'paused'),
  'blocked/urgency_hold': served('paused', 'paused', 'no_agent', 'paused', 'urgency'),
  'blocked/wake_pending': served('paused', 'paused', 'no_agent', 'paused'),
  'blocked/wake_unknown': served('paused', 'paused', 'no_agent', 'paused'),
  'pending/queued': served('starting', 'starting', 'pending', 'pending'),
  'pending/starting': served('starting', 'starting', 'pending', 'pending'),
  'pending/quota_wait': served('paused', 'paused', 'pending', 'pending'),
  'pending/urgency_hold': served('paused', 'paused', 'pending', 'pending'),
  'blocked/model_retry': served('paused', 'paused', 'no_agent', 'paused'),
  'working/quota_wait': served('paused', 'paused', 'working', 'working'),
  'done/closed': served('closed', 'done', null, null),
  'done/pull_late_silent': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_late_change_unread': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_late_merge_unknown': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_late_carry_pending': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_late_light_missing': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_late_review2_unread': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_many_rounds': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_job_again': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_draft': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_conflict': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_checks_red': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_review_defects': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_review_missing': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_checks_missing': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_checks_running': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_person': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_held': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_undecided': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_unread': served('pull', 'pull', 'no_agent', 'pull'),
  'done/pull_hub_merge': served('pull', 'pull', 'no_agent', 'pull'),
  'done/unstarted': served('none', 'none', 'no_agent', 'todo'),
};

/** The values the hub sends for a record of `category` and `reason`. */
export const servedOf = (category: string, reason: string): Served =>
  PAIRS[`${category}/${reason}`] ?? CATEGORY[category] ?? served('none', 'none', null, null);

export function record(task: string, overrides: Partial<AttentionRow> = {}): AttentionRow {
  const category = overrides.category ?? 'needs_decision';
  const reason = overrides.reason ?? 'question';
  return {
    task_id: task,
    category,
    reason,
    ref_kind: 'operation',
    ref_id: '0190f000-0000-7000-8000-0000000000b1',
    since: at(0),
    seq: 1,
    subagents_total: 0,
    subagents_active: 0,
    updated_at: at(0),
    ...servedOf(category, reason),
    waits_for: null,
    ...overrides,
  };
}
