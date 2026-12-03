// The runtime of a task's work VMs and dedicated Macs (ADR-477): the hub never sees it - it lives in the sealed
// `workvm.state` and `mac.state` events of the task - so the consumption tab reads it from the verified events of the
// workgroup scope, as the session header does (`workvmRuntime` of `core/chat/workvm.ts`, `macRuntimeMs` of
// `core/mac/state.ts`). Per Mac its newest state counts (a release stays: nothing follows it).
import { sortedEntries } from '../chat/shape';
import { parseTestRun, TEST_RUN_KIND, type TestRun } from '../chat/testrun';
import {
  parseWorkvmRun,
  parseWorkvmState,
  type Runtime,
  type WorkvmRun,
  type WorkvmState,
  workvmRuntime,
} from '../chat/workvm';
import { MAC_STATE_KIND, macRuntimeMs, type MacState, parseMacState } from '../mac/state';
import type { Timed } from './machines';
import type { ScopeEvents } from '../store/slices/events';
import type { StoreState } from '../store/store';

const WORKVM_STATE_KIND = 'workvm.state';
const WORKVM_RUN_KIND = 'workvm.run';

/** The event kinds the machines' figures come from (also the test runs and the jobs of ADR-477 section 6), and the
 * pages of them the tab reads (newest first). */
export const MACHINE_KINDS: readonly string[] = [WORKVM_STATE_KIND, MAC_STATE_KIND, TEST_RUN_KIND, WORKVM_RUN_KIND];
export const MACHINE_PAGES = 10;

export interface MachineStates {
  readonly workvms: readonly WorkvmState[];
  readonly macs: readonly MacState[];
  /** The same work VM states with the time of their event (its `created` event is when the VM was ready). */
  readonly timedWorkvms: readonly Timed<WorkvmState>[];
  readonly testRuns: readonly Timed<TestRun>[];
  readonly jobs: readonly Timed<WorkvmRun>[];
}

const PARSERS: Readonly<Record<string, (body: unknown) => unknown>> = {
  [WORKVM_STATE_KIND]: parseWorkvmState,
  [MAC_STATE_KIND]: parseMacState,
  [TEST_RUN_KIND]: parseTestRun,
  [WORKVM_RUN_KIND]: parseWorkvmRun,
};

function collect(scope: ScopeEvents | undefined, task: string): MachineStates {
  const found = new Map<string, Timed<unknown>[]>(MACHINE_KINDS.map((kind) => [kind, []]));
  for (const entry of sortedEntries(scope)) {
    if (entry.status !== 'verified' || entry.header!.task !== task) continue;
    const kind = String(entry.header!.kind);
    const parse = PARSERS[kind];
    const body = parse === undefined ? null : parse(entry.body);
    if (body !== null) found.get(kind)!.push({ ts: String(entry.header!.ts), body });
  }
  const of = <T>(kind: string) => found.get(kind)! as Timed<T>[];
  const timedWorkvms = of<WorkvmState>(WORKVM_STATE_KIND);
  return {
    workvms: timedWorkvms.map((item) => item.body),
    macs: of<MacState>(MAC_STATE_KIND).map((item) => item.body),
    timedWorkvms,
    testRuns: of<TestRun>(TEST_RUN_KIND),
    jobs: of<WorkvmRun>(WORKVM_RUN_KIND),
  };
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
