// The full list of the timeline of a topic (ADR-906 sections 5 and 10; calm pages C3 and C4; work package WM-22):
// route `/o/:org/topics/:topic/timeline/all`, below the timeline, whose landing page shows the first ten epics. Every
// epic the hub answers to this reader - or with `?parent=<epic>` every child of that epic - in the hub's order (the
// rank), read in pages of 100 by the timeline's cursor ("Load more" on request), each with its key and title as the link
// to the task, its span in words and the hub's overdue state, in the shared sub-page shell: the way back to the
// timeline, a search over key and title (the text in the fragment `#q=`, titles are sealed: D-906-11, case 1), and the
// order - the rank (the hub's) or the start (once every page is read: an order of the pages read so far would look like
// an order of the whole list). The bars and their editing stand on the timeline; this list names the dates in words.
import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { loadTask, sendErrorCode } from '../../../core/tasks/send';
import { selectRowsOf } from '../../../core/work/children';
import { dayNumber } from '../../../core/work/days';
import { isUuid7 } from '../../../core/encoding/ids';
import { taskWords } from '../../../core/work/label';
import type { WorkRow } from '../../../core/work/naming';
import { loadTimeline, type Span, TIMELINE_PAGE } from '../../../core/work/timeline';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useReader, useWorkNames } from '../../work/hooks';
import { TaskKey } from '../../work/TaskName';
import { RowTypeIcon } from '../../work/TicketParts';
import { useTitle, useTitles } from '../tasks/hooks';
import { FailedRead } from '../task/work/TaskOfPage';
import { useTopicView } from '../topics/context';
import { spanWords } from './TimelineScreen';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/timeline';
import '../../../core/i18n/lazy/work';

/** A row of the list: the task and its span as the hub answered it. */
interface Item {
  readonly row: TaskRow;
  readonly span: Span | null;
}

