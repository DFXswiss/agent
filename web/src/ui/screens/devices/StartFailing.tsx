// Rule E-78 point 6, task 01a29cae: the one badge of a device whose starts the hub counts as failing, shown by the device
// card (`DeviceCard.tsx`) and the platform overview (`platform-fleet/PlatformFleetScreen.tsx`) alike: "Starts failing" /
// "Starts scheitern" in the bad tone, followed by the count and the window in words. The hub judges (`start_failures`);
// the client compares nothing.
import '../../../core/i18n/lazy/device-card';
import { type DeviceStartFailures, startFailing } from '../../../core/org/start-failures';
import { StateLabel } from '../../calm/StateLabel';
import { useI18n } from '../../i18n';

/** The badge for `failures` while the hub takes the device out of the placement for them, else nothing. `testId`
 *  names the badge, `${testId}.state` its state word; the badge carries the count as data. */
export function StartFailing(props: {
  readonly failures: DeviceStartFailures | null | undefined;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const found = startFailing(props.failures);
  if (found === null) return null;
  const minutes = String(Math.round(found.window_seconds / 60));
  return (
    <span
      className="flex min-w-0 flex-wrap items-center gap-x-2"
      data-testid={props.testId}
      data-count={String(found.count)}
    >
      <StateLabel label={t('device-card.start-failing')} tone="bad" testId={`${props.testId}.state`} />
      <span className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]">
        {t('device-card.start-failing.detail', { count: String(found.count), minutes })}
      </span>
    </span>
  );
}
