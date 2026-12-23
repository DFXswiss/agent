// The timeline of a topic (ADR-906 sections 5 and 10; work package WM-22): the view `timeline` of the topic shell,
// route `/o/:org/topics/:topic/timeline`. The hub computes it (`core/work/timeline.ts`): the epics of the topic by
// rank, each with its span - its own dates, else the span of its children -, the `blocks` links between them with
// `late`, and the topic's figures for the window. The page shows them as a calm page (ADR-796):
//
// - **Summary** - the hub's three figures: the open epics, the tasks due in the period and the late dependencies.
// - **Zoom and period** - weeks, months or quarters (`?zoom=`), and the period the page shows (`?from=`); the page
//   pages through time by whole periods ("Earlier", "Today", "Later") instead of scrolling sideways (C12). "Today" is
//   the hub's reader's day: a read without a period gets the hub's 91 days from it.
// - **The rows** - the first ten epics (C3), each with its key and title as the link to the task, its dates in words
//   and its bar; an epic with children opens its first ten children below it, and "Show all" leads to the full list
//   (`TimelineAllScreen.tsx`, `/timeline/all`, also with `?parent=`). A row without dates says so and has no bar; a bar
//   outside the period says on which side it lies. The hub's overdue state marks a bar and names it in words.
// - **Arrows** - each `blocks` link of a page from the end of the blocking bar to the start of the blocked one, a late
//   one in the colour of a danger; each row also says its dependencies in words (its bar's description), so no arrow is
//   the only way to know one.
// - **Editing** (a writer of the task's workgroup, a task with its own dates): the shared drag and drop of WM-06
//   (`ui/work/DragDrop.tsx`) - the handle at the start of a bar moves the bar, the one at its end moves the due date,
//   by pointer, touch and keyboard (Space lifts, the arrows go day by day, Space or Enter drops, Escape puts it back).
//   The bar holds its drop place with the pending mark until the hub answered, then shows the hub's state: the
//   timeline read again, or its old place with the refusal in words. A span the hub derives from the children is no
//   date of the epic and has no handle; its dates are changed on its children.
//
// The view belongs to work management, as the shell (`WORK_ROUTE`); with the switch off the address is no page.
import {
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { formatNumber, type Locale } from '../../../core/i18n';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../core/tasks/send';
import { selectRowsOf } from '../../../core/work/children';
import { addDays, dayNumber, daysBetween, formatDay, formatMonth, isDay, weekday } from '../../../core/work/days';
import { placeOf, refusalOf } from '../../../core/work/dnd';
import { taskWords } from '../../../core/work/label';
import type { WorkRow } from '../../../core/work/naming';
import {
  DEFAULT_ZOOM,
  isZoom,
  loadTimeline,
  movedDates,
  ownDates,
  type Span,
  TIMELINE_SHOWN,
  type TimelineLink,
  type TimelinePage,
  windowOf,
  writeDates,
  type Zoom,
  ZOOMS,
} from '../../../core/work/timeline';
import { Page, PageHead } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ToggleGroup } from '../../responsive/ToggleGroup';
import { useAppEnv } from '../../shell/context';
import {
  Announcer,
  type DragDrop,
  DragHandle,
  DROP_OVER,
  dropZone,
  PendingMark,
  Refusal,
  refusalText,
  useDragDrop,
} from '../../work/DragDrop';
import { useReader } from '../../work/hooks';
import { Progress } from '../../work/Progress';
import { TaskKey } from '../../work/TaskName';
import { RowTypeIcon } from '../../work/TicketParts';
import { useOrgView, useTitle, useTitles } from '../tasks/hooks';
import { useTopicView } from '../topics/context';
import { HubError } from '../../../core/net/signedFetch';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/timeline';
import '../../../core/i18n/lazy/work';

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** What a page of the timeline is: being read (with the answer before, kept while a read runs), read - with the request
 *  it answers (`asked`, the period or `''` for none) -, or failed. */
export type Read =
  | { readonly status: 'loading'; readonly page: TimelinePage | null }
  | { readonly status: 'ready'; readonly page: TimelinePage; readonly asked: string }
  | { readonly status: 'error'; readonly code: string; readonly page: TimelinePage | null };

/** The request of a read for a period (`''`: the hub's window of the reader's day). */
const askedOf = (from: string | null, to: string | null): string => (from === null ? '' : `${from} ${to}`);

/** The two handles of a bar: the start (moves the whole bar) and the due date (moves the end). */
export type Mode = 'move' | 'due';

/** The item of a handle in the shared drag and drop: the task and the handle. */
export const itemOf = (task: string, mode: Mode): string => `${task} ${mode}`;
/** The task and the handle of an item. */
export const partsOf = (item: string): { readonly task: string; readonly mode: Mode } => {
  const [task = '', mode = 'move'] = item.split(' ');
  return { task, mode: mode === 'due' ? 'due' : 'move' };
};

