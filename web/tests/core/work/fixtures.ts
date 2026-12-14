// Shared fixtures of the tests of the shared parts of work management (WM-06): sealed events of an organization as
// the event reader stores them, the switch in the hub's configuration, and rows with the work fields.
import type { PlatformConfig } from '../../../src/core/config/check';
import type { Store } from '../../../src/core/store';
import { setConfig } from '../../../src/core/store/slices/config';
import type { EventEntry } from '../../../src/core/store/slices/events';
import { WORK_MANAGEMENT } from '../../../src/core/work/features';
import { CONFIG } from '../account/hub';

export const TOPIC = '0190f000-0000-7000-8000-00000000c001';
export const OTHER_TOPIC = '0190f000-0000-7000-8000-00000000c002';
export const WORKFLOW = '0190f000-0000-7000-8000-00000000f001';
export const STATUS = '0190f000-0000-7000-8000-00000000f101';
export const OWN_TYPE = '0190f000-0000-7000-8000-00000000e001';

/** The hub's configuration with work management on or off. */
export const switched = (on: boolean): PlatformConfig => ({ ...CONFIG, features: { [WORK_MANAGEMENT]: on } });

/** Sets the switch of the store's hub configuration. */
export function setSwitch(store: Store, on: boolean | null): void {
  setConfig(store, on === null ? CONFIG : switched(on));
}

/** A stored event of `scope`. */
export function sealed(
  scope: string,
  seq: number,
  kind: string,
  ref: string,
  body: unknown,
  status: EventEntry['status'] = 'verified',
): EventEntry {
  return {
    org: scope,
    scopeId: scope,
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `e${seq}`, kind } },
    status,
    code: null,
    header: status === 'verified' ? { id: `e${seq}`, kind, ref } : null,
    body,
  };
}

/** Puts `entries` into the events of `scope` (beside what it holds). */
export function putSealed(store: Store, scope: string, entries: readonly EventEntry[]): void {
  store.update('events', (state) => {
    const known = state[scope]?.entries ?? new Map<number, EventEntry>();
    const next = new Map(known);
    for (const entry of entries) next.set(entry.scopeSeq, entry);
    return { ...state, [scope]: { entries: next } };
  });
}

/** The sealed names of an organization: the key prefix of `TOPIC` (formerly OPS), an own type, a workflow's status. */
export function names(org: string): EventEntry[] {
  return [
    sealed(org, 1, 'topic.key', TOPIC, { key: 'OPS', former_keys: [] }),
    sealed(org, 2, 'topic.key', TOPIC, { key: 'SEC', former_keys: ['OPS'] }),
    sealed(org, 3, 'type.profile', OWN_TYPE, { name: 'Research spike' }),
    sealed(org, 4, 'workflow.profile', WORKFLOW, { name: 'Review flow', statuses: { [STATUS]: 'In review' } }),
  ];
}
