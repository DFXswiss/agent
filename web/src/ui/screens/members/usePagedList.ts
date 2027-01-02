// A hub list read page by page (ADR-086 section 2, `core/org/pages.ts`): the first page, the next one on `loadMore`,
// and – whenever `version` changes (a change, a revocation, the presence poll), and on `reload` – the range loaded so far read again
// from the newest page. A new `read` (another org or workgroup) starts over with one page and shows nothing of the
// previous list. Answers can arrive out of order (a slow poll after a change): only the newest request's answer is
// shown. Every re-read brings a cursor of its own, and a further page is read with that one alone: a page on its way
// when a re-read starts is dropped and asked again after it, and one wanted during a re-read waits for its end, so the
// rows shown never hold a page of an older cursor and no wanted page is lost. After a cursor the hub refused,
// `loadMore` reads that range again instead of sending the same cursor. The hub's number of the list
// (`total`) and what else it says of it (`meta`) belong to the rows of the same answer, so they are never those of another
// list or of a dropped answer.
import { useCallback, useEffect, useRef, useState } from 'react';
import type { ListPaging } from '../../../core/lists/window';
import { actionErrorCode } from '../../../core/org/batch';
import { appendRows, type ListPage, readPages } from '../../../core/org/pages';

type Read<T, M> = (before: string | null) => Promise<ListPage<T, M>>;

export interface PagedList<T, M = unknown> {
  /** The loaded rows; null before the first answer. */
  readonly rows: T[] | null;
  /** The error code of the last failed read. */
  readonly code: string | null;
  /** Older pages exist. */
  readonly more: boolean;
  /** The hub cut its (unpaged) answer at its cap. */
  readonly truncated: boolean;
  /** The hub's number of the whole list as the newest answer names it; null while none is read or it names none. */
  readonly total: number | null;
  /** What the answer of the rows shown says beside them (`ListPage.meta`); null while none is read or it says nothing. */
  readonly meta: M | null;
  /** The `version` whose read ended last, answered or failed; undefined before the first one ended. */
  readonly answered: unknown;
  readonly paging: ListPaging;
  /** Reads the range loaded so far again ("Try again" after a failed read, a change of the caller's own). */
  readonly reload: () => void;
}

/** What the last answers of the list `read` hold. */
interface Loaded<T, M> {
  readonly read: Read<T, M>;
  readonly rows: T[] | null;
  readonly next: string | null;
  readonly truncated: boolean;
  readonly total: number | null;
  readonly meta: M | null;
  readonly code: string | null;
  /** The last read was one of the next page and failed; a failed re-read of the rows shown is none. */
  readonly stopped: boolean;
}

/** `read` must be stable per list; `id` is a module-level row key; nothing is read while `active` is false. */
export function usePagedList<T, M = unknown>(
  read: Read<T, M>,
  id: (row: T) => string,
  version: unknown,
  active = true,
): PagedList<T, M> {
  const [loaded, setLoaded] = useState<Loaded<T, M> | null>(null);
  const [loading, setLoading] = useState(false);
  const [answered, setAnswered] = useState<unknown>(undefined);
  const [turn, setTurn] = useState(0);
  const reload = useCallback(() => setTurn((value) => value + 1), []);
  // the loaded range in pages with the cursor after it, and the list it belongs to
  const range = useRef<{ read: Read<T, M>; pages: number; next: string | null }>({ read, pages: 1, next: null });
  const latest = useRef(0);
  // the newest read of the range has not ended; a further page is wanted and has not ended
  const reading = useRef(false);
  const wanted = useRef(false);
  // the page is left: an answer that comes later sets nothing
  const left = useRef(false);
  useEffect(() => {
    left.current = false;
    return () => {
      left.current = true;
    };
  }, []);
  // the page after the range shown; a read of the range that starts meanwhile drops its answer
  const further = useCallback(
    (before: string) => {
      const request = latest.current;
      // false: the page was left, or a newer read of the range asks for this page again
      const ended = (): boolean => {
        if (left.current || request !== latest.current) return false;
        wanted.current = false;
        setLoading(false);
        return true;
      };
      read(before).then(
        (page) => {
          if (!ended()) return;
          range.current.pages += 1;
          range.current.next = page.nextBefore;
          setLoaded((held) => ({
            ...held!,
            rows: appendRows(held!.rows!, page.rows, id),
            next: page.nextBefore,
            truncated: held!.truncated || page.truncated,
            total: page.total ?? null,
            meta: page.meta ?? null,
            code: null,
            stopped: false,
          }));
        },
        (failure: unknown) => {
          if (ended()) setLoaded((held) => ({ ...held!, code: actionErrorCode(failure), stopped: true }));
        },
      );
    },
    [read, id],
  );
  useEffect(() => {
    if (!active) return;
    if (range.current.read !== read) {
      range.current = { read, pages: 1, next: null };
      wanted.current = false;
    }
    reading.current = true;
    latest.current += 1;
    const request = latest.current;
    // a further page wanted meanwhile is read now, with the cursor of this answer; without one there is none to read
    const ended = (next: string | null) => {
      reading.current = false;
      if (wanted.current && next !== null) {
        further(next);
        return;
      }
      wanted.current = false;
      setLoading(false);
    };
    readPages(read, range.current.pages, id).then(
      (found) => {
        if (left.current || request !== latest.current) return;
        range.current.pages = found.pages;
        range.current.next = found.nextBefore;
        setAnswered(version);
        setLoaded({
          read,
          rows: found.rows,
          next: found.nextBefore,
          truncated: found.truncated,
          total: found.total ?? null,
          meta: found.meta ?? null,
          code: null,
          stopped: false,
        });
        ended(found.nextBefore);
      },
      (failure: unknown) => {
        if (left.current || request !== latest.current) return;
        setAnswered(version);
        const code = actionErrorCode(failure);
        // a failed re-read keeps the rows shown so far
        setLoaded((before) =>
          before?.read === read
            ? { ...before, code, stopped: false }
            : { read, rows: null, next: null, truncated: false, total: null, meta: null, code, stopped: false },
        );
        ended(null);
      },
    );
  }, [read, id, version, active, turn, further]);
  const current = loaded?.read === read ? loaded : null;
  const next = current?.next ?? null;
  // the hub refused the cursor `next` itself: asked again, it would refuse it for ever
  const refused = current?.stopped === true && current.code === 'request_invalid';
  // offered only while `next` is set (the end of the windowed list asks); once wanted, a page is asked for only once
  const loadMore = useCallback(() => {
    const before = range.current.next;
    if (wanted.current || before === null) return;
    // so "Try again" reads the range loaded so far from its beginning, which brings a cursor of the hub of now
    if (refused && !reading.current) {
      reload();
      return;
    }
    wanted.current = true;
    setLoading(true);
    if (!reading.current) further(before);
  }, [further, refused, reload]);
  return {
    rows: current?.rows ?? null,
    code: current?.code ?? null,
    more: next !== null,
    truncated: current?.truncated ?? false,
    total: current?.total ?? null,
    meta: current?.meta ?? null,
    answered,
    paging: { hasMore: next !== null, loading, failed: current?.stopped ?? false, loadMore },
    reload,
  };
}
