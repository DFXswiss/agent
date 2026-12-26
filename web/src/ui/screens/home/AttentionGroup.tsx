// One list of attention records (06-web.md sections 4.0 and 5.1a: the list of a tile of the start page's overview, the
// situation filter of the task overview), paged by the hub. The group loads its first page when shown and again after
// a reconnect (KOR-11). On a landing page it shows its first entries and the way to the full list (ADR-796 C3); the
// full list on its sub-page is the shared windowed list (`WindowedList`, list `attention.list`: at most `WINDOW`
// entries in the DOM, HOT-05, moved by `STEP`), whose "Load more" reads the hub's next page on request. An empty
// group shows one short line. The titles of the entries are pulled once the list rests for `TITLES_MS` (during a live
// burst the streamed `task.meta` events bring them; a pull per new entry would cost a request each). Entries that are
// no task come first (`lead`: the subscriptions that need their owner in the list of the tile "Needs a decision").
import '../../../core/i18n/lazy/calm';
import { type ReactNode, useEffect, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { loadGroup, loadGroupMore } from '../../../core/attention/load';
import { formatNumber } from '../../../core/i18n';
import { knownPersonName } from '../../names/names';
import { TaskCardTable } from '../tasks/TaskCardTable';
import type { TaskItemData } from '../tasks/TaskItem';
import { selectTaskRows, STEP, WINDOW } from '../../../core/attention/view';
import { type OrgState, WG } from '../../../core/log/state';
import { attentionGroup, type GroupFilter, type ListKind } from '../../../core/store/slices/attention';
import { searchMatches } from '../../../core/calm/query';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Locale } from '../../../core/i18n/locale';
import type { Directory, Title } from '../../../core/tasks/directory';
import { titles } from '../../../core/tasks/list';
import { Overview as CalmOverview, OverviewList } from '../../calm/Overview';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { type RowAttributes, type RowProps, WindowedList } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useRowInfo, useTitles } from '../tasks/hooks';
import { AttentionItem, type AttentionItemProps } from './AttentionItem';

/** The entries' titles are pulled after the list rested this long. */
export const TITLES_MS = 500;

/** One entry of the full list as the shared windowed list renders it: the list gives the row, the entry its content. */
function EntryRow({ item }: RowProps<AttentionItemProps>) {
  return <AttentionItem {...item} />;
}

/** One of the first entries of a landing page, as the content of an item of the calm overview list. */
function OverviewRow({ item }: RowProps<AttentionItemProps>) {
  return <AttentionItem {...item} plain />;
}

const entryKey = (entry: AttentionItemProps): string => entry.id;
/** The item of an entry in the calm overview list (`attention.list.*` are the controls of the windowed full list). */
const OVERVIEW_ITEM = { 'data-testid': 'attention.overview.item' } as const;
const overviewItem = (): RowAttributes => OVERVIEW_ITEM;

export interface AttentionGroupProps {
  readonly org: string;
  readonly category: ListKind;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  readonly now: number;
  /** Further content of the heading (a link). */
  readonly extra?: ReactNode;
  /** Narrows the list (`core/attention/tiles.ts`, `core/attention/situation.ts`); `NO_FILTER`: the whole category. */
  readonly filter: GroupFilter;
  /** The heading. */
  readonly title: string;
  /** What the empty list says. */
  readonly empty: string;
  /** Right below the heading: how the list's tasks relate to the tile's number (the start page, 06-web.md §4.0). */
  readonly scope?: string | undefined;
  /** Entries before the tasks (the subscriptions that need their owner in "Needs a decision"). */
  readonly lead?: ReactNode;
  /** How many entries `lead` stands for: the list is not empty while there is any. They are no entries of the list
   *  itself: "Show all {n}" never counts them (its sub-page lists the tasks). */
  readonly leading?: number;
  /**
   * The list on a landing page (ADR-796 C3): only its first `limit` entries, without a window and without paging, in
   * the overview of the calm building blocks with the link "Show all {n}" to the sub-page `allTo`. `total` is the
   * hub's number of the list's tasks where the caller has one; without it the link names the number of tasks once
   * the hub delivered them all, and reads "Show all" before that (rule E-58: no number of the client's own).
   */
  readonly limit?: number;
  readonly allTo?: string;
  readonly total?: number | null;
  /** The sub-page (C4): a search over the titles of the loaded entries ('' or absent: none) … */
  readonly query?: string;
  /** … and the loaded entries by title instead of in the hub's order. */
  readonly byTitle?: boolean;
  /**
   * The design's card of a landing page (Home's "Waiting for you", the list of a tile of the organization card): the
   * heading and the hub's number in the head of a card, the first `limit` tasks as the card table of the task list
   * (title, workgroup, person, state as ring and word, last activity) instead of the entries; `bare` leaves out the
   * card's frame (the list stands in a card of the caller).
   */
  readonly table?: boolean | 'bare';
}

