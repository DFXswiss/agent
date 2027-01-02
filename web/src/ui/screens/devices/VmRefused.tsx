// ADR-5880 section 2: the badge of a device that refused the start of a VM and whose figures have not changed since,
// with what was short, what the VM needed and what the device had free. The hub judges (`vm_refusal`); the client
// compares no figures. Every change comes as a live frame (`core/store/slices/deviceRefusal.ts`), so the badge comes
// and goes with the event.
import '../../../core/i18n/lazy/device-card';
import { type DeviceVmRefusal, standingRefusal } from '../../../core/org/vm-refusal';
import { StateLabel } from '../../calm/StateLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

/** The badge while a refusal stands, else nothing. `refusal` is what the page's list says of the device. `testId` names
 *  the badge, `${testId}.state` its state word. */
export function VmRefused(props: {
  readonly device: string;
  readonly refusal: DeviceVmRefusal | undefined;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const { app } = useAppEnv();
  const pushed = useStore((state) => state.deviceRefusal[props.device], app.store);
  const found = standingRefusal(props.refusal, pushed);
  if (found === null) return null;
  const gib = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
  return (
    <span
      className="flex min-w-0 flex-wrap items-center gap-x-2"
      data-testid={props.testId}
      data-resource={found.resource}
    >
      <StateLabel label={t('device-card.vm-refused')} tone="warn" testId={`${props.testId}.state`} />
      <span className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]">
        {t(found.resource === 'disk' ? 'device-card.vm-refused.disk' : 'device-card.vm-refused.memory', {
          need: gib.format(found.need_mib / 1024),
          free: gib.format(found.free_mib / 1024),
        })}
      </span>
    </span>
  );
}
