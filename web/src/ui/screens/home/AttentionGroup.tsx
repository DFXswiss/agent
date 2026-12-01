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
import type { Directory } from '../../../core/tasks/directory';
import { titles } from '../../../core/tasks/list';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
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
}: AttentionGroupProps) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  // the same object while its values are the same (the effects below load again only when they change)
  const { owner, after } = given;
  const filter = useMemo(() => ({ owner, after }), [owner, after]);
  const group = useStore((store) => attentionGroup(store.attention, org, category, filter), app.store);
  const [view, setView] = useState<{ start: string | null; from: number }>({ start: null, from: 0 });
  const span = groupWindow(group.ids, view.start, view.from);
  // the window follows its first entry and keeps its place when that entry leaves (state derived during render)
  const want = windowAt(group.ids, span.from);
  if (want.start !== view.start || want.from !== view.from) setView(want);
  const end = useRef<HTMLLIElement>(null);
  const shownKey = group.ids.slice(span.from, span.to).join(' ');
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
    if (loaded().ids.length - span.to < STEP) await loadGroupMore(app.tasks, org, category, filter);
    const ids = loaded().ids;
    setView(windowAt(ids, laterFrom(ids, span.from)));
  };
  const latest = useRef(more);
  useEffect(() => {
    latest.current = more;
  });
  const later = span.to < group.ids.length || group.nextBefore !== null;
  useEffect(() => {
    const target = end.current;
    if (!later || target === null || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) void latest.current();
    });
    observer.observe(target);
    return () => observer.disconnect();
  }, [later]);
  const earlier = () => setView(windowAt(group.ids, earlierFrom(span.from)));

  const headingId = `attention-group-${category}`;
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
      {span.from > 0 && (
        <button type="button" className={LINK} onClick={earlier} data-testid="attention.earlier">
          {t('attention.earlier')}
        </button>
      )}
      {group.ids.length > 0 && (
        <ul className="flex flex-col" data-testid="attention.list" aria-busy={group.status === 'loading'}>
          {group.ids.slice(span.from, span.to).map((id) => (
            <AttentionItem
              key={id}
              org={org}
              id={id}
              category={category}
              state={state}
              userId={userId}
              directory={directory}
              now={now}
            />
          ))}
          {later && <li ref={end} aria-hidden="true" data-testid="attention.end" />}
        </ul>
      )}
      {later && (
        <button type="button" className={LINK} onClick={() => void more()} data-testid="attention.more">
          {span.to < group.ids.length ? t('attention.later') : t('attention.more')}
        </button>
      )}
    </section>
  );
}
