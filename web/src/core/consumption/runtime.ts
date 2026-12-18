// The runtime of a task's work VMs and dedicated Macs (ADR-477): the hub never sees it - it lives in the sealed
// `workvm.state` and `mac.state` events of the task - so the consumption tab reads it from the verified events of the
// workgroup scope, as the session header does (`workvmRuntime` of `core/chat/workvm.ts`, `macRuntimeMs` of
// `core/mac/state.ts`). Per Mac its newest state counts (a release stays: nothing follows it).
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
import type { EventEntry, ScopeEvents } from '../store/slices/events';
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

/** The parsed machine event of each verified entry (entries are immutable: a new state is a new entry), null for a
 * body its kind's parser refuses. */
const parsed = new WeakMap<EventEntry, Timed<unknown> | null>();

function machineOf(entry: EventEntry, parse: (body: unknown) => unknown): Timed<unknown> | null {
  let found = parsed.get(entry);
  if (found === undefined) {
    const body = parse(entry.body);
    found = body === null ? null : { ts: String(entry.header!.ts), body };
    parsed.set(entry, found);
  }
  return found;
}

/**
 * The machine states of `task` in scope order. It runs at every change of the scope's events - while the tab pulls its
 * ten pages, at every batch the reader writes -, so it sorts only the task's machine events and parses each of them
 * once, not every event of the scope at every change (KOR-35, the tab "Consumption" of the volume task).
 */
function collect(scope: ScopeEvents | undefined, task: string): MachineStates {
  const found = new Map<string, Timed<unknown>[]>(MACHINE_KINDS.map((kind) => [kind, []]));
  const mine = [...(scope?.entries.values() ?? [])].filter(
    (entry) =>
      entry.status === 'verified' && entry.header!.task === task && Object.hasOwn(PARSERS, String(entry.header!.kind)),
  );
  for (const entry of mine.sort((a, b) => a.scopeSeq - b.scopeSeq)) {
    const kind = String(entry.header!.kind);
    const timed = machineOf(entry, PARSERS[kind]!);
    if (timed !== null) found.get(kind)!.push(timed);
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
