// The rows a list of the task's work management has read page by page, in the order its page asks the hub for: the first
// page at once, a further one - or the page whose read failed - on `readOn`. Another order is another `load`, which
// starts the list over; an answer of the order before is dropped.
import { useCallback, useEffect, useState } from 'react';
import { sendErrorCode } from '../../../../core/tasks/send';

export interface RowsPage<T> {
  readonly items: readonly T[];
  readonly next: string | null;
}

export interface OrderedPages<T> extends RowsPage<T> {
  /** The state of the newest read; `next` is the cursor of the next page, after a failed read the one it failed with. */
  readonly status: 'loading' | 'ready' | 'error';
  readonly code: string | null;
}

type Load<T> = (before: string | null) => Promise<RowsPage<T>>;

interface Held<T> extends OrderedPages<T> {
  readonly load: Load<T>;
  /** The read asked for last: a new object is a new read. */
  readonly asked: { readonly cursor: string | null };
}

const begun = <T>(load: Load<T>): Held<T> => ({
  load,
  status: 'loading',
  code: null,
  items: [],
  next: null,
  asked: { cursor: null },
});

/** `load` must be stable per list and order, `keyOf` is module-level; nothing is read while `enabled` is false. */
export function useOrderedPages<T>(load: Load<T>, keyOf: (item: T) => string, enabled = true) {
  const [held, setHeld] = useState<Held<T>>(() => begun(load));
  if (held.load !== load) setHeld(begun(load));
  const { asked, next } = held;
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    load(asked.cursor).then(
      (page) =>
        live &&
        setHeld((was) => {
          // a row put in here while the page was read (`change`) may be on the page too: it stands once, as it is here
          const known = new Set(was.items.map(keyOf));
          const fresh = page.items.filter((item) => !known.has(keyOf(item)));
          return { ...was, status: 'ready', code: null, items: [...was.items, ...fresh], next: page.next };
        }),
      // the cursor stays the one that failed: "Read again" reads that page again
      (failure: unknown) =>
        live && setHeld((was) => ({ ...was, status: 'error', code: sendErrorCode(failure), next: asked.cursor })),
    );
    return () => {
      live = false;
    };
  }, [load, keyOf, asked, enabled]);
  const readOn = useCallback(
    () => setHeld((was) => ({ ...was, status: 'loading', code: null, asked: { cursor: next } })),
    [next],
  );
  /** Changes the rows read so far in place. */
  const change = useCallback(
    (by: (items: readonly T[]) => readonly T[]) => setHeld((was) => ({ ...was, items: by(was.items) })),
    [],
  );
  const pages: OrderedPages<T> = held;
  return { pages, readOn, change };
}

/** What `useListSorts` and the page shell read on with. */
export const pagingOf = (pages: OrderedPages<unknown>, readOn: () => void) => ({
  hasMore: pages.next !== null,
  loading: pages.status === 'loading',
  failed: pages.status === 'error',
  loadMore: readOn,
});
