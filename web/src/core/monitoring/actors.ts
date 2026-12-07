// The agent actors of the audit (ADR-095 section 4, 06-web.md section 4.0a): a `main_agent` / `subagent` actor is a
// session, and the page's `actors` map (`parseAuditPage`, as sent) names its task and the handles the hub computed
// (`handle`, `main_handle`; rule E-58: the client shows them, it builds none). Checked here, when a row names it: an
// entry that breaks `audit_agent` names no agent, and the view shows the actor by its kind. Only the audit view loads
// this module (it stays out of the first load).
import { isRecord } from '../registry';
import { type AuditActors, type AuditRow, isUuid } from './audit';

/** `audit_agent` of the contracts, as far as the view reads it: the task and the hub's handles. */
export interface AuditAgent {
  readonly task_id: string;
  readonly handle: string;
  readonly main_handle: string;
}

const HANDLE = /^#[1-9][0-9]{0,15}(\.[1-9][0-9]{0,8})*$/;
const MAIN_HANDLE = /^#[1-9][0-9]{0,15}$/;

export function isAuditAgent(value: unknown): value is AuditAgent {
  return (
    isRecord(value) &&
    typeof value.task_id === 'string' &&
    isUuid(value.task_id) &&
    typeof value.handle === 'string' &&
    HANDLE.test(value.handle) &&
    typeof value.main_handle === 'string' &&
    MAIN_HANDLE.test(value.main_handle)
  );
}

/** The agent actor of a row: its kind, its handle and its main agent's handle, its task and the person it acted for. */
export interface AgentActor {
  readonly kind: 'main_agent' | 'subagent';
  readonly handle: string;
  /** The handle of the main agent (equal to `handle` for a main agent). */
  readonly main: string;
  readonly task: string;
  readonly onBehalfOf: string | null;
}

/** The agent actor of `row` when the page's `actors` name it (null for other actors and unknown agents). */
export function agentActor(row: AuditRow, actors: AuditActors): AgentActor | null {
  if ((row.actor_kind !== 'main_agent' && row.actor_kind !== 'subagent') || row.actor_id === null) return null;
  const agent = Object.hasOwn(actors, row.actor_id) ? actors[row.actor_id] : null;
  if (!isAuditAgent(agent)) return null;
  return {
    kind: row.actor_kind,
    handle: agent.handle,
    main: agent.main_handle,
    task: agent.task_id,
    onBehalfOf: row.on_behalf_of ?? null,
  };
}
