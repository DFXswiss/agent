// The load score of a device as one figure (06-web.md section 7.3, ADR-819 section 10, contracts/changes/E-71.md):
// "Load 63%" – the one number the hub places new sessions by, read from `load` of the device row and written as a
// percentage of the reader's locale (`formatPercent`, the formatter of the monitoring and the calm pages; criterion C10
// of ADR-796: the fleet's device page is a calm page). The devices page
// shows it on the device card with its two inputs as bars (`CapacityBars`), its one place; only the fleet page names it
// as well, on the page of one device through this same component, beside the capacity warning (the monitoring page
// shows no score). A score the hub does not count as fresh is greyed with "no current measurement"; a device that never
// reported one shows a dash. The hub judges the age (`fresh`); the client only formats. The texts are the lazily
// added area `capacity`.
import '../../../core/i18n/lazy/capacity';
import { formatPercent } from '../../../core/monitoring/units';
import type { DeviceLoad } from '../../../core/org/capacity';
import { useI18n } from '../../i18n';

export function LoadFigure({ load, testId }: { readonly load: DeviceLoad | null; readonly testId: string }) {
  const { t, locale } = useI18n();
  if (load === null) {
    return (
      <span className="text-sm text-gray-700" data-testid={testId} data-load="none">
        {t('capacity.load.none')}
      </span>
    );
  }
  return (
    <span
      className={`text-sm tabular-nums ${load.fresh ? 'text-gray-900' : 'text-gray-600'}`}
      data-testid={testId}
      data-load={load.fresh ? 'fresh' : 'stale'}
    >
      {t(load.fresh ? 'capacity.load' : 'capacity.load.stale', {
        score: formatPercent(load.score_pct / 100, locale),
      })}
    </span>
  );
}
