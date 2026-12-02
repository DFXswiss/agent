// The runtime of a task's work VMs and dedicated Macs (ADR-477): the hub never sees it - it lives in the sealed
// `workvm.state` and `mac.state` events of the task - so the consumption tab reads it from the verified events of the
// workgroup scope, as the session header does (`workvmRuntime` of `core/chat/workvm.ts`, `macRuntimeMs` of
// `core/mac/state.ts`). Per Mac its newest state counts (a release stays: nothing follows it).
import { sortedEntries } from '../chat/shape';
import { parseWorkvmState, type Runtime, type WorkvmState, workvmRuntime } from '../chat/workvm';
import { MAC_STATE_KIND, macRuntimeMs, type MacState, parseMacState } from '../mac/state';
import type { ScopeEvents } from '../store/slices/events';
import type { StoreState } from '../store/store';

const WORKVM_STATE_KIND = 'workvm.state';

/** The event kinds the runtime of the machines comes from, and the pages of them the tab reads (newest first). */
export const MACHINE_KINDS: readonly string[] = [WORKVM_STATE_KIND, MAC_STATE_KIND];
export const MACHINE_PAGES = 10;

export interface MachineStates {
  readonly workvms: readonly WorkvmState[];
  readonly macs: readonly MacState[];
}

function collect(scope: ScopeEvents | undefined, task: string): MachineStates {
  const workvms: WorkvmState[] = [];
  const macs: MacState[] = [];
  for (const entry of sortedEntries(scope)) {
    if (entry.status !== 'verified' || entry.header!.task !== task) continue;
    if (entry.header!.kind === WORKVM_STATE_KIND) {
      const body = parseWorkvmState(entry.body);
      if (body !== null) workvms.push(body);
    } else if (entry.header!.kind === MAC_STATE_KIND) {
      const body = parseMacState(entry.body);
      if (body !== null) macs.push(body);
    }
  }
  return { workvms, macs };
}

/** A selector of the valid work VM and Mac states of `task`, memoized on the scope's events. */
export function selectMachineStates(wg: string, task: string): (state: StoreState) => MachineStates {
  let last: { scope: unknown; states: MachineStates } | null = null;
  return (state) => {
    const scope = state.events[wg];
    if (last !== null && last.scope === scope) return last.states;
    last = { scope, states: collect(scope, task) };
    return last.states;
  };
}

/** The summed runtime of the Macs of `states` at `now`, their number and whether one is still assigned. */
export function macRuntime(states: readonly MacState[], now: number): Runtime {
  const current = new Map<string, MacState>();
  for (const state of states) if (current.get(state.mac_id)?.state !== 'released') current.set(state.mac_id, state);
  let ms = 0;
  for (const state of current.values()) ms += macRuntimeMs(state, now);
  return { ms, vms: current.size, running: [...current.values()].some((state) => state.state === 'assigned') };
}

/** The runtime of the work VMs and of the Macs of `states` at `now`. */
export function machineRuntime(states: MachineStates, now: number): { workvms: Runtime; macs: Runtime } {
  return { workvms: workvmRuntime(states.workvms, now), macs: macRuntime(states.macs, now) };
}
