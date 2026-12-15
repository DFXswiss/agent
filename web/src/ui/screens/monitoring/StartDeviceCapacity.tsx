// The device capacity on the start page (ADR-1291; owner, 2026-12-15: "das sind die 2 wichtigsten Kernmarken"), below
// "Net free over time" of the subscriptions while the hub has `start_device_capacity` on: the heading "Devices: net
// free", the link to the monitoring page, the chart "Net free over time" of the devices (`CapacityChart`, the same
// component, route and range switch as on the monitoring page) and below it the hourly charts of the used device
// capacity (`RunnerHoursChart`, the same component as on the monitoring page). Open, not closed as on the monitoring
// page: the start page shows its two charts at once (ADR-1189 section 1 for the chart of the subscriptions).
//
// Part of the lazily loaded chunk of the screens, like the start page (`NetFreeScreen`) that shows it, so the first
// load of the app does not grow by it; the chart code (uPlot) loads on first use as on the monitoring page. It reads
// what the monitoring page reads with the same rights - a member of the organization, the workgroups the member reads
// -, and shows nothing until the organization is known as one the user is a member of.
import '../../../core/i18n/lazy/monitoring';
import { Link } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { useOrgView } from '../tasks/hooks';
import { CapacityChart } from './CapacityCharts';
import { RunnerHoursChart } from './RunnerHoursChart';

export function StartDeviceCapacity({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { state } = useOrgView(org);
  if (state === null) return null;
  return (
    <section className="flex min-w-0 flex-col gap-3" data-testid="home.devices" aria-labelledby="home-devices-heading">
      <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-2">
        <h2 id="home-devices-heading" className="text-lg font-semibold" data-testid="home.devices.heading">
          {t('monitoring.start.heading')}
        </h2>
        <Link
          className="inline-flex min-h-11 items-center text-sm text-blue-800 underline"
          to={`/o/${encodeURIComponent(org)}/monitoring`}
          data-testid="home.devices.link"
        >
          {t('monitoring.start.link')}
        </Link>
      </div>
      <CapacityChart org={org} />
      <RunnerHoursChart org={org} />
    </section>
  );
}
