// How often the stored pull requests of several organizations changed (the live frame `pulls`, `store/slices/repos.ts`):
// a page that reads across organizations reads again when the number moves.
import { useAppEnv } from '../shell/context';
import { useStore } from './useStore';

/** How often a live frame `pulls` of one of `orgs` (their IDs in one text, null while unknown) arrived. */
export function usePullChanges(orgs: string | null): number {
  const { app } = useAppEnv();
  return useStore(
    (state) => (orgs ?? '').split(' ').reduce((sum, org) => sum + (state.repos.changes[org] ?? 0), 0),
    app.store,
  );
}
