// The newest model switch of a task (ADR-081 section 5): when the platform moves a session to another model access
// (its access was used up, could not be used or was released again) or continues a session whose access the provider
// refused once it was renewed (`renewed`, HOT-26), the hub writes the audit row
// `session.model_switched` with its new access order (ADR-818 section 6; a runner from before ADR-818, which chooses
// itself, still sends the row as an audit item) with the access kinds and models before and after, the cause and the
// release time of the used-up access – metadata only. The task view shows the newest one as a line
// ("Model switched: … → …"). The hub names it with the task (`model_switch` of `GET /v1/tasks/{task}`,
// contracts/changes/TASK-SESSION-FACTS.md; `loadTask` keeps it in the store, slice `tasks`); one that does not have
// this form (an access or a cause outside the closed lists of the contract) counts as none.
import { parseTime } from '../encoding/time';
import { isRecord } from '../registry';

export interface ModelSwitch {
  /** Unix ms of the switch. */
  readonly at: number;
  readonly sessionId: string | null;
  /** One of `SWITCH_ACCESSES`. */
  readonly fromAccess: string;
  readonly toAccess: string;
  readonly fromModel: string | null;
  readonly toModel: string | null;
  /** One of `SWITCH_CAUSES`. */
  readonly cause: string;
  /** Unix ms of the release of the used-up access, null without one. */
  readonly until: number | null;
}

/** The access kinds of a switch (`model_access` and `operator`, an operator subscription). */
export const SWITCH_ACCESSES: readonly string[] = ['subscription', 'operator', 'api_key', 'platform'];
/** The causes of a switch. */
export const SWITCH_CAUSES: readonly string[] = ['exhausted', 'unusable', 'released', 'renewed', 'model_unavailable'];

const text = (value: unknown): value is string => typeof value === 'string' && value !== '';
const oneOf = (list: readonly string[], value: unknown): value is string => list.includes(value as string);
const optionalText = (value: unknown): value is string | null => value === null || text(value);

function time(value: unknown): number | null | undefined {
  if (value === null) return null;
  if (typeof value !== 'string') return undefined;
  try {
    return parseTime(value);
  } catch {
    return undefined;
  }
}

/** The switch the hub names (`model_switch`), or null when it names none or a malformed one. */
export function modelSwitch(value: unknown): ModelSwitch | null {
  if (!isRecord(value)) return null;
  const at = time(value.at);
  const until = time(value.until);
  if (typeof at !== 'number' || !optionalText(value.session_id)) return null;
  if (!oneOf(SWITCH_ACCESSES, value.from_access) || !oneOf(SWITCH_ACCESSES, value.to_access)) return null;
  if (!oneOf(SWITCH_CAUSES, value.cause) || until === undefined) return null;
  if (!optionalText(value.from_model) || !optionalText(value.to_model)) return null;
  return {
    at,
    sessionId: value.session_id,
    fromAccess: value.from_access,
    toAccess: value.to_access,
    fromModel: value.from_model,
    toModel: value.to_model,
    cause: value.cause,
    until,
  };
}
