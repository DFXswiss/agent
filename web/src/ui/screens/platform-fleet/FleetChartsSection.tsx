// Where the charts of the platform overview stand (06-web.md section 7.6): above the devices of the landing page, open
// at load by the owner's order of 2026-12-26 (an exception to 06-web.md section 12.3c C6, as on "My subscriptions"), and
// in the page of one device, a disclosure closed by default (C6). Each keeps a person's choice in the address (`?charts=1`
// opens, `?charts=0` closes) and its padlock keeps it. The disclosure renders its content only while it is open, so the
// reads of the series start only then, and the chart library itself loads lazily (`Chart`), as on the monitoring page.
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/platform-fleet';
import { deviceSection, platformSection } from '../../../core/calm/collapse';
import { Disclosure } from '../../calm/Disclosure';
import { useI18n } from '../../i18n';
import { DeviceCharts, PlatformCharts, PlatformRange } from './FleetCharts';

/** The address key that opens the charts. */
const CHARTS_KEY = 'charts';

/** The platform's free capacity and work over time, above the devices of the landing page: open at load (the owner's order of
 *  2026-12-26, "Here I miss the charts"; C6 exception, 06-web.md section 12.3c), a person may still close it. */
export function PlatformChartsSection() {
  const { t } = useI18n();
  return (
    <Disclosure
      summary={t('platform-fleet.charts.title')}
      heading={2}
      urlKey={CHARTS_KEY}
      lockId={platformSection('fleet.charts')}
      defaultOpen
      // the range switch on the heading's line while the charts are open, so it takes no line of its own (C2)
      aside={(open) => open && <PlatformRange />}
      testId="platform-fleet.charts.disclosure"
    >
      <PlatformCharts />
    </Disclosure>
  );
}

/** The course of what is free of one device and of its CPU, memory and disk, on its page. */
export function DeviceChartsSection({ device }: { readonly device: string }) {
  const { t } = useI18n();
  return (
    <Disclosure
      summary={t('platform-fleet.charts.device.title')}
      heading={2}
      urlKey={CHARTS_KEY}
      lockId={deviceSection(device, 'charts')}
      testId="platform-fleet.device.charts.disclosure"
    >
      <DeviceCharts device={device} />
    </Disclosure>
  );
}