/** The span of a row as the page shows it: the hub's, or its drop place while its move waits for the hub. */
export function shownSpan(span: Span | null, task: string, drag: DragDrop['state']): Span | null {
  if (span === null || span.fromChildren) return span;
  for (const mode of ['move', 'due'] as const) {
    const item = itemOf(task, mode);
    const home = mode === 'move' ? span.start : span.due;
    const to = placeOf(drag, item, home);
    if (to === home) continue;
    if (mode === 'due') return { ...span, due: to };
    const days = daysBetween(span.start, to);
    return { ...span, start: to, due: addDays(span.due, days) };
  }
  return span;
}

/** Where a span lies in a window: its bar's left edge and width as shares of the window, or the side it lies on. */
export type Placed =
  | {
      readonly kind: 'bar';
      readonly left: number;
      readonly width: number;
      readonly startIn: boolean;
      readonly dueIn: boolean;
    }
  | { readonly kind: 'before' }
  | { readonly kind: 'after' };

export function placeSpan(span: Span, window: { readonly from: string; readonly to: string }): Placed {
  const length = daysBetween(window.from, window.to) + 1;
  if (dayNumber(span.due) < dayNumber(window.from)) return { kind: 'before' };
  if (dayNumber(span.start) > dayNumber(window.to)) return { kind: 'after' };
  const start = Math.max(0, daysBetween(window.from, span.start));
  const end = Math.min(length, daysBetween(window.from, span.due) + 1);
  return {
    kind: 'bar',
    left: start / length,
    width: (end - start) / length,
    startIn: dayNumber(span.start) >= dayNumber(window.from),
    dueIn: dayNumber(span.due) <= dayNumber(window.to),
  };
}

/** The marks of the axis: the Mondays of a week or month view, the first days of the months of a quarter view. */
export function ticksOf(
  window: { readonly from: string; readonly to: string },
  zoom: Zoom,
): readonly { readonly day: string; readonly share: number }[] {
  const length = daysBetween(window.from, window.to) + 1;
  const found: { day: string; share: number }[] = [];
  for (let at = 0; at < length; at += 1) {
    const day = addDays(window.from, at);
    const mark = zoom === 'quarter' ? day.endsWith('-01') : weekday(day) === 0;
    if (mark) found.push({ day, share: at / length });
  }
  return found;
}

/** A span in words: "Dec 1, 2026 to Dec 9, 2026", one day once. */
export function spanWords(t: Translate, span: Span, locale: Locale): string {
  return span.start === span.due
    ? formatDay(span.start, locale)
    : t('timeline.span', { start: formatDay(span.start, locale), due: formatDay(span.due, locale) });
}

/** The links of a page by task: those it blocks and those that block it. */
function linksBy(links: readonly TimelineLink[]): ReadonlyMap<string, readonly TimelineLink[]> {
  const found = new Map<string, TimelineLink[]>();
  for (const link of links) {
    for (const task of [link.from, link.to]) found.set(task, [...(found.get(task) ?? []), link]);
  }
  return found;
}

/** The pages of a topic's timeline that are shown (the epics, and each open epic's children): each read again after a
 *  write, so a move resolves once every page shows the hub's state. */
type Reloads = Map<string, () => Promise<void>>;
/** The page's one map of the pages shown (a ref the page holds from its first render). */
type ReloadsRef = { readonly current: Reloads };

/** One page of the timeline (`parent` null: the epics), read at every visit and again after each write. */
function useTimelinePage(
  org: string,
  topic: string,
  window: { readonly from: string; readonly to: string } | null,
  parent: string | null,
  reloads: ReloadsRef,
): {
  readonly read: Read;
  readonly reload: () => Promise<void>;
  /** The answer of the request the page makes now (not one of a period it showed before), null while there is none. */
  readonly current: TimelinePage | null;
} {
  const { app } = useAppEnv();
  const [read, setRead] = useState<Read>({ status: 'loading', page: null });
  // the ticket of the newest read: an answer writes only while its read is still the newest one of this page (a read of
  // another period, a read again after a move, or the page gone take a new ticket), so an older read answered after a
  // newer one is dropped
  const newest = useRef(0);
  const from = window?.from ?? null;
  const to = window?.to ?? null;
  const reload = useCallback(async () => {
    newest.current += 1;
    const ticket = newest.current;
    setRead((was) => ({ status: 'loading', page: was.page }));
    try {
      const page = await loadTimeline(app.tasks, org, topic, {
        window: from === null || to === null ? null : { from, to },
        parent,
        limit: TIMELINE_SHOWN,
      });
      if (ticket === newest.current) setRead({ status: 'ready', page, asked: askedOf(from, to) });
    } catch (failure) {
      if (ticket === newest.current) {
        setRead((was) => ({ status: 'error', code: sendErrorCode(failure), page: was.page }));
      }
    }
  }, [app, org, topic, from, to, parent]);
  useEffect(() => {
    const key = parent ?? '';
    const registry = reloads.current;
    const tickets = newest;
    registry.set(key, reload);
    void reload();
    return () => {
      // the reads of this request write nothing more
      tickets.current += 1;
      registry.delete(key);
    };
  }, [reload, parent, reloads]);
  // right after the period changed the answer of the period before is still read (its read starts in an effect)
  const current = read.status === 'ready' && read.asked === askedOf(from, to) ? read.page : null;
  return { read, reload, current };
}

