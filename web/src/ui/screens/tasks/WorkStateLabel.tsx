// The state of a task in the seven words of the DFX Work design ("Waiting for merge", "Waiting", "Running", "Goes on by
// itself", "Not known", "No agent", "Finished"; contracts/changes/DFX-WORK-STATES.md and TASK-WAITS.md) as the ring and
// its word (`StateLabel`), in every task list and on the tiles of the start page. The state is the hub's (`work_state` of the task's attention record, `selectWorkState`):
// the client derives none, and shows nothing while the hub names none.
import { useMemo } from 'react';
import { selectWorkState, type WorkState, workStateKey } from '../../../core/tasks/workStates';
import type { RingKind } from '../../calm/ring';
import { StateLabel } from '../../calm/StateLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

/** The ring of each state (the prototype's `PROTO.ring`); a wait that ends by itself and a device that does not answer
 *  never have the ring of work (ADR-4759). */
export const WORK_RING: Readonly<Record<WorkState, RingKind>> = {
  merge: 'merge',
  waiting: 'wait',
  working: 'work',
  pending: 'wait',
  unknown: 'cancel',
  noagent: 'idle',
  done: 'done',
};

/** The state's word and ring; `state` as the hub names it, `reason` the reason of the same record: a task whose pull
 *  request lacks something says what (`workStateKey`). */
export function WorkStateWord({
  state,
  reason,
  testId,
}: {
  readonly state: WorkState;
  readonly reason?: string | undefined;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  return (
    <StateLabel
      label={t(workStateKey(state, reason))}
      ring={WORK_RING[state]}
      code={state}
      {...(testId !== undefined && { testId })}
    />
  );
}

/** The state of the task `task` as its list row shows it: nothing while the hub names none. */
export function WorkStateLabel({ task, testId }: { readonly task: string; readonly testId?: string }) {
  const { app } = useAppEnv();
  const select = useMemo(() => selectWorkState(task), [task]);
  const state = useStore(select, app.store);
  const reason = useStore((store) => store.attention.rows[task]?.reason, app.store);
  if (state === null) return null;
  return <WorkStateWord state={state} reason={reason} {...(testId !== undefined && { testId })} />;
}
