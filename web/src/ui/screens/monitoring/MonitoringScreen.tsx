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
import '../../../core/i18n/lazy/vm-memory';
import { Link } from 'react-router-dom';
import { alarmed } from '../../../core/monitoring/memory';
import { hostShort } from '../../../core/org/capacity';
import { useI18n } from '../../i18n';
import { unassignedCount } from './tree';
import { useUnits } from './units';
import { OverviewNotes, TreeList, useMonitoringView } from './view';

export function MonitoringScreen() {
  const { t } = useI18n();
  const units = useUnits();
  const view = useMonitoringView('assigned');
  const { org, overview, tree } = view;
  const lowDevices = overview?.devices.filter((item) => item.capacity_low) ?? [];
  const low = lowDevices.length;
  // red while a host itself is short; amber while every low device only has its RAM promised or queued for (the badge
  // of each device names which, CAPACITY-STATE)
  const red = lowDevices.some((item) => hostShort(item.capacity_reasons));
  // the VMs and work VMs whose memory inside raised an alarm, also while their device is closed (08-monitoring.md
  // section 1.1)
  const pressed = overview === null ? 0 : alarmed([...overview.vms, ...overview.workvms]).length;
  const unassigned = tree === null ? 0 : unassignedCount(tree);
  return (
    <section className="flex flex-col gap-4 p-4" data-testid="monitoring.screen">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-xl font-semibold" data-testid="monitoring.title">
          {t('monitoring.title')}
        </h1>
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
      {low > 0 && (
        <p
          className={`rounded p-3 ${red ? 'bg-red-50 text-red-900' : 'bg-amber-50 text-amber-900'}`}
          role="status"
          data-testid="monitoring.capacity-warning"
          data-tone={red ? 'red' : 'amber'}
        >
          {t('monitoring.capacity-warning', { count: low })}
        </p>
      )}
      {pressed > 0 && (
        <p className="rounded bg-red-50 p-3 text-red-900" role="status" data-testid="monitoring.memory-warning">
          {t('vm-memory.warning', { count: units.number(pressed) })}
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
