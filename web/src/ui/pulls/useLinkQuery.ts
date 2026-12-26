// A list of linked pull requests as the hub orders, filters and counts it (`core/pulls/queries.ts`), for the previews of
// the one page "Pull Requests" and their list pages (ADR-1516 section 12). The first page is read when the list is shown
// and again after a link, an unlink or a change of a link's person; the further ones are read by the list page while
// scrolling (`more`).
import { useCallback, useEffect, useMemo } from 'react';
import { loadQuery } from '../../core/pulls/links';
import { type LinkQuery, linkSearch, queryKey, watchQuery } from '../../core/pulls/queries';
import { linkList } from '../../core/pulls/state';
import { autoFixOn } from '../../core/work/features';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { type Links, selectLinks } from './LinkList';

/** The list of `query`, null while the page cannot name it yet (the person is not known, the workgroup is being
 *  unlocked): nothing is read then. With `rows` false only the hub's figures are wanted, so no auto-fix is read. */
export function useLinkQuery(org: string, wg: string, query: LinkQuery | null, rows = true): Links {
  const { app } = useAppEnv();
  const search = query === null ? null : linkSearch(query);
  const key = search === null ? '' : queryKey(wg, search);
  const list = useStore((state) => linkList(state.pulls, key), app.store);
  const select = useMemo(() => selectLinks(key), [key]);
  const items = useStore(select, app.store);
  const fixOn = useStore(autoFixOn, app.store);
  const read = useCallback(
    async (more: boolean) => {
      if (search !== null) await loadQuery(app.tasks, org, wg, search, more, rows);
    },
    [app, org, wg, search, rows],
  );
  const more = useCallback(() => void read(true), [read]);
  const reload = useCallback(() => void read(false), [read]);
  useEffect(() => {
    if (search === null) return undefined;
    reload();
    return watchQuery(app.store, wg, () => read(false));
  }, [app, wg, search, read, reload, fixOn]);
  return { list, items, more, reload };
}
