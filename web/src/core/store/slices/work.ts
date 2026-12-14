// Slice `work` (ADR-906 section 2; work package WM-06): the hub's own issue types of each organization - level, icon
// code and colour name, never a name (the name is the sealed `type.profile`, `core/work/names.ts`) - as
// `GET /v1/orgs/{org}/issue-types?archived=true` answers them (`core/work/types.ts`). The shared parts read the icon
// and the level of a task's own type from here; archived types are kept, because they stay on the tasks that hold them.
import type { Slice, Store } from '../store';

/** One own type as the shared parts need it. */
export interface OwnType {
  readonly level: string;
  readonly icon: string;
  readonly color: string | null;
}

export type TypesStatus = 'loading' | 'ready' | 'error';

export interface OrgTypes {
  readonly status: TypesStatus;
  readonly types: Readonly<Record<string, OwnType>>;
}

export interface WorkState {
  readonly types: Readonly<Record<string, OrgTypes>>;
}

declare module '../store' {
  interface StoreState {
    work: WorkState;
  }
}

export const slice: Slice<'work'> = {
  name: 'work',
  initial: () => ({ types: {} }),
};

/** The own types of `org` start loading (the types read before stay until the answer). */
export function typesLoading(store: Store, org: string): void {
  store.update('work', (state) => ({
    types: { ...state.types, [org]: { status: 'loading', types: state.types[org]?.types ?? {} } },
  }));
}

/** The answered own types of `org`. */
export function putTypes(store: Store, org: string, types: Readonly<Record<string, OwnType>>): void {
  store.update('work', (state) => ({ types: { ...state.types, [org]: { status: 'ready', types } } }));
}

/** The read of the own types of `org` failed (the types read before stay). */
export function typesFailed(store: Store, org: string): void {
  store.update('work', (state) => ({
    types: { ...state.types, [org]: { status: 'error', types: state.types[org]?.types ?? {} } },
  }));
}
