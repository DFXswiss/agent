// The full list of the children of a task (ADR-906 sections 2, 3 and 10; calm pages C4 and D-906-5; work package
// WM-08): route `/o/:org/t/:task/children`, the sub-page of the task page, whose tab "Details" shows the first ten
// children by rank and "Show all {n} children" to here (`TaskChildren.tsx`). Every child the hub answers to this reader,
// in the hub's order (the rank), read in pages of 200 by the list's cursor ("Load more" on request), each as the row of
// the task page (`ChildRow`), in the shared sub-page shell: the way back to the task, a search over key and title (the
// text in the fragment `#q=`, titles are sealed: D-906-11, case 1), and the order - the rank (the hub's) or the status.
// The route belongs to work management (`WORK_ROUTE`): while the hub has it off, the address shows the not-found page.
// The task's row is read first when the store does not hold it (a link opened directly).
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import type { StoreState } from '../../../../core/store/store';
import { loadTask, sendErrorCode } from '../../../../core/tasks/send';
import { CHILDREN_PAGE, loadChildren, selectRowsOf } from '../../../../core/work/children';
import { taskWords } from '../../../../core/work/label';
import { rowCategory } from '../../../../core/work/naming';
import { FullListPage, type SortDef } from '../../../calm/FullListPage';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { LoadError } from '../../errors/pages';
import { useDirectory, useOrgView, useTitles } from '../../tasks/hooks';
import { useWorkNames } from '../../../work/hooks';
import { ChildRow } from './TaskChildren';
import { useTaskWords } from './parts';
import '../../../../core/i18n/lazy/tasks';
import '../../../../core/i18n/lazy/work';

const CATEGORY_ORDER: Readonly<Record<string, number>> = { todo: 0, inProgress: 1, completed: 2 };

/** One child: the row of the task page, without moves (the order of this list is the reader's choice), its parts on one
 *  line as in the task page's list, wrapping below the title only where the line is too narrow. */
function Row({ item }: RowProps<TaskRow>) {
  const { state } = useOrgView(item.org_id);
  const directory = useDirectory(item.org_id, state !== null);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-2" data-testid="task.children.page.row">
      <ChildRow row={item} directory={directory} moves={null} />
    </div>
  );
}

const keyOf = (row: TaskRow): string => row.task_id;

/**
 * A selector of the search text of each of `rows` - its key (or handle) and its title, as the store holds them -: the
 * same map while no text changed (a stable snapshot for `useStore`). Create it once per list of rows.
 */
function textsOf(rows: readonly TaskRow[]): (state: StoreState) => ReadonlyMap<string, string> {
  let last: ReadonlyMap<string, string> | null = null;
  return (state) => {
    const texts = new Map<string, string>();
    // the key (or handle) before the title, as every place names a task (`taskWords`)
    for (const child of rows) texts.set(child.task_id, taskWords(state, child, ''));
    if (last !== null && last.size === texts.size && [...texts].every(([id, text]) => last!.get(id) === text)) {
      return last;
    }
    last = texts;
    return texts;
  };
}

/** The pages read so far: the children's IDs in the hub's order, the cursor of the next page (null: the last one read)
 *  and the state of the newest read. A failed read keeps what was read before and the cursor it failed with. */
type Read =
  | { readonly status: 'loading'; readonly ids: readonly string[]; readonly next: string | null }
  | { readonly status: 'error'; readonly code: string; readonly ids: readonly string[]; readonly next: string | null }
  | { readonly status: 'ready'; readonly ids: readonly string[]; readonly next: string | null };

/** The page to read: its cursor (null: the first page) and the attempt, so the same page is read again after a failure. */
interface Asked {
  readonly cursor: string | null;
  readonly attempt: number;
}