/** The tasks of the entries as the rows of the card table (`TaskCardTable`). */
function useTableItems(
  enabled: boolean,
  rows: readonly TaskRow[],
  ids: readonly string[],
  org: string,
  directory: Directory,
  now: number,
): readonly TaskItemData[] {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const info = useRowInfo(enabled ? rows : NO_ROWS);
  const attention = useStore((store) => store.attention.rows, app.store);
  return useMemo(() => {
    if (!enabled) return [];
    const byId = new Map(rows.map((row) => [row.task_id, row]));
    return ids.flatMap((id): TaskItemData[] => {
      const row = byId.get(id);
      const found = info.get(id);
      if (row === undefined || found === undefined) return [];
      return [
        {
          org,
          row,
          title: found.title,
          owner: knownPersonName(t, directory, found.owner) ?? null,
          workgroup: directory.workgroups.get(row.wg_id) ?? t('tasks.wg.unnamed'),
          now,
          attention: attention[id],
        },
      ];
    });
  }, [enabled, rows, ids, info, attention, org, directory, now, t]);
}

const NO_ROWS: readonly TaskRow[] = [];

/** The text of a title the search matches and the order by title compares ('' while it is not readable). */
const titleText = (title: Title | undefined): string => (title?.status === 'verified' ? title.text : '');

/**
 * The loaded entries `ids` a search leaves (`query` anywhere in the title `text`; an empty search leaves all), in the
 * hub's order or, `byTitle`, by title – entries whose title is not readable last, equal titles by ID.
 */
export function arrange(
  ids: readonly string[],
  text: (id: string) => string,
  query: string,
  byTitle: boolean,
  locale: Locale,
): readonly string[] {
  const found = ids.filter((id) => searchMatches(text(id), query, locale));
  if (!byTitle) return found;
  return [...found].sort((a, b) => {
    const [first, second] = [text(a), text(b)];
    return Number(first === '') - Number(second === '') || first.localeCompare(second, locale) || a.localeCompare(b);
  });
}

