// The resources of one device on its page (06-web.md section 7.6), the details the overview leaves out: the reasons of
// its one state in words with since when, its free capacity with the resource that binds, its CPU, memory and disk with
// their absolute values, the free share of each and the time of the measurement (the CPU of the hub's load measurement
// with its own time where the sample has none, the free disk below the disk), its reachability as a value of the sample
// (no second state), the sizes of its hardware, and what used its CPU (`CpuUse`). Every figure is the hub's (rule E-58):
// the free shares (`free_shares`, `load_use`) and the split of the CPU (`cpu_split`) as they came, the sizes as the runner
// reported them, a dash where a value is missing. A value of a sample that is no longer current, or of an offline device,
// is greyed with the words "(last report 08:00)", the time of that sample, never shown as current (08-monitoring.md
// section 1.2).
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/platform-fleet';
import { useId } from 'react';
import type { FleetDevice } from '../../../core/platform/fleet';
import { hardwareHint, hardwareOf, hardwareTotals } from '../../../core/platform/fleet-view';
import { useI18n } from '../../i18n';
import { Info } from '../../calm/Info';
import { TimeLabel } from '../../calm/TimeLabel';
import { Metric, orNone } from '../monitoring/parts';
import { useUnits } from '../monitoring/units';
import {
  HostValue,
  LastReport,
  loadIsOld,
  StateReasons,
  useCpuSplitText,
  useFreeText,
  useLoadHint,
  useMeasuredTime,
} from './FleetState';

/** A value "4 of 8 GiB" and below it what is free of the resource where the hub said it ("50% free"): a small line of its
 *  own, so the value stays one line in a fifth of the width (the calm-page height C2 of ADR-796). */
function UsedAndFree({
  value,
  free,
  testId,
}: {
  readonly value: string;
  readonly free: string | null;
  readonly testId: string;
}) {
  return (
    <span className="flex min-w-0 flex-col">
      <span>{value}</span>
      {free !== null && (
        <span className="text-xs" data-testid={testId}>
          {free}
        </span>
      )}
    </span>
  );
}

/** What is free of a device's CPU, memory and disk in words, null where the hub gave no share; the disk also with its free
 *  space of the same sample (FLEET-HARDWARE): "90 GiB free (90%)". */
function useFreeParts(device: FleetDevice) {
  const { t } = useI18n();
  const units = useUnits();
  // the free parts as the hub sends them; an older hub sends none: the absolute values stand without a share
  const shares = device.free_shares ?? { cpu: null, memory: null, disk: null };
  const part = (share: number | null) =>
    share === null ? null : t('platform-fleet.free', { percent: units.percent(share) });
  const space = device.disk_free_bytes === null ? null : units.bytes(device.disk_free_bytes);
  const disk =
    space === null
      ? part(shares.disk)
      : shares.disk === null
        ? t('platform-fleet.disk.free', { free: space })
        : t('platform-fleet.disk.free.share', { free: space, percent: units.percent(shares.disk) });
  return { cpuShare: shares.cpu, cpu: part(shares.cpu), memory: part(shares.memory), disk };
}

/** What used the device's CPU, in cores as the hub splits it (`cpu_split`, HOST-CPU-SPLIT): its VMs, the platform itself
 *  and the rest of the host, what each means behind the (i). "Not measured" without the split (an older runner, its
 *  first round); of a sample that is no longer current the hub gives none, so the line names the time of that sample. One
 *  line of its own over the whole width, its label beside its value: an eleventh cell would add a whole row (the
 *  calm-page height C2 of ADR-796). */
