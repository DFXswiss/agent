// The hooks of the shared parts of work management (ADR-906 section 10; work package WM-06). Each part asks through
// them, so the switch, invariant 16 and the reads are decided in one place:
// - `useWorkOn`: whether the hub has work management on (WM-01's read of the switch); off, every part renders what
//   the base rendered and reads nothing;
// - `useWorkNames`: the sealed names of the organization for a reader who can open them (pulled once per sign-in),
//   null for a reader who cannot (invariant 16) and while the switch is off;
// - `useOwnType`: the hub's own type of a task of the type `custom` (read once per organization and sign-in);
// - `useReader`: the per-reader object of a task, read again while it is stale.
// The existing parts that show a task (the row and the card) are also rendered on their own, outside the app (their
// tests): there no hub is known, so work management counts as off and the parts render as before.
import { useEffect } from 'react';
import { workManagementOn } from '../../core/work/features';
import { loadWorkNames, orgSealed, selectWorkNames, type WorkNames } from '../../core/work/names';
import { type ReaderState, selectReader } from '../../core/work/reader';
import { refreshReaders } from '../../core/work/refresh';
import { loadTypes, selectOwnType } from '../../core/work/types';
import type { OwnType } from '../../core/store/slices/work';
import type { StoreState } from '../../core/store/store';
import { useStore } from '../hooks/useStore';
import { useAppEnvOrNull } from '../shell/context';

const off = (): false => false;
const none = (): null => null;

/** Whether the hub has work management switched on (off outside the app). */
export function useWorkOn(): boolean {
  const env = useAppEnvOrNull();
  return useStore(env === null ? off : workManagementOn, env?.app.store);
}

/** Whether the reader can open the sealed names of `org` while work management is on. */
function useReadable(org: string): boolean {
  const env = useAppEnvOrNull();
  return useStore(
    env === null ? off : (state: StoreState) => workManagementOn(state) && orgSealed(org)(state),
    env?.app.store,
  );
}

/** The sealed names of `org` for this reader (module comment); null while off or for a reader without the org key. */
export function useWorkNames(org: string): WorkNames | null {
  const env = useAppEnvOrNull();
  const readable = useReadable(org);
  useEffect(() => {
    if (env !== null && readable) void loadWorkNames(env.app.tasks, org).catch(() => undefined);
  }, [env, org, readable]);
  return useStore(readable ? selectWorkNames(org) : none, env?.app.store);
}

/** The own type `type` of `org` (null: no own type, not read yet, off, or a reader who is no member). */
export function useOwnType(org: string, type: string | null): OwnType | null {
  const env = useAppEnvOrNull();
  const wanted = useReadable(org) && type !== null;
  useEffect(() => {
    if (env !== null && wanted) void loadTypes(env.app.tasks, org);
  }, [env, org, wanted]);
  return useStore(wanted ? selectOwnType(org, type) : none, env?.app.store);
}

const LOADING: ReaderState = { status: 'loading' };
const loading = (): ReaderState => LOADING;

/** The per-reader object of `task`: loading while none is stored or it is stale - then it is read again. */
export function useReader(task: string): ReaderState {
  const env = useAppEnvOrNull();
  const on = useWorkOn();
  const reader = useStore(on ? selectReader(task) : loading, env?.app.store);
  const wanted = on && reader.status === 'loading';
  useEffect(() => {
    if (wanted && env !== null) refreshReaders(env.app.tasks, [task]);
  });
  return reader;
}
