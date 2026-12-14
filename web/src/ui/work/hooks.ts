// The hooks of the shared parts of work management (ADR-906 section 10; work package WM-06). Each part asks through
// them, so the switch, invariant 16 and the reads are decided in one place:
// - `useWorkOn`: whether the hub has work management on (WM-01's read of the switch); off, every part renders what
//   the base rendered and reads nothing;
// - `useWorkNames`: the sealed names of the organization for a reader who can open them (pulled once per sign-in),
//   null for a reader who cannot (invariant 16) and while the switch is off;
// - `useOwnType`: the hub's own type of a task of the type `custom` (read once per organization and sign-in);
// - `useReader`: the per-reader object of a task, read again while it is stale.
import { useEffect } from 'react';
import { workManagementOn } from '../../core/work/features';
import { loadWorkNames, orgSealed, selectWorkNames, type WorkNames } from '../../core/work/names';
import { type ReaderState, selectReader } from '../../core/work/reader';
import { refreshReaders } from '../../core/work/refresh';
import { loadTypes, selectOwnType } from '../../core/work/types';
import type { OwnType } from '../../core/store/slices/work';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';

/** Whether the hub has work management switched on. */
export function useWorkOn(): boolean {
  const { app } = useAppEnv();
  return useStore(workManagementOn, app.store);
}

const none = (): null => null;

/** The sealed names of `org` for this reader (module comment); null while off or for a reader without the org key. */
export function useWorkNames(org: string): WorkNames | null {
  const { app } = useAppEnv();
  const on = useStore(workManagementOn, app.store);
  const sealed = useStore(orgSealed(org), app.store);
  const readable = on && sealed;
  useEffect(() => {
    if (readable) void loadWorkNames(app.tasks, org).catch(() => undefined);
  }, [app, org, readable]);
  return useStore(readable ? selectWorkNames(org) : none, app.store);
}

/** The own type `type` of `org` (null: no own type, not read yet, off, or a reader who is no member). */
export function useOwnType(org: string, type: string | null): OwnType | null {
  const { app } = useAppEnv();
  const on = useStore(workManagementOn, app.store);
  const sealed = useStore(orgSealed(org), app.store);
  const wanted = on && sealed && type !== null;
  useEffect(() => {
    if (wanted) void loadTypes(app.tasks, org);
  }, [app, org, wanted]);
  return useStore(wanted ? selectOwnType(org, type) : none, app.store);
}

const loading = (): ReaderState => LOADING;
const LOADING: ReaderState = { status: 'loading' };

/** The per-reader object of `task`: loading while none is stored or it is stale - then it is read again. */
export function useReader(task: string): ReaderState {
  const { app } = useAppEnv();
  const on = useStore(workManagementOn, app.store);
  const reader = useStore(on ? selectReader(task) : loading, app.store);
  const wanted = on && reader.status === 'loading';
  useEffect(() => {
    if (wanted) refreshReaders(app.tasks, [task]);
  });
  return reader;
}
