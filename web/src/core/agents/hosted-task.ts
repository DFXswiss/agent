// Whether a task is the user's hosted orchestrator (ADR-320, ADR-763), from what the store holds of it: the hub gives
// the built-in profile `orchestrator` only to a hosted orchestrator (`PLATFORM_ONLY` of `core/profiles/profiles.ts`), so
// its task row names it. A module of its own and without imports of the start page's code, so the shell can tell an
// old link to the orchestrator's task (`/o/<private org>/t/<task>`) without loading `hosted.ts`.
import { isRecord } from '../registry';
import type { StoreState } from '../store/store';

/** The name of the hosted orchestrator's built-in profile. */
export const HOSTED_PROFILE = 'orchestrator';

/** The address of the hosted orchestrator (ADR-320 section 1): it belongs to no organization. */
export const HOSTED_PATH = '/orchestrator';

/**
 * Whether `task` is a hosted orchestrator: `yes` or `no` once its row is in the store (or its load failed: `no`, the
 * task page then shows the failure), `unknown` while it is being loaded.
 */
export function hostedTask(state: StoreState, task: string): 'yes' | 'no' | 'unknown' {
  const row = state.tasks.tasks[task];
  if (row !== undefined) return isRecord(row.agent_profile) && row.agent_profile.name === HOSTED_PROFILE ? 'yes' : 'no';
  return state.chat.loads[task]?.status === 'error' ? 'no' : 'unknown';
}
