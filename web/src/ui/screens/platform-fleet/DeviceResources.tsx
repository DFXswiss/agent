// The resources of one device on its page (06-web.md section 7.6), the details the overview leaves out: the reasons of
// its one state in words with since when, its load figure with the resource that binds, its CPU, memory and disk with
// their absolute values and the time of the measurement (the CPU of the hub's load measurement with its own time where
// the sample has none, the free disk below the disk), its reachability as a value of the sample (no second state), and
// the sizes of its hardware. Every figure is the hub's (rule
// E-58): the shares (`cpu_share`, `mem_share`, `disk_share`, `load_use`) as they came, the sizes as the runner reported
// them, a dash where a value is missing. A value of a sample that is no longer current, or of an offline device, is
// greyed with the words "(last report)", never shown as current (08-monitoring.md section 1.2).
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/platform-fleet';
import { useId } from 'react';
import type { FleetDevice } from '../../../core/platform/fleet';
import { hardwareHint, hardwareOf, hardwareTotals } from '../../../core/platform/fleet-view';
import { useI18n } from '../../i18n';
import { TimeLabel } from '../../calm/TimeLabel';
import { Metric, orNone } from '../monitoring/parts';
import { useUnits } from '../monitoring/units';
import { HostValue, LastReport, loadIsOld, StateReasons, useLoadHint, useMeasuredTime } from './FleetState';

/** `used of total`, with the hub's share where it gave one. */
function useUsedOf() {
  const { t } = useI18n();
  const units = useUnits();
  return (used: string, total: string, share: number | null): string => {
    const text = t('platform-fleet.memory.value', { used, total });
    return share === null ? text : t('platform-fleet.share', { value: text, percent: units.percent(share) });
  };
}

