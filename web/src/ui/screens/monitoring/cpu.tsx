// The CPU health of a VM and a work VM on its row (CPU-HEALTH; 06-web.md section 9.1, 08-monitoring.md sections 1 and
// 6): the badge of the hub's `cpu_state` (ok, tight, full - the light names of the memory state) and the values
// measured inside the guest: the busy share, for a work VM also the busy share of its job limit (vCPUs − 1, which its
// state was judged on), the CPU pressure and the load. An older hub sends neither: no badge and no values. The badge is
// a judgement of now: the row leaves it out while its sample is stale; the values stay, greyed with their age. A probe
// that failed reads "not measured", the word the memory inside the VM uses on the same row (`vm-memory.pressure.none`).
import { cpuHealth, type CpuState, type Sampled } from '../../../core/monitoring/overview';
import { useI18n } from '../../i18n';
import { StateLabel } from '../../calm/StateLabel';
import type { Tone } from '../../calm/tone';
import { Metric, orNone } from './parts';
import { useUnits } from './units';
import '../../../core/i18n/lazy/cpu-health';
import '../../../core/i18n/lazy/vm-memory';

/** The tone of a level (its ring: ok passed, tight waiting, full failed). */
export const TONES: Readonly<Record<CpuState, Tone>> = { ok: 'good', tight: 'warn', full: 'bad' };

/** The level's words: `ok` in #385's words of its light, `tight` and `full` in the CPU's own (#385's say "Memory"). */
const LEVEL: Readonly<Record<CpuState, string>> = {
  ok: 'vm-memory.state.ok',
  tight: 'cpu-health.state.tight',
  full: 'cpu-health.state.full',
};

/** The badge of the CPU state ("CPU: tight"); nothing without a state. */
export function CpuStateBadge(props: { readonly state: CpuState | null; readonly prefix: string }) {
  const { t } = useI18n();
  if (props.state === null) return null;
  return (
    <StateLabel
      label={t('cpu-health.state', { level: t(LEVEL[props.state]) })}
      tone={TONES[props.state]}
      testId={`${props.prefix}.cpu-state`}
      data={{ 'data-level': props.state }}
    />
  );
}

/**
 * The CPU health of the newest sample (nothing without CPU health). A workgroup VM leaves the busy share out (`busy`
 * false): its row's "CPU" cell already shows the same in-guest busy time in cores, so it stands once; a work VM's "CPU"
 * cell is the host's cost of the VM, another figure.
 */
export function CpuValues(props: { readonly item: Sampled; readonly prefix: string; readonly busy: boolean }) {
  const { t } = useI18n();
  const units = useUnits();
  const health = cpuHealth(props.item.latest);
  if (health === null) return null;
  if (health.probe === 'unavailable')
    return (
      <Metric label={t('cpu-health.metric.cpu_psi_some_avg10')} testId={`${props.prefix}.cpu-health`}>
        {t('vm-memory.pressure.none')}
      </Metric>
    );
  return (
    <>
      {props.busy && (
        <Metric label={t('cpu-health.metric.cpu_busy_ratio')} testId={`${props.prefix}.cpu-health`}>
          {orNone(health.busy, units.percent)}
        </Metric>
      )}
      {health.jobBusy !== null && (
        <Metric label={t('cpu-health.metric.cpu_job_busy_ratio')} testId={`${props.prefix}.job-busy`}>
          {units.percent(health.jobBusy)}
        </Metric>
      )}
      <Metric label={t('cpu-health.metric.cpu_psi_some_avg10')} testId={`${props.prefix}.cpu-wait`}>
        {orNone(health.psiSome, units.psi)}
      </Metric>
      <Metric label={t('cpu-health.metric.load1')} testId={`${props.prefix}.load`}>
        {orNone(health.load1, units.load)}
      </Metric>
    </>
  );
}
