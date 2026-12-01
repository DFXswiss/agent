// The platform's automatic next attempt (ADR-368, HOT-51): a main session that failed for a reason the platform is
// responsible for is started again by the hub, which reports on the attempt's `session_row` `recovery_of` (the failed
// session), `recovery_cause` (its failure reason) and `recovery_attempt` (the number of the attempt). Older hubs send
// none of them, so anything missing or malformed means "nothing to show".
import { isUuid7 } from '../encoding/ids';
import { isRecord } from '../registry';
import type { SessionEntry } from '../store/slices/tasks';

export interface Recovery {
  /** The failed session this attempt continues. */
  readonly of: string;
  /** The failure reason of that session (a session failure reason). */
  readonly cause: string;
  /** The number of this automatic attempt in its row (1, 2, ...). */
  readonly attempt: number;
}

const CAUSE = /^[a-z][a-z0-9_]{0,63}$/;

/** The automatic attempt a session row reports, or null when it is none. */
export function recovery(entry: SessionEntry | null | undefined): Recovery | null {
  const raw: unknown = entry?.row;
  const row: Readonly<Record<string, unknown>> = isRecord(raw) ? raw : {};
  const { recovery_of: of, recovery_cause: cause, recovery_attempt: attempt } = row;
  if (!isUuid7(of) || typeof cause !== 'string' || !CAUSE.test(cause)) return null;
  if (typeof attempt !== 'number' || !Number.isInteger(attempt) || attempt < 1) return null;
  return { of, cause, attempt };
}
