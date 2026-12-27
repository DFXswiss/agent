// The runtime of a task's dedicated Macs and its test runs (ADR-477): the hub never sees them - they live in the sealed
// `mac.state` and `test.run` events of the task - so the consumption tab reads them from the verified events of the
// workgroup scope (`macRuntimeMs` of `core/mac/state.ts`). Per Mac its newest state counts (a release stays: nothing
// follows it). A work VM is not logged (ADR-3022): its measured runtime comes with the hub's answer, and only the
// `workvm.run` events stored before that are read here.
import { parseTestRun, TEST_RUN_KIND, type TestRun } from '../chat/testrun';
import { parseWorkvmRun, type WorkvmRun } from '../chat/workvm';
import { MAC_STATE_KIND, macRuntimeMs, type MacState, parseMacState } from '../mac/state';
import type { Timed } from './machines';
import { memoize } from '../store/selectors';
import { type EventEntry, matchesQuery, type ScopeEvents } from '../store/slices/events';
import type { StoreState } from '../store/store';

const WORKVM_RUN_KIND = 'workvm.run';

/** The event kinds the machines' figures come from (also the test runs of ADR-477 section 6), and the pages of them the
 * tab reads (newest first). */
export const MACHINE_KINDS: readonly string[] = [MAC_STATE_KIND, TEST_RUN_KIND];
export const MACHINE_PAGES = 10;

/** The stored jobs have a read of their own, so that they never take a page from the machines' events; as many pages as
 * the bounded event store holds of them (`MAX_EVENTS`). */
export const JOB_KINDS: readonly string[] = [WORKVM_RUN_KIND];
export const JOB_PAGES = 5;

export interface MachineStates {
  readonly macs: readonly MacState[];
  readonly testRuns: readonly Timed<TestRun>[];
  /** The jobs of work VMs and Macs stored before ADR-3022. */
  readonly jobs: readonly Timed<WorkvmRun>[];
  /** The events of such jobs that could not be read: locked, not verifiable or malformed. */
  readonly jobsUnread: number;
}

/** The summed runtime of machines. */
export interface Runtime {
  readonly ms: number;
  /** Number of distinct machines. */
  readonly vms: number;
  /** Whether one of them still runs (its runtime grows with `now`). */
  readonly running: boolean;
}

const PARSERS: Readonly<Record<string, (body: unknown) => unknown>> = {
  [MAC_STATE_KIND]: parseMacState,
  [TEST_RUN_KIND]: parseTestRun,
  [WORKVM_RUN_KIND]: parseWorkvmRun,
};

/** The parsed machine event of a verified entry of a machine kind, once per entry (entries are immutable: a new state
 * is a new entry), null for a body its kind's parser refuses. */
const machineOf = memoize((entry: EventEntry): Timed<unknown> | null => {
  const body = PARSERS[String(entry.header!.kind)]!(entry.body);
  return body === null ? null : { ts: String(entry.header!.ts), body };
});

/**
 * The machine states of `task` in scope order. It runs at every change of the scope's events - while the tab pulls its
 * ten pages, at every batch the reader writes -, so it sorts only the task's machine events and parses each of them
 * once, not every event of the scope at every change (KOR-35, the tab "Consumption" of the volume task).
 */
function collect(scope: ScopeEvents | undefined, task: string): MachineStates {
  const found = new Map<string, Timed<unknown>[]>(Object.keys(PARSERS).map((kind) => [kind, []]));
  const mine = [...(scope?.entries.values() ?? [])].filter(
    (entry) =>
      entry.status === 'verified' && entry.header!.task === task && Object.hasOwn(PARSERS, String(entry.header!.kind)),
  );
  for (const entry of mine.sort((a, b) => a.scopeSeq - b.scopeSeq)) {
    const timed = machineOf(entry);
    if (timed !== null) found.get(String(entry.header!.kind))!.push(timed);
  }
  const unread = [...(scope?.entries.values() ?? [])].filter(
    (entry) =>
      entry.status !== 'pending' &&
      (entry.status !== 'verified' || (entry.header!.kind === WORKVM_RUN_KIND && machineOf(entry) === null)) &&
      matchesQuery(entry, { kinds: JOB_KINDS, task }),
  );
  const of = <T>(kind: string) => found.get(kind)! as Timed<T>[];
  return {
    macs: of<MacState>(MAC_STATE_KIND).map((item) => item.body),
    testRuns: of<TestRun>(TEST_RUN_KIND),
    jobs: of<WorkvmRun>(WORKVM_RUN_KIND),
    jobsUnread: unread.length,
  };
}

/** A selector of the valid Mac states, test runs and stored jobs of `task`, memoized on the scope's events. */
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
