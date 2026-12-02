// The capacity of a device card (06-web.md section 7.3, contracts/changes/DEVICE-CPU.md, DEVICE-VCPU.md): two bars of
// one style, one under the other – the memory the host really uses of the RAM above its reserve, and the vCPUs the VMs
// reserve of the cores minus the host reserve (an older runner: the CPU load of its cores with the bound up to which it
// starts new VMs) – each red while that input is short by the runner's rule (`lowReasons`),
// and the capacity-low badge with its reason and its (i): the rule, with the device's numbers. The texts of the CPU,
// the reasons and the (i) are the lazily added area `capacity`.
import { useEffect, useRef, useState } from 'react';
import '../../../core/i18n/lazy/capacity';
import { useI18n } from '../../i18n';
import {
  capacityUse,
  cpuLoad,
  cpuUse,
  type CpuUse,
  type HubDevice,
  LOW_DIVISOR,
  type LowReason,
  lowReasons,
  memoryShort,
  vcpuUse,
} from '../../../core/org/devices';
import { Explain } from '../../responsive/Explain';

/** One bar of the card: the busy share of a resource, red while it is short, and its text below it. */
function Bar(props: {
  readonly testId: string;
  readonly text: string;
  readonly share: number;
  readonly short: boolean;
  readonly now: number;
  readonly max: number;
}) {
  const { testId, text, share, short, now, max } = props;
  return (
    <div className="flex flex-col gap-1" data-testid={testId} data-short={String(short)}>
      <div
        role="meter"
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={now}
        aria-label={text}
        className="h-2 w-full max-w-xs overflow-hidden rounded bg-gray-200"
      >
        <div
          className={short ? 'h-full bg-red-700' : 'h-full bg-blue-700'}
          style={{ width: `${Math.round(share * 100)}%` }}
        />
      </div>
      <span className="text-sm text-gray-700">{text}</span>
    </div>
  );
}

/** The load and the bound of `cpu` in cores, with the decimals `cpuDigits` chose ("0.5 of 8 cores"). */
function useCores() {
  const { locale } = useI18n();
  return (cpu: CpuUse) => {
    const format = new Intl.NumberFormat(locale, { maximumFractionDigits: cpu.digits });
    return { load: format.format(cpu.load), cores: cpu.cores, bound: format.format(cpu.bound) };
  };
}

/** The memory bar and the CPU bar: the vCPUs the VMs reserve of the budget when the runner reports them
 *  (DEVICE-VCPU), else its load and cores (an older runner). A runner that does not report its free memory colours the
 *  memory bar by the hub's warning, as before. */
export function CapacityBars({ hub }: { readonly hub: HubDevice }) {
  const { t } = useI18n();
  const cores = useCores();
  const use = capacityUse(hub.capacity);
  const vcpus = vcpuUse(hub.capacity);
  const cpu = vcpus === null ? cpuUse(hub.capacity) : null;
  return (
    <div className="flex flex-col gap-2" data-testid="devices.item.capacity">
      <Bar
        testId="devices.item.memory"
        text={t('devices.capacity', { used: use.used, total: use.total })}
        share={use.share}
        short={memoryShort(hub.capacity) ?? hub.capacity_low}
        now={use.used}
        max={use.total}
      />
      {vcpus !== null && (
        <Bar
          testId="devices.item.vcpus"
          text={t('capacity.vcpus', { reserved: vcpus.reserved, total: vcpus.total, free: vcpus.free })}
          share={vcpus.share}
          short={vcpus.short}
          now={Math.min(vcpus.reserved, vcpus.total)}
          max={vcpus.total}
        />
      )}
      {cpu !== null && (
        <Bar
          testId="devices.item.cpu"
          text={t('capacity.cpu', cores(cpu))}
          share={cpu.share}
          short={cpu.short}
          now={Math.min(cpu.load, cpu.cores)}
          max={cpu.cores}
        />
      )}
    </div>
  );
}

/** The badge's text per reason (`lowReasons` joined); without a reason the plain "Capacity low". */
const BADGE: Readonly<Record<string, string>> = {
  cpu: 'capacity.low.cpu',
  memory: 'capacity.low.memory',
  'cpu memory': 'capacity.low.both',
};

