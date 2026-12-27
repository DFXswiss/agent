// KONZEPT E-89, ADR-1299: the one badge of a device whose runner the hub judged below the minimum runner version, shown
// by the device card (`DeviceCard.tsx`; the platform overview names it as a reason of the device's one state instead):
// "Outdated" / "Veraltet" in the bad tone, followed by the running and the minimum version in words, "Runner version
// unknown" where the runner reported no valid version. The hub judges (`runner_version`); the client compares nothing.
import '../../../core/i18n/lazy/device-card';
import type { DeviceRunnerVersion } from '../../../core/org/runner-version';
import { StateLabel } from '../../calm/StateLabel';
import { useI18n } from '../../i18n';

/** The badge for `version` when the hub judged it below the minimum, else nothing. `testId` names the badge,
 *  `${testId}.state` its state word; the badge carries the running and the expected version as data. */
export function RunnerBelow(props: {
  readonly version: DeviceRunnerVersion | null | undefined;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const { version, testId } = props;
  if (version?.state !== 'below_minimum_version') return null;
  const expected = String(version.expected);
  return (
    <span
      className="flex min-w-0 flex-wrap items-center gap-x-2"
      data-testid={testId}
      data-running={String(version.running ?? '')}
      data-expected={expected}
    >
      <StateLabel label={t('device-card.runner-below')} tone="bad" code={version.state} testId={`${testId}.state`} />
      <span className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]">
        {version.running === null
          ? t('device-card.runner-below.unknown', { expected })
          : t('device-card.runner-below.detail', { running: String(version.running), expected })}
      </span>
    </span>
  );
}