function Row({ item }: RowProps<Item>) {
  const { t, locale } = useI18n();
  const { row, span } = item;
  const title = useTitle(row);
  const reader = useReader(row.task_id);
  const overdue = reader.status === 'ready' && reader.reader.overdue === true;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1" data-testid="timeline.page.row">
      <RowTypeIcon row={row as WorkRow} testId="timeline.page.type" />
      <Link
        // a touch target of 44 px (the key and the title stay one inline run)
        className="flex min-h-11 min-w-0 grow basis-48 items-center text-theme-accent-text underline [overflow-wrap:anywhere] md:min-h-9"
        to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`}
        data-testid="timeline.page.link"
      >
        <span className="min-w-0">
          <TaskKey row={row} />
          {title.status === 'verified' ? title.text : t('tasks.title.loading')}
        </span>
      </Link>
      <span className="text-sm text-theme-text-muted" data-testid="timeline.page.dates">
        {span === null
          ? t('timeline.row.no-dates')
          : span.fromChildren
            ? t('timeline.row.from-children', { span: spanWords(t, span, locale) })
            : spanWords(t, span, locale)}
      </span>
      {overdue && (
        <span className="text-sm font-medium text-theme-danger-text" data-testid="timeline.page.overdue">
          {t('timeline.row.overdue')}
        </span>
      )}
    </div>
  );
}

const keyOf = (item: Item): string => item.row.task_id;

/** A selector of the search text of each item - its key (or handle) and its title -: the same map while none changed. */
function textsOf(items: readonly Item[]): (state: StoreState) => ReadonlyMap<string, string> {
  let last: ReadonlyMap<string, string> | null = null;
  return (state) => {
    const texts = new Map<string, string>();
    for (const item of items) texts.set(item.row.task_id, taskWords(state, item.row, ''));
    if (last !== null && last.size === texts.size && [...texts].every(([id, text]) => last!.get(id) === text)) {
      return last;
    }
    last = texts;
    return texts;
  };
}

/** The pages read so far (the IDs in the hub's order with their spans), the cursor of the next page and the state of
 *  the newest read; a failed read keeps what was read before and the cursor it failed with. */
type Read = {
  readonly ids: readonly string[];
  readonly spans: Readonly<Record<string, Span | null>>;
  readonly next: string | null;
  readonly total: number | null;
} & ({ readonly status: 'loading' | 'ready' } | { readonly status: 'error'; readonly code: string });

/** The epic the address names (`?parent=`), null for the epics of the topic. */
function useParent(): string | null {
  const [params] = useSearchParams();
  const asked = params.get('parent');
  return isUuid7(asked) ? asked : null;
}

/** The full list: one list per organization, topic and epic. The topic shell already starts anew for another
 *  organization or topic (`TopicShell`); only a change of `?parent=` keeps this screen mounted (a history jump between
 *  two such entries), so the key names the epic, and the organization and topic part is a second guard that does not
 *  rely on the shell. The list of another one starts from its first page; the reads of the list before write nothing
 *  more (their effect ended). */
export function TimelineAllScreen() {
  const { org, topic } = useTopicView();
  const parent = useParent();
  return <TimelineAllList key={`${org} ${topic} ${parent ?? ''}`} />;
}

function TimelineAllList() {
  const { org, topic, name } = useTopicView();
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const parent = useParent();
  const parentRow = useStore((state) => (parent === null ? undefined : state.tasks.tasks[parent]), app.store);
  // the epic's row names the page (a link opened directly reads it once; a failed read leaves the title loading)
  const missing = parent !== null && parentRow === undefined;
  useEffect(() => {
    if (missing) void loadTask(app.tasks, parent).catch(() => undefined);
  }, [app, missing, parent]);
  const [read, setRead] = useState<Read>({ status: 'loading', ids: [], spans: {}, next: null, total: null });
  const [cursor, setCursor] = useState<{ readonly at: string | null; readonly attempt: number }>({
    at: null,
    attempt: 0,
  });
  useEffect(() => {
    let live = true;
    loadTimeline(app.tasks, org, topic, { window: null, parent, cursor: cursor.at, limit: TIMELINE_PAGE }).then(
      (page) =>
        live &&
        setRead((was) => ({
          status: 'ready',
          ids: [...was.ids, ...page.ids],
          spans: { ...was.spans, ...page.spans },
          next: page.next,
          total: page.total,
        })),
      // the cursor stays the one that failed: "Load more" (or "Try again" before the first page) reads it again
      (failure: unknown) =>
        live && setRead((was) => ({ ...was, status: 'error', code: sendErrorCode(failure), next: cursor.at })),
    );
    return () => {
      live = false;
    };
  }, [app, org, topic, parent, cursor]);
  const readOn = () => {
    setRead((was) => ({ ...was, status: 'loading' }));
    setCursor((was) => ({ at: read.next, attempt: was.attempt + 1 }));
  };
  const failedFirst = read.status === 'error' && read.ids.length === 0;
  const complete = read.status !== 'loading' && read.next === null && !failedFirst;
  const rows = useStore(
    useMemo(() => selectRowsOf(read.ids), [read.ids]),
    app.store,
  );
  useTitles(rows);
  useWorkNames(org);
  const items = useMemo(() => rows.map((row) => ({ row, span: read.spans[row.task_id] ?? null })), [rows, read.spans]);
  const selectTexts = useMemo(() => textsOf(items), [items]);
  const textOf = useStore(selectTexts, app.store);
  const sorts = useMemo<readonly SortDef<Item>[]>(
    () => [
      { id: 'rank', label: t('timeline.page.sort.rank'), compare: () => 0 },
      ...(complete
        ? [
            {
              id: 'start',
              label: t('timeline.page.sort.start'),
              // a row without dates last, as a row without dates has no place in time
              compare: (a: Item, b: Item) =>
                (a.span === null ? Infinity : dayNumber(a.span.start)) -
                  (b.span === null ? Infinity : dayNumber(b.span.start)) || 0,
            },
          ]
        : []),
    ],
    [t, complete],
  );
  const epicWords = useStore(
    (state) =>
      parentRow === undefined ? t('tasks.title.loading') : taskWords(state, parentRow, t('tasks.title.loading')),
    app.store,
  );
  const title =
    parent === null
      ? t('timeline.page.title', { topic: name })
      : t('timeline.page.children-title', { task: epicWords });
  return (
    <FullListPage<Item>
      title={title}
      back={{
        to: `/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/timeline`,
        label: t('timeline.page.back'),
      }}
      searchLabel={t('timeline.page.search')}
      searchPlaceholder={t('timeline.page.search')}
      listId="topic.timeline"
      items={items}
      getKey={keyOf}
      Row={Row}
      // the texts are selected for exactly these items in the same render (`textsOf`)
      text={(item) => textOf.get(item.row.task_id)!}
      sorts={sorts}
      ready={read.ids.length > 0 || read.status === 'ready'}
      hasMore={read.next !== null}
      loading={read.status === 'loading'}
      failed={read.status === 'error'}
      onLoadMore={readOn}
      testId="timeline.page"
      rowAttributes={(item) => ({ 'data-testid': 'timeline.page.item', 'data-task': item.row.task_id })}
      {...(read.status === 'error' &&
        !failedFirst && {
          intro: (
            <p
              className="text-sm text-theme-danger-text"
              role="alert"
              data-testid="timeline.page.failed"
              data-code={read.code}
            >
              {t('timeline.failed', { reason: error(read.code).title })}
            </p>
          ),
        })}
      empty={
        failedFirst ? (
          <FailedRead
            textKey="timeline.failed"
            code={read.code}
            retry={readOn}
            testId="timeline.page.failed"
            on="text"
            retryKey="timeline.retry"
            retryTestId="timeline.page.retry"
          />
        ) : (
          <p className="text-sm text-theme-text-muted" data-testid="timeline.page.empty" data-state={read.status}>
            {read.status === 'loading'
              ? t('timeline.loading')
              : parent === null
                ? t('timeline.empty')
                : t('timeline.page.children-empty')}
          </p>
        )
      }
    />
  );
}
