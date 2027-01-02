// The state a session is shown with (ADR-4759, KONZEPT E-106): its row names the last state its device reported and, in
// `meaning`, what the hub derived from it - that its model requests are held, that the platform continues its turn later,
// or that its device does not answer. The hub stores the meaning and serves it with every row of a session; this module
// only picks the word and derives nothing from the task, a time or the presence of a device.
import { isRecord } from '../registry';

/** What a row of a session says of its state; `meaning` as received (`common.json#/$defs/session_meaning`), absent from an
 *  older hub. */
export interface Shown {
  readonly state: string;
  readonly meaning?: unknown;
}

/** The states a meaning replaces; a start and an end keep the word of their own. */
const COVERED: readonly string[] = ['working', 'idle', 'suspended'];

const WORDS: Readonly<Record<string, string>> = { wait: 'pending', unknown: 'unknown', end: 'stopped' };

/** The cause the hub names for a session it ended because its job is done while a job still runs that its end would end
 *  (ADR-088, amendment PR-5819), and the key of its word. */
const RUNNING_JOB = 'running_job';

/** Since when the end of a `stopping` session waits for a running job, as the hub names it; null for every other row. */
export function endWaitsSince({ state, meaning }: Shown): string | null {
  if (state !== 'stopping' || !isRecord(meaning) || meaning.cause !== RUNNING_JOB) return null;
  return typeof meaning.since === 'string' ? meaning.since : null;
}

/** The key of the word `task.state.*`: `pending` while the session waits, `unknown` while the hub cannot know, `stopped`
 *  where it ended with its device, `running_job` while its end waits for a job, else the state itself. */
export function shownState({ state, meaning }: Shown): string {
  if (endWaitsSince({ state, meaning }) !== null) return RUNNING_JOB;
  if (!COVERED.includes(state) || !isRecord(meaning) || typeof meaning.kind !== 'string') return state;
  return WORDS[meaning.kind] ?? state;
}
