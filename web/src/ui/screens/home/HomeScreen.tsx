// Home of an organization (06-web.md sections 4.0 and 4.1, route `/o/:org`, right `org:member`), a calm landing page
// (rule E-70, ADR-796): the summary of all tasks with the link to the user's AI subscriptions in its head, "New task"
// (the composer behind one control, reachable without scrolling; open while the organization has no task yet, and for
// a person who used it meanwhile it stays open when the first task appears, until they close it), then
// the first ten entries of the shown situation with "Show all {n}" to its sub-page (`/o/:org/situation?show=…`,
// `HomeSituationScreen`).
//
// - First the overview (`Overview.tsx`, `core/attention/tiles.ts`): one set of tiles over every org and workgroup the
//   user reads – one per situation of the open tasks (HOT-53: "Waiting for an answer", "With a person", "Waiting for
//   the merge", "Needs a decision", "Stuck", "Paused", "Result ready", "No agent started", "Running"; every open task in exactly one,
//   their sum "open") and "Finished today". A tile is a switch
//   (`?show=answer|person|merge|decision|stuck|paused|result|todo|working|done`,
//   "Waiting for an answer" while the address names none): right below it the list of exactly its tasks of this org,
//   their first ten entries (`AttentionGroup.tsx`; the windowed list paged by the hub is the sub-page). The switch "By situation | By person" (section 4.0a, ADR-095 section 5; kept in the URL as
//   `?by=person`) shows the first ten people with their main agents instead of the list (`people/PeopleView.tsx`),
//   with "Show all {n}" to the sub-page of every person (`/o/:org/people`, `people/PeopleScreen.tsx`).
// - The list of the tile "Needs a decision" (`decision`) starts with the user's subscriptions that need a login or a check for
//   humans (`SubscriptionRequests`, 2026-12-01), counted in the number of that tile (not in the sum of the open tasks:
//   they are no task); they stay until the hub no longer names the need. The landing page shows at most
//   `REQUESTS_LIMIT` of them, the longest waiting first, and a link to all of them at their one place, "My
//   subscriptions" (ADR-796 section 8 point 3, C3); "Show all {n}" of the list names the tasks alone, which is what
//   its sub-page lists.
// - Behind "New task", above the list, the compact composer (section 4.1): the context line with the organization
//   and the workgroup selector (preselected with the default workgroup; only workgroups with `wg:write`) and the prompt field. The suggestion
//   chips are shown while the organization has no task yet, otherwise behind "Suggestions". A user without write
//   access anywhere sees a short note instead (controls the rights do not allow are not rendered, section 1). Next to
//   it "Optimize processes" (ADR-097 section 6): an analysis of the organization, in the default workgroup unless
//   chosen otherwise.
// - Last, while the hub has milestones on and one is open, the line "Milestones: 1 overdue, 2 at risk, 3 open"
//   (`MilestoneLine`, ADR-1049 section 9): a link to their one place, not a view.
// - In the head the link "Go to your AI subscriptions": the subscriptions are shown in one place only, the overview of the
//   category "AI subscriptions" (rule E-61, ADR-642; until then the card "My subscriptions" repeated it here).
// Live `attention` frames update the entries and the counters (batched in the store, counters at most once a second).
// While the hub has the start page of net free on (ADR-1189) the route shows `NetFreeScreen.tsx` instead (`routes.tsx`);
// this page's sub-pages stay, the situations linked from the numbers of that page, every person from the landing page
// of the tasks.
import { useEffect, useId, useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { refreshAcross } from '../../../core/attention/load';
import { FIRST_TILE, isTile, type Tile, TILE_FIELD, tileList } from '../../../core/attention/tiles';
import { selectNoTask } from '../../../core/attention/view';
import { formatNumber } from '../../../core/i18n';
import { ownerRequests } from '../../../core/subscriptions/subscriptions';
import { withFiles } from '../../../core/subscriptions/summary';
import { writableWorkgroups } from '../../../core/tasks/send';
import { startNetFreeOn } from '../../../core/work/features';
import { FullListPage } from '../../calm/FullListPage';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { Composer } from '../../composer/Composer';
import { AnalysisButton } from '../../analysis/AnalysisButton';
import { useAppEnv } from '../../shell/context';
import { workgroupLabel } from '../tasks/FirstTask';
import { useDirectory, useOrgView } from '../tasks/hooks';
import '../../../core/i18n/lazy/mainagent';
import { AttentionGroup } from './AttentionGroup';
import { useSituationBack } from './hooks';
import { MilestoneLine } from './MilestoneLine';
import { ElsewhereList, type GroupBy, Overview, TileHint, tileHint, tileScope, useAcross } from './Overview';
import { PeopleView } from './people/PeopleView';
import { SubscriptionRequests } from '../../subscriptions/SubscriptionRequests';
import { useSubscriptions, useSummary } from '../../subscriptions/useSubscriptions';
import { ModelAvailability, useAvailabilityRead } from './ModelAvailability';
import { PAGE, PageHead } from '../../calm/Page';
import { OrgCard } from './OrgCard';
import { HEAD_BUTTON, HEAD_PRIMARY, HomeCards } from './HomeCards';
import { useQueryParam } from '../../calm/useQuery';
import '../../../core/i18n/lazy/tickets';

/** The most subscriptions that need their owner the landing page shows above the tasks of "Needs a decision". */
export const REQUESTS_LIMIT = 3;

/** The tile whose tasks are shown (`?show=`; anything else: the first tile). */
/** The tiles of before HOT-53 that an old address or bookmark may name, and the tile that holds their tasks now. */
const FORMER_TILES: Readonly<Record<string, Tile>> = { no_agent: 'stuck', waiting: 'answer' };

export const shownTile = (value: string | null): Tile =>
  isTile(value) ? value : (FORMER_TILES[value ?? ''] ?? FIRST_TILE);

export function HomeScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const selectId = useId();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const { app } = useAppEnv();
  const across = useStore((store) => store.attention.across, app.store);
  const empty = useStore(
    useMemo(() => selectNoTask(org), [org]),
    app.store,
  );
  // "New task" stands open while the organization has no task yet. A person who uses the composer while it stands open
  // for that reason (types the prompt, chooses the workgroup, a model or a file) keeps it open when the first task
  // appears – closing it would drop the composer and the typed text – until the person closes it. Untouched, it closes
  // with the first task (also when the page opens on counters of before that still count none)
  const [used, setUsed] = useState(false);
  const composeId = useId();
  const [newParam, setNewParam] = useQueryParam('new');
  const autoOpen = empty || used;
  const composeOpen = newParam === '1' ? true : newParam === '0' ? false : autoOpen;
  // the person's choice in the address; the automatic state leaves the address as it is
  const toggleCompose = () => {
    const next = !composeOpen;
    setNewParam(next === autoOpen ? null : next ? '1' : '0');
  };
  const now = useNow(true, 30_000);
  // the reads of the card "Model availability" (the prototype's Home always shows it: the figures first, as on "My
  // subscriptions")
  const availability = useAvailabilityRead();
  // loaded for "Needs a decision" (the subscriptions that need their owner): the own records, opened at once, and,
  // from the hub's summary, the token files of an operator (`withFiles`)
  const subscriptions = useSubscriptions();
  const summary = useSummary(subscriptions.rows, null);
  const owned = useMemo(
    () => (subscriptions.rows === null ? null : withFiles(subscriptions.rows, summary.summary)),
    [subscriptions.rows, summary.summary],
  );
  // the tile's count of them is the hub's (`subscription_requests` of the counters over every org): read it again
  // whenever the list reloads, so tile and list follow the same reads (owner rule 2026-12-10)
  useEffect(() => {
    if (subscriptions.rows !== null) refreshAcross(app.tasks);
  }, [app, subscriptions.rows]);
  const [chosen, setChosen] = useState<string | null>(null);
  const [chips, setChips] = useState(false);
  const [search, setSearch] = useSearchParams();
  const by: GroupBy = search.get('by') === 'person' ? 'person' : 'situation';
  const show = shownTile(search.get('show'));
  const group = (next: GroupBy) => {
    const params = new URLSearchParams(search);
    if (next === 'person') params.set('by', 'person');
    else params.delete('by');
    setSearch(params);
  };
  // a tile shows its tasks (and leaves "By person")
  const choose = (next: Tile) => {
    const params = new URLSearchParams(search);
    params.delete('by');
    if (next === FIRST_TILE) params.delete('show');
    else params.set('show', next);
    setSearch(params);
  };
  const loading = (
    <p className="p-4" data-testid="home.loading">
      {t('home.loading')}
    </p>
  );
  // two checks (KOR-32): each condition on its own
  if (state === null) return loading;
  if (userId === null) return loading;
  const writable = writableWorkgroups(state, userId);
  const wg = chosen !== null && writable.includes(chosen) ? chosen : writable[0];
  const wgName = (id: string) => workgroupLabel(t, directory, state, id);
  const list = tileList(show, userId, now);
  // the subscriptions that need their owner: first in the list of "Needs a decision" and counted in its tile – the
  // number is the hub's, from the database (owner rule 2026-12-10), never a count of the rows this browser opened
  const requests = across?.subscription_requests ?? 0;
  // the tile counts every org, the list only this one: where they differ the list names the split right at its head
  // (`line`; the subscriptions stand in both, so they count on both sides), and "Show all {n}" names the hub's number
  // of the list's tasks in this organization (`tasks`), which its sub-page lists
  const { line, here: tasks } = tileScope(t, locale, show, org, across);
  // the subscriptions that need their owner, the longest waiting first: the first ones stand above the tasks
  // the list holds the rows whose key the hub names in `owner_requests` of its summary (`ownerAsks`)
  // the tile's number beside it is the hub's `subscription_requests`, counted by the hub's same rule without the names
  const named = summary.summary?.asking ?? null;
  const asking = owned === null ? [] : ownerRequests(owned, named);
  // below the heading of the list: what the shown situation means (its hint), and the split where it differs
  const scope = [tileHint(t, show), ...(line === null ? [] : [line])].join(' · ');
  const allTasks = (
    <Link
      className="flex min-h-11 items-center text-sm underline"
      to={`/o/${encodeURIComponent(org)}/w/${encodeURIComponent(state.defaultWg)}`}
      data-testid="home.all-tasks"
    >
      {t('attention.all-tasks', { wg: wgName(state.defaultWg) })}
    </Link>
  );
  const compose = (
    <section
      className="flex flex-col gap-2"
      // a change of any control of the composer while it stands open by itself: the person uses it (`used`)
      onChange={() => {
        if (empty) setUsed(true);
      }}
      data-testid="attention.compose"
    >
      <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="home.context">
        <span data-testid="home.org">{directory.orgName ?? t('home.org.unnamed')}</span>
        <span aria-hidden="true">/</span>
        {wg !== undefined && (
          <>
            <label htmlFor={selectId} className="sr-only">
              {t('home.wg.label')}
            </label>
            <select
              id={selectId}
              className="min-h-11 rounded border border-gray-300 px-2"
              value={wg}
              onChange={(event) => setChosen(event.target.value)}
              data-testid="home.wg"
            >
              {writable.map((id) => (
                <option key={id} value={id}>
                  {wgName(id)}
                </option>
              ))}
            </select>
            {!empty && (
              <button
                type="button"
                className="min-h-11 px-2 text-blue-800 underline"
                aria-expanded={chips}
                onClick={() => setChips(!chips)}
                data-testid="home.suggestions"
              >
                {t('attention.suggestions')}
              </button>
            )}
            <AnalysisButton org={org} scope="org" workgroups={writable} initial={writable[0]!} name={wgName} />
          </>
        )}
      </div>
      {wg === undefined ? (
        <p className="text-gray-700" data-testid="home.read-only">
          {t('home.read-only')}
        </p>
      ) : (
        <Composer org={org} wg={wg} suggestions={empty || chips} />
      )}
    </section>
  );
  return (
    <main className={PAGE} data-testid="home.screen">
      {/* the design's head: "Home" with "Capture task" (the capture form of the Tasks page) and "New task with agent",
          the one control of the composer (06-web.md section 12.3a) */}
      <PageHead
        title={t('home.nav')}
        tools={
          <>
            {writable.length > 0 && (
              <Link
                className={HEAD_BUTTON}
                to={`/o/${encodeURIComponent(org)}/tasks?capture=1`}
                data-testid="home.capture"
              >
                {t('tickets.capture.open')}
              </Link>
            )}
            <button
              type="button"
              className={HEAD_PRIMARY}
              aria-expanded={composeOpen}
              aria-controls={composeId}
              onClick={toggleCompose}
              data-testid="home.new.toggle"
            >
              {t('home.new-agent')}
            </button>
          </>
        }
        testId="home.head"
      />
      {/* the composer right below the head, reachable without scrolling (ADR-796 C2: with its model, device and
          attachment controls it is a third of a screen): open while the organization has no task yet, and for a person
          who used it meanwhile (`used`) until they close it; `?new=1` (open) and `?new=0` (closed) name it in the
          address */}
      <div id={composeId} hidden={!composeOpen} data-testid="home.new" data-open={composeOpen}>
        {composeOpen && (
          <section
            className="flex min-w-0 flex-col gap-4 rounded-lg border border-gray-200 bg-white p-4 md:p-6"
            aria-labelledby={`${composeId}-title`}
            data-testid="home.new.panel"
          >
            <h2 id={`${composeId}-title`} className="text-lg font-bold tracking-tight">
              {t('home.new-agent')}
            </h2>
            {compose}
          </section>
        )}
      </div>
      {/* the organization with the five task states as its tiles, then what waits for the reader and the reader's own
          tasks (the prototype's Home) */}
      <OrgCard org={org} state={state} userId={userId} directory={directory} />
      <ModelAvailability state={availability} />
      <HomeCards org={org} state={state} userId={userId} directory={directory} now={now} />
      <Overview
        org={org}
        show={show}
        onShow={choose}
        by={by}
        onBy={group}
        requests={requests}
        links={
          <Link
            className="flex min-h-11 items-center text-sm text-blue-800 hover:underline"
            to="/subscriptions"
            data-testid="home.subscriptions"
          >
            {t('shell.link.subscriptions')}
          </Link>
        }
      />
      {by === 'person' ? (
        // the first ten people; all of them on their sub-page (C3, C4)
        <PeopleView
          org={org}
          state={state}
          userId={userId}
          directory={directory}
          now={now}
          allTo={`/o/${encodeURIComponent(org)}/people`}
        />
      ) : (
        <AttentionGroup
          key={show}
          org={org}
          category={list.category}
          filter={list.filter}
          title={t(`attention.overview.list.${show}`)}
          empty={t(`attention.overview.empty.${show}`)}
          state={state}
          userId={userId}
          directory={directory}
          now={now}
          scope={scope}
          // the first ten entries of the shown situation; all of them on its sub-page (C3, C4)
          limit={OVERVIEW_LIMIT}
          allTo={`/o/${encodeURIComponent(org)}/situation?show=${show}`}
          total={tasks}
          {...(show === 'done' && { extra: allTasks })}
          {...(show === 'decision' && {
            lead: (
              <>
                <SubscriptionRequests rows={asking.slice(0, REQUESTS_LIMIT)} asking={named} now={now} />
                {/* the others at their one place (rule E-61), with the hub's number of them all */}
                {requests > REQUESTS_LIMIT && (
                  <Link
                    className="flex min-h-11 items-center self-start text-sm text-blue-800 underline"
                    to="/subscriptions"
                    data-testid="attention.subscriptions.all"
                    data-total={requests}
                  >
                    {t('attention.subscriptions.all', { count: formatNumber(requests, locale) })}
                  </Link>
                )}
              </>
            ),
            leading: requests,
          })}
        />
      )}
      <MilestoneLine org={org} />
    </main>
  );
}

