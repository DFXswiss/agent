// One list of attention records (06-web.md sections 4.0 and 5.1a: the list of a tile of the start page's overview, the
// situation filter of the task overview): a windowed list paged by the hub. The group loads its first
// page when shown and again after a reconnect (KOR-11); at most `WINDOW` entries are in the DOM (HOT-05): "Show later
// entries" (also when the end of the list becomes visible) moves the window by `STEP`, loading the hub's next page when
// the loaded entries run out, and "Show earlier entries" moves it back. An empty group shows one short line. The titles
// of the shown entries are pulled once the window rests for `TITLES_MS` (during a live burst the streamed `task.meta`
// events bring them; a pull per new entry would cost a request each). Entries that are no task come first (`lead`:
// the subscriptions that need their owner in the list of the tile "Needs a decision").
import { type ReactNode, useEffect, useMemo, useRef, useState } from 'react';
import { loadGroup, loadGroupMore } from '../../../core/attention/load';
import { earlierFrom, groupWindow, laterFrom, selectTaskRows, STEP, windowAt } from '../../../core/attention/view';
import type { OrgState } from '../../../core/log/state';
import { attentionGroup, type GroupFilter, type ListKind } from '../../../core/store/slices/attention';
import { searchMatches } from '../../../core/calm/query';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Locale } from '../../../core/i18n/locale';
import { type Directory, selectTitle, type Title } from '../../../core/tasks/directory';
import { titles } from '../../../core/tasks/list';
import { Overview as CalmOverview } from '../../calm/Overview';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useRowInfo, useTitles } from '../tasks/hooks';
import { AttentionItem } from './AttentionItem';

const LINK = 'min-h-11 self-start py-2 text-sm text-blue-800 underline';

/** The shown entries' titles are pulled after the window rested this long. */
export const TITLES_MS = 500;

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
  /** How many entries `lead` shows: the list is not empty while it shows any. */
  readonly leading?: number;
  /**
   * The list on a landing page (ADR-796 C3): only its first `limit` entries, without a window and without paging, in
   * the overview of the calm building blocks with the link "Show all {n}" to the sub-page `allTo`. `total` is the
   * hub's number of the list's entries where the caller has one; without it the link names the number of entries once
   * the hub delivered them all, and reads "Show all" before that (rule E-58: no number of the client's own).
   */
  readonly limit?: number;
  readonly allTo?: string;
  readonly total?: number | null;
  /** The sub-page (C4): a search over the titles of the loaded entries ('' or absent: none) … */
  readonly query?: string;
  /** … and the loaded entries by title instead of in the hub's order. */
  readonly byTitle?: boolean;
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
}: AttentionGroupProps) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  // the same object while its values are the same (the effects below load again only when they change)
  const { owner, after } = given;
  const filter = useMemo(() => ({ owner, after }), [owner, after]);
  const group = useStore((store) => attentionGroup(store.attention, org, category, filter), app.store);
  // a search or the order by title works on the titles of every loaded entry (sealed: the hub cannot search them)
  const arranging = query.trim() !== '' || byTitle;
  const loadedKey = arranging ? group.ids.join(' ') : '';
  const selectLoaded = useMemo(() => selectTaskRows(loadedKey === '' ? [] : loadedKey.split(' ')), [loadedKey]);
  const loadedRows = useStore(selectLoaded, app.store);
  const known = arranging ? loadedRows : NO_ROWS;
  useTitles(known);
  const info = useRowInfo(known);
  const ids = useMemo(
    () => (arranging ? arrange(group.ids, (id) => titleText(info.get(id)?.title), query, byTitle, locale) : group.ids),
    [arranging, group.ids, info, query, locale, byTitle],
  );
  const [view, setView] = useState<{ start: string | null; from: number }>({ start: null, from: 0 });
  const windowed = groupWindow(ids, view.start, view.from);
  const span = limit === undefined ? windowed : { from: 0, to: Math.min(limit, ids.length) };
  // the window follows its first entry and keeps its place when that entry leaves (state derived during render)
  const want = windowAt(ids, span.from);
  if (limit === undefined && (want.start !== view.start || want.from !== view.from)) setView(want);
  const end = useRef<HTMLLIElement>(null);
  const shownKey = ids.slice(span.from, span.to).join(' ');
  const select = useMemo(() => selectTaskRows(shownKey === '' ? [] : shownKey.split(' ')), [shownKey]);
  const rows = useStore(select, app.store);
  useEffect(() => {
    if (rows.length === 0) return;
    const timer = setTimeout(() => void titles(app.tasks, rows), TITLES_MS);
    return () => clearTimeout(timer);
  }, [app, rows]);
  useEffect(() => {
    void loadGroup(app.tasks, org, category, false, false, filter);
  }, [app, org, category, filter]);
  useLiveReload(app.store, () => void loadGroup(app.tasks, org, category, false, true, filter));
  const more = async () => {
    const loaded = () => attentionGroup(app.store.getState().attention, org, category, filter);
    if (ids.length - span.to < STEP) await loadGroupMore(app.tasks, org, category, filter);
    // searched or ordered by title, the list is arranged again from the store as it is now, so the entries of a page
    // just loaded are part of it and the window moves with the first click
    const state = app.store.getState();
    const title = (id: string) => {
      const row = state.tasks.tasks[id];
      return row === undefined ? '' : titleText(selectTitle(row.wg_id, row.task_id, row.title_event_id)(state));
    };
    const next = arranging ? arrange(loaded().ids, title, query, byTitle, locale) : loaded().ids;
    setView(windowAt(next, laterFrom(next, span.from)));
  };
  const latest = useRef(more);
  useEffect(() => {
    latest.current = more;
  });
  // a landing page shows its first entries only: the later ones are the sub-page's
  const later = limit === undefined && (span.to < ids.length || group.nextBefore !== null);
  useEffect(() => {
    const target = end.current;
    if (!later || target === null || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) void latest.current();
    });
    observer.observe(target);
    return () => observer.disconnect();
  }, [later]);
  const earlier = () => setView(windowAt(ids, earlierFrom(span.from)));

  const headingId = `attention-group-${category}`;
  const list = ids.length > 0 && (
    <ul
      className="flex min-w-0 flex-col"
      data-testid="attention.list"
      aria-busy={group.status === 'loading'}
      {...(limit !== undefined && { 'data-calm-list': '' })}
    >
      {ids.slice(span.from, span.to).map((id) => (
        <AttentionItem key={id} org={org} id={id} state={state} userId={userId} directory={directory} now={now} />
      ))}
      {later && <li ref={end} aria-hidden="true" data-testid="attention.end" />}
    </ul>
  );
  // the number the link "Show all {n}" names: the hub's, or the number of entries once the hub delivered them all
  const count = total ?? (group.nextBefore === null ? group.ids.length + leading : null);
  return (
    <section
      className="flex flex-col gap-2"
      aria-labelledby={headingId}
      data-testid={`attention.group.${category}`}
      data-total={group.ids.length}
      data-from={span.from}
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
      {span.from > 0 && (
        <button type="button" className={LINK} onClick={earlier} data-testid="attention.earlier">
          {t('attention.earlier')}
        </button>
      )}
      {limit === undefined || allTo === undefined ? (
        list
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
          {list}
        </CalmOverview>
      )}
      {later && (
        <button type="button" className={LINK} onClick={() => void more()} data-testid="attention.more">
          {span.to < group.ids.length ? t('attention.later') : t('attention.more')}
        </button>
      )}
    </section>
  );
}
