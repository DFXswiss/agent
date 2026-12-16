// Slice `work` (ADR-906 section 2; work package WM-06): the hub's own issue types of each organization - level, icon
// code and colour name, never a name (the name is the sealed `type.profile`, `core/work/names.ts`) - as
// `GET /v1/orgs/{org}/issue-types?archived=true` answers them (`core/work/types.ts`). The shared parts read the icon
// and the level of a task's own type from here; archived types are kept, because they stay on the tasks that hold them.
import type { DragState } from '../../work/dnd';
import type { Slice, Store } from '../store';

/** One own type as the shared parts need it. */
export interface OwnType {
  readonly level: string;
  readonly icon: string;
  readonly color: string | null;
  /** True for a type archived since (it stays on its tasks and is offered no more; the task page of WM-08). */
  readonly archived?: boolean;
}

export type TypesStatus = 'loading' | 'ready' | 'error';

export interface OrgTypes {
  readonly status: TypesStatus;
  readonly types: Readonly<Record<string, OwnType>>;
}

export interface WorkState {
  readonly types: Readonly<Record<string, OrgTypes>>;
  /**
   * The move of each place that waits for the hub or that the hub refused (`useDragDrop` with a `place`): kept while
   * the place is not shown, so a refusal that arrives after the person left the page is shown when it is shown again.
   */
  readonly moves: Readonly<Record<string, DragState>>;
}

declare module '../store' {
  interface StoreState {
    work: WorkState;
  }
}

export const slice: Slice<'work'> = {
  name: 'work',
  initial: () => ({ types: {}, moves: {} }),
};

/** The own types of `org` start loading (the types read before stay until the answer). */
export function typesLoading(store: Store, org: string): void {
  store.update('work', (state) => ({
    ...state,
    types: { ...state.types, [org]: { status: 'loading', types: state.types[org]?.types ?? {} } },
  }));
}

/** The answered own types of `org`. */
export function putTypes(store: Store, org: string, types: Readonly<Record<string, OwnType>>): void {
  store.update('work', (state) => ({ ...state, types: { ...state.types, [org]: { status: 'ready', types } } }));
}

/** The read of the own types of `org` failed (the types read before stay). */
export function typesFailed(store: Store, org: string): void {
  store.update('work', (state) => ({
    ...state,
    types: { ...state.types, [org]: { status: 'error', types: state.types[org]?.types ?? {} } },
  }));
}

/** Keeps the move of `place` while it waits or was refused; any other state lets it go. */
export function keepMove(store: Store, place: string, move: DragState): void {
  const keep = move.phase === 'pending' || move.phase === 'refused';
  const kept = store.getState().work.moves[place];
  if (keep ? kept === move : kept === undefined) return;
  store.update('work', (state) => {
    const { [place]: _gone, ...rest } = state.moves;
    return { ...state, moves: keep ? { ...rest, [place]: move } : rest };
  });
}
