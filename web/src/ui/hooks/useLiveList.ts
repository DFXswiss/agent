// The newest entries of a hub list whose rows also arrive live in the store (operations, sessions of a task): the range
// read from the hub (`usePagedList`), what the store holds of it, and the hub's number of the whole list. The store may
// hold entries the range has not reached (a card of the chat, an opened link): they are not shown before the range
// reaches them, so the list never has a gap. What was read is shown whatever its time says: the hub orders by a finer
// time than its answers name, so within one millisecond the order of the rows here may differ from its own. The range
// and the number are read again after every reconnect (`live`: frames may have been missed) and, debounced, when a
// newer entry arrived that the last answer does not hold; nothing is counted here.
import { useCallback, useEffect, useMemo, useState } from 'react';
import type { ListPage } from '../../core/org/pages';
import { type PagedList, usePagedList } from '../screens/members/usePagedList';
import { useAppEnv } from '../shell/context';
import { useStore } from './useStore';

/** How long a list waits after a new entry before it reads the hub's page and number again. */
export const LIVE_LIST_DEBOUNCE_MS = 1000;

/** One page of the hub with its number of the whole list (null: none named, or past the bound of its count). */
export interface LivePage<T> {
  readonly rows: readonly T[];
  readonly next: string | null;
  readonly total: number | null;
}

export interface LiveList<T, V> {
  /** The hub's list as it was read: its state, its next page and what failed. */
  readonly list: PagedList<T>;
  /** The stored entries of the read range and the ones that arrived since, newest first. */
  readonly shown: readonly V[];
  readonly total: number | null;
  readonly again: () => void;
}

/** `read` must be stable per list, `id`, `rowOf` and `order` module-level; `stored` is in the order `order`. */
export function useLiveList<T, V>(
  read: (before: string | null) => Promise<LivePage<T>>,
  stored: readonly V[],
  { id, rowOf, order }: { id: (row: T) => string; rowOf: (item: V) => T; order: (a: T, b: T) => number },
): LiveList<T, V> {
  const { app } = useAppEnv();
  const live = useStore((state) => state.operations.round, app.store);
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  const [total, setTotal] = useState<number | null>(null);
  const page = useCallback(
    async (before: string | null): Promise<ListPage<T>> => {
      const found = await read(before);
      setTotal(found.total);
      return { rows: [...found.rows], nextBefore: found.next, truncated: false };
    },
    [read],
  );
  const list = usePagedList(page, id, `${live} ${round}`);
  const range = list.more ? list.rows : null;
  const shown = useMemo(() => {
    const first = range?.[0];
    if (range === null || first === undefined) return stored;
    const read = new Set(range.map(id));
    return stored.filter((item) => read.has(id(rowOf(item))) || order(rowOf(item), first) < 0);
  }, [stored, range, id, order, rowOf]);
  const newest = stored.length === 0 ? undefined : id(rowOf(stored[0]!));
  const known = list.rows === null || newest === undefined || list.rows.some((row) => id(row) === newest);
  useEffect(() => {
    if (known) return;
    const timer = setTimeout(again, LIVE_LIST_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [known, newest, again]);
  return { list, shown, total, again };
}
