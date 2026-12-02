// The memory health of a VM and a work VM on its row (06-web.md section 9.1, 08-monitoring.md sections 1 and 4.1): the
// badge of the hub's `memory_alerts` with its reasons, and the memory pressure (PSI some / full over 10 s) measured
// inside the guest - the memory itself is the row's "Memory" cell, MemTotal - MemAvailable inside the guest, so it
// stands once. An older hub sends neither: no badge and no values. The same
// for the CPU health (CPU-HEALTH): busy share, CPU pressure, load of the vCPUs, and for a work VM the busy share of
// the vCPUs its jobs may use, which its CPU status was judged on. The badge and that share are judgements of now: the
// row leaves them out while its sample is stale (like the device load, `core/monitoring/load.ts`); the values stay,
// greyed with their age.
import { cpuHealth, jobBusyOf, type MemoryAlert, memoryHealth, type Sampled } from '../../../core/monitoring/overview';
import { useI18n } from '../../i18n';
import '../../../core/i18n/lazy/deviceload';
import { Metric, orNone } from './parts';
import { useUnits } from './units';

/** The badge of the memory alerts (nothing while none is flagged). */
export function MemoryAlerts(props: { readonly alerts: readonly MemoryAlert[]; readonly prefix: string }) {
  const { t } = useI18n();
  if (props.alerts.length === 0) return null;
  return (
    <span
      className="rounded bg-red-100 px-2 text-sm text-red-900"
      data-testid={`${props.prefix}.memory-alerts`}
      data-alerts={props.alerts.join(' ')}
    >
      {t('monitoring.memory-alerts', {
        reasons: props.alerts.map((alert) => t(`monitoring.memory-alert.${alert}`)).join(', '),
      })}
    </span>
  );
}

/**
 * The memory pressure of the newest sample (nothing without memory health). The memory itself stands once on the row:
 * the "Memory" cell (`mem_used_bytes`, MemTotal - MemAvailable inside the guest, of the VM's size); a probe that did
 * not answer reads "Not measurable in the VM" here instead.
 */
export function MemoryValues(props: { readonly item: Sampled; readonly prefix: string }) {
  const { t } = useI18n();
  const units = useUnits();
  const health = memoryHealth(props.item.latest);
  if (health === null) return null;
  if (health.probe === 'unavailable')
    return (
      <Metric label={t('monitoring.memory-pressure')} testId={`${props.prefix}.memory-health`}>
        {t('monitoring.probe.unavailable')}
      </Metric>
    );
  return (
    <Metric label={t('monitoring.memory-pressure')} testId={`${props.prefix}.memory-pressure`}>
      {t('monitoring.memory-pressure.value', {
        some: orNone(health.psiSome, units.percent),
        full: orNone(health.psiFull, units.percent),
      })}
    </Metric>
  );
}

/**
 * The CPU health of the newest sample (CPU-HEALTH): the busy share of the vCPUs (`busy`), the CPU pressure and the load
 * of the vCPUs measured inside the guest (nothing without CPU health). A workgroup VM leaves the busy share out: its
 * row's "CPU" cell already shows the same in-guest busy time in cores, so it stands once; a work VM's "CPU" cell is the
 * host's cost of the VM, another figure. The work VM's busy share of its job limit is a judgement of now like the status
 * badges: only while the sample is fresh (`judged`), else it is left out.
 */
export function CpuValues(props: {
  readonly item: Sampled;
  readonly prefix: string;
  readonly judged: boolean;
  readonly busy: boolean;
}) {
  const { t } = useI18n();
  const units = useUnits();
  const health = cpuHealth(props.item.latest);
  const jobBusy = props.judged ? jobBusyOf(props.item) : null;
  if (health === null) return null;
  if (health.probe === 'unavailable')
    return (
      <Metric label={t('monitoring.metric.cpu_psi_some_avg10')} testId={`${props.prefix}.cpu-health`}>
        {t('monitoring.probe.unavailable')}
      </Metric>
    );
  return (
    <>
      {props.busy && (
        <Metric label={t('monitoring.metric.cpu_busy_ratio')} testId={`${props.prefix}.cpu-health`}>
          {orNone(health.busy, units.percent)}
        </Metric>
      )}
      {jobBusy !== null && (
        <Metric label={t('deviceload.vm.job-busy')} testId={`${props.prefix}.job-busy`}>
          {units.percent(jobBusy)}
        </Metric>
      )}
      <Metric label={t('monitoring.metric.cpu_psi_some_avg10')} testId={`${props.prefix}.cpu-wait`}>
        {orNone(health.psiSome, units.percent)}
      </Metric>
      <Metric label={t('monitoring.metric.load1')} testId={`${props.prefix}.load`}>
        {t('deviceload.vm.load.value', {
          load: orNone(health.load1, units.load),
          vcpus: orNone(health.vcpus, units.number),
        })}
      </Metric>
    </>
  );
}
