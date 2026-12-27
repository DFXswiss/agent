// Home of an organization (06-web.md sections 4.0 and 4.1, route `/o/:org`, right `org:member`), a calm landing page
// (rule E-70, ADR-796) in the form of the prototype's Home (DFX Work):
//
// - The head "Home" with "Capture task" (the capture form of the Tasks page) and "New task with agent", the one control
//   of the composer (section 4.1): right below the head, open while the organization has no task yet, and for a person
//   who used it meanwhile it stays open when the first task appears, until they close it (`?new=1` / `?new=0`). The
//   context line holds the organization, the workgroup selector (only workgroups with `wg:write`), "Suggestions" and
//   "Optimize processes" (ADR-097 section 6); a user without write access anywhere sees a short note instead.
// - The organization card (`OrgCard.tsx`): the five task states as its tiles, the page's one summary (C14: five
//   figures), each tile the switch of its list in the card.
// - The reader's open steps (`OpenSteps.tsx`, ADR-2911): what only they can do, across every organization, the most
//   urgent and longest waiting first, shown only while there is one.
// - "Model availability" (`ModelAvailability.tsx`): the compact workspace figure and the two charts of "My
//   subscriptions" one below the other, a card of its own.
// - The open deploy requests that wait for the reader's approval (`DeployApprovals.tsx`, ADR-849 section 7), shown only
//   while there is one; the list "Needs a decision" of the sub-page starts with them as well.
// - "Waiting for you" and "My tasks" (`HomeCards.tsx`).
// - One quiet line: "Situations", the way to the hub's situations of the open tasks (HOT-53) at their one place, the
//   sub-page `/o/:org/situation?show=…` (`HomeSituationScreen` below: their tiles, what each means and its list), and,
//   while the hub has milestones on and one is open, the line of the milestones (`MilestoneLine`, ADR-1049 section 9).
//
// The situations are not shown on Home a second time (rule E-61, 06-web.md section 12.3b: the same data once on a page;
// the five task states are their summary here). An address of the situation view of before leads to the list it named:
// `?show=…` to the sub-page of that situation, `?by=person` to every person (`/o/:org/people`; C6: a deep link keeps
// opening its target). While the hub has the start page of net free on (ADR-1189) the route shows `NetFreeScreen.tsx`
// instead (`routes.tsx`), the same Home without the composer; the sub-pages stay.
import '../../../core/i18n/lazy/home';
import { useId, useMemo, useState } from 'react';
import { Link, Navigate, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { FIRST_TILE, isTile, type Tile, tileList } from '../../../core/attention/tiles';
import { selectNoTask } from '../../../core/attention/view';
import { formatNumber } from '../../../core/i18n';
import { adminOrgIds, orgRequests } from '../../../core/subscriptions/orgs';
import type { WaitingPlaces } from '../../../core/subscriptions/overview-view';
import { ownerRequests } from '../../../core/subscriptions/subscriptions';
import { withFiles } from '../../../core/subscriptions/summary';
import { writableWorkgroups } from '../../../core/tasks/send';
import { Info } from '../../calm/Info';
import { FullListPage } from '../../calm/FullListPage';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import { Composer } from '../../composer/Composer';
import { AnalysisButton } from '../../analysis/AnalysisButton';
import { useAppEnv } from '../../shell/context';
import { workgroupLabel } from '../tasks/FirstTask';
import { useDirectory, useOrgView } from '../tasks/hooks';
import '../../../core/i18n/lazy/mainagent';
import { AttentionGroup } from './AttentionGroup';
import { DeployApprovalList } from './DeployApprovals';
import { MilestoneLine } from './MilestoneLine';
import { Overview, tileHint, tileScope, useAcross } from './Overview';
import { SubscriptionRequests } from '../../subscriptions/SubscriptionRequests';
import { useSubscriptions, useSummary } from '../../subscriptions/useSubscriptions';
import { ModelAvailability, useAvailabilityRead } from './ModelAvailability';
import { PAGE, PageHead } from '../../calm/Page';
import { OpenStepList, OpenStepsPage, STEPS_SHOW } from './OpenSteps';
import { OrgCard } from './OrgCard';
import { HEAD_BUTTON, HEAD_PRIMARY, HomeCards } from './HomeCards';
import { useQueryParam } from '../../calm/useQuery';
import '../../../core/i18n/lazy/tickets';

/** The most subscriptions that need their owner the list of "Needs a decision" shows above its tasks. */
export const REQUESTS_LIMIT = 3;

/** The tiles of before HOT-53 that an old address or bookmark may name, and the tile that holds their tasks now. */
const FORMER_TILES: Readonly<Record<string, Tile>> = { no_agent: 'stuck', waiting: 'answer' };

/** The situation an address names (`?show=`; anything else: the first one). */
export const shownTile = (value: string | null): Tile =>
  isTile(value) ? value : (FORMER_TILES[value ?? ''] ?? FIRST_TILE);

/** The quiet link of a page line (06-web.md section 12.3a). */
const QUIET_LINK = 'flex min-h-11 items-center text-sm text-blue-800 hover:underline';

/**
 * The address of the situation view of before (a bookmark, a link) as the page it names now: "By person" to every
 * person (first, as the switch of before kept `?show=` beside `?by=person`), a situation to its sub-page; null for
 * every other address of Home (literal paths, so the one-place check sees these links:
 * `web/tests/ui/one-place.test.tsx`).
 */
export function formerTarget(org: string, search: URLSearchParams): string | null {
  if (search.get('by') === 'person') return `/o/${encodeURIComponent(org)}/people`;
  const show = search.get('show');
  return show === null ? null : `/o/${encodeURIComponent(org)}/situation?show=${encodeURIComponent(show)}`;
}

/** "Situations": the one way from Home to the hub's situations of the open tasks, at their sub-page. */
export function SituationsLink({ org }: { readonly org: string }) {
  const { t } = useI18n();
  return (
    <Link className={QUIET_LINK} to={`/o/${encodeURIComponent(org)}/situation`} data-testid="home.situations">
      {t('home.situations')}
    </Link>
  );
}

export function HomeScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const selectId = useId();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const { app } = useAppEnv();
  // The store keeps an org's counters between reads: the counters the page opens on are those of the last answer, which
  // may be of before the org's first task (a task sent since has not been counted by any answer yet). "No task yet"
  // therefore counts only on counters read during this visit – the org's first counters, or any answer newer than the
  // one the page opened on – so "New task" never opens on a stale "none" and closes again under the user once the hub
  // answers.
  const opened = useMemo(() => app.store.getState().attention.summaries[org], [app, org]);
  const fresh = useStore((store) => store.attention.summaries[org] !== opened, app.store);
  const none = useStore(
    useMemo(() => selectNoTask(org), [org]),
    app.store,
  );
  const empty = fresh && none;
  // "New task" stands open while the organization has no task yet. A person who uses the composer while it stands open
  // for that reason (types the prompt, chooses the workgroup, a model or a file) keeps it open when the first task
  // appears – closing it would drop the composer and the typed text – until the person closes it. Untouched, it closes
  // with the first task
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
  // the reads of the card "Model availability" (the prototype's Home always shows it)
  const availability = useAvailabilityRead();
  const [chosen, setChosen] = useState<string | null>(null);
  const [chips, setChips] = useState(false);
  // the route keeps this page when another org is opened (`/o/A` -> `/o/B`): what the person did with the composer of
  // one org – used it, opened the suggestions – is not carried into the next org's page (a chosen workgroup needs no
  // reset: it counts only while it is a writable workgroup of the shown org)
  const [shownOrg, setShownOrg] = useState(org);
  if (shownOrg !== org) {
    setShownOrg(org);
    setUsed(false);
    setChips(false);
  }
  const [search] = useSearchParams();
  const former = formerTarget(org, search);
  if (former !== null) return <Navigate to={former} replace />;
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
  const use = () => {
    if (empty) setUsed(true);
  };
  const compose = (
    <section
      className="flex flex-col gap-2"
      // a change of any control of the composer while it stands open by itself: the person uses it (`used`)
      onChange={use}
      // a searched choice (`PickerSelect`) is made by a click or a key, without a change event
      onClick={(event) => {
        if ((event.target as Element).closest('[role="option"]') !== null) use();
      }}
      onKeyDown={(event) => {
        if (event.key === 'Enter' && (event.target as Element).getAttribute('role') === 'combobox') use();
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
            <PickerSelect
              id={selectId}
              className="min-h-11 rounded border border-gray-300 px-2"
              options={writable.map((id) => ({ value: id, label: wgName(id) }))}
              value={wg}
              onChange={setChosen}
              testId="home.wg"
              overlay
            />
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
      {/* the organization with the five task states as its tiles (the page's summary), the model availability, then
          what waits for the reader and the reader's own tasks (the prototype's Home) */}
      <OrgCard org={org} state={state} userId={userId} directory={directory} />
      {/* what only the reader can do, across every organization, before everything that needs nobody (ADR-2911) */}
      <OpenStepList org={org} />
      <ModelAvailability state={availability} />
      {/* the open deploy requests that wait for the reader's approval, like a decision of a task (ADR-849 section 7) */}
      <DeployApprovalList org={org} wgName={wgName} />
      <HomeCards org={org} state={state} userId={userId} directory={directory} now={now} />
      <div className="flex min-w-0 flex-wrap items-center gap-x-6" data-testid="home.links">
        <SituationsLink org={org} />
        <MilestoneLine org={org} />
      </div>
    </main>
  );
}

/**
 * What the sub-page says at the list of the situation `show`, with the hub's counters (`useAcross`): the split of the
 * tile's number into this organization and the others where the others have some (`tileScope`), else the hub's number
 * of the situation's tasks here (nothing while the counters are unknown). The other organizations with tasks of it
 * stand in the overview's own list (`ElsewhereList`). For "Needs a decision" the link to the user's subscriptions that
 * need their owner with the hub's number of them, and the one to those of the organizations that need the user as their
 * admin (`waiting`, each number the hub's own; the latter only for such an admin, `orgRequests`). While one of the two
 * is not known (its read failed, or an older hub names none) and the tile counts some (`requests`), the plain way there
 * stands without a number.
 */
function SituationScope({
  org,
  show,
  waiting,
  requests,
  admin,
  settled,
}: {
  readonly org: string;
  readonly show: Tile;
  /** How many subscriptions wait for the user, per place. */
  readonly waiting: WaitingPlaces;
  /** The hub's number of all of them, the one the tile adds. */
  readonly requests: number;
  /** The user is an active admin of an organization with subscriptions. */
  readonly admin: boolean;
  /** The read of the own ones has ended, also by a failure of it or of the list it waits for. */
  readonly settled: boolean;
}) {
  const { t, locale } = useI18n();
  const across = useAcross();
  const { line, here } = tileScope(t, locale, show, org, across);
  const text = line ?? (here === null ? null : t('mainagent.situation.here', { count: formatNumber(here, locale) }));
  const { own, orgs } = show === 'decision' ? waiting : { own: 0, orgs: 0 };
  const some = requests > 0;
  return (
    <>
      {text !== null && (
        <p className="text-sm text-gray-700" data-testid="home.situation.scope" data-count={here}>
          {text}
        </p>
      )}
      {/* "Needs a decision" also counts the user's subscriptions that need their owner and those of the organizations that
          need an admin: the way to all of them at their one place (rule E-61), the own ones with the hub's number */}
      {own !== null && own > 0 && (
        <Link
          className="flex min-h-11 items-center self-start text-sm text-blue-800 underline"
          to="/subscriptions/all?waiting=1"
          data-testid="home.situation.subscriptions"
          data-total={own}
        >
          {t('attention.subscriptions.all', { count: formatNumber(own, locale) })}
        </Link>
      )}
      {own === null && settled && some && (
        <Link
          className="flex min-h-11 items-center self-start text-sm text-blue-800 underline"
          to="/subscriptions/all"
          data-testid="home.situation.subscriptions"
        >
          {t('subscriptions.all.link.none')}
        </Link>
      )}
      {(orgs === null ? admin && some : orgs > 0) && (
        <Link
          className="flex min-h-11 items-center self-start text-sm text-blue-800 underline"
          to="/subscriptions/orgs"
          data-testid="home.situation.subscriptions.orgs"
        >
          {t(orgs === null ? 'subscriptions.orgs.link' : 'attention.subscriptions.orgs')}
        </Link>
      )}
    </>
  );
}

/** The orders of the full list of a situation: the hub's (the default) and by title. */
const SITUATION_SORTS = ['hub', 'title'] as const;

/**
 * The situations of the open tasks at their one place (the sub-page `/o/:org/situation?show=…`, ADR-796 C4; HOT-53):
 * the hub's situations over every organization of the user as the tiles of the calm overview (`Overview.tsx`: each a
 * switch of the list below, "By person" leads to every person), what the shown one means and its numbers, then every
 * task of it in this organization - in the sub-page shell with the way back to Home, a search over the titles of the
 * loaded entries (sealed, so the browser searches them) and the order (the hub's or by title). The list keeps its
 * window and loads the hub's next page on request. The list of "Needs a decision" starts with the user's subscriptions
 * that need a login or a check for humans (`SubscriptionRequests`, 2026-12-01), counted in that tile's number: at most
 * `REQUESTS_LIMIT` of them, the longest waiting first; the way to all of them at their one place, the list
 * `/subscriptions/all` and for an organization's `/subscriptions/orgs` (rule E-61), stands above in the intro
 * (`SituationScope`). `?show=steps` is the full list of the person's open steps (`OpenStepsPage`, ADR-2911).
 */
export function HomeSituationScreen() {
  const { org } = useParams() as { readonly org: string };
  const [search] = useSearchParams();
  // the open steps of the person across every organization (ADR-2911): a list of their own on the same sub-page
  return search.get('show') === STEPS_SHOW ? <OpenStepsPage org={org} /> : <SituationPage org={org} />;
}

function SituationPage({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const now = useNow(true, 30_000);
  const [search, setSearch] = useSearchParams();
  const navigate = useNavigate();
  const show = shownTile(search.get('show'));
  const sorts = useMemo(() => SITUATION_SORTS.map((id) => ({ id, label: t(`attention.sort.${id}`) })), [t]);
  const { app } = useAppEnv();
  const across = useStore((store) => store.attention.across, app.store);
  const admin = useStore((store) => adminOrgIds(store).length > 0, app.store);
  const orgs = useStore(orgRequests, app.store);
  // the open deploy requests that lead "Needs a decision" (ADR-849 section 7), as `DeployApprovalList` read them
  const [deploys, setDeploys] = useState(0);
  // loaded for "Needs a decision" (the subscriptions that need their owner): the own records and, from the hub's
  // summary, the token files of an operator (`withFiles`)
  const subscriptions = useSubscriptions();
  const summary = useSummary(subscriptions.rows, null, null, true, subscriptions.error);
  const owned = useMemo(
    () => (subscriptions.rows === null ? null : withFiles(subscriptions.rows, summary.summary)),
    [subscriptions.rows, summary.summary],
  );
  const loading = (
    <p className="p-4" data-testid="home.loading">
      {t('home.loading')}
    </p>
  );
  if (state === null) return loading;
  if (userId === null) return loading;
  const list = tileList(show, userId, now);
  // the number is the hub's, from the database (owner rule 2026-12-10), never a count of the rows this browser opened
  const requests = across?.subscription_requests ?? 0;
  const named = summary.summary?.asking ?? null;
  const asking = owned === null ? [] : ownerRequests(owned, named);
  const settled = summary.summary !== null || summary.failed;
  // a tile shows its tasks; "By person" leads to every person
  const choose = (next: Tile) => {
    const params = new URLSearchParams(search);
    if (next === FIRST_TILE) params.delete('show');
    else params.set('show', next);
    setSearch(params);
  };
  return (
    <FullListPage
      title={t(`attention.overview.list.${show}`)}
      info={
        <Info topic={t(`attention.overview.list.${show}`)} testId="home.situation.info">
          {tileHint(t, show)}
        </Info>
      }
      back={{ to: `/o/${encodeURIComponent(org)}`, label: t('home.nav') }}
      intro={
        <>
          <Overview
            org={org}
            show={show}
            onShow={choose}
            onBy={(by) => {
              if (by === 'person') navigate(`/o/${encodeURIComponent(org)}/people`);
            }}
            requests={requests}
            open
          />
          <SituationScope
            org={org}
            show={show}
            waiting={{
              // the number of an earlier read is not the one of now, neither to count them nor to say that none waits
              own: summary.failed ? null : (summary.summary?.requests ?? null),
              // the hub's number for an admin alone, and only while its newest read is there
              orgs,
            }}
            requests={requests}
            admin={admin}
            settled={settled}
          />
        </>
      }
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
          {...(show === 'decision' && {
            lead: (
              <>
                {/* the open deploy requests that wait for the reader's approval (ADR-849 section 7) */}
                <DeployApprovalList
                  org={org}
                  wgName={(id) => workgroupLabel(t, directory, state, id)}
                  onCount={setDeploys}
                  testId="home.situation.deploys"
                />
                <SubscriptionRequests rows={asking.slice(0, REQUESTS_LIMIT)} asking={named} now={now} />
              </>
            ),
            // both lead the list: once both were read, it says nothing waits only while neither waits
            leading: requests + deploys,
          })}
        />
      )}
    />
  );
}
