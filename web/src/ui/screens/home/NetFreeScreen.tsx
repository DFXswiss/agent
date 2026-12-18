// The start page of net free (06-web.md section 4.0, ADR-1189; route `/o/:org` while the hub has `start_net_free` on,
// `routes.tsx`), a calm landing page (rule E-70, ADR-796) with what "My subscriptions" opens with about the workspace's
// net free share (owner, 2026-12-14: "Netto frei (DFX Workspace) 8,1 % diese zahl gehört auf die startseite. Netto frei
// im Verlauf als diagramm ebenfalls. das was heute auf der startseite ist kann weg") and the overview of the tasks
// without a single task (owner, 2026-12-15, ADR-1189 sections 9 and 10):
//
// - the design's head "Home" and the organization card with the five task states as its tiles (`OrgCard.tsx`, the
//   prototype's Home);
// - one compact row (`home.netfree.chart.head`, wrapping where the width ends): the figure "Net free (DFX Workspace)",
//   the hub's headline in the percentage of the locale (`useFreeFigure`), beside the range and the preview;
// - below it "Net free over time", the course with the preview's sentences and the legend (`NetFreeChart` in its
//   compact form): the general variant (no switch "Fable"), no milestones "When free again" and the control "Data
//   table" out of sight until it has the keyboard focus - both stay on "My subscriptions" as they are;
// - while the hub has `start_device_capacity` on (ADR-1291), the headings "Subscriptions: net free" above the figure
//   and "Devices: net free" below the chart, with the devices' "Net free over time" and the hourly charts of the used
//   device capacity (`StartDeviceCapacity`, in the lazily loaded chunk of the screens like this page; its chart code
//   loads on first use as on the monitoring page);
// - the figure and the chart of the subscriptions, and the devices' part, are collapsible monitoring sections with
//   their locks (`calm/Disclosure.tsx`): open by default as decided, the figure and the headings in sight while closed,
//   the subscriptions' section opened again by itself on a warning in red of their figures (`countsNeedAttention`);
// - the overview of the tasks (`NetFreeTasks`): the hub's numbers of the situations, each a link to its sub-page.
//
// The figure and the chart come from the reads "My subscriptions" makes, with the same rights (`useSubscriptionsRead`:
// the user's own and the shared subscriptions the hub lists for them, `GET /v1/me/subscriptions` and
// `/v1/me/subscriptions/summary`), the overview of the tasks from the counters of the situation view of before
// (`GET /v1/me/attention/summary`); no further read, no figure of its own. Like "My subscriptions" the page says
// "Loading the subscriptions…" until the list and its figures are there, a failed read with its reason and "Reload", a
// user without a subscription the empty text of that page, and a locked session signs in again; the overview of the
// tasks stands in each case. An address of the situation view of before (`?show=…`, `?by=person`) opens the sub-page
// of that list, and `?new=1` "New task" of the workgroup the old composer preselected.
import { useState } from 'react';
import { Navigate, useParams, useSearchParams } from 'react-router-dom';
import { orgSection } from '../../../core/calm/collapse';
import { startDevicesOn } from '../../../core/monitoring/start-switch';
import { countsNeedAttention, overviewCounts } from '../../../core/subscriptions/overview-view';
import { DEFAULT_HISTORY_RANGE } from '../../../core/subscriptions/summary';
import { Disclosure } from '../../calm/Disclosure';
import { Overview } from '../../calm/Overview';
import { useChartCode } from '../../charts/Chart';
import { newTaskTarget } from '../../../core/tasks/send';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { NetFreeChart, useFreeFigure, useSubscriptionsRead } from '../../subscriptions/NetFree';
import { useTexts } from '../../subscriptions/texts';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { StartDeviceCapacity } from '../monitoring/StartDeviceCapacity';
import { NetFreeTasks } from './NetFreeTasks';
import { PAGE, PageHead } from '../../calm/Page';
import { Link } from 'react-router-dom';
import { writableWorkgroups } from '../../../core/tasks/send';
import { useNow } from '../../countdown/useNow';
import { HEAD_BUTTON, HEAD_PRIMARY, HomeCards } from './HomeCards';
import { OrgCard } from './OrgCard';
import '../../../core/i18n/lazy/tickets';
import { CARD } from '../../calm/Card';

/** A quiet link among the tools of a card's head (the prototype's "AI subscriptions"). */
const CARD_TOOL =
  'inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-gray-700 hover:bg-gray-100 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8';

