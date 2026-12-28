// The device capacity on the start page (ADR-1291; owner, 2026-12-15: "das sind die 2 wichtigsten Kernmarken"), below
// "Net free over time" of the subscriptions while the hub has `start_device_capacity` on: the heading "Devices: net
// free", the link to the monitoring page, the chart "Net free over time" of the devices (`CapacityChart`, the same
// component and route as on the monitoring page) and below it the hourly charts of the used device capacity
// (`RunnerHoursChart`, the same component as on the monitoring page). All of them follow the one period at the top of
// the start page and have no range switch here (ADR-3861). A collapsible monitoring section with
// its lock (`calm/Disclosure.tsx`): its heading and the link stay in sight; the charts are open, not closed as on the
// monitoring page – the start page shows its two charts at once (ADR-1189 section 1) – until the person closes or
// locks them (this page reads no warning of the devices, so nothing reopens them by itself).
//
// Part of the lazily loaded chunk of the screens, like the start page (`NetFreeScreen`) that shows it, so the first
// load of the app does not grow by it; the chart code (uPlot) loads on first use as on the monitoring page. It reads
// what the monitoring page reads with the same rights - a member of the organization, the workgroups the member reads
// -, and shows nothing until the organization is known as one the user is a member of; the charts read only while
// the section is open.
import '../../../core/i18n/lazy/home';
import '../../../core/i18n/lazy/monitoring';
import { Link } from 'react-router-dom';
import { orgSection } from '../../../core/calm/collapse';
import { capacityRange } from '../../../core/monitoring/capacity';
import { Disclosure } from '../../calm/Disclosure';
import { useI18n } from '../../i18n';
import { useOrgView } from '../tasks/hooks';
import { CapacityChart } from './CapacityCharts';
import { RunnerHoursChart } from './RunnerHoursChart';

/** `period`: the ID of the page's period, one of the ranges of these charts as well. */
export function StartDeviceCapacity({ org, period }: { readonly org: string; readonly period: string }) {
  const { t } = useI18n();
  const range = capacityRange(period);
  const { state } = useOrgView(org);
  if (state === null) return null;
  const title = t('monitoring.start.heading');
  return (
    <section className="flex min-w-0 flex-col gap-4" data-testid="home.devices" aria-label={title}>
      <Disclosure
        summary={<span data-testid="home.devices.heading">{title}</span>}
        name={title}
        heading={2}
        lockId={orgSection(org, 'home.devices')}
        defaultOpen
        aside={
          <Link
            className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8"
            to={`/o/${encodeURIComponent(org)}/monitoring`}
            data-testid="home.devices.link"
          >
            {t('monitoring.start.link')}
          </Link>
        }
        testId="home.devices.section"
      >
        <div className="flex min-w-0 flex-col gap-4">
          <CapacityChart org={org} period={range} />
          <RunnerHoursChart org={org} period={range} />
        </div>
      </Disclosure>
    </section>
  );
}
