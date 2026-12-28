// The reads of the list pages of the merge views (the grants, the managers and the decision history): the hub's pages
// in their order, one after the other while the reader scrolls. A page that could not be read leaves the rows read
// before it, with "Try again" at the end of the list (`FullListPage`); a first page that could not be read has it in
// place of the rows (`ListState`, `reload`).
import { useCallback, useEffect, useRef, useState } from 'react';
import { requestErrorCode } from '../../core/requests/client';

/** Numbers the reads of one list: the returned function begins a read and answers whether it is still the newest one. An
 *  older answer that arrives after a change would show the list as it was before it, so only the newest read counts. */
export function useNewestRead(): () => () => boolean {
  const newest = useRef(0);
  return useCallback(() => {
    newest.current += 1;
    const mine = newest.current;
    return () => newest.current === mine;
  }, []);
}

/** The rows of one page of a list page. */
export const PAGE_ROWS = 50;

/** One page of the hub. */
interface HubPage {
  readonly next: string | null;
}

/** What a list page knows of its pages. */
export interface HubPages<P> {
  /** The pages read so far, in the hub's order. */
  readonly pages: readonly P[];
  /** Whether the first page is read or its read failed (`code`). */
  readonly status: 'loading' | 'ready' | 'failed';
  readonly code: string | null;
  readonly hasMore: boolean;
  /** The next page is being read, or its last read failed. */
  readonly loading: boolean;
  readonly failed: boolean;
  readonly loadMore: () => void;
  /** Reads the list again from its first page. */
  readonly reload: () => void;
}

interface State<P> {
  /** What the pages were read for; the state of another list is never shown. */
  readonly key: string;
  readonly pages: readonly P[];
  readonly code: string | null;
  readonly loading: boolean;
  readonly failed: boolean;
}

/** The pages of the list `key` names (its scope and its filters), read by `load` from the hub's place `before`, with
 *  the first page for every later one; null for `load` reads nothing. `load` belongs to the key: a new one alone reads
 *  nothing again. */
export function useHubPages<P extends HubPage>(
  key: string,
  load: ((before: string | null, first: P | null) => Promise<P>) | null,
): HubPages<P> {
  const [state, setState] = useState<State<P> | null>(null);
  // how often the reader read the list again from its first page
  const [round, setRound] = useState(0);
  const reads = useRef({ key, load });
  useEffect(() => {
    reads.current = { key, load };
  });
  const on = load !== null;
  useEffect(() => {
    const read = reads.current.load;
    if (!on || read === null) return undefined;
    let live = true;
    read(null, null).then(
      (page) => live && setState({ key, pages: [page], code: null, loading: false, failed: false }),
      (caught: unknown) =>
        live && setState({ key, pages: [], code: requestErrorCode(caught), loading: false, failed: false }),
    );
    return () => {
      live = false;
    };
  }, [key, on, round]);
  const reload = useCallback(() => {
    setState(null);
    setRound((value) => value + 1);
  }, []);
  const own = state !== null && state.key === key ? state : null;
  const next = own?.pages.at(-1)?.next ?? null;
  const loadMore = useCallback(() => {
    const read = reads.current.load;
    if (own === null || own.loading || next === null || read === null) return;
    const asked: State<P> = { ...own, loading: true, failed: false };
    setState(asked);
    // a further page lands only on the pages it was read for: a new first page, of another filter or of this one again,
    // stays as it is
    const put = (value: State<P>) => setState((shown) => (shown === asked ? value : shown));
    read(next, own.pages[0]!).then(
      (page) => put({ ...own, pages: [...own.pages, page], loading: false, failed: false }),
      () => put({ ...own, loading: false, failed: true }),
    );
  }, [own, next]);
  return {
    pages: own?.pages ?? [],
    status: own === null ? 'loading' : own.code === null ? 'ready' : 'failed',
    code: own?.code ?? null,
    hasMore: next !== null,
    loading: own?.loading === true,
    failed: own?.failed === true,
    loadMore,
    reload,
  };
}