/**
 * What the start page said at the list of the situation `show` and beside its tiles, for its sub-page while the start
 * page of net free is on (ADR-1189), with the same hub counters (`useAcross`): the split of the tile's number into this
 * organization and the others where the others have some (`tileScope`, worded without the tile, which this page has
 * not), else the hub's number of the situation's tasks here, which "Show all {n}" named (nothing while the counters are
 * unknown); for "Needs a decision" the link to the user's subscriptions that need their owner with the hub's number of
 * them, which the number "Needs a decision" of the start page counts beside the tasks and this list does not list
 * (their one place is "My subscriptions", rule E-61); then the other organizations with tasks of the situation and the
 * hub's number of each (`ElsewhereList` of the start page's overview), each a link to the same situation there –
 * nothing while there is none.
 */
function SituationScope({ org, show }: { readonly org: string; readonly show: Tile }) {
  const { t, locale } = useI18n();
  const across = useAcross();
  const { line, here } = tileScope(t, locale, show, org, across, true);
  const text = line ?? (here === null ? null : t('mainagent.situation.here', { count: formatNumber(here, locale) }));
  const requests = show === 'decision' ? (across?.subscription_requests ?? 0) : 0;
  return (
    <>
      {text !== null && (
        <p className="text-sm text-gray-700" data-testid="home.situation.scope" data-count={here}>
          {text}
        </p>
      )}
      {requests > 0 && (
        <Link
          className="flex min-h-11 items-center self-start text-sm text-blue-800 underline"
          to="/subscriptions"
          data-testid="home.situation.subscriptions"
          data-total={requests}
        >
          {t('attention.subscriptions.all', { count: formatNumber(requests, locale) })}
        </Link>
      )}
      <ElsewhereList
        org={org}
        across={across}
        count={(summary) => summary[TILE_FIELD[show]]}
        to={(other) => `/o/${encodeURIComponent(other)}/situation?show=${show}`}
      />
    </>
  );
}

