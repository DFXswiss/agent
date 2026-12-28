// Rule E-78 (runner devices are interchangeable): the badge of a device that announces other features than the other
// runner devices, shown by the platform overview (`platform-fleet/PlatformFleetScreen.tsx`): "Differs from the other
// devices" / "Weicht von den anderen Geräten ab" in the warn tone, followed by the features it has more and those it
// lacks. The hub judges (`feature_difference`); the client compares nothing.
import '../../../core/i18n/lazy/device-card';
import type { DeviceFeatureDifference } from '../../../core/org/feature-difference';
import { StateLabel } from '../../calm/StateLabel';
import { useI18n } from '../../i18n';

/** The badge for `difference`, nothing for a device that does not differ. `testId` names the badge, `${testId}.state`
 *  its state word. */
export function FeaturesDiffer(props: {
  readonly difference: DeviceFeatureDifference | null | undefined;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const found = props.difference;
  if (found === null || found === undefined) return null;
  const parts = [
    ...(found.extra.length > 0 ? [t('device-card.features-differ.extra', { names: found.extra.join(', ') })] : []),
    ...(found.missing.length > 0
      ? [t('device-card.features-differ.missing', { names: found.missing.join(', ') })]
      : []),
  ];
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2" data-testid={props.testId}>
      <StateLabel label={t('device-card.features-differ')} tone="warn" testId={`${props.testId}.state`} />
      <span className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]">{parts.join(' · ')}</span>
    </span>
  );
}
