// Memory inside a VM for the monitoring and the platform overview (06-web.md sections 7.6 and 9.1, 08-monitoring.md
// section 1.1): the runner's light (enough reserve, tight, at the limit) with its reasons, MemAvailable against the
// VM's RAM, the reserve, the memory pressure (PSI `some`/`full` over 60 s), the processes ended for lack of memory and
// whether swap is set up. The host value of the VM (what the VM process holds on the host) is shown by the caller as
// an extra, labelled as such (`vm-memory.host`).
import '../../../core/i18n/lazy/vm-memory';
import type { MetricSample } from '../../../core/monitoring/overview';
import { formatPsi, type MemoryState, vmMemory } from '../../../core/monitoring/memory';
import { useI18n } from '../../i18n';
import { StateLabel } from '../../calm/StateLabel';
import type { Tone } from '../../calm/tone';
import { Metric, orNone } from './parts';
import { useUnits } from './units';

/** The tone of the light (its ring: enough reserve passed, tight waiting, at the limit failed). */
const TONES: Readonly<Record<MemoryState, Tone>> = { ok: 'good', tight: 'warn', full: 'bad' };

/** The light of a VM's memory with its reasons (nothing while the memory inside the VM was not measured). */
export function MemoryBadge(props: { readonly sample: MetricSample | null; readonly prefix: string }) {
  const { t } = useI18n();
  const memory = vmMemory(props.sample);
  if (memory === null) return null;
  const reasons = memory.alarms.map((alarm) => t(`vm-memory.alarm.${alarm}`)).join(', ');
  return (
    <StateLabel
      label={
        reasons === '' ? t(`vm-memory.state.${memory.state}`) : `${t(`vm-memory.state.${memory.state}`)}: ${reasons}`
      }
      tone={TONES[memory.state]}
      code={memory.state}
      testId={`${props.prefix}.memory-state`}
      data={{ 'data-alarms': memory.alarms.join(',') }}
      wrap
      {...(memory.alarms.length > 0 && { role: 'status' as const })}
    />
  );
}

/** The values of the memory inside the VM, as cells of the caller's `<dl>`. */
export function MemoryInside(props: { readonly sample: MetricSample | null; readonly prefix: string }) {
  const { t, locale } = useI18n();
  const units = useUnits();
  const memory = vmMemory(props.sample);
  const prefix = props.prefix;
  if (memory === null)
    return (
      <Metric label={t('vm-memory.available')} testId={`${prefix}.inside`}>
        {t('vm-memory.unmeasured')}
      </Metric>
    );
  const available = t('vm-memory.available.value', {
    available: units.bytes(memory.availableBytes),
    total: units.bytes(memory.totalBytes),
    percent: orNone(memory.availableShare, units.percent),
  });
  const psi = (value: number | null) => orNone(value, (percent) => formatPsi(percent, locale));
  return (
    <>
      <Metric label={t('vm-memory.available')} testId={`${prefix}.inside`}>
        {available}
      </Metric>
      <Metric label={t('vm-memory.reserve')} testId={`${prefix}.reserve`}>
        {t('vm-memory.reserve.value', { reserve: units.bytes(memory.reserveBytes) })}
      </Metric>
      <Metric label={t('vm-memory.pressure')} testId={`${prefix}.pressure`}>
        {memory.someAvg60 === null && memory.fullAvg60 === null
          ? t('vm-memory.pressure.none')
          : t('vm-memory.pressure.value', { some: psi(memory.someAvg60), full: psi(memory.fullAvg60) })}
      </Metric>
      <Metric label={t('vm-memory.oom')} testId={`${prefix}.oom`}>
        {memory.oomKills === null ? t('vm-memory.oom.none') : units.number(memory.oomKills)}
      </Metric>
      <Metric label={t('vm-memory.swap')} testId={`${prefix}.swap`}>
        {memory.swapTotalBytes === null
          ? t('vm-memory.swap.unknown')
          : memory.swapTotalBytes === 0
            ? t('vm-memory.swap.none')
            : units.bytes(memory.swapTotalBytes)}
      </Metric>
    </>
  );
}