export function HomeNetFreeScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useTexts();
  const { app } = useAppEnv();
  // the device capacity below the subscriptions, each part under its heading (ADR-1291)
  const devices = useStore(startDevicesOn, app.store);
  const [search] = useSearchParams();
  // the range of the chart: the summary is read with its window (ADR-091 section 3c)
  const [rangeId, setRangeId] = useState(DEFAULT_HISTORY_RANGE);
  // the preview (ADR-091 section 3d): on by default, kept beside the range as on "My subscriptions"
  const [foresee, setForesee] = useState(true);
  const state = useSubscriptionsRead(rangeId, false);
  const free = useFreeFigure();
  // the organization and the user, for the workgroup of "New task" (`?new=1`)
  const view = useOrgView(org);
  const directory = useDirectory(org, view.state !== null);
  const now = useNow(true, 30_000);
  // the chart's code is read beside its data, not after it (06-web.md section 12.2a), as on "My subscriptions"
  useChartCode();
  // an address of the situation view of before (a bookmark, a link) leads to the list it named: a situation to its
  // sub-page, the view "By person" to every person (C6: a deep link keeps opening its target); "By person" first, as
  // on the page of before, whose switch keeps `?show=` in the address beside `?by=person` (`HomeScreen`)
  // (literal paths, so the one-place check sees these links: `web/tests/ui/one-place.test.tsx`)
  if (search.get('by') === 'person') return <Navigate to={`/o/${encodeURIComponent(org)}/people`} replace />;
  const show = search.get('show');
  if (show !== null)
    return <Navigate to={`/o/${encodeURIComponent(org)}/situation?show=${encodeURIComponent(show)}`} replace />;
  // "New task" (`?new=1`) opens the composer of the workgroup the start page's composer preselected (`newTaskTarget`)
  // once the organization is read; one who may write none stays here
  const target = search.get('new') === '1' ? newTaskTarget(org, view.state, view.userId) : null;
  if (target !== null) return <Navigate to={target.to} replace />;
  if (state.locked !== null) return <Navigate to={state.locked} replace />;
  const { page } = state;
  const counts = page === null ? null : overviewCounts(page.entries, page.variant, page.asking);
  const figure =
    counts === null ? null : <Overview inline figures={[free(counts.workspace)]} testId="home.netfree.overview" />;
  const subscriptionsLink = (
    <Link className={CARD_TOOL} to="/subscriptions" data-testid="home.netfree.subscriptions">
      {t('shell.category.ai')}
    </Link>
  );
  return (
    <main className={PAGE} data-testid="home.netfree">
      {/* the design's head (the prototype's Home): the page's name, then the organization with its task states */}
      <PageHead
        title={t('home.nav')}
        tools={
          view.state !== null &&
          view.userId !== null &&
          writableWorkgroups(view.state, view.userId).length > 0 && (
            <>
              <Link
                className={HEAD_BUTTON}
                to={`/o/${encodeURIComponent(org)}/tasks?capture=1`}
                data-testid="home.capture"
              >
                {t('tickets.capture.open')}
              </Link>
              {/* "New task" of the workgroup the start page's composer preselected (`?new=1`, below) */}
              <Link className={HEAD_PRIMARY} to={`/o/${encodeURIComponent(org)}?new=1`} data-testid="home.new.toggle">
                {t('home.new-agent')}
              </Link>
            </>
          )
        }
        testId="home.head"
      />
      {view.state !== null && view.userId !== null && (
        <OrgCard org={org} state={view.state} userId={view.userId} directory={directory} />
      )}
      {/* "Model availability" (the prototype's Home: the compact workspace figure and its trend), a card of the design
          around the course of net free; the way to the subscriptions in its head */}
      <section className={`${CARD} flex flex-col gap-2 px-4 pb-4`} data-testid="home.netfree.availability">
        {(page === null || page.entries.size === 0) && (
          <div className="flex min-h-10 min-w-0 flex-wrap items-center gap-2 pt-4">
            <h2
              className="min-w-0 text-lg font-bold tracking-tight"
              data-testid={devices ? 'home.netfree.heading' : undefined}
            >
              {t('subscriptions.availability')}
            </h2>
            <span className="ml-auto flex items-center gap-2">{subscriptionsLink}</span>
          </div>
        )}
        <SubscriptionsLoadState {...state.load} />
        {page !== null && page.entries.size === 0 && (
          <p className="text-gray-700" data-testid="home.netfree.empty">
            {t('subscriptions.empty')}
          </p>
        )}
        {page !== null && page.entries.size > 0 && (
          // the course as a collapsible monitoring section with its lock: the figure stays in sight, the chart is open
          // and opens again by itself on a warning of the subscriptions after it was closed (`calm/Disclosure.tsx`)
          <Disclosure
            summary={
              <span data-testid={devices ? 'home.netfree.heading' : undefined}>{t('subscriptions.availability')}</span>
            }
            name={t('subscriptions.availability')}
            heading={2}
            attention={countsNeedAttention(counts!)}
            lockId={orgSection(org, 'home.subscriptions')}
            // open while calm as well: the start page shows its chart at once (ADR-1189 section 1)
            defaultOpen
            aside={subscriptionsLink}
            // the figure in the row of the chart's controls while open (owner, 2026-12-15), below the heading while
            // closed
            lead={(open) => (open ? null : figure)}
            testId="home.netfree.section"
          >
            <NetFreeChart
              lead={figure}
              variant={page.variant}
              ready={state.read.range === rangeId}
              rangeId={rangeId}
              onRange={setRangeId}
              foresee={foresee}
              onForesee={setForesee}
              now={state.now}
              fable={false}
              testId="home.netfree.chart"
              compact
            />
          </Disclosure>
        )}
      </section>
      {view.state !== null && view.userId !== null && (
        <HomeCards org={org} state={view.state} userId={view.userId} directory={directory} now={now} />
      )}
      {devices && <StartDeviceCapacity org={org} />}
      <NetFreeTasks org={org} />
    </main>
  );
}
