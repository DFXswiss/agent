// The milestones of an organization (ADR-1049 section 9, a calm page of ADR-796):
//
// - `/o/:org/milestones` (`MilestonesScreen`), the one place of the milestone list, as the prototype's page: the head
//   with "Create", "Every milestone" and the magnifier that opens the filter card (search over the titles shown, the
//   hub's workgroup; closed it takes no height, `calm/FilterCard.tsx`), the hub's counts of the open milestones (open,
//   at risk, overdue) as ring tiles in one card - a tile shows only the milestones of its state (`?state=`, cleared
//   with the filter card's "Reset") -, then the card of the open milestones by target as the hub orders them, at most
//   ten (one read of ten), each with its title, its state in words, its target (relative, the exact time on request),
//   the hub's figures as a sentence and the responsible person; "Show all {n}" with the hub's `counts.live`, or its count of the
//   state a tile chose (C3), the reached and cancelled ones as a line of their own with the hub's `counts.ended`, and
//   "Create" for whoever may create one (section 5).
// - `/o/:org/milestones/all` (`MilestonesAllScreen`), every milestone in the shared sub-page shell: open, of these
//   only those at risk or overdue, or ended (the hub's `state` and `status`, each choice with the hub's count of its
//   list), one workgroup or all (the hub's `wg`) and one task (`?task=`, the way from a task) as filters, read from
//   the hub page by page as it is scrolled, a search over the opened titles and the order by target or by title. The
//   titles are sealed, so the hub cannot order by them: while the order by title is chosen, the page reads the whole
//   list and keeps the hub's order until it holds it, so it never sorts a list it read in part.
// Every value is the hub's; the page reloads it with the data and keeps nothing.
import '../../../core/i18n/lazy/calm';
import { type RefObject, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { SORT_KEY, withAddress } from '../../../core/calm/query';
import { type Listed, listMilestones, milestoneErrorCode } from '../../../core/milestones/api';
import type { Counts } from '../../../core/milestones/model';
import { creatableScopes } from '../../../core/milestones/rights';
import { appendRows } from '../../../core/org/pages';
import type { Directory } from '../../../core/tasks/directory';
import type { FilterDef } from '../../calm/FilterBar';
import { FilterPanel, FilterToggle, useFilterCard } from '../../calm/FilterCard';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../../calm/orders';
import { Card } from '../../calm/Card';
import { OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { RingMark, TONE_RING } from '../../calm/ring';
import { type Tone, TONE_TEXT } from '../../calm/tone';
import { FIELD_CONTROL, FIELD_LABEL, SELECT_FIELD } from '../tasks/TasksFilterCard';
import { TimeLabel } from '../../calm/TimeLabel';
import { type UrlFilters, useQueryParam, useUrlFilters } from '../../calm/useQuery';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import type { RowProps } from '../../lists/WindowedList';
import { knownPersonName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { LoadError } from '../errors/pages';
import { useDirectory, useOrgView } from '../tasks/hooks';
import {
  Failure,
  Loading,
  MilestoneStateLabel,
  milestonePath,
  useFiguresText,
  useMilestoneList,
  useMilestoneName,
} from './parts';
import { Info } from '../../calm/Info';
import { HEAD_LAST_TOOL, PAGE, PageHead } from '../../calm/Page';

/** The open milestones the overview shows: one read of ten (C3). */
export const OVERVIEW_READ = 10;

/** The order the page makes itself, once it holds the whole list. */
const BY_TITLE = 'title';

const MAIN = PAGE;
const LINK = 'inline-flex min-h-11 min-w-0 items-center font-medium text-blue-800 underline [overflow-wrap:anywhere]';
const PRIMARY_LINK = 'inline-flex min-h-11 items-center rounded bg-blue-700 px-4 text-sm font-medium text-white';
/** A quiet tool of the head (the prototype's ghost button). */
const GHOST_LINK =
  'inline-flex min-h-11 items-center rounded px-4 text-sm font-medium text-gray-700 hover:bg-gray-100 ' +
  'hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-10';
/** A way on below the rows of a card. */
const MORE_LINK = 'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8';

/** A milestone of a list with what its row needs from the page. */
interface Row {
  readonly org: string;
  readonly listed: Listed;
  readonly directory: Directory;
}

const rowKey = (row: Row): string => row.listed.milestone.id;
const rowAttributes = (row: Row) => ({
  'data-testid': 'milestones.row',
  'data-milestone': row.listed.milestone.id,
  'data-state': row.listed.milestone.state,
});

/** One milestone: its title as the way to its page, its state, target, figures and responsible person. */
function MilestoneRow({ item }: RowProps<Row>) {
  const { t } = useI18n();
  const name = useMilestoneName();
  const figures = useFiguresText();
  const { milestone, profile } = item.listed;
  const responsible = knownPersonName(t, item.directory, milestone.responsible_id) ?? t('milestone.person.unknown');
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
      <Link className={LINK} to={milestonePath(item.org, milestone.id)} data-testid="milestones.row.link">
        {name(profile)}
      </Link>
      <MilestoneStateLabel milestone={milestone} testId="milestones.row.state" />
      <span className="text-sm text-gray-700">
        <TimeLabel at={Date.parse(milestone.due_at)} testId="milestones.row.due" />
      </span>
      <span className="text-sm text-gray-700" data-testid="milestones.row.figures">
        {figures(milestone.figures)}
      </span>
      <span className="text-sm text-gray-700" data-testid="milestones.row.responsible">
        {t('milestone.responsible.short', { name: responsible })}
      </span>
    </div>
  );
}

/** The org's verified state, the user and the names: what both pages need besides the hub's answer. */
function useOrgPage(org: string) {
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const creatable = state !== null && userId !== null ? creatableScopes(state, userId) : [];
  return { ready: state !== null && userId !== null, directory, creatable, state, userId };
}

/** The keys of the landing page's filters in the address. */
const LANDING_FILTERS: readonly string[] = ['q', 'wg', 'state'];
/** The ones whose fields stand in the filter card; the state is chosen by the tiles, which show it themselves. */
const CARD_FILTERS: readonly string[] = ['q', 'wg'];

/** The states of the tiles (the prototype's `milestoneTiles`) and the ring of each word. */
const TILE_STATES = ['open', 'at_risk', 'overdue'] as const;
type TileState = (typeof TILE_STATES)[number];
const TILE_RING: Readonly<Record<TileState, Tone>> = { open: 'neutral', at_risk: 'warn', overdue: 'bad' };

/** The states of open milestones the hub lists on their own (its `status`). */
const STATUSES = ['at_risk', 'overdue'] as const;
type Status = (typeof STATUSES)[number];
const statusOf = (value: string | null): Status | null => STATUSES.find((status) => status === value) ?? null;

const TILE =
  'grid min-h-11 min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 rounded-lg border border-gray-200 ' +
  'bg-white px-4 py-2 text-left hover:border-gray-400 focus-visible:outline focus-visible:outline-2 ' +
  'focus-visible:outline-blue-700 aria-pressed:border-blue-700 aria-pressed:bg-blue-50 md:min-h-24 md:grid-cols-1 ' +
  'md:grid-rows-[auto_1fr] md:items-stretch md:p-4';

/** The hub's counts of the open milestones as the design's tiles in one card, each with the ring of its word; a tile
 *  shows only the milestones of its state in the list below (a second click or "Clear" shows all again), as the
 *  filter card's state in the address (`?state=`). */
function MilestoneTiles({
  counts,
  selected,
  onSelect,
}: {
  readonly counts: Counts;
  readonly selected: TileState | null;
  readonly onSelect: (state: TileState | null) => void;
}) {
  const { t, locale } = useI18n();
  const value: Readonly<Record<TileState, number>> = {
    open: counts.open,
    at_risk: counts.at_risk,
    overdue: counts.overdue,
  };
  return (
    <Card
      title={t('milestone.title')}
      tools={
        selected === null ? undefined : (
          <button
            type="button"
            className="inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-gray-700 hover:bg-gray-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8"
            onClick={() => onSelect(null)}
            data-testid="milestones.tiles.clear"
          >
            {t('milestone.tiles.clear')}
          </button>
        )
      }
      testId="milestones.tiles"
    >
      <div
        role="group"
        aria-label={t('milestone.tiles.label')}
        className="grid min-w-0 auto-rows-fr grid-cols-[repeat(auto-fit,minmax(140px,1fr))] gap-2 px-4 pb-4 md:grid-cols-[repeat(auto-fit,minmax(180px,1fr))] md:gap-4"
        data-testid="milestones.overview.figures"
      >
        {TILE_STATES.map((state) => {
          const tone: Tone = state !== 'open' && value[state] > 0 ? TILE_RING[state] : 'neutral';
          return (
            <button
              key={state}
              type="button"
              className={TILE}
              aria-pressed={selected === state}
              onClick={() => onSelect(selected === state ? null : state)}
              data-testid={`milestones.overview.figure.${state}`}
            >
              <span className="flex min-w-0 items-start gap-2 text-xs leading-4 text-gray-600 md:min-h-8">
                <RingMark kind={TONE_RING[TILE_RING[state]]} />
                <span className="min-w-0">{t(`milestone.state.${state}`)}</span>
              </span>
              <span
                className={`text-xl font-bold tabular-nums tracking-tight md:self-end md:text-[32px] md:leading-none ${TONE_TEXT[tone]}`}
                data-tone={tone}
              >
                {formatNumber(value[state], locale)}
              </span>
            </button>
          );
        })}
      </div>
    </Card>
  );
}

/** The workgroups of the org the user reads (the choices of the filter "Workgroup"). */
function useReadableWorkgroups(page: ReturnType<typeof useOrgPage>): readonly string[] {
  return useMemo(() => {
    const view = page.state;
    if (view === null || page.userId === null) return [];
    return view.readableScopes(page.userId).flatMap(([scope, id]) => (scope === 'wg' ? [id] : []));
  }, [page.state, page.userId]);
}

/** The filter card of the landing page as the prototype's (`PROTO.filterCard`): the search over the titles shown, the
 *  workgroup (the hub's `wg`), each applies on change, "Reset" only while one is set. The values stand in the
 *  address (`?q=`, `?wg=`). `field` is the search field, which takes the focus when the card opens and after "Reset",
 *  whose button goes. */
function MilestoneFilters({
  page,
  filters,
  field,
}: {
  readonly page: ReturnType<typeof useOrgPage>;
  readonly filters: UrlFilters;
  readonly field: RefObject<HTMLInputElement>;
}) {
  const { t } = useI18n();
  const { q: query = '', wg = '' } = filters.values;
  const onQuery = (value: string | null) => filters.write({ q: value });
  const onWg = (value: string | null) => filters.write({ wg: value });
  const searchId = useId();
  const wgId = useId();
  const workgroups = useReadableWorkgroups(page);
  return (
    <form
      role="search"
      aria-label={t('milestone.filter.card')}
      className="flex min-w-0 flex-wrap items-end gap-4 rounded-lg border border-gray-200 bg-white p-4"
      onSubmit={(event) => event.preventDefault()}
      data-testid="milestones.filters"
    >
      <span className="flex w-full min-w-0 flex-col gap-2 md:w-auto md:flex-[2_1_320px]">
        <label htmlFor={searchId} className={FIELD_LABEL}>
          {t('milestone.all.search')}
        </label>
        <input
          ref={field}
          id={searchId}
          type="search"
          className={FIELD_CONTROL}
          value={query}
          autoComplete="off"
          onChange={(event) => onQuery(event.target.value === '' ? null : event.target.value)}
          data-testid="milestones.filter.search"
        />
      </span>
      <span className={SELECT_FIELD}>
        <label htmlFor={wgId} className={`${FIELD_LABEL} truncate`}>
          {t('milestone.filter.wg')}
        </label>
        <PickerSelect
          id={wgId}
          className={`${FIELD_CONTROL} truncate pr-10`}
          options={[
            { value: '', label: t('calm.filter.all') },
            ...workgroups.map((id) => ({
              value: id,
              label: page.directory.workgroups.get(id) ?? t('milestone.wg.unnamed'),
            })),
          ]}
          value={wg}
          onChange={(next) => onWg(next === '' ? null : next)}
          testId="milestones.filter.wg"
          overlay
        />
      </span>
      {filters.active.length > 0 && (
        <button
          type="button"
          className="inline-flex h-11 flex-none items-center self-end rounded px-4 text-sm font-medium text-gray-700 hover:bg-gray-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:h-10"
          onClick={() => {
            filters.reset();
            field.current!.focus();
          }}
          data-testid="milestones.filter.reset"
        >
          {t('calm.filter.reset')}
        </button>
      )}
    </form>
  );
}

export function MilestonesScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const page = useOrgPage(org);
  const name = useMilestoneName();
  const filters = useUrlFilters(LANDING_FILTERS);
  const card = useFilterCard(filters.active.filter((key) => CARD_FILTERS.includes(key)).length);
  const { q: query = '', wg = '', state: stateValue = '' } = filters.values;
  // the state a tile chose (`?state=`): open shows every open milestone, at risk and overdue only theirs
  const tile: TileState | null = (TILE_STATES as readonly string[]).includes(stateValue)
    ? (stateValue as TileState)
    : null;
  const read = useMilestoneList(org, { state: 'open', limit: OVERVIEW_READ, ...(wg !== '' && { wg }) });
  const rows = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase(locale);
    return (
      (read.value?.items ?? [])
        .map((listed): Row => ({ org, listed, directory: page.directory }))
        // the tile and the search narrow the rows the page holds; the order by target is the hub's
        .filter((row) => tile === null || tile === 'open' || row.listed.milestone.state === tile)
        .filter((row) => needle === '' || name(row.listed.profile).toLocaleLowerCase(locale).includes(needle))
    );
  }, [read.value, org, page.directory, query, tile, name, locale]);
  // the full list opens with the filters of this page, the state of a tile among them; the ended ones are the same list
  // by its state
  const every = (state: string | null = tile) => ({
    pathname: milestonePath(org, undefined, 'all'),
    ...withAddress({ search: '', hash: '' }, { q: query, wg, state }),
  });
  // the hub's number of the list "Show all" opens, and whether it holds more than the rows this page read of it: a
  // state's milestones may stand behind the first ten open ones
  const status = statusOf(tile);
  const counts = read.value?.counts;
  const total = counts === undefined ? 0 : status === null ? counts.live : counts[status];
  const held = (read.value?.items ?? []).filter((listed) => listed.milestone.state === status).length;
  const showAll = total > (status === null ? OVERVIEW_LIMIT : held);
  // a failed read is the shared error page (06-web.md section 12.6): not found and forbidden alike "not available"
  if (read.code !== null) return <LoadError code={read.code} testId="milestones.error" retry={read.reload} />;
  return (
    <main className={MAIN} data-testid="milestones.screen">
      {/* the design's head: the heading, its primary action and "Every milestone" as a quiet tool */}
      <PageHead
        info={
          <Info topic={t('milestone.title')} testId="milestones.info">
            {t('milestone.intro')}
          </Info>
        }
        title={t('milestone.title')}
        filter={<FilterToggle card={card} testId="milestones.filter" />}
        tools={
          <>
            {page.ready && page.creatable.length > 0 && (
              <Link className={PRIMARY_LINK} to={milestonePath(org, undefined, 'new')} data-testid="milestones.create">
                {t('milestone.create')}
              </Link>
            )}
            <Link className={`${GHOST_LINK} ${HEAD_LAST_TOOL}`} to={every()} data-testid="milestones.every">
              {t('milestone.all.title')}
            </Link>
          </>
        }
        testId="milestones.head"
      />
      <FilterPanel card={card} testId="milestones.filter">
        <MilestoneFilters page={page} filters={filters} field={card.field} />
      </FilterPanel>
      {read.value === null && <Loading testId="milestones.loading" />}
      {read.value !== null && (
        <>
          <MilestoneTiles counts={read.value.counts} selected={tile} onSelect={(state) => filters.write({ state })} />
          {/* no number beside the title: the rows are the read's first open milestones narrowed by the tile and the
              search in the browser; the hub's counts are the tiles' and "Show all" (rule E-58) */}
          <Card title={t('milestone.overview.list')} testId="milestones.open">
            {rows.length === 0 ? (
              <p className="px-4 pb-4 text-gray-600" data-testid="milestones.empty">
                {t(filters.active.length > 0 ? 'calm.list.none' : 'milestone.overview.empty')}
              </p>
            ) : (
              <OverviewList
                items={rows}
                getKey={rowKey}
                Row={MilestoneRow}
                label={t('milestone.overview.list')}
                rowAttributes={rowAttributes}
                framed={false}
                testId="milestones.list"
              />
            )}
            {/* "Show all {n}" with the hub's number of the list it opens (C3); the ended ones are a remainder group of
                their own, the full list filtered by its state, with the hub's number of them - in the card's inset
                below its rows */}
            {(showAll || read.value.counts.ended > 0) && (
              <div
                className="flex min-w-0 flex-wrap gap-x-6 border-t border-gray-200 px-4 py-2"
                data-testid="milestones.open.more"
              >
                {showAll && (
                  <Link className={MORE_LINK} to={every()} data-testid="milestones.open.show-all" data-total={total}>
                    {t('calm.overview.show-all', { count: formatNumber(total, locale) })}
                  </Link>
                )}
                {read.value.counts.ended > 0 && (
                  <Link className={MORE_LINK} to={every('ended')} data-testid="milestones.open.remainder">
                    {t('milestone.overview.ended', { count: formatNumber(read.value.counts.ended, locale) })}
                  </Link>
                )}
              </div>
            )}
          </Card>
        </>
      )}
    </main>
  );
}