/** The timeline of the open topic: one page per organization and topic. The topic shell already starts anew for
 *  another organization or topic (`TopicShell`); this key is a second guard that does not rely on it, so a page of
 *  another topic starts fresh (its reads, its open epics, a move on its way and the reader's day) and the reads of the
 *  page before write nothing more (`useTimelinePage`). */
export function TimelineScreen() {
  const { org, topic } = useTopicView();
  return <TopicTimeline key={`${org} ${topic}`} />;
}

function TopicTimeline() {
  const { org, topic, name } = useTopicView();
  const { t } = useI18n();
  const [params, setParams] = useSearchParams();
  const zoom: Zoom = isZoom(params.get('zoom')) ? (params.get('zoom') as Zoom) : DEFAULT_ZOOM;
  const fromParam = params.get('from');
  const from = isDay(fromParam) ? fromParam : null;
  const window = from === null ? null : windowOf(from, zoom);
  const reloads = useRef<Reloads>(new Map());
  const epics = useTimelinePage(org, topic, window, null, reloads);
  const page = epics.read.page;
  // the reader's day, as the hub answers it to a read without a period (module comment): the start of its window
  // (kept while a later period is shown; adjusted while rendering, React's pattern for state derived from a read)
  const [today, setToday] = useState<string | null>(null);
  const answeredToday = from === null && epics.current !== null ? epics.current.window.from : null;
  if (answeredToday !== null && answeredToday !== today) setToday(answeredToday);
  // a zoom other than the hub's default without a period: once the hub named the reader's day, its window of that zoom
  useEffect(() => {
    if (answeredToday !== null && zoom !== DEFAULT_ZOOM) {
      const next = new URLSearchParams(params);
      next.set('from', answeredToday);
      setParams(next, { replace: true });
    }
  }, [answeredToday, zoom, params, setParams]);
  const shown = page?.window ?? null;
  const setPeriod = (zoomTo: Zoom, start: string | null) => {
    const next = new URLSearchParams(params);
    if (zoomTo === DEFAULT_ZOOM) next.delete('zoom');
    else next.set('zoom', zoomTo);
    if (start === null) next.delete('from');
    else next.set('from', start);
    setParams(next);
  };
  const read = {
    answer: page,
    error: epics.read.status === 'error' ? epics.read.code : null,
    reload: () => void epics.reload(),
  };
  return (
    <Page
      head={<PageHead title={t('timeline.title', { topic: name })} testId="timeline.head" />}
      testId="timeline"
      data={{ 'data-read': String(epics.current !== null), 'data-zoom': zoom }}
    >
      {page === null ? (
        <ReadState read={read} failed="timeline.failed" loading="timeline.loading" testId="timeline.read" />
      ) : (
        <>
          <StaleFailure read={read} failed="timeline.failed" loading="timeline.loading" testId="timeline.stale" />
          <Summary page={page} />
          <Period
            zoom={zoom}
            window={shown!}
            onZoom={(next) => setPeriod(next, shown!.from)}
            onEarlier={() => setPeriod(zoom, addDays(shown!.from, -daysBetween(shown!.from, shown!.to) - 1))}
            onToday={() => setPeriod(zoom, null)}
            onLater={() => setPeriod(zoom, addDays(shown!.to, 1))}
          />
          <TimelineChart
            org={org}
            topic={topic}
            page={page}
            zoom={zoom}
            today={today}
            reloads={reloads}
            window={shown!}
            requested={window}
          />
        </>
      )}
    </Page>
  );
}