function ChildrenPage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const task = useTaskWords(row);
  const [read, setRead] = useState<Read>({ status: 'loading', ids: [], next: null });
  const [asked, setAsked] = useState<Asked>({ cursor: null, attempt: 0 });
  const { task_id: taskId, wg_id: wg } = row;
  useEffect(() => {
    let live = true;
    loadChildren(app.tasks, wg, taskId, asked.cursor, CHILDREN_PAGE).then(
      (page) => live && setRead((was) => ({ status: 'ready', ids: [...was.ids, ...page.ids], next: page.next })),
      // the cursor stays the one that failed: "Load more" (or "Try again" before the first page) reads that page again
      (failure: unknown) =>
        live && setRead((was) => ({ ...was, status: 'error', code: sendErrorCode(failure), next: asked.cursor })),
    );
    return () => {
      live = false;
    };
  }, [app, wg, taskId, asked]);
  /** Reads the next page, or the page whose read failed, again. */
  const readOn = () => {
    setRead((was) => ({ status: 'loading', ids: was.ids, next: was.next }));
    setAsked((was) => ({ cursor: read.next, attempt: was.attempt + 1 }));
  };
  // nothing read yet and the first read failed: the failure with "Try again", never "no children"
  const failedFirst = read.status === 'error' && read.ids.length === 0;
  // every page is read: only then may the list be ordered by status (an order of the pages read so far would look like
  // an order of the whole list)
  const complete = read.status !== 'loading' && read.next === null && !failedFirst;
  const rows = useStore(
    useMemo(() => selectRowsOf(read.ids), [read.ids]),
    app.store,
  );
  useTitles(rows);
  // the key prefixes the search texts name (a link opened directly pulls them here)
  useWorkNames(row.org_id);
  // the search text of a child: its key (or handle) and its title, as the store holds them
  const selectTexts = useMemo(() => textsOf(rows), [rows]);
  const textOf = useStore(selectTexts, app.store);
  const sorts = useMemo<readonly SortDef<TaskRow>[]>(
    () => [
      // the hub's order: the list as it was read
      { id: 'rank', label: t('work.page.children.sort.rank'), compare: () => 0 },
      // the hub has no order by status for this list: the page orders the children itself, so only once all are read
      ...(complete
        ? [
            {
              id: 'status',
              label: t('work.page.children.sort.status'),
              compare: (a: TaskRow, b: TaskRow) => CATEGORY_ORDER[rowCategory(a)]! - CATEGORY_ORDER[rowCategory(b)]!,
            },
          ]
        : []),
    ],
    [t, complete],
  );
  return (
    <FullListPage<TaskRow>
      title={t('work.page.children.title', { task })}
      back={{
        to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`,
        label: t('work.page.children.back'),
      }}
      searchLabel={t('work.page.children.search')}
      searchPlaceholder={t('work.page.children.search')}
      listId="task.children"
      items={rows}
      getKey={keyOf}
      Row={Row}
      text={(child) => textOf.get(child.task_id)!}
      sorts={sorts}
      ready={read.ids.length > 0 || read.status === 'ready'}
      hasMore={read.next !== null}
      loading={read.status === 'loading'}
      onLoadMore={readOn}
      testId="task.children.page"
      rowAttributes={(child) => ({ 'data-testid': 'task.children.item', 'data-task': child.task_id })}
      // a further page that failed: said above the list, "Load more" reads it again
      {...(read.status === 'error' &&
        !failedFirst && {
          intro: (
            <p
              className="text-sm text-theme-danger-text"
              role="alert"
              data-testid="task.children.page.failed"
              data-code={read.code}
            >
              {t('work.page.children.failed', { reason: error(read.code).title })}
            </p>
          ),
        })}
      empty={
        failedFirst ? (
          <FirstFailed code={read.code} retry={readOn} />
        ) : (
          <p className="text-sm text-theme-text-muted" data-testid="task.children.page.empty" data-state={read.status}>
            {read.status === 'loading' ? t('work.page.children.loading') : t('work.page.children.empty')}
          </p>
        )
      }
    />
  );
}

/** The first page could not be read: the reason in words and "Try again", never a statement about the children. */
function FirstFailed({ code, retry }: { readonly code: string; readonly retry: () => void }) {
  const { t, error } = useI18n();
  return (
    <p className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text" role="alert" data-code={code}>
      <span data-testid="task.children.page.failed">
        {t('work.page.children.failed', { reason: error(code).title })}
      </span>
      <button
        type="button"
        className="min-h-11 rounded border border-theme-border px-4 text-theme-text"
        onClick={(event) => {
          // the button goes while the page is read again: the focus waits on the page's search field, never the body
          event.currentTarget.closest('main')!.querySelector<HTMLElement>('input[type="search"]')!.focus();
          retry();
        }}
        data-testid="task.children.page.retry"
      >
        {t('work.page.children.retry')}
      </button>
    </p>
  );
}

export function ChildrenScreen() {
  const { task } = useParams() as { readonly task: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const row = useStore((state) => state.tasks.tasks[task] ?? null, app.store);
  const [failed, setFailed] = useState<string | null>(null);
  const load = useCallback(
    () => loadTask(app.tasks, task).catch((failure: unknown) => setFailed(sendErrorCode(failure))),
    [app, task],
  );
  // the task's row, once, when a link opened this page directly (the task page keeps it in the store)
  const known = row !== null;
  useEffect(() => {
    if (!known) void load();
  }, [known, load]);
  if (row !== null) return <ChildrenPage key={row.task_id} row={row} />;
  if (failed !== null)
    return (
      <LoadError
        code={failed}
        testId="task.children.page.error"
        retry={() => {
          setFailed(null);
          void load();
        }}
      />
    );
  return (
    <p className="p-4" data-testid="task.children.page.loading">
      {t('task.loading')}
    </p>
  );
}
