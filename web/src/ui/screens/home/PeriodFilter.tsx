// The one period of the start page (06-web.md section 4.0, ADR-3861): the filter line directly under the head of both
// forms of the page, with one switch of the ranges 1 h, 5 h, 24 h, 7 d, 30 d and 90 d. Every chart and every other figure
// of the page that depends on a period follows it; none has a switch of its own there. The choice is in the address
// (`?range=`), so a reload and a link keep it; without it, and with one the page does not know, the default counts. The
// ranges of the charts of the subscriptions and of the devices are the same six under the same names.
import { DEFAULT_HISTORY_RANGE, HISTORY_RANGES, historyRange } from '../../../core/subscriptions/summary';
import { useQueryParam } from '../../calm/useQuery';
import { RangeSwitch } from '../../charts/RangeSwitch';
import { useI18n } from '../../i18n';

/** The query parameter of the page's period. */
export const PERIOD_KEY = 'range';

/** The ID of the page's period and its change; the default leaves the address as it is. */
export function usePeriod(): readonly [string, (id: string) => void] {
  const [value, setValue] = useQueryParam(PERIOD_KEY);
  return [historyRange(value).id, (id) => setValue(id === DEFAULT_HISTORY_RANGE ? null : id)];
}

export function PeriodFilter({
  period,
  onPeriod,
}: {
  readonly period: string;
  readonly onPeriod: (id: string) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1" data-testid="home.filters">
      {/* the words of the switch's own name, for the eye alone */}
      <span className="text-sm text-gray-600" aria-hidden="true">
        {t('monitoring.range.label')}
      </span>
      <RangeSwitch ranges={HISTORY_RANGES} value={historyRange(period)} onChange={onPeriod} testId="home.period" />
    </div>
  );
}