/** The hub's three figures of the topic (module comment). */
function Summary({ page }: { readonly page: TimelinePage }) {
  const { t, locale } = useI18n();
  const items: readonly [string, number, string][] = [
    ['epics', page.summary.epicsOpen, 'timeline.summary.epics'],
    ['due', page.summary.dueInWindow, 'timeline.summary.due'],
    ['late', page.summary.lateLinks, 'timeline.summary.late'],
  ];
  return (
    <dl className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-3" data-testid="timeline.summary">
      {items.map(([id, value, key]) => (
        <div
          key={id}
          className="flex min-w-0 flex-col rounded border border-theme-border bg-theme-surface px-4 py-2"
          data-testid={`timeline.summary.${id}`}
        >
          <dt className="text-xs text-theme-text-muted">{t(key)}</dt>
          <dd className="text-xl font-semibold tabular-nums text-theme-text">{formatNumber(value, locale)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The zoom and the period with "Earlier", "Today" and "Later" (module comment). */
function Period({
  zoom,
  window,
  onZoom,
  onEarlier,
  onToday,
  onLater,
}: {
  readonly zoom: Zoom;
  readonly window: { readonly from: string; readonly to: string };
  readonly onZoom: (zoom: Zoom) => void;
  readonly onEarlier: () => void;
  readonly onToday: () => void;
  readonly onLater: () => void;
}) {
  const { t, locale } = useI18n();
  const button =
    'inline-flex min-h-11 items-center rounded border border-theme-border px-4 text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-9';
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2" data-testid="timeline.period">
      <ToggleGroup
        value={zoom}
        values={ZOOMS}
        label={t('timeline.zoom.label')}
        text={(value) => t(`timeline.zoom.${value}`)}
        onChange={onZoom}
        testId="timeline.zoom"
      />
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <button type="button" className={button} onClick={onEarlier} data-testid="timeline.earlier">
          {t('timeline.earlier')}
        </button>
        <button type="button" className={button} onClick={onToday} data-testid="timeline.today">
          {t('timeline.today')}
        </button>
        <button type="button" className={button} onClick={onLater} data-testid="timeline.later">
          {t('timeline.later')}
        </button>
      </div>
      <p className="text-sm text-theme-text-muted" role="status" data-testid="timeline.window">
        {t('timeline.window', { from: formatDay(window.from, locale), to: formatDay(window.to, locale) })}
      </p>
    </div>
  );
}

/** The inset of the bars inside their track: room for the handles beside a bar's ends (no sideways scroll, C12). */
const TRACK_INSET = 'px-11';

/** The axis above the bars: the marks of the period (`ticksOf`), every second one unnamed on a phone. */
function Axis({
  window,
  zoom,
  today,
}: {
  readonly window: { readonly from: string; readonly to: string };
  readonly zoom: Zoom;
  readonly today: string | null;
}) {
  const { t, locale } = useI18n();
  const ticks = ticksOf(window, zoom);
  const length = daysBetween(window.from, window.to) + 1;
  const todayShare =
    today !== null && dayNumber(today) >= dayNumber(window.from) && dayNumber(today) <= dayNumber(window.to)
      ? daysBetween(window.from, today) / length
      : null;
  return (
    <div className={TRACK_INSET} aria-hidden="true" data-testid="timeline.axis">
      <div className="relative h-6 border-b border-theme-border text-xs text-theme-text-muted">
        {ticks.map((tick, at) => (
          // every mark is drawn; its name stands where there is room for it: every second Monday of a month view, every
          // second mark of the other views on a phone (the period above names the years of a quarter view's months)
          <span
            key={tick.day}
            className="absolute top-0 h-full whitespace-nowrap"
            style={{ left: `${tick.share * 100}%` }}
            data-testid="timeline.axis.tick"
          >
            {/* the mark: a short line below the names, so no line crosses the name of the mark beside it */}
            <span className="absolute bottom-0 left-0 h-2 border-l border-theme-border" />
            {(zoom !== 'month' || at % 2 === 0) && (
              <span
                className={`absolute left-0 top-0 pl-1 ${at % 2 === 1 ? 'hidden md:inline' : ''}`}
                data-testid="timeline.axis.name"
              >
                {zoom === 'quarter' ? formatMonth(tick.day, locale, 'short') : formatDay(tick.day, locale, 'short')}
              </span>
            )}
          </span>
        ))}
        {todayShare !== null && (
          <span
            className="absolute bottom-0 h-2 border-l-2 border-theme-accent-border-strong"
            style={{ left: `${todayShare * 100}%` }}
            title={t('timeline.today')}
            data-testid="timeline.axis.today"
          />
        )}
      </div>
    </div>
  );
}

/** The chart: the axis, the rows of the epics with their open children, the arrows and the shared drag and drop. */
function TimelineChart({
  org,
  topic,
  page,
  zoom,
  today,
  reloads,
  window,
  requested,
}: {
  readonly org: string;
  readonly topic: string;
  readonly page: TimelinePage;
  readonly zoom: Zoom;
  readonly today: string | null;
  readonly reloads: ReloadsRef;
  readonly window: { readonly from: string; readonly to: string };
  readonly requested: { readonly from: string; readonly to: string } | null;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const chart = useRef<HTMLDivElement>(null);
  const targets = useMemo(() => {
    const length = daysBetween(window.from, window.to) + 1;
    return Array.from({ length }, (_, at) => addDays(window.from, at));
  }, [window.from, window.to]);
  const words = (task: string): string => {
    const state = app.store.getState();
    const row = state.tasks.tasks[task];
    return row === undefined ? t('tasks.title.loading') : taskWords(state, row, t('tasks.title.loading'));
  };
  const itemName = (item: string): string => {
    const { task, mode } = partsOf(item);
    return t(mode === 'due' ? 'timeline.item.due' : 'timeline.item.move', { task: words(task) });
  };
  const drag = useDragDrop({
    targets,
    itemName,
    targetName: (day) => formatDay(day, locale),
    place: `timeline ${org} ${topic}`,
    onMove: async (item, to) => {
      const { task, mode } = partsOf(item);
      const row = app.store.getState().tasks.tasks[task];
      if (row === undefined) throw new HubError('not_found', 404);
      const own = ownDates(row);
      const fields = mode === 'due' ? { due_date: to } : movedDates(row, daysBetween(own.start ?? own.due ?? to, to));
      await writeDates(app.tasks, row, fields);
      // every shown page read again: the hub computes the spans and the links anew (module comment)
      await Promise.all([...reloads.current.values()].map((reload) => reload()));
    },
    words: {
      pending: (item, to) => t('timeline.dnd.pending', { item: itemName(item), day: formatDay(to, locale) }),
      accepted: (item, to) => t('timeline.dnd.accepted', { item: itemName(item), day: formatDay(to, locale) }),
    },
    refusal: {
      of: (failure) =>
        failure instanceof HubError && failure.code === 'request_invalid'
          ? { reason: 'order', conditions: [] }
          : refusalOf(failure),
      text: (reason, conditions, item, to) =>
        reason === 'order'
          ? t('timeline.refused.order', { item: itemName(item), day: formatDay(to, locale) })
          : refusalText(t, reason, conditions, itemName(item), formatDay(to, locale)),
    },
    focusFallback: () => chart.current,
  });
  const [version, setVersion] = useState(0);
  // a change of the rows (a read, an epic opened or closed) measures the arrows again
  const onLayout = useCallback(() => setVersion((value) => value + 1), []);
  return (
    <section
      ref={chart}
      tabIndex={-1}
      className="relative flex min-w-0 flex-col gap-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus"
      aria-label={t('timeline.chart.label')}
      data-testid="timeline.chart"
    >
      <div className="hidden md:grid md:grid-cols-[minmax(12rem,18rem)_minmax(0,1fr)] md:gap-x-4">
        <span className="text-xs font-medium text-theme-text-muted">{t('timeline.column.task')}</span>
        <Axis window={window} zoom={zoom} today={today} />
      </div>
      <div className="md:hidden">
        <Axis window={window} zoom={zoom} today={today} />
      </div>
      {page.ids.length === 0 ? (
        <p className="text-sm text-theme-text-muted" data-testid="timeline.empty">
          {t('timeline.empty')}
        </p>
      ) : (
        <Rows
          org={org}
          topic={topic}
          page={page}
          window={window}
          drag={drag}
          reloads={reloads}
          requested={requested}
          depth={0}
          onLayout={onLayout}
        />
      )}
      <Arrows chart={chart} version={version} moving={drag.state} />
      <Refusal drag={drag} testId="timeline.refused" />
      <Announcer drag={drag} testId="timeline.live" />
      {page.total > page.ids.length && (
        <Link
          className="inline-flex min-h-11 items-center self-start text-theme-accent-text underline"
          to={`/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/timeline/all`}
          data-testid="timeline.all"
        >
          {t('timeline.all', { count: formatNumber(page.total, locale) })}
        </Link>
      )}
    </section>
  );
}

/** The rows of a page (the epics, or the children of an open epic). */
function Rows({
  org,
  topic,
  page,
  window,
  drag,
  reloads,
  requested,
  depth,
  onLayout,
}: {
  readonly org: string;
  readonly topic: string;
  readonly page: TimelinePage;
  readonly window: { readonly from: string; readonly to: string };
  readonly drag: DragDrop;
  readonly reloads: ReloadsRef;
  readonly requested: { readonly from: string; readonly to: string } | null;
  readonly depth: number;
  readonly onLayout: () => void;
}) {
  const { app } = useAppEnv();
  const rows = useStore(
    useMemo(() => selectRowsOf(page.ids), [page.ids]),
    app.store,
  );
  useTitles(rows);
  const links = useMemo(() => linksBy(page.links), [page.links]);
  useLayoutEffect(onLayout, [onLayout, page, rows]);
  return (
    <>
      {/* the links of this page, which the arrows draw between the bars they find (`Arrows`) */}
      <div hidden data-testid="timeline.links">
        {page.links.map((link) => (
          <span key={link.id} data-link={`${link.id} ${link.from} ${link.to} ${link.late ? 'late' : ''}`} />
        ))}
      </div>
      <ol
        className={`flex min-w-0 flex-col divide-y divide-theme-border ${depth > 0 ? 'border-l-2 border-theme-border pl-3 md:pl-4' : ''}`}
        data-testid={depth === 0 ? 'timeline.rows' : 'timeline.children'}
      >
        {rows.map((row) => (
          <li key={row.task_id} className="flex min-w-0 flex-col" data-testid="timeline.row" data-task={row.task_id}>
            <RowView
              row={row}
              span={page.spans[row.task_id] ?? null}
              window={window}
              drag={drag}
              links={links.get(row.task_id) ?? []}
              children={
                depth === 0 ? (
                  <ChildRows
                    org={org}
                    topic={topic}
                    epic={row}
                    window={window}
                    drag={drag}
                    reloads={reloads}
                    requested={requested}
                    onLayout={onLayout}
                  />
                ) : null
              }
            />
          </li>
        ))}
      </ol>
    </>
  );
}

/** The dependencies of a row in words: what it blocks and what blocks it, a late one named as late. */
function dependencyWords(t: Translate, task: string, links: readonly TimelineLink[], words: (task: string) => string) {
  return links
    .map((link) =>
      link.from === task
        ? t(link.late ? 'timeline.links.blocks-late' : 'timeline.links.blocks', { task: words(link.to) })
        : t(link.late ? 'timeline.links.blocked-late' : 'timeline.links.blocked', { task: words(link.from) }),
    )
    .join(' ');
}

/** One row: the task with its dates in words, its bar with the handles, and below an epic its open children. */
function RowView({
  row,
  span,
  window,
  drag,
  links,
  children,
}: {
  readonly row: TaskRow;
  readonly span: Span | null;
  readonly window: { readonly from: string; readonly to: string };
  readonly drag: DragDrop;
  readonly links: readonly TimelineLink[];
  readonly children: ReactNode;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const title = useTitle(row);
  const reader = useReader(row.task_id);
  const overdue = reader.status === 'ready' && reader.reader.overdue === true;
  const { state, userId } = useOrgView(row.org_id);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const shown = shownSpan(span, row.task_id, drag.state);
  const pending = drag.state.phase === 'pending' && partsOf(drag.state.item).task === row.task_id;
  const late = links.some((link) => link.late);
  const words = (task: string): string => {
    const found = app.store.getState().tasks.tasks[task];
    return found === undefined ? t('tasks.title.loading') : taskWords(app.store.getState(), found, '');
  };
  const description = dependencyWords(t, row.task_id, links, words);
  const descriptionId = `timeline-links-${row.task_id}`;
  return (
    <>
      <div className="grid min-w-0 grid-cols-1 gap-x-4 gap-y-1 py-2 md:grid-cols-[minmax(12rem,18rem)_minmax(0,1fr)] md:items-center">
        <div className="flex min-w-0 flex-col">
          <span className="flex min-w-0 items-center gap-2">
            <RowTypeIcon row={row as WorkRow} testId="timeline.row.type" />
            <Link
              // a touch target of 44 px (the row's text stays one inline run: the key and the title as one name)
              className="flex min-h-11 min-w-0 items-center text-theme-accent-text underline [overflow-wrap:anywhere] md:min-h-9"
              to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`}
              aria-describedby={description === '' ? undefined : descriptionId}
              data-testid="timeline.row.link"
            >
              <span className="min-w-0">
                <TaskKey row={row} />
                {title.status === 'verified' ? title.text : t('tasks.title.loading')}
              </span>
            </Link>
          </span>
          <span className="flex min-w-0 flex-wrap items-center gap-2 text-xs text-theme-text-muted">
            <span data-testid="timeline.row.dates">
              {shown === null
                ? t('timeline.row.no-dates')
                : shown.fromChildren
                  ? t('timeline.row.from-children', { span: spanWords(t, shown, locale) })
                  : spanWords(t, shown, locale)}
            </span>
            {overdue && (
              <span className="font-medium text-theme-danger-text" data-testid="timeline.row.overdue">
                {t('timeline.row.overdue')}
              </span>
            )}
            {late && (
              <span className="font-medium text-theme-danger-text" data-testid="timeline.row.late">
                {t('timeline.row.late')}
              </span>
            )}
            {pending && <PendingMark testId="timeline.row.pending" />}
          </span>
          {/* the hub's progress of the children (the shared part of WM-06; nothing for a task without children) */}
          <Progress task={row.task_id} testId="timeline.row.progress" />
          {description !== '' && (
            // on a phone, where the bars stand below the names and an arrow would cross them, the words are shown
            <span
              id={descriptionId}
              className="text-xs text-theme-text-muted md:sr-only"
              data-testid="timeline.row.links"
            >
              {description}
            </span>
          )}
        </div>
        <Track
          task={row.task_id}
          span={shown}
          home={span}
          window={window}
          drag={drag}
          overdue={overdue}
          writer={writer}
        />
      </div>
      {children}
    </>
  );
}

/** The track of a row: the bar inside the period, or the side it lies on, with the handles of a writer. */
function Track({
  task,
  span,
  home,
  window,
  drag,
  overdue,
  writer,
}: {
  readonly task: string;
  readonly span: Span | null;
  /** The hub's span, the place the handles start from. */
  readonly home: Span | null;
  readonly window: { readonly from: string; readonly to: string };
  readonly drag: DragDrop;
  readonly overdue: boolean;
  readonly writer: boolean;
}) {
  const { t } = useI18n();
  const lifted = drag.state.phase === 'lifted' && partsOf(drag.state.item).task === task;
  const placed = span === null ? null : placeSpan(span, window);
  const editable = writer && home !== null && !home.fromChildren;
  const bar =
    span !== null && span.fromChildren
      ? 'border border-dashed border-theme-accent-border bg-theme-accent-surface'
      : 'border border-theme-accent-border-strong bg-theme-accent-surface-heavy';
  return (
    <div className={`relative min-h-11 ${TRACK_INSET}`} data-testid="timeline.track">
      <div className="relative h-11">
        {lifted && (
          // the days of the period as drop targets while a handle of this row is lifted (`dropZone`)
          <div className="absolute inset-0 z-10 flex" aria-hidden="true">
            {drag.options.targets.map((day) => (
              <span key={day} className={`h-full flex-1 ${DROP_OVER}`} {...dropZone(drag, day)} />
            ))}
          </div>
        )}
        {placed?.kind === 'bar' && (
          <span
            className={`absolute top-2 h-7 rounded ${bar} ${overdue ? 'outline outline-2 outline-theme-danger-border-strong' : ''}`}
            style={{ left: `${placed.left * 100}%`, width: `max(${placed.width * 100}%, 4px)` }}
            aria-hidden="true"
            data-testid="timeline.bar"
            data-bar={task}
            data-from-children={span!.fromChildren}
          />
        )}
        {placed?.kind === 'before' && (
          <span className="absolute left-0 top-3 text-xs text-theme-text-muted" data-testid="timeline.row.before">
            {t('timeline.row.before')}
          </span>
        )}
        {placed?.kind === 'after' && (
          <span className="absolute right-0 top-3 text-xs text-theme-text-muted" data-testid="timeline.row.after">
            {t('timeline.row.after')}
          </span>
        )}
        {editable && placed?.kind === 'bar' && placed.startIn && (
          <span
            className="absolute top-0 z-20 -translate-x-full"
            style={{ left: `${placed.left * 100}%` }}
            data-testid="timeline.handle.move"
          >
            <DragHandle drag={drag} item={itemOf(task, 'move')} from={home.start} testId="timeline.move" />
          </span>
        )}
        {editable && placed?.kind === 'bar' && placed.dueIn && (
          <span
            className="absolute top-0 z-20"
            style={{ left: `${(placed.left + placed.width) * 100}%` }}
            data-testid="timeline.handle.due"
          >
            <DragHandle drag={drag} item={itemOf(task, 'due')} from={home.due} testId="timeline.due" />
          </span>
        )}
      </div>
    </div>
  );
}

/** The children of an epic on the timeline: closed by default (C6), opened on request, its first ten. */
function ChildRows({
  org,
  topic,
  epic,
  window,
  drag,
  reloads,
  requested,
  onLayout,
}: {
  readonly org: string;
  readonly topic: string;
  readonly epic: TaskRow;
  readonly window: { readonly from: string; readonly to: string };
  readonly drag: DragDrop;
  readonly reloads: ReloadsRef;
  readonly requested: { readonly from: string; readonly to: string } | null;
  readonly onLayout: () => void;
}) {
  const { t, locale } = useI18n();
  const reader = useReader(epic.task_id);
  const total = reader.status === 'ready' ? (reader.reader.children?.total ?? 0) : 0;
  const [open, setOpen] = useState(false);
  useLayoutEffect(onLayout, [onLayout, open]);
  if (total === 0) return null;
  return (
    <div className="flex min-w-0 flex-col gap-1 pb-2" data-testid="timeline.row.children">
      <button
        type="button"
        className="inline-flex min-h-11 items-center self-start rounded px-2 text-sm text-theme-accent-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-9"
        aria-expanded={open}
        onClick={() => setOpen((was) => !was)}
        data-testid="timeline.row.toggle"
      >
        {t(open ? 'timeline.children.hide' : 'timeline.children.show', { count: formatNumber(total, locale) })}
      </button>
      {open && (
        <ChildPage
          org={org}
          topic={topic}
          epic={epic}
          window={window}
          drag={drag}
          reloads={reloads}
          requested={requested}
          onLayout={onLayout}
        />
      )}
    </div>
  );
}

function ChildPage({
  org,
  topic,
  epic,
  window,
  drag,
  reloads,
  requested,
  onLayout,
}: {
  readonly org: string;
  readonly topic: string;
  readonly epic: TaskRow;
  readonly window: { readonly from: string; readonly to: string };
  readonly drag: DragDrop;
  readonly reloads: ReloadsRef;
  readonly requested: { readonly from: string; readonly to: string } | null;
  readonly onLayout: () => void;
}) {
  const { t, locale } = useI18n();
  // the children of the period the page shows (the hub's window of the epics' read)
  const { read, reload } = useTimelinePage(org, topic, requested ?? window, epic.task_id, reloads);
  const page = read.page;
  if (page === null) {
    return (
      <ReadState
        read={{ answer: null, error: read.status === 'error' ? read.code : null, reload: () => void reload() }}
        failed="timeline.children.failed"
        loading="timeline.children.loading"
        testId="timeline.children.read"
      />
    );
  }
  return (
    <>
      <Rows
        org={org}
        topic={topic}
        page={page}
        window={window}
        drag={drag}
        reloads={reloads}
        requested={requested}
        depth={1}
        onLayout={onLayout}
      />
      {page.total > page.ids.length && (
        <Link
          className="inline-flex min-h-11 items-center self-start text-sm text-theme-accent-text underline"
          to={`/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/timeline/all?parent=${encodeURIComponent(epic.task_id)}`}
          data-testid="timeline.children.all"
        >
          {t('timeline.children.all', { count: formatNumber(page.total, locale) })}
        </Link>
      )}
    </>
  );
}

/** One arrow: from the end of the blocking bar to the start of the blocked one, in the chart's pixels. */
interface Drawn {
  readonly id: string;
  readonly late: boolean;
  readonly path: string;
  readonly tip: { readonly x: number; readonly y: number };
}

/** The arrows between the bars of a chart as they stand: from the right end of the blocking bar to the left end of the
 *  blocked one, each link once. */
export function measureArrows(node: HTMLElement): {
  readonly width: number;
  readonly height: number;
  readonly arrows: Drawn[];
} {
  const box = node.getBoundingClientRect();
  const bars = new Map<string, DOMRect>();
  node.querySelectorAll<HTMLElement>('[data-bar]').forEach((bar) => {
    bars.set(bar.dataset.bar!, bar.getBoundingClientRect());
  });
  const arrows: Drawn[] = [];
  node.querySelectorAll<HTMLElement>('[data-link]').forEach((link) => {
    const [id = '', from = '', to = '', late = ''] = link.dataset.link!.split(' ');
    const a = bars.get(from);
    const b = bars.get(to);
    if (a === undefined || b === undefined || arrows.some((arrow) => arrow.id === id)) return;
    const x1 = a.right - box.left;
    const y1 = a.top + a.height / 2 - box.top;
    const x2 = b.left - box.left;
    const y2 = b.top + b.height / 2 - box.top;
    const bend = Math.max(x1 + 8, Math.min(x2 - 8, x1 + 16));
    arrows.push({ id, late: late === 'late', path: `M${x1},${y1} H${bend} V${y2} H${x2}`, tip: { x: x2, y: y2 } });
  });
  return { width: box.width, height: box.height, arrows };
}

/**
 * The arrows of the `blocks` links between two bars the chart shows (module comment), measured from the bars where
 * they are drawn - again after every change of the rows and of the chart's size. A link whose bar is not shown (outside
 * the period, a closed epic's child) draws nothing; the row still names it in words.
 */
function Arrows({
  chart,
  version,
  moving,
}: {
  readonly chart: RefObject<HTMLDivElement>;
  readonly version: number;
  /** The state of a move: a bar at its drop place is measured there. */
  readonly moving: DragDrop['state'];
}) {
  const [drawn, setDrawn] = useState<{ readonly width: number; readonly height: number; readonly arrows: Drawn[] }>({
    width: 0,
    height: 0,
    arrows: [],
  });
  // measured in the frame after a change of the rows or of a move, and again whenever the chart's size changes
  useEffect(() => {
    // the chart this component is drawn in holds its element once the effects run
    const node = chart.current!;
    const measure = () => setDrawn(measureArrows(node));
    const frame = requestAnimationFrame(measure);
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [chart, version, moving]);
  if (drawn.arrows.length === 0) return null;
  return (
    <svg
      // from md, where the bars stand beside the names; on a phone each row says its dependencies in words
      className="pointer-events-none absolute left-0 top-0 hidden overflow-visible md:block"
      width={drawn.width}
      height={drawn.height}
      aria-hidden="true"
      data-testid="timeline.arrows"
    >
      {drawn.arrows.map((arrow) => (
        <g
          key={arrow.id}
          className={arrow.late ? 'text-theme-danger-text' : 'text-theme-text-subtle'}
          data-testid="timeline.arrow"
          data-late={arrow.late}
        >
          <path d={arrow.path} fill="none" stroke="currentColor" strokeWidth="1.5" />
          <path d={`M${arrow.tip.x},${arrow.tip.y} l-6,-4 v8 z`} fill="currentColor" stroke="none" />
        </g>
      ))}
    </svg>
  );
}