// --- every milestone ---

const FILTER_STATE = 'state';
const FILTER_WG = 'wg';

/** The task whose milestones the list shows (`?task=`, the way from a task's tab "Details"); '' for every milestone. */
const FILTER_TASK = 'task';

/** What `useAllPages` holds of the list `key` names. */
interface AllRead {
  readonly key: string;
  readonly items: readonly Listed[];
  readonly next: string | null;
  readonly loading: boolean;
  readonly code: string | null;
  /** The hub's counts of the newest page read (the same for every state and page). */
  readonly counts: Counts | null;
  /** How many pages the items are; a new read reads as many. */
  readonly pages: number;
}

const unread = (key: string): AllRead => ({
  key,
  items: [],
  next: null,
  loading: true,
  code: null,
  counts: null,
  pages: 1,
});

const listedId = (listed: Listed): string => listed.milestone.id;

/** The pages of the hub's list for the chosen state (open: every one or those of one `status`), workgroup and task
 *  (reading on adds the hub's next page). A new read - "Try again", a reconnect of the live channel - reads every
 *  loaded page again, one after the other, and shows them at once; a failed one keeps the rows and says so. */
function useAllPages(org: string, state: 'open' | 'ended', status: Status | null, wg: string, task: string) {
  const { app } = useAppEnv();
  const key = JSON.stringify([org, state, status, wg, task]);
  const [read, setRead] = useState<AllRead>(() => unread(key));
  // the newest state, for the reads that end after the render that started them
  const newest = useRef(read);
  const show = useCallback((next: AllRead) => {
    newest.current = next;
    setRead(next);
  }, []);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => setRound((n) => n + 1), []);
  useLiveReload(app.store, reload);
  const query = useMemo(
    () => ({ state, ...(status !== null && { status }), ...(wg !== '' && { wg }), ...(task !== '' && { task }) }),
    [state, status, wg, task],
  );
  useEffect(() => {
    let live = true;
    // asked before every page: one read by scrolling meanwhile counts too
    const held = () => (newest.current.key === key ? newest.current : unread(key));
    const readLoaded = async (): Promise<AllRead> => {
      let page = await listMilestones(app.tasks, org, query);
      let items = page.items;
      let pages = 1;
      while (live && page.nextCursor !== null && pages < held().pages) {
        page = await listMilestones(app.tasks, org, { ...query, cursor: page.nextCursor });
        items = appendRows(items, page.items, listedId);
        pages += 1;
      }
      return { key, items, next: page.nextCursor, loading: false, code: null, counts: page.counts, pages };
    };
    readLoaded().then(
      (next) => live && show(next),
      (failure: unknown) => live && show({ ...held(), loading: false, code: milestoneErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, key, query, round, show]);
  const more = () => {
    // offered only while the hub names a further page and no page is being read (`hasMore`, `loading`)
    const asked = { ...newest.current, loading: true };
    // a page that arrives after the list was read again or its filters changed belongs to a list no longer shown
    const settle = (change: Partial<AllRead>) => {
      if (newest.current === asked) show({ ...asked, loading: false, ...change });
    };
    show(asked);
    listMilestones(app.tasks, org, { ...query, cursor: asked.next }).then(
      (page) =>
        settle({
          items: appendRows(asked.items, page.items, listedId),
          next: page.nextCursor,
          code: null,
          counts: page.counts,
          pages: asked.pages + 1,
        }),
      (failure: unknown) => settle({ code: milestoneErrorCode(failure) }),
    );
  };
  const current = read.key === key ? read : unread(key);
  // the first page is read (the list exists) unless it is still being read or its read failed
  const empty = current.items.length === 0;
  const ready = !(empty && (current.loading || current.code !== null));
  return { ...current, ready, more, reload };
}

export function MilestonesAllScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const page = useOrgPage(org);
  const [stateValue] = useQueryParam(FILTER_STATE);
  const [wgValue] = useQueryParam(FILTER_WG);
  const [taskValue] = useQueryParam(FILTER_TASK);
  const state = stateValue === 'ended' ? 'ended' : 'open';
  const status = statusOf(stateValue);
  const all = useAllPages(org, state, status, wgValue, taskValue);
  const name = useMilestoneName();
  const rows = useMemo(
    () =>
      all.items
        // a hub that does not know `status` yet answers with every open milestone
        .filter((listed) => status === null || listed.milestone.state === status)
        .map((listed): Row => ({ org, listed, directory: page.directory })),
    [all.items, status, org, page.directory],
  );
  const workgroups = useMemo(() => {
    const view = page.state;
    if (view === null || page.userId === null) return [];
    return view.readableScopes(page.userId).flatMap(([scope, id]) => (scope === 'wg' ? [id] : []));
  }, [page.state, page.userId]);
  const counts = all.counts;
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        key: FILTER_STATE,
        label: t('milestone.filter.state'),
        // each state with the hub's number of its list (`counts.live` for every open one), once the hub answered
        options: [
          {
            value: 'open',
            label:
              counts === null
                ? t('milestone.filter.open')
                : t('milestone.filter.open.count', { count: formatNumber(counts.live, locale) }),
          },
          ...STATUSES.map((value) => ({
            value,
            label:
              counts === null
                ? t(`milestone.state.${value}`)
                : t(`milestone.filter.${value}.count`, { count: formatNumber(counts[value], locale) }),
          })),
          {
            value: 'ended',
            label:
              counts === null
                ? t('milestone.filter.ended')
                : t('milestone.filter.ended.count', { count: formatNumber(counts.ended, locale) }),
          },
        ],
      },
      {
        key: FILTER_WG,
        label: t('milestone.filter.wg'),
        options: workgroups.map((id) => ({
          value: id,
          label: page.directory.workgroups.get(id) ?? t('milestone.wg.unnamed'),
        })),
      },
    ],
    [t, locale, counts, workgroups, page.directory],
  );
  const whole = all.next === null;
  const sorts = useMemo<readonly SortDef<Row>[]>(
    () => [
      // the hub's order: open ones by target, ended ones the newest change first
      { id: 'target', label: t('milestone.sort.target'), compare: asGiven },
      {
        id: BY_TITLE,
        label: t('milestone.sort.title'),
        // the hub's order until the whole list is read
        compare: whole ? byText<Row>((row) => name(row.listed.profile), locale) : asGiven,
      },
    ],
    [t, name, locale, whole],
  );
  useWholeList(sorts, { hasMore: !whole, loading: all.loading, failed: all.code !== null, loadMore: all.more });
  // the chosen order waits for the whole list: the page says so, as the whiteboard does (a failed read says itself)
  const [sort] = useQueryParam(SORT_KEY);
  const waits = sort === BY_TITLE && all.ready && !whole && all.code === null;
  const moreFailed = all.ready && all.code !== null;
  const noneOpen = status === null ? 'milestone.overview.empty' : 'calm.list.none';
  // a first page that could not be read is the shared error page (06-web.md section 12.6); a further page
  // (asked for by scrolling) keeps the rows read so far with its failure above them
  if (!all.ready && all.code !== null) {
    return <LoadError code={all.code} testId="milestones.all.error" retry={all.reload} />;
  }
  return (
    <FullListPage<Row>
      title={t('milestone.all.title')}
      back={{ to: milestonePath(org), label: t('milestone.title') }}
      listId="milestones"
      items={rows}
      // the task of the address narrows the list outside the shell
      narrowedBy={taskValue}
      getKey={rowKey}
      Row={MilestoneRow}
      rowAttributes={rowAttributes}
      text={(row) => name(row.listed.profile)}
      searchLabel={t('milestone.all.search')}
      sorts={sorts}
      filters={filters}
      ready={all.ready}
      hasMore={all.next !== null}
      loading={all.loading}
      failed={all.code !== null}
      onLoadMore={all.more}
      // the scope of the list (one task's milestones) and a further page that could not be read: the rows read so far
      // stay, the failure stands above them; so does the notice of an order that waits for the rest
      {...((taskValue !== '' || moreFailed || waits) && {
        intro: (
          <>
            {taskValue !== '' && (
              <p
                className="flex min-w-0 flex-wrap items-center gap-x-4 text-sm text-gray-700"
                data-testid="milestones.all.task"
              >
                {t('milestone.all.task')}
                <Link
                  className={LINK}
                  to={milestonePath(org, undefined, 'all')}
                  data-testid="milestones.all.task.reset"
                >
                  {t('milestone.all.task.reset')}
                </Link>
              </p>
            )}
            {moreFailed && <Failure code={all.code!} testId="milestones.all.more-error" />}
            {waits && (
              <p className="text-sm text-gray-600" role="status" data-testid="milestones.all.whole">
                {t('milestone.all.whole')}
              </p>
            )}
          </>
        ),
      })}
      empty={
        !all.ready ? (
          <Loading testId="milestones.all.loading" />
        ) : (
          <p className="text-gray-600" data-testid="milestones.all.empty">
            {t(state === 'ended' ? 'milestone.all.empty.ended' : noneOpen)}
          </p>
        )
      }
      testId="milestones.all"
    />
  );
}
