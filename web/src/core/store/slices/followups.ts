// Slice `followups` (ADR-4749): the writes that follow an action the person took and that the hub refused or that failed.
// The action itself stands - the device is assigned, the instruction is sent - so its place says so; what is missing of
// its effect is named here with its reason and can be tried again (`ui/shell/FollowUps.tsx`), instead of being dropped.
//
// `attempt` runs such a write. It never throws: a failure is kept under the ID of the step, a success removes it, also
// the success of a later attempt of the same step. A sign-out empties the list, and a write that ends after it leaves
// nothing in the next person's store.
import type { Slice, Store } from '../store';

/** What was not written (`followups.<kind>` of the catalog): the key of the person's accounts for a new device, the
 *  person's request at a pull request, the person's GitHub account at the platform. */
export type FollowUpKind = 'device-key' | 'ask' | 'account';

export interface FollowUp {
  /** The step: a later attempt of the same one replaces it. */
  readonly id: string;
  readonly kind: FollowUpKind;
  /** What the step is about, for its words ('' where they name nothing). */
  readonly about: string;
}

export interface FailedFollowUp extends FollowUp {
  /** The code of the error catalog. */
  readonly code: string;
  readonly again: () => Promise<void>;
}

export interface FollowUpsState {
  readonly failed: readonly FailedFollowUp[];
}

declare module '../store' {
  interface StoreState {
    followups: FollowUpsState;
  }
}

export const slice: Slice<'followups'> = { name: 'followups', initial: () => ({ failed: [] }) };

/** Removes a step from the list: it was written, or the person closed its line. */
export function dropFollowUp(store: Store, id: string): void {
  store.update('followups', (state) =>
    state.failed.some((item) => item.id === id) ? { failed: state.failed.filter((item) => item.id !== id) } : state,
  );
}

/** Runs the write of a step (module comment); whether it was written. */
export async function attempt(
  store: Store,
  step: FollowUp,
  write: () => Promise<unknown>,
  codeOf: (error: unknown) => string,
): Promise<boolean> {
  const generation = store.generation;
  let code: string | null = null;
  try {
    await write();
  } catch (error) {
    code = codeOf(error);
  }
  if (store.generation !== generation) return code === null;
  if (code === null) {
    dropFollowUp(store, step.id);
    return true;
  }
  const again = async () => {
    await attempt(store, step, write, codeOf);
  };
  const failed: FailedFollowUp = { ...step, code, again };
  store.update('followups', (state) => ({
    failed: state.failed.some((item) => item.id === step.id)
      ? state.failed.map((item) => (item.id === step.id ? failed : item))
      : [...state.failed, failed],
  }));
  return false;
}
