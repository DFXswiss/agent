// Task 01a2cba7: the one badge of a device with operations that wait for their start, shown by the device card
// (`DeviceCard.tsx`) and the page of one device (`platform-fleet/PlatformFleetScreen.tsx`) alike: "Operations waiting" /
// "Operationen warten" in the bad tone, followed by their number and the age of the oldest. The hub counts
// (`operations_waiting`); the client compares nothing.
import '../../../core/i18n/lazy/device-card';
import type { DeviceOperationsWaiting } from '../../../core/org/operations-waiting';
import { StateLabel } from '../../calm/StateLabel';
import { useI18n } from '../../i18n';

/** The badge while the hub counts any, else nothing. `testId` names the badge, `${testId}.state` its state word. */
export function OperationsWaiting(props: {
  readonly waiting: DeviceOperationsWaiting | null | undefined;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const found = props.waiting;
  if (found == null || found.count === 0) return null;
  const minutes = String(Math.floor((found.oldest_seconds ?? found.limit_seconds) / 60));
  return (
    <span
      className="flex min-w-0 flex-wrap items-center gap-x-2"
      data-testid={props.testId}
      data-count={String(found.count)}
    >
      <StateLabel label={t('device-card.operations-waiting')} tone="bad" testId={`${props.testId}.state`} />
      <span className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]">
        {t('device-card.operations-waiting.detail', { count: String(found.count), minutes })}
      </span>
    </span>
  );
}
