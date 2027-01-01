// Task 01a2cba7: the one badge of a device with operations that wait for their start, shown by the device card
// (`DeviceCard.tsx`) and the page of one device (`platform-fleet/PlatformFleetScreen.tsx`) alike: "Operations waiting" /
// "Operationen warten" in the bad tone, followed by their number and the age of the oldest. The hub counts
// (`operations_waiting`) and sends every change as a live frame (`core/store/slices/deviceWaiting.ts`), so the badge
// comes, changes and goes with the event; the client judges nothing.
import '../../../core/i18n/lazy/device-card';
import { type DeviceOperationsWaiting, newerWaiting } from '../../../core/org/operations-waiting';
import { StateLabel } from '../../calm/StateLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

/** The badge while the hub counts any, else nothing. `waiting` is what the page's list says of the device. `testId`
 *  names the badge, `${testId}.state` its state word. */
export function OperationsWaiting(props: {
  readonly device: string;
  readonly waiting: DeviceOperationsWaiting | null | undefined;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const pushed = useStore((state) => state.deviceWaiting[props.device], app.store);
  const found = newerWaiting(props.waiting, pushed);
  if (found === null || found.oldest_seconds === null) return null;
  const minutes = String(Math.floor(found.oldest_seconds / 60));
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
