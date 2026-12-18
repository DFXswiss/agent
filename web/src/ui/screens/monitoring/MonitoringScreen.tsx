// Monitoring of an organization (06-web.md section 9.1, route `/o/:org/monitoring`, right org:member; 08-monitoring.md
// section 6): the warnings over everything the member sees – the hub's count of the devices with low capacity and of
// the VMs and work VMs with a memory alarm –, the quiet link to the entries not assigned to a listed device or VM
// (`UnassignedScreen`, absent while there are none) and the link to the devices. The devices themselves, with their
// measured values, their VMs, sessions and work VMs and the charts of each, are shown once, on the page "Devices"
// (`devices/DeviceCard.tsx`, ADR-760, ADR-642): this page repeats none of them. The numbers of the warnings and of the
// link are the hub's (`summary` of the overview, counted before the session cap). Live values and reads: `view.tsx`.
// Below, while the hub has the feature `device_capacity_charts` on, the two device capacity charts, each closed until
// asked for (`CapacityCharts.tsx`, 08-monitoring.md section 6.3), and while it has `start_device_capacity` on the
// hourly charts of the used device capacity, closed the same way (`RunnerHoursChart.tsx`, ADR-1291).
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/device-card';
import '../../../core/i18n/lazy/vm-memory';
import { Link } from 'react-router-dom';
import { deviceCapacityChartsOn } from '../../../core/monitoring/capacity';
import { startDeviceCapacityOn } from '../../../core/monitoring/start-switch';
import { hostShort } from '../../../core/org/capacity';
import { Disclosure } from '../../calm/Disclosure';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { orgSection } from '../../../core/calm/collapse';
import { CapacityCharts } from './CapacityCharts';
import { DeviceTiles } from './DeviceTiles';
import { RunnerHoursChart } from './RunnerHoursChart';
import { useUnits } from './units';
import { loadOverview } from '../../../core/store/slices/monitoring';
import { OverviewError, useOverview } from './view';
import { PAGE, PageHead } from '../../calm/Page';
import { StateLabel } from '../../calm/StateLabel';

/** A quiet tool in the head of the page (the prototype's ghost button): no frame, the secondary text colour, a
 *  surface on hover; "Read again" and the two ways on look alike. */
const READ_AGAIN =
  'inline-flex min-h-11 items-center rounded-lg px-4 text-sm font-medium text-gray-700 hover:bg-gray-100 ' +
  'hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-10';
const HEAD_LINK = READ_AGAIN;

export function MonitoringScreen() {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const units = useUnits();
  // the device capacity charts only where the hub has them switched on (08-monitoring.md section 6.3)
  const charts = useStore(deviceCapacityChartsOn, app.store);
  // the hourly charts of the used device capacity, closed until asked for like the two above (ADR-1291)
  const hours = useStore(startDeviceCapacityOn, app.store);
  // the overview alone: this page shows no session, so it reads no task titles (`useOverview`)
  const view = useOverview();
  const { org, overview, entry } = view;
  const summary = overview?.summary ?? null;
  const low = summary?.capacity_low ?? 0;
  // red while a host itself is short; amber while every listed low device only has its RAM promised or queued for (the
  // badge of each device names which, CAPACITY-STATE)
  const red = overview?.devices.some((item) => item.capacity_low && hostShort(item.capacity_reasons)) ?? false;
  // the VMs and work VMs whose memory inside raised an alarm, also while their device is closed (08-monitoring.md
  // section 1.1)
  const pressed = summary?.memory_alarms ?? 0;
  const unassigned = summary?.unassigned ?? 0;
  const devices = `/o/${encodeURIComponent(org)}/devices`;
  return (
    <section className={PAGE} data-testid="monitoring.screen">
      {/* the design's head: the heading, the ways to the tasks without a device and to the devices as its tools */}
      <PageHead
        title={<span data-testid="monitoring.title">{t('monitoring.title')}</span>}
        tools={
          <>
            {/* the prototype's "Read again": the overview read at once, not only on its interval */}
            <button
              type="button"
              className={READ_AGAIN}
              onClick={() => void loadOverview(app.tasks, org)}
              data-testid="monitoring.reload"
            >
              {t('monitoring.reload')}
            </button>
            {unassigned > 0 && (
              <Link
                className={HEAD_LINK}
                to={`/o/${encodeURIComponent(org)}/monitoring/unassigned`}
                data-testid="monitoring.unassigned.link"
                data-count={unassigned}
              >
                {t('monitoring.unassigned.link', { count: unassigned })}
              </Link>
            )}
            <Link className={HEAD_LINK} to={devices} data-testid="monitoring.devices.link">
              {t('device-card.monitoring-link')}
            </Link>
          </>
        }
        testId="monitoring.head"
      />
      {overview === null && entry.status === 'loading' && (
        <p className="text-gray-600" role="status" data-testid="monitoring.loading">
          {t('monitoring.loading')}
        </p>
      )}
      <OverviewError view={view} />
      {/* the warnings as the design's state: a ring with its words (red while a host is short, else the wait ring) */}
      {low > 0 && (
        <p role="status" data-testid="monitoring.capacity-warning" data-tone={red ? 'red' : 'amber'}>
          <StateLabel label={t('monitoring.capacity-warning', { count: low })} tone={red ? 'bad' : 'warn'} wrap />
        </p>
      )}
      {pressed > 0 && (
        <p role="status" data-testid="monitoring.memory-warning">
          <StateLabel label={t('vm-memory.warning', { count: units.number(pressed) })} tone="bad" wrap />
        </p>
      )}
      {overview !== null && low === 0 && pressed === 0 && (
        <p data-testid="monitoring.calm">
          <StateLabel label={t('device-card.calm')} tone="good" wrap />
        </p>
      )}
      {/* the devices as the prototype's tiles and table, from the overview the page reads */}
      {overview !== null && <DeviceTiles org={org} overview={overview} />}
      {/* each section closed while calm, the net free chart open by itself while the hub reports low capacity, each with
          its lock (`calm/Disclosure.tsx`) */}
      {charts && <CapacityCharts org={org} attention={low > 0} />}
      {hours && (
        <Disclosure
          summary={t('monitoring.hours.title')}
          urlKey="hours"
          heading={2}
          lockId={orgSection(org, 'monitoring.hours')}
          testId="monitoring.hours.disclosure"
        >
          <RunnerHoursChart org={org} />
        </Disclosure>
      )}
    </section>
  );
}