export function DeviceResources({ device }: { readonly device: FleetDevice }) {
  const { t } = useI18n();
  const timeOf = useMeasuredTime();
  const loadCpu = device.load?.cpu_pct ?? null;
  const offline = device.status?.state === 'offline';
  const units = useUnits();
  const usedOf = useUsedOf();
  const loadHint = useLoadHint();
  const headingId = useId();
  const latest = device.latest;
  const load = device.load_use ?? null;
  const sizes = hardwareTotals(device);
  // a hardware name that is only the host name (ADR-3033) is no hardware
  const hint = hardwareHint(device)?.trim() ?? '';
  const hardware = hardwareOf(hardwareHint(device));
  const cpu = t('platform-fleet.cpu.value', {
    used: orNone(latest?.cpu_ratio ?? null, (value) => units.number(Math.round(value * 100) / 100)),
    total: orNone(sizes.cores, units.number),
  });
  return (
    <section
      className="flex min-w-0 flex-col gap-2"
      aria-labelledby={headingId}
      data-testid="platform-fleet.device.resources"
    >
      <h2 id={headingId} className="font-semibold">
        {t('platform-fleet.resources')}
      </h2>
      {/* each reason with what lies behind it: a low capacity what is short (the memory of the host, all memory for
          VMs promised, the VMs queued, no free memory reported), failing starts their count, window and placement, a device state other
          than active whether it waits for certification or was decertified */}
      <StateReasons status={device.status} device={device} />
      {/* five columns on a wide screen, so the values of the sample with a second line (load, CPU, memory, disk and
          reachability) share the first row and the one-line ones the second: two rows instead of three (the calm-page
          height C2 of ADR-796) */}
      <dl className="grid min-w-0 grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-5">
        <Metric label={t('platform-fleet.col.load')} testId="platform-fleet.device.load">
          {load === null ? (
            t('platform-fleet.value.unknown')
          ) : (
            <LastReport old={loadIsOld(device, load)}>
              <span className="flex min-w-0 flex-col">
                <span className="font-semibold tabular-nums" data-testid="platform-fleet.device.load.pct">
                  {units.percent(load.pct / 100)}
                </span>
                <span className="text-xs" data-testid="platform-fleet.device.load.hint">
                  {loadHint(load)}
                </span>
              </span>
            </LastReport>
          )}
        </Metric>
        <Metric label={t('monitoring.cpu')} testId="platform-fleet.device.cpu">
          {latest?.cpu_ratio == null && loadCpu != null ? (
            // the sample has no CPU: the CPU of the hub's load measurement, with its own time, greyed while that
            // measurement is not current or the device is offline
            <HostValue device={device} shown sampled={false} stale={!device.load!.fresh || offline}>
              <span className="flex min-w-0 flex-col" data-testid="platform-fleet.device.cpu.load">
                <span>{t('platform-fleet.cpu.of-load', { percent: units.percent(loadCpu / 100) })}</span>
                {/* the source in the small line with the time, so the value stays one line in a fifth of the width */}
                <span className="text-xs" data-testid="platform-fleet.device.cpu.load.at">
                  {t('platform-fleet.cpu.of-load.at', { at: timeOf(device.load!.measured_at) })}
                </span>
              </span>
            </HostValue>
          ) : (
            <HostValue device={device} shown={latest?.cpu_ratio != null}>
              {device.cpu_share === null
                ? cpu
                : t('platform-fleet.share', { value: cpu, percent: units.percent(device.cpu_share) })}
            </HostValue>
          )}
        </Metric>
        <Metric label={t('monitoring.memory')} testId="platform-fleet.device.memory">
          {/* a total without the bytes in use is a value of the sample as well */}
          <HostValue device={device} shown={latest?.mem_used_bytes != null || latest?.mem_limit_bytes != null}>
            {usedOf(
              orNone(latest?.mem_used_bytes ?? null, units.bytes),
              orNone(latest?.mem_limit_bytes ?? null, units.bytes),
              latest?.mem_share ?? null,
            )}
          </HostValue>
        </Metric>
        <Metric label={t('monitoring.disk')} testId="platform-fleet.device.disk">
          <HostValue device={device} shown={latest?.disk_used_bytes != null || latest?.disk_limit_bytes != null}>
            <span className="flex min-w-0 flex-col">
              <span>
                {usedOf(
                  orNone(latest?.disk_used_bytes ?? null, units.bytes),
                  orNone(latest?.disk_limit_bytes ?? null, units.bytes),
                  latest?.disk_share ?? null,
                )}
              </span>
              {/* the hub's free space of the same sample (FLEET-HARDWARE) */}
              {device.disk_free_bytes !== null && (
                <span className="text-xs" data-testid="platform-fleet.device.disk.free">
                  {t('platform-fleet.disk.free', { free: units.bytes(device.disk_free_bytes) })}
                </span>
              )}
            </span>
          </HostValue>
        </Metric>
        {/* a value of the newest sample, not a second state (the state's reason `not_reachable` says it as well): red
            while current, greyed as the last report once the sample is old or the device is offline */}
        <Metric label={t('platform-fleet.reachability')} testId="platform-fleet.device.reachable">
          {latest === null ? (
            t('platform-fleet.value.unknown')
          ) : (
            <span className="flex min-w-0" data-reachable={String(latest.reachable)}>
              <HostValue device={device} shown current={latest.reachable ? '' : 'text-red-800'}>
                <span className="flex min-w-0 flex-col">
                  <span data-testid="platform-fleet.device.reachable.value">
                    {t(latest.reachable ? 'monitoring.reachable' : 'monitoring.unreachable')}
                  </span>
                  <span className="text-xs" data-testid="platform-fleet.device.reachable.at">
                    {t('platform-fleet.measured.at', { at: timeOf(latest.ts) })}
                  </span>
                </span>
              </HostValue>
            </span>
          )}
        </Metric>
        <Metric label={t('platform-fleet.measured')} testId="platform-fleet.device.measured">
          {latest === null ? (
            t('platform-fleet.value.unknown')
          ) : (
            <TimeLabel at={Date.parse(latest.ts)} testId="platform-fleet.device.measured.time" />
          )}
        </Metric>
        {/* the sizes of the hardware, as the runner reported them */}
        <Metric label={t('platform-fleet.hardware')} testId="platform-fleet.device.hardware-model">
          {hint === ''
            ? '–'
            : hardware === null
              ? hint
              : [hardware.type, hardware.model, hardware.chip, hardware.variant].filter(Boolean).join(' ')}
        </Metric>
        <Metric label={t('platform-fleet.col.cores')} testId="platform-fleet.device.cores">
          {orNone(sizes.cores, units.number)}
        </Metric>
        <Metric label={t('platform-fleet.col.ram')} testId="platform-fleet.device.ram-size">
          {orNone(sizes.memoryBytes, units.bytes)}
        </Metric>
        <Metric label={t('platform-fleet.col.disk')} testId="platform-fleet.device.disk-size">
          {orNone(sizes.diskBytes, units.bytes)}
        </Metric>
      </dl>
    </section>
  );
}
