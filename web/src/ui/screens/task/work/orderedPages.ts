// The rows a list of the task's work management has read page by page, in the order its page asks the hub for: the first
// page at once, a further one - or the page whose read failed - on `readOn`. Another order is another `load`, which
// starts the list over; an answer of the order before is dropped.
import { useCallback, useEffect, useState } from 'react';
import { sendErrorCode } from '../../../../core/tasks/send';

export interface RowsPage<T> {
  readonly items: readonly T[];
  readonly next: string | null;
  /** Whether a new row is the last of the whole list: the page came with the oldest first, not only asked for so (an
   *  older hub answers the newest first). */
  readonly atEnd?: boolean;
}

export interface OrderedPages<T> extends RowsPage<T> {
  /** The state of the newest read; `next` is the cursor of the next page, after a failed read the one it failed with. */
  readonly status: 'loading' | 'ready' | 'error';
  readonly code: string | null;
}

type Load<T> = (before: string | null) => Promise<RowsPage<T>>;

interface Held<T> extends OrderedPages<T> {
  readonly load: Load<T>;
  /** How many of the last rows were put in behind the pages read so far (`change`): a further page stands before them. */
  readonly late: number;
  /** The read asked for last: a new object is a new read. */
  readonly asked: { readonly cursor: string | null };
}

const begun = <T>(load: Load<T>): Held<T> => ({
  load,
  status: 'loading',
  code: null,
  items: [],
  next: null,
  late: 0,
  asked: { cursor: null },
});

/** The rows with those of a further page behind the pages read. A row put in here (`change`) may be on the page too: it
 *  stands once, at the page's place and as it is here. */
function joined<T>(was: Held<T>, page: readonly T[], keyOf: (item: T) => string): Pick<Held<T>, 'items' | 'late'> {
  const here = new Map(was.items.map((item) => [keyOf(item), item]));
  const paged = new Set(page.map(keyOf));
  const rest = (items: readonly T[]) => items.filter((item) => !paged.has(keyOf(item)));
  const end = was.items.length - was.late;
  const late = rest(was.items.slice(end));
  const read = page.map((item) => here.get(keyOf(item)) ?? item);
  return { items: [...rest(was.items.slice(0, end)), ...read, ...late], late: late.length };
}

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
        setHeld((was) => ({
          ...was,
          ...joined(was, page.items, keyOf),
          status: 'ready',
          code: null,
          next: page.next,
          atEnd: page.atEnd ?? false,
        })),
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
  /** Changes the rows read so far in place; `by` learns where the pages read have a new row (`RowsPage.atEnd`): one at
   *  the end is the last of the whole list, so every further page stands before it. */
  const change = useCallback(
    (by: (items: readonly T[], atEnd: boolean) => readonly T[]) =>
      setHeld((was) => {
        const atEnd = was.atEnd ?? false;
        const items = by(was.items, atEnd);
        return { ...was, items, late: was.late + (atEnd ? items.length - was.items.length : 0) };
      }),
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
