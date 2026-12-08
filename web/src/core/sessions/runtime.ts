// The runtime of a session or a task (concept section 7: runtime visible; KOR-40) as the hub serves it on the row
// (contracts/changes/TASK-SESSION-FACTS.md): which start and which end count, and whether the clock runs, is the
// hub's; the client only counts the running clock to `now`. Null when the hub shows no runtime, sends a malformed
// value or is older than these fields.
import { parseTime } from '../encoding/time';

/** The runtime fields of a task or session row. */
export interface RuntimeFields {
  readonly runtime_ms?: number | null;
  readonly runtime_since?: string | null;
}

/** Whole seconds: the hub's `runtime_ms`, else from `runtime_since` to `now` while the clock runs. */
export function runtimeSeconds(row: RuntimeFields, now: number): number | null {
  const whole = row.runtime_ms;
  if (Number.isSafeInteger(whole) && whole! >= 0) return Math.floor(whole! / 1000);
  try {
    return Math.max(0, Math.floor((now - parseTime(row.runtime_since)) / 1000));
  } catch {
    return null;
  }
}

/** The clock of the row runs (the hub names its start): the runtime is redrawn. */
export const runtimeRuns = (row: RuntimeFields): boolean => typeof row.runtime_since === 'string';
