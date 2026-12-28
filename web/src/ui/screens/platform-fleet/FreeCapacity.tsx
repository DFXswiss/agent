// The head figure of the platform overview (06-web.md section 7.6), the first thing in its card of tiles: how much of the
// whole platform is still free ("38.1% free" with its bar, the look of "Model availability", `calm/FreeShare.tsx`) and how
// many devices are usable, by their state alone. The (i) of the card's heading (`FreeInfo`) says what the figure means and
// when it was measured, so on a phone the figure and the count fit on one line (ADR-796 C2).
//
// Every figure is the hub's (rule E-58): `free` is the newest computed 300-s step of the series the chart "Free capacity
// of the platform" draws, `summary.usable` its count of the devices. Without a current measurement the page says so in
// words: no bar, never 0 % and never an older value. The figure always shows its one decimal place ("38.0% free").
import '../../../core/i18n/lazy/platform-fleet';
import type { Fleet } from '../../../core/platform/fleet';
import { fleetCounts } from '../../../core/platform/fleet-view';
import { FREE_ROW, FreeShare } from '../../calm/FreeShare';
import { Info } from '../../calm/Info';
import { useI18n } from '../../i18n';
import { useUnits } from '../monitoring/units';
import { useFreeText, useMeasuredTime } from './FleetState';

export function FreeCapacity({ fleet }: { readonly fleet: Fleet }) {
  const { t } = useI18n();
  const units = useUnits();
  const freeText = useFreeText(true);
  const { devices, usable } = fleetCounts(fleet);
  const free = fleet.free;
  return (
    // no more room below than the tiles need: the page keeps within the calm-page height (ADR-796 C2)
    <div className={`${FREE_ROW} px-4 pb-1.5 md:pb-2`} data-testid="platform-fleet.free">
      {free === null || free.pct === null ? (
        <span data-testid="platform-fleet.free.none">{t('platform-fleet.free.none')}</span>
      ) : (
        <FreeShare text={freeText(free.pct)} percent={free.pct} testId="platform-fleet.free.pct" />
      )}
      {usable !== null && (
        <span data-testid="platform-fleet.free.usable">
          {t(devices === 1 ? 'platform-fleet.free.usable.one' : 'platform-fleet.free.usable.many', {
            usable: units.number(usable),
            count: units.number(devices),
          })}
        </span>
      )}
    </div>
  );
}

/** The (i) of the card's heading: which resource decides the figure, what usable means, and the step it was measured in. */
export function FreeInfo({ fleet: { free } }: { readonly fleet: Fleet }) {
  const { t } = useI18n();
  const units = useUnits();
  const timeOf = useMeasuredTime();
  return (
    <Info topic={t('platform-fleet.charts.load')} testId="platform-fleet.free.info">
      {t('platform-fleet.free.info')}
      {free !== null && free.pct !== null && (
        <span className="mt-2 block" data-testid="platform-fleet.free.info.measured">
          {t(free.measured === 1 ? 'platform-fleet.free.measured.one' : 'platform-fleet.free.measured.many', {
            at: timeOf(free.ts),
            count: units.number(free.measured),
          })}
        </span>
      )}
    </Info>
  );
}
