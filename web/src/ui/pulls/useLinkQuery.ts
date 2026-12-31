// A list of linked pull requests as the hub orders, filters and counts it (`core/pulls/queries.ts`), for its list pages
// and for the figures of the page "Pull Requests" (ADR-1516 sections 12 and 15). The first page is read when the list is shown,
// the further ones by the list page while scrolling (`more`); after a link, an unlink or a change of a link's person as
// many pages are read again as the list holds, so a reader further down keeps the place, and so they are after the live
// channel brought the end of a link the list holds (`watchList`). A page that shows only the
// figures keeps them as the hub holds them (`refresh`, `../screens/open-pulls/linkFigures.ts`).
import { useCallback, useEffect, useMemo } from 'react';
import { loadQuery, type QueryRead } from '../../core/pulls/links';
import { type LinkQuery, linkSearch, queryKey, watchList } from '../../core/pulls/queries';
import { linkList } from '../../core/pulls/state';
import { autoFixOn } from '../../core/work/features';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { type Links, selectLinks } from './LinkList';

export interface QueryLinks extends Links {
  /** Reads the first page again beside what the page shows (`loadQuery` `fresh`); while a read of the list runs it reads
   *  nothing and returns false. */
  readonly refresh: () => boolean;
}

/** The list of `query`, null while the page cannot name it yet (the person is not known, the workgroup is being
 *  unlocked): nothing is read then. With `rows` false only the hub's figures are wanted, so no auto-fix is read. */
export function useLinkQuery(org: string, wg: string, query: LinkQuery | null, rows = true): QueryLinks {
  const { app } = useAppEnv();
  const search = query === null ? null : linkSearch(query);
  const key = search === null ? '' : queryKey(wg, search);
  const list = useStore((state) => linkList(state.pulls, key), app.store);
  const select = useMemo(() => selectLinks(key), [key]);
  const items = useStore(select, app.store);
  const fixOn = useStore(autoFixOn, app.store);
  const read = useCallback(
    async (mode: QueryRead) => {
      if (search !== null) await loadQuery(app.tasks, org, wg, search, mode, rows);
    },
    [app, org, wg, search, rows],
  );
  const more = useCallback(() => void read('next'), [read]);
  const reload = useCallback(() => void read('first'), [read]);
  const refresh = useCallback(() => {
    // a list nobody can name yet has no read to follow up
    if (search !== null && linkList(app.store.getState().pulls, key).status === 'loading') return false;
    void read('fresh');
    return true;
  }, [app, search, key, read]);
  useEffect(() => {
    if (search === null) return undefined;
    reload();
    return watchList(app.store, wg, key, () => read('again'));
  }, [app, wg, search, key, read, reload, fixOn]);
  return { list, items, more, reload, refresh };
}
