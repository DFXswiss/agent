// What fills a device's disk (contracts/changes/STORAGE-NOTICE.md), shown by the platform overview: stopped VMs held for
// longer than the hub's bound with their size, and a disk that takes no further VM start or not the next image build. The
// hub judges (`storage_notice`). A row of the device list says it in short (`detail` false); the page of the device also names each
// cause with its number of VMs and since when the oldest holds.
import '../../../core/i18n/lazy/device-card';
import type { StorageNotice } from '../../../core/org/storage-notice';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { useUnits } from '../monitoring/units';

/** The warning for `notice`, nothing without one. `testId` names it, `${testId}.held`, `.low` and `.reason` its parts. */
export function StorageWarning(props: {
  readonly notice: StorageNotice | null | undefined;
  readonly detail?: boolean;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const units = useUnits();
  const { notice, testId } = props;
  if (notice === null || notice === undefined) return null;
  const { held_vms: held, low_disk: low } = notice;
  return (
    <span className="flex min-w-0 flex-col gap-y-1" data-testid={testId}>
      {low !== null && (
        <span className="flex min-w-0 flex-wrap items-center gap-x-2" data-testid={`${testId}.low`}>
          <StateLabel
            label={low.need === 'build' ? t('device-card.storage.low.build') : t('device-card.storage.low')}
            tone="warn"
            testId={`${testId}.low.state`}
          />
          <span className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]">
            {t('device-card.storage.low.detail', {
              free: units.bytes(low.free_bytes),
              needed: units.bytes(low.needed_bytes),
            })}
          </span>
        </span>
      )}
      {held !== null && (
        <span className="flex min-w-0 flex-wrap items-center gap-x-2" data-testid={`${testId}.held`}>
          <StateLabel label={t('device-card.storage.held')} tone="warn" testId={`${testId}.held.state`} />
          <span className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]">
            {held.bytes === null
              ? units.number(held.count)
              : t('device-card.storage.held.detail', {
                  count: units.number(held.count),
                  size: units.bytes(held.bytes),
                })}
          </span>
        </span>
      )}
      {props.detail === true &&
        held?.reasons.map((item) => (
          <span key={item.reason} className="text-sm text-gray-700" data-testid={`${testId}.reason`}>
            {t(`device-card.storage.reason.${item.reason}`)}: {units.number(item.count)} ·{' '}
            {t('device-card.storage.since')} <TimeLabel at={Date.parse(item.since)} testId={`${testId}.reason.since`} />
          </span>
        ))}
    </span>
  );
}
