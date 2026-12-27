// The to-do list of one task as a page holds it (docs/platform/pull-request-records.md, "The to-do list of a task"):
// the compact list of a task or pull request page (`TodoList`, the first ten only) and the full list of the sub-page
// `/o/:org/t/:task/todos` (`TodosScreen`, page after page on request). Every read and write goes through the Agent API
// (`core/records/api.ts`).
//
// - The first page is read once (again on "Read again"); a further page only on request, one at a time, after the
//   hub's `next_after`.
// - A write applies the to-do the hub answered in its place and the hub's count of open to-dos. A new to-do comes at
//   the end of what is loaded only when no further page is left (else it comes with that page); one that is loaded
//   already is replaced, never doubled.
// - A page read and a write may end in either order. Every write counts up `writes`; a page read that a write ended
//   during is read again before it is applied, so an older answer never overwrites the newer count of a write and
//   never ends the list before a to-do the write added. A read that ends before the write is applied first, and the
//   write's answer after it.
// - An answer that comes after the page was left changes nothing.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { type Added, readTaskTodos, type TodoRow, type Written } from '../../core/records/api';
import { requestErrorCode } from '../../core/requests/client';
import { useAppEnv } from '../shell/context';

export type TodoLoad =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | {
      readonly kind: 'ready';
      readonly rows: readonly TodoRow[];
      /** The position the next page starts after, null when every page is loaded. */
      readonly next: number | null;
      /** The task's count of open to-dos as the hub's newest answer named it. */
      readonly open: number;
      /** The to-dos of the task over all pages as the hub names them, null when it names none. */
      readonly total: number | null;
    };

/** A further page being read, or the code of its failed read. */
export interface TodoMore {
  readonly busy: boolean;
  readonly code: string | null;
}

export interface TodoPages {
  readonly load: TodoLoad;
  readonly more: TodoMore;
  /** Reads the next page (nothing while one is read or none is left). */
  readonly loadMore: () => void;
  /** Reads the first page again after it failed. */
  readonly retry: () => void;
  /** A to-do as the hub answered a write (done, drop). */
  readonly replace: (written: Written) => void;
  /** A to-do a person added. */
  readonly added: (added: Added) => void;
}

/** The loaded list: its rows, where the next page starts and the hub's newest count of open to-dos. */
interface Loaded {
  readonly rows: readonly TodoRow[];
  readonly next: number | null;
  readonly open: number;
  readonly total: number | null;
}

/** The phase of the first page's read; the list itself is kept in `Loaded`. */
type Phase =
  { readonly kind: 'loading' } | { readonly kind: 'failed'; readonly code: string } | { readonly kind: 'ready' };

/** `rows` with the rows of `page` that are not among them at the end. */
function joined(rows: readonly TodoRow[], page: readonly TodoRow[]): TodoRow[] {
  const known = new Set(rows.map((row) => row.todo.id));
  return [...rows, ...page.filter((row) => !known.has(row.todo.id))];
}

/** The to-dos of `task`, `limit` a page (the hub's page when not given). */
export function useTodoPages(org: string, wg: string, task: string, limit?: number): TodoPages {
  const { app } = useAppEnv();
  const [phase, setPhase] = useState<Phase>({ kind: 'loading' });
  // the list exists from the first answer on; writes and further pages, offered only on a loaded list, change it alone
  const [list, setList] = useState<Loaded>({ rows: [], next: null, open: 0, total: null });
  const [attempt, setAttempt] = useState(0);
  const [more, setMore] = useState<TodoMore>({ busy: false, code: null });
  // the writes applied so far (module comment) and whether the page is still mounted
  const writes = useRef(0);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  useEffect(() => {
    let current = true;
    readTaskTodos(app.tasks, org, wg, task, null, limit).then(
      (page) => {
        if (current) {
          setList({ rows: page.rows, next: page.nextAfter, open: page.openTodos, total: page.total });
          setPhase({ kind: 'ready' });
        }
      },
      (caught: unknown) => current && setPhase({ kind: 'failed', code: requestErrorCode(caught) }),
    );
    return () => {
      current = false;
    };
  }, [app, org, wg, task, limit, attempt]);

  // a further page is asked for only while one is left and none is read (the list asks for nothing while
  // `more.busy`, the failure with its retry is shown only after the read ended)
  const next = list.next;
  const loadMore = useCallback(() => {
    setMore({ busy: true, code: null });
    void (async () => {
      try {
        let page;
        let seen;
        // a write that ended during the read makes its answer older than the write's: read the same page again
        do {
          seen = writes.current;
          page = await readTaskTodos(app.tasks, org, wg, task, next, limit);
        } while (seen !== writes.current && live.current);
        const read = page;
        if (live.current) {
          setList((current) => ({
            rows: joined(current.rows, read.rows),
            next: read.nextAfter,
            open: read.openTodos,
            total: read.total,
          }));
          setMore({ busy: false, code: null });
        }
      } catch (caught) {
        if (live.current) setMore({ busy: false, code: requestErrorCode(caught) });
      }
    })();
  }, [app, org, wg, task, limit, next]);

  const retry = useCallback(() => {
    setPhase({ kind: 'loading' });
    setAttempt((value) => value + 1);
  }, []);

  const replace = useCallback(({ todo, openTodos }: Written) => {
    writes.current += 1;
    setList((current) => ({
      ...current,
      rows: current.rows.map((row) => (row.todo.id === todo.id ? { ...row, todo } : row)),
      open: openTodos,
    }));
  }, []);

  const added = useCallback(({ todo, text, openTodos }: Added) => {
    writes.current += 1;
    setList((current) => {
      const loaded = current.rows.some((row) => row.todo.id === todo.id);
      const rows = loaded
        ? current.rows.map((row) => (row.todo.id === todo.id ? { todo, text } : row))
        : current.next !== null
          ? current.rows
          : [...current.rows, { todo, text }];
      // positions follow without a gap and no to-do is ever deleted: the highest position is the hub's number of them
      const total = current.total === null ? null : Math.max(current.total, todo.position);
      return { rows, next: current.next, open: openTodos, total };
    });
  }, []);

  const load = useMemo<TodoLoad>(() => (phase.kind === 'ready' ? { kind: 'ready', ...list } : phase), [phase, list]);
  return { load, more, loadMore, retry, replace, added };
}
