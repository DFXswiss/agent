// Monitoring of an organization (06-web.md section 9.1, route `/o/:org/monitoring`, right org:member; 08-monitoring.md
// section 6): the org's devices with CPU, RAM, disk, network, uptime, reachability, state, free capacity and the
// `capacity_low` badge; a drill-down to the VMs of the workgroups the user reads, then to their sessions (CPU, memory,
// task, workspace, state, tokens, cost, context share) and below a session its work VMs (KOR-29: CPU, memory, disk,
// network, runtime). Every level opens its charts. The hub decides what is visible
// (a shared platform device shows only its device totals, never another org's VMs or sessions).
//
// The entries not assigned to a listed device or VM are not shown here: one quiet link with their number leads to
// their subpage (`UnassignedScreen`), and it is absent while there are none. Live values, reads and the windowed
// list: `view.tsx`.
//
// Admins of the organization also get a link to the page "Device load" (DEVICE-LOAD), the view `?view=load` of this
// route (`DeviceLoad.tsx`).
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { useOrgView } from '../tasks/hooks';
import { DeviceLoadPage } from './DeviceLoad';
import { unassignedCount } from './tree';
import { OverviewNotes, TreeList, useMonitoringView } from './view';

/** The query of the view "Device load" of the monitoring route. */
export const LOAD_VIEW = 'load';

export function MonitoringScreen() {
  const { org } = useParams() as { org: string };
  const [search] = useSearchParams();
  return search.get('view') === LOAD_VIEW ? <DeviceLoadPage org={org} /> : <MonitoringPage />;
}

function MonitoringPage() {
  const { t } = useI18n();
  const view = useMonitoringView('assigned');
  const { org, overview, tree } = view;
  const { state, userId } = useOrgView(org);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const low = overview?.devices.filter((item) => item.capacity_low).length ?? 0;
  const unassigned = tree === null ? 0 : unassignedCount(tree);
  return (
    <section className="flex flex-col gap-4 p-4" data-testid="monitoring.screen">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-xl font-semibold" data-testid="monitoring.title">
          {t('monitoring.title')}
        </h1>
        <div className="flex flex-wrap gap-4">
          {admin && (
            <Link
              className="inline-flex min-h-11 items-center text-sm text-gray-700 underline"
              to={`/o/${encodeURIComponent(org)}/monitoring?view=${LOAD_VIEW}`}
              data-testid="monitoring.load.link"
            >
              {t('monitoring.load.link')}
            </Link>
          )}
          {unassigned > 0 && (
            <Link
              className="inline-flex min-h-11 items-center text-sm text-gray-700 underline"
              to={`/o/${encodeURIComponent(org)}/monitoring/unassigned`}
              data-testid="monitoring.unassigned.link"
              data-count={unassigned}
            >
              {t('monitoring.unassigned.link', { count: unassigned })}
            </Link>
          )}
        </div>
      </div>
      {low > 0 && (
        <p className="rounded bg-red-50 p-3 text-red-900" role="status" data-testid="monitoring.capacity-warning">
          {t('monitoring.capacity-warning', { count: low })}
        </p>
      )}
      <OverviewNotes view={view} />
      <TreeList
        view={view}
        testId="monitoring.devices"
        empty={
          <p className="text-gray-600" data-testid="monitoring.empty">
            {t('monitoring.empty')}
          </p>
        }
      />
    </section>
  );
}
