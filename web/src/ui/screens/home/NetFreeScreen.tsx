// The start page of net free (06-web.md section 4.0, ADR-1189; route `/o/:org` while the hub has `start_net_free` on,
// `routes.tsx`), a calm landing page (rule E-70, ADR-796) in the form of the prototype's Home (owner, 2026-12-17: the
// prototype supersedes the notes of 2026-12-14 and 2026-12-15). It is an overview only (ADR-3861): counts, tiles and
// charts, each count the link to the page that lists what it counts, and no single entry of any list:
//
// - the design's head "Home" with "Capture task" and "New task with agent";
// - in the header after the organization switcher, the one period of every chart of the page (`PeriodFilter.tsx`,
//   `?range=`, ADR-4707);
// - the first tile: how many open deploy requests wait for the reader (`DeployTile`, ADR-849 section 7), always there;
// - the organization card with the five task states as its tiles (`OrgCard.tsx`), with the first tile the page's summary
//   (C14: six figures);
// - the reader's own numbers: the open steps across every organization (ADR-2911), "Waiting for you" and "My open tasks"
//   (`HomeCards.tsx`);
// - "Model availability", the compact workspace figure and, one below the other, the two charts of "My subscriptions"
//   (`ModelAvailability.tsx`; ADR-1189 §11);
// - one quiet line with "Situations", the way to the hub's situations of the open tasks at their sub-page
//   (`/o/:org/situation`, `HomeSituationScreen`); they are not shown here a second time (rule E-61);
// - below, while the hub has `start_device_capacity` on (ADR-1291), the devices' part (`StartDeviceCapacity`:
//   "Devices: net free" with its charts).
//
// The figures of "Model availability" come from the reads of the user's subscriptions, with the same rights
// (`useAvailabilityRead`: the subscriptions, the hub's summary with the course of the page's period and, beside them,
// the token use per hour); a locked session signs in again. An address of the situation view of before (`?show=…`,
// `?by=person`) opens the sub-page of that list, and `?new=1` "New task" of the workgroup the old composer preselected.
import '../../../core/i18n/lazy/home';
import { Link, Navigate, useParams, useSearchParams } from 'react-router-dom';
import { startDevicesOn } from '../../../core/monitoring/start-switch';
import { newTaskTarget, writableWorkgroups } from '../../../core/tasks/send';
import { PAGE, PageHead } from '../../calm/Page';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useTexts } from '../../subscriptions/texts';
import { StartDeviceCapacity } from '../monitoring/StartDeviceCapacity';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { DeployTile } from './DeployApprovals';
import { HEAD_BUTTON, HEAD_PRIMARY, HomeCards } from './HomeCards';
import { ModelAvailability, useAvailabilityRead } from './ModelAvailability';
import { OrgCard } from './OrgCard';
import { PeriodFilter, usePeriod } from './PeriodFilter';
import '../../../core/i18n/lazy/tickets';

export function HomeNetFreeScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useTexts();
  const { app } = useAppEnv();
  // the device capacity below the prototype's cards (ADR-1291)
  const devices = useStore(startDevicesOn, app.store);
  const [search] = useSearchParams();
  const [period, setPeriod] = usePeriod();
  const state = useAvailabilityRead(period);
  // the organization and the user, for the workgroup of "New task" (`?new=1`)
  const view = useOrgView(org);
  const directory = useDirectory(org, view.state !== null);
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
              {/* "New task" of the workgroup the start page's composer preselected (`?new=1`, above) */}
              <Link className={HEAD_PRIMARY} to={`/o/${encodeURIComponent(org)}?new=1`} data-testid="home.new.toggle">
                {t('home.new-agent')}
              </Link>
            </>
          )
        }
        testId="home.head"
      />
      {/* the one period of every chart of the page, in the header (ADR-3861, ADR-4707) */}
      <PeriodFilter period={period} onPeriod={setPeriod} />
      {/* the first tile: the deploy requests that wait for the reader's approval (ADR-849 section 7), as on the start
          page with the switch off */}
      <DeployTile org={org} />
      {view.state !== null && view.userId !== null && (
        <>
          <OrgCard org={org} state={view.state} userId={view.userId} directory={directory} />
          {/* what only the reader can do before what needs nobody (ADR-2911), then the reader's own tasks */}
          <HomeCards org={org} state={view.state} userId={view.userId} />
        </>
      )}
      <ModelAvailability state={state} />
      {/* "Situations": the one way to the hub's situations of the open tasks, at their sub-page; they are not shown
          here a second time (the five task states are the page's summary, rule E-61) */}
      <div className="flex min-w-0 flex-wrap items-center gap-x-6" data-testid="home.links">
        <Link
          className="flex min-h-11 items-center text-sm text-blue-800 hover:underline"
          to={`/o/${encodeURIComponent(org)}/situation`}
          data-testid="home.situations"
        >
          {t('home.situations')}
        </Link>
      </div>
      {devices && <StartDeviceCapacity org={org} period={period} />}
    </main>
  );
}
