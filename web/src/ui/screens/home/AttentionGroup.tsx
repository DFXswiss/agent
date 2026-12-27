// One list of attention records (06-web.md sections 4.0 and 5.1a: the list of a tile of the start page's overview, the
// situation filter of the task overview), paged by the hub. The group loads its first page when shown and again after
// a reconnect (KOR-11). It is the shared windowed list (`WindowedList`, list `attention.list`: at most `WINDOW`
// entries in the DOM, HOT-05, moved by `STEP`), which reads the hub's next page when the reader comes near its end. An empty
// group shows one short line. The titles of the entries are pulled once the list rests for `TITLES_MS` (during a live
// burst the streamed `task.meta` events bring them; a pull per new entry would cost a request each). Entries that are
// no task come first (`lead`: the subscriptions that need their owner in the list of the tile "Needs a decision").
import { type ReactNode, useEffect, useMemo } from 'react';
import { loadGroup, loadGroupMore } from '../../../core/attention/load';
import { selectTaskRows, STEP, WINDOW } from '../../../core/attention/view';
import { type OrgState, WG } from '../../../core/log/state';
import { attentionGroup, type GroupFilter, type ListKind } from '../../../core/store/slices/attention';
import { searchMatches } from '../../../core/calm/query';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Locale } from '../../../core/i18n/locale';
import type { Directory, Title } from '../../../core/tasks/directory';
import { titles } from '../../../core/tasks/list';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { type RowProps, WindowedList } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useRowInfo, useTitles } from '../tasks/hooks';
import { AttentionItem, type AttentionItemProps } from './AttentionItem';

/** The entries' titles are pulled after the list rested this long. */
export const TITLES_MS = 500;

/** One entry of the full list as the shared windowed list renders it: the list gives the row, the entry its content. */
function EntryRow({ item }: RowProps<AttentionItemProps>) {
  return <AttentionItem {...item} />;
}

const entryKey = (entry: AttentionItemProps): string => entry.id;

export interface AttentionGroupProps {
  readonly org: string;
  readonly category: ListKind;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  readonly now: number;
  /** Narrows the list (`core/attention/tiles.ts`, `core/attention/situation.ts`); `NO_FILTER`: the whole category. */
  readonly filter: GroupFilter;
  /** The heading. */
  readonly title: string;
  /** What the empty list says. */
  readonly empty: string;
  /** Entries before the tasks (the subscriptions that need their owner in "Needs a decision"). */
  readonly lead?: ReactNode;
  /** How many entries `lead` stands for: the list is not empty while there is any. */
  readonly leading?: number;
  /** The sub-page (C4): a search over the titles of the loaded entries ('' or absent: none) … */
  readonly query?: string;
  /** … and the loaded entries by title instead of in the hub's order. */
  readonly byTitle?: boolean;
}

const NO_ROWS: readonly TaskRow[] = [];

/** The text of a title the search matches and the order by title compares ('' while it is not readable). */
export const titleText = (title: Title | undefined): string => (title?.status === 'verified' ? title.text : '');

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
  filter: given,
  title,
  empty,
  lead,
  leading = 0,
  query = '',
  byTitle = false,
}: AttentionGroupProps) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  // the same object while its values are the same (the effects below load again only when they change)
  const { owner, after } = given;
  const filter = useMemo(() => ({ owner, after }), [owner, after]);
  const group = useStore((store) => attentionGroup(store.attention, org, category, filter), app.store);
  // the task rows the list works on: every loaded entry
  const wantedKey = group.ids.join(' ');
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

  const headingId = `attention-group-${category}`;
  return (
    <section
      className="flex flex-col gap-2"
      aria-labelledby={headingId}
      data-testid={`attention.group.${category}`}
      data-total={group.ids.length}
    >
      <h2 id={headingId} className="font-semibold">
        {title}
      </h2>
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
      {/* the shared windowed list, newest first as the hub orders it; it reads the hub's next page when the reader comes
          near its end */}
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
    </section>
  );
}