export function AttentionGroup({
  org,
  category,
  state,
  userId,
  directory,
  now,
  extra,
  filter: given,
  title,
  empty,
  scope,
  lead,
  leading = 0,
  limit,
  allTo,
  total = null,
  query = '',
  byTitle = false,
  table = false,
}: AttentionGroupProps) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  // the same object while its values are the same (the effects below load again only when they change)
  const { owner, after } = given;
  const filter = useMemo(() => ({ owner, after }), [owner, after]);
  const group = useStore((store) => attentionGroup(store.attention, org, category, filter), app.store);
  // the full list, unless the caller names the first entries of a landing page and the sub-page of the others
  const full = limit === undefined || allTo === undefined;
  // the task rows the list works on: the first entries of a landing page, every loaded entry of the full list
  const wantedKey = (full ? group.ids : group.ids.slice(0, limit)).join(' ');
  const select = useMemo(() => selectTaskRows(wantedKey === '' ? [] : wantedKey.split(' ')), [wantedKey]);
  const rows = useStore(select, app.store);
  // a search or the order by title works on the titles of every loaded entry (sealed: the hub cannot search them)
  const arranging = query.trim() !== '' || byTitle;
  const known = arranging ? rows : NO_ROWS;
  useTitles(known);
  const info = useRowInfo(known);
  const ids = useMemo(
    () => (arranging ? arrange(group.ids, (id) => titleText(info.get(id)?.title), query, byTitle, locale) : group.ids),
    [arranging, group.ids, info, query, locale, byTitle],
  );
  useEffect(() => {
    if (rows.length === 0) return;
    const timer = setTimeout(() => void titles(app.tasks, rows), TITLES_MS);
    return () => clearTimeout(timer);
  }, [app, rows]);
  useEffect(() => {
    void loadGroup(app.tasks, org, category, false, false, filter);
  }, [app, org, category, filter]);
  useLiveReload(app.store, () => void loadGroup(app.tasks, org, category, false, true, filter));
  // the rows of the full list (the shared windowed list renders the same objects again without rendering a row): an
  // entry of a workgroup the verified log does not let the user read is never a row (the hub does not send one; this
  // is the second check, as in `AttentionItem`)
  const entries = useMemo((): readonly AttentionItemProps[] => {
    const unreadable = new Set(
      rows.filter((row) => !state.canRead(userId, WG, row.wg_id)).map((row): string => row.task_id),
    );
    return ids.filter((id) => !unreadable.has(id)).map((id) => ({ org, id, state, userId, directory, now }));
  }, [ids, rows, org, state, userId, directory, now]);

  const shownIds = useMemo(() => entries.map((entry) => entry.id), [entries]);
  const tableItems = useTableItems(table !== false, rows, shownIds, org, directory, now);
  const headingId = `attention-group-${category}`;
  // the count of the card's head: the hub's number, or the number of tasks once the hub delivered them all
  const headCount = total ?? (group.nextBefore === null && group.status === 'ready' ? group.ids.length : null);
  if (table !== false) {
    return (
      <section
        className={`flex min-w-0 flex-col${table === 'bare' ? '' : ' rounded-lg border border-gray-200 bg-white'}`}
        aria-labelledby={headingId}
        data-testid={`attention.card.${category}`}
        data-total={group.ids.length}
      >
        <div className="flex min-h-10 min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-4 pb-2 pt-4">
          <h2 id={headingId} className="min-w-0 text-lg font-bold tracking-tight">
            {title}
          </h2>
          {headCount !== null && (
            <span className="font-mono text-xs text-gray-500" data-testid="attention.card.count">
              {headCount}
            </span>
          )}
          {extra !== undefined && <span className="ml-auto flex items-center gap-2">{extra}</span>}
        </div>
        {group.code !== null && (
          <div
            role="alert"
            className="flex flex-wrap items-center gap-2 px-4 pb-2 text-red-800"
            data-testid="attention.card.error"
          >
            <span>{error(group.code).title}</span>
            <button
              type="button"
              className="min-h-11 underline"
              onClick={() => void loadGroup(app.tasks, org, category, group.ids.length > 0, false, filter)}
              data-testid="attention.card.reload"
            >
              {t('attention.reload')}
            </button>
          </div>
        )}
        {(group.status === 'idle' || (group.status === 'loading' && group.ids.length === 0)) && (
          <p className="px-4 pb-4 text-sm text-gray-600" data-testid="attention.card.loading">
            {t('attention.loading')}
          </p>
        )}
        {group.status === 'ready' && group.ids.length === 0 && (
          <p className="px-4 pb-4 text-sm text-gray-600" data-testid="attention.card.empty">
            {empty}
          </p>
        )}
        {tableItems.length > 0 && (
          // at most 480 px high, the rows scroll inside (the prototype's `scroll: true`)
          <div className="max-h-[480px] min-w-0 overflow-y-auto border-t border-gray-200" data-scroll-ok="">
            <TaskCardTable
              items={limit === undefined ? tableItems : tableItems.slice(0, limit)}
              showWorkgroup
              owner={table === 'bare'}
              // what waits for the reader: since when it waits (the prototype's "Since" of "Waiting for you")
              since={table === true}
              card={false}
              testId="attention.table"
            />
          </div>
        )}
        {allTo !== undefined &&
          limit !== undefined &&
          (group.nextBefore !== null || (headCount !== null && headCount > limit)) && (
            <Link
              className="flex min-h-11 items-center self-start px-4 text-sm text-blue-800 hover:underline"
              to={allTo}
              data-testid="attention.card.show-all"
            >
              {headCount === null
                ? t('attention.show-all')
                : t('calm.overview.show-all', { count: formatNumber(headCount, locale) })}
            </Link>
          )}
      </section>
    );
  }
  // a landing page shows its first entries only, in the calm overview list (ADR-796 C3): the later ones are the
  // sub-page's
  const first = !full && entries.length > 0 && (
    <OverviewList<AttentionItemProps>
      items={entries}
      getKey={entryKey}
      Row={OverviewRow}
      label={title}
      limit={limit}
      rowAttributes={overviewItem}
      testId="attention.list"
    />
  );
  // the number the link "Show all {n}" names: the hub's, or the number of tasks once the hub delivered them all
  const count = total ?? (group.nextBefore === null ? group.ids.length : null);
  return (
    <section
      className="flex flex-col gap-2"
      aria-labelledby={headingId}
      data-testid={`attention.group.${category}`}
      data-total={group.ids.length}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id={headingId} className="font-semibold">
          {title}
        </h2>
        {extra}
      </div>
      {scope !== undefined && (
        <p className="text-sm text-gray-700" data-testid="attention.group.scope">
          {scope}
        </p>
      )}
      {group.code !== null && (
        <div role="alert" className="flex flex-wrap items-center gap-2 text-red-800" data-testid="attention.error.load">
          <span>{error(group.code).title}</span>
          <button
            type="button"
            className="min-h-11 underline"
            onClick={() => void loadGroup(app.tasks, org, category, group.ids.length > 0, false, filter)}
            data-testid="attention.reload"
          >
            {t('attention.reload')}
          </button>
        </div>
      )}
      {lead}
      {(group.status === 'idle' || (group.status === 'loading' && group.ids.length === 0)) && (
        <p className="text-sm text-gray-600" data-testid="attention.loading">
          {t('attention.loading')}
        </p>
      )}
      {group.status === 'ready' && group.ids.length === 0 && leading === 0 && (
        <p className="text-sm text-gray-600" data-testid="attention.empty">
          {empty}
        </p>
      )}
      {group.status === 'ready' && group.ids.length > 0 && ids.length === 0 && (
        <p className="text-sm text-gray-600" data-testid="attention.none">
          {t('attention.search.none')}
        </p>
      )}
      {limit === undefined || allTo === undefined ? (
        // the full list: the shared windowed list, newest first as the hub orders it; it reads the hub's next page
        // when the reader comes near its end
        <WindowedList<AttentionItemProps>
          listId="attention.list"
          items={entries}
          getKey={entryKey}
          Row={EntryRow}
          newest="start"
          size={WINDOW}
          page={STEP}
          maxRows={WINDOW}
          testId="attention.list"
          className="flex min-w-0 flex-col"
          rowClassName="min-w-0"
          hasMore={group.nextBefore !== null}
          loading={group.status === 'loading'}
          failed={group.code !== null}
          onLoadMore={() => void loadGroupMore(app.tasks, org, category, filter)}
        />
      ) : (
        <CalmOverview
          testId="attention.overview"
          limit={limit}
          allTo={allTo}
          {...(count !== null
            ? { total: count }
            : // the hub has more entries than it delivered and names no number: the way on without one
              { remainder: { label: t('attention.show-all'), to: allTo } })}
        >
          {first}
        </CalmOverview>
      )}
    </section>
  );
}
