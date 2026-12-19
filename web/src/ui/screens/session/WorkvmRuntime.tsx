// The work VM time of a session (13-work-vm.md section 10, KONZEPT idea 46): the runtime of the work VMs of this session
// and of the whole task from their `workvm.state` events (`core/chat/workvm.ts`), the tile "Work VM time" of the card
// "Overview" on the session page (`SessionOverview.tsx`, the prototype's tile); it ticks every second while a VM is
// created and not deleted. Null while the task had no work VM (the tile then names the session's runtime).
import { useMemo } from 'react';
import { selectWorkvmStates, workvmRuntime } from '../../../core/chat/workvm';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

export interface WorkvmTimes {
  /** The runtime of the session's work VMs in ms. */
  readonly sessionMs: number;
  /** The runtime of every work VM of the task in ms. */
  readonly taskMs: number;
  /** A VM of the task runs now. */
  readonly running: boolean;
}

export function useWorkvmTimes(wg: string, task: string, session: string): WorkvmTimes | null {
  const { app } = useAppEnv();
  const select = useMemo(() => selectWorkvmStates(wg, task, session), [wg, task, session]);
  const states = useStore(select, app.store);
  const running = states.task.some((state) => state.state === 'created');
  const now = useNow(running, 1000);
  const ofTask = workvmRuntime(states.task, now);
  if (ofTask.vms === 0) return null;
  const ofSession = workvmRuntime(states.session, now);
  return { sessionMs: ofSession.ms, taskMs: ofTask.ms, running: ofTask.running };
}