function CpuUse({ device }: { readonly device: FleetDevice }) {
  const { t } = useI18n();
  const splitText = useCpuSplitText();
  const timeOf = useMeasuredTime();
  const split = device.cpu_split ?? null;
  const topic = t('platform-fleet.cpu-split');
  return (
    <div
      className="col-span-full flex min-w-0 flex-wrap items-center gap-x-2"
      data-testid="platform-fleet.device.cpu-split"
      data-measured={String(split !== null)}
    >
      <dt className="text-xs text-gray-600">{topic}</dt>
      <dd className="flex min-w-0 flex-wrap items-center gap-x-1 tabular-nums">
        {split !== null ? (
          <HostValue device={device} shown>
            {splitText(split)}
          </HostValue>
        ) : (
          <span className="text-gray-600">
            {device.stale && device.latest !== null
              ? t('platform-fleet.cpu-split.stale', { at: timeOf(device.latest.ts) })
              : t('platform-fleet.host.not-measured')}
          </span>
        )}
        <Info topic={topic} testId="platform-fleet.device.cpu-split.info">
          {t('platform-fleet.cpu-split.info')}
          {t('platform-fleet.cpu-split.info.missing')}
        </Info>
      </dd>
    </div>
  );
}

export function DeviceResources({ device }: { readonly device: FleetDevice }) {
  const { t } = useI18n();
  const timeOf = useMeasuredTime();
  const parts = useFreeParts(device);
  const offline = device.status?.state === 'offline';
  const units = useUnits();
  const freeText = useFreeText();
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
                  {freeText(load.free_pct)}
                </span>
                <span className="text-xs" data-testid="platform-fleet.device.load.hint">
                  {loadHint(load)}
                </span>
              </span>
            </LastReport>
          )}
        </Metric>
        <Metric label={t('monitoring.cpu')} testId="platform-fleet.device.cpu">
          {latest?.cpu_ratio == null && parts.cpuShare !== null && device.load != null ? (
            // the sample has no CPU: the hub's free share is that of its load measurement, with its own time, greyed
            // while that measurement is not current or the device is offline
            <HostValue device={device} shown sampled={false} stale={!device.load.fresh || offline}>
              <span className="flex min-w-0 flex-col" data-testid="platform-fleet.device.cpu.load">
                <span>{t('platform-fleet.cpu.of-load', { percent: units.percent(parts.cpuShare) })}</span>
                {/* the source in the small line with the time, so the value stays one line in a fifth of the width */}
                <span className="text-xs" data-testid="platform-fleet.device.cpu.load.at">
                  {t('platform-fleet.cpu.of-load.at', { at: timeOf(device.load.measured_at) })}
                </span>
              </span>
            </HostValue>
          ) : (
            <HostValue device={device} shown={latest?.cpu_ratio != null}>
              <UsedAndFree value={cpu} free={parts.cpu} testId="platform-fleet.device.cpu.free" />
            </HostValue>
          )}
        </Metric>
        <Metric label={t('monitoring.memory')} testId="platform-fleet.device.memory">
          {/* a total without the bytes in use is a value of the sample as well */}
          <HostValue device={device} shown={latest?.mem_used_bytes != null || latest?.mem_limit_bytes != null}>
            <UsedAndFree
              value={t('platform-fleet.memory.value', {
                used: orNone(latest?.mem_used_bytes ?? null, units.bytes),
                total: orNone(latest?.mem_limit_bytes ?? null, units.bytes),
              })}
              free={parts.memory}
              testId="platform-fleet.device.memory.free"
            />
          </HostValue>
        </Metric>
        <Metric label={t('monitoring.disk')} testId="platform-fleet.device.disk">
          <HostValue device={device} shown={latest?.disk_used_bytes != null || latest?.disk_limit_bytes != null}>
            <UsedAndFree
              value={t('platform-fleet.memory.value', {
                used: orNone(latest?.disk_used_bytes ?? null, units.bytes),
                total: orNone(latest?.disk_limit_bytes ?? null, units.bytes),
              })}
              free={parts.disk}
              testId="platform-fleet.device.disk.free"
            />
          </HostValue>
        </Metric>
        {/* a value of the newest sample, not a second state (the state's reason `not_reachable` says it as well): red
            while current, greyed as the last report once the sample is old or the device is offline */}
        <Metric label={t('platform-fleet.reachability')} testId="platform-fleet.device.reachable">
          {latest === null ? (
            t('platform-fleet.value.unknown')
          ) : (
            <span className="flex min-w-0" data-reachable={String(latest.reachable)}>
              <HostValue device={device} shown dated current={latest.reachable ? '' : 'text-red-800'}>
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
        <CpuUse device={device} />
      </dl>
    </section>
  );
}
