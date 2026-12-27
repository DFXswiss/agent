// Where the charts of the platform overview stand (06-web.md section 7.6): above the devices of the landing page and in
// the page of one device, each a disclosure closed by default (06-web.md section 12.3c C6) that an address opens
// (`?charts=1`) and its padlock keeps open. The disclosure renders its content only while it is open, so the reads of
// the series start only then, and the chart library itself loads lazily (`Chart`), as on the monitoring page.
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/platform-fleet';
import { deviceSection, platformSection } from '../../../core/calm/collapse';
import { Disclosure } from '../../calm/Disclosure';
import { useI18n } from '../../i18n';
import { DeviceCharts, PlatformCharts } from './FleetCharts';

/** The address key that opens the charts. */
const CHARTS_KEY = 'charts';

/** The platform's load and work over time, above the devices of the landing page. */
export function PlatformChartsSection() {
  const { t } = useI18n();
  return (
    <Disclosure
      summary={t('platform-fleet.charts.title')}
      heading={2}
      urlKey={CHARTS_KEY}
      lockId={platformSection('fleet.charts')}
      testId="platform-fleet.charts.disclosure"
    >
      <PlatformCharts />
    </Disclosure>
  );
}

/** The course of one device's load, CPU, memory and disk, on its page. */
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
