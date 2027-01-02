// A list of linked pull requests as the hub orders, filters and counts it (`core/pulls/queries.ts`), for its list pages
// and for the figures of the page "Pull Requests" (ADR-1516 sections 12 and 15). The first page is read when the list is shown,
// the further ones by the list page while scrolling (`more`). While the list is on the screen it stays as the hub holds it
// (`watchQuery`): once the hub stored a change of the workgroup's links, and after every new connection of the live
// channel, as many pages are read again as the list holds, so a reader further down keeps the place. A page that shows
// only the figures keeps them the same way, and the figures and a failure shown stay until the answer.
import { useCallback, useEffect, useMemo } from 'react';
import { loadQuery, type QueryRead } from '../../core/pulls/links';
import { type LinkQuery, linkSearch, queryKey, watchQuery } from '../../core/pulls/queries';
import { linkList } from '../../core/pulls/state';
import { autoFixOn } from '../../core/work/features';
import type { FullListPageProps } from '../calm/FullListPage';
import { useHubView } from '../calm/useHubView';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { type LinkEntry, type Links, selectLinks } from './LinkList';

/** The list of `query`, null while the page cannot name it yet (the person is not known, the workgroup is being
 *  unlocked): nothing is read then. With `rows` false only the hub's figures are wanted, so no auto-fix is read. `asks`:
 *  the order is one the hub may not know (`useOrderedLinks`). */
export function useLinkQuery(org: string, wg: string, query: LinkQuery | null, rows = true, asks = false): Links {
  const { app } = useAppEnv();
  const search = query === null ? null : linkSearch(query);
  const key = search === null ? '' : queryKey(wg, search);
  const list = useStore((state) => linkList(state.pulls, key), app.store);
  const select = useMemo(() => selectLinks(key), [key]);
  const items = useStore(select, app.store);
  const fixOn = useStore(autoFixOn, app.store);
  const read = useCallback(
    // how the read ended goes back to what asked for it: the lists on the screen read on for it (`watchQuery`)
    async (mode: QueryRead, signal?: AbortSignal) =>
      search === null ? undefined : loadQuery(app.tasks, org, wg, search, mode, rows, asks, signal),
    [app, org, wg, search, rows, asks],
  );
  const more = useCallback(() => void read('next'), [read]);
  const reload = useCallback(() => void read('first'), [read]);
  useEffect(() => {
    if (search === null) return undefined;
    reload();
    // a read that still runs when the list leaves the screen is ended, and its request cancelled (`watchQuery`)
    return watchQuery(app.store, wg, (signal) => read(rows ? 'again' : 'fresh', signal));
  }, [app, wg, search, rows, read, reload, fixOn]);
  return { list, items, more, reload };
}

/** The list of `query` newest or oldest first by the hub, as the address says (`useHubView`): `order` is what the list
 *  page passes on. A hub that does not know the orders of this list gives it as before, and the page offers none. */
export function useOrderedLinks(
  org: string,
  wg: string,
  query: LinkQuery | null,
): { readonly links: Links; readonly order: Pick<FullListPageProps<LinkEntry>, 'sorts' | 'sortStays'> } {
  const { view, took, controls } = useHubView<LinkEntry>();
  const links = useLinkQuery(org, wg, query === null ? null : { ...query, sort: view.sort }, true, true);
  const { viewed } = links.list;
  useEffect(() => {
    if (viewed !== undefined) took({ viewed });
  }, [viewed, took]);
  return { links, order: { ...(controls.sorts !== undefined && { sorts: controls.sorts }), sortStays: true } };
}