/** The orders of the full list of a situation: the hub's (the default) and by title. */
const SITUATION_SORTS = ['hub', 'title'] as const;

/**
 * Every task of one situation of the start page (the sub-page `/o/:org/situation?show=…`, ADR-796 C4): the list the
 * start page shows the first ten entries of, in the sub-page shell with the way back, a search over the titles of the
 * loaded entries (sealed, so the browser searches them) and the order – the hub's or by title. The list keeps its
 * window and loads the hub's next page on request.
 */
export function HomeSituationScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const now = useNow(true, 30_000);
  const [search] = useSearchParams();
  const show = shownTile(search.get('show'));
  const sorts = useMemo(() => SITUATION_SORTS.map((id) => ({ id, label: t(`attention.sort.${id}`) })), [t]);
  const { app } = useAppEnv();
  const netFree = useStore(startNetFreeOn, app.store);
  // back to the start page with this situation shown, or to the start page of net free itself, whose numbers link it
  // (ADR-1189 section 9; decided here, in the lazy chunk of this page, not in `useSituationBack` of the first load)
  const before = useSituationBack(org, `?show=${show}`);
  const back = netFree ? { to: `/o/${encodeURIComponent(org)}`, label: t('home.nav') } : before;
  const loading = (
    <p className="p-4" data-testid="home.loading">
      {t('home.loading')}
    </p>
  );
  if (state === null) return loading;
  if (userId === null) return loading;
  const list = tileList(show, userId, now);
  return (
    <FullListPage
      title={t(`attention.overview.list.${show}`)}
      back={back}
      // what the situation means, its numbers here and elsewhere and the other organizations with tasks of it, which the
      // start page named at its list and beside its tiles: here while the start page of net free is on (ADR-1189),
      // whose page names only the number of each situation over every organization (and what the situations behind
      // "More situations" mean)
      {...(netFree && {
        intro: (
          <>
            <TileHint name={show} testId="home.situation.hint" />
            <SituationScope org={org} show={show} />
          </>
        ),
      })}
      search
      searchLabel={t('attention.search')}
      sorts={sorts}
      testId="home.situation"
      body={(view) => (
        <AttentionGroup
          key={show}
          org={org}
          category={list.category}
          filter={list.filter}
          title={t('attention.list.all')}
          empty={t(`attention.overview.empty.${show}`)}
          state={state}
          userId={userId}
          directory={directory}
          now={now}
          query={view.query}
          byTitle={view.sort === 'title'}
        />
      )}
    />
  );
}