/**
 * The capacity-low badge (`capacity_low`) with its reason and its (i). The (i) stays while its sheet is open, also when
 * a poll ends the warning meanwhile: the badge is gone and the sheet says that the warning has ended (with the current
 * figures of a runner that reports them; the sentence on an older runner's slots only while the warning lasts); closed,
 * it goes with the badge. Without the cores the (i) gives the CPU load per core in percent, as the runner reports it.
 */
export function CapacityLow({ hub }: { readonly hub: HubDevice }) {
  const [open, setOpen] = useState(false);
  return hub.capacity_low || open ? <LowBadge hub={hub} onOpenChange={setOpen} /> : null;
}

function LowBadge({ hub, onOpenChange }: { readonly hub: HubDevice; readonly onOpenChange: (open: boolean) => void }) {
  const { t, locale } = useI18n();
  const cores = useCores();
  const gib = (mib: number) => new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(mib / 1024);
  const reasons: readonly LowReason[] = lowReasons(hub.capacity);
  const badge = t(BADGE[reasons.join(' ')] ?? 'devices.capacity-low');
  const vcpus = vcpuUse(hub.capacity);
  // an older runner's load only while the vCPUs are not reported (the runner's own rule, `cpuShort`)
  const load = vcpus === null ? cpuLoad(hub.capacity) : null;
  const cpu = vcpus === null ? cpuUse(hub.capacity) : null;
  const short = memoryShort(hub.capacity);
  const budget = hub.capacity.vm_memory_budget_mib;
  const box = useRef<HTMLSpanElement>(null);
  // the focus is in the badge's (i) or its sheet (React passes the sheet's focus events on through the portal)
  const focused = useRef(false);
  useEffect(() => {
    const row = box.current!.closest('li')!;
    // the badge goes while it holds the focus (the warning ended, its sheet was closed): the focus moves to its device
    // row instead of falling to the page, which the sheet's own return to the (i) could not prevent
    return () => {
      if (focused.current && document.activeElement === document.body) row.focus();
    };
  }, []);
  return (
    <span
      ref={box}
      className="inline-flex items-center gap-1"
      onFocus={() => (focused.current = true)}
      onBlur={() => (focused.current = false)}
    >
      {hub.capacity_low && (
        <span
          className="rounded bg-red-100 px-2 text-sm text-red-900"
          data-testid="devices.item.capacity-low"
          data-reasons={reasons.join(' ')}
        >
          {badge}
        </span>
      )}
      <Explain
        label={t('capacity.why.open', { badge })}
        closeLabel={t('capacity.why.close')}
        title={t('capacity.why.title')}
        testId="devices.item.capacity-low.why"
        onOpenChange={onOpenChange}
      >
        <p>{t('capacity.why.rule')}</p>
        {!hub.capacity_low && <p data-testid="devices.capacity-low.why.ended">{t('capacity.why.ended')}</p>}
        {vcpus !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.cpu">
            {t(vcpus.short ? 'capacity.why.vcpus.short' : 'capacity.why.vcpus.ok', {
              reserved: vcpus.reserved,
              total: vcpus.total,
              free: vcpus.free,
            })}
          </p>
        )}
        {cpu !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.cpu">
            {t(cpu.short ? 'capacity.why.cpu.short' : 'capacity.why.cpu.ok', cores(cpu))}
          </p>
        )}
        {cpu === null && load !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.cpu">
            {t(load.short ? 'capacity.why.cpu.short.percent' : 'capacity.why.cpu.ok.percent', {
              load: load.loadPct,
              bound: load.boundPct,
            })}
          </p>
        )}
        {short !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.memory">
            {t(short ? 'capacity.why.memory.short' : 'capacity.why.memory.ok', {
              // `memoryShort` is not null only for a reported `memory_free_mib`
              free: gib(hub.capacity.memory_free_mib!),
              total: gib(budget),
              threshold: gib(budget / LOW_DIVISOR),
            })}
          </p>
        )}
        {hub.capacity_low && vcpus === null && load === null && short === null && (
          <p data-testid="devices.capacity-low.why.unknown">{t('capacity.why.unknown')}</p>
        )}
      </Explain>
    </span>
  );
}
