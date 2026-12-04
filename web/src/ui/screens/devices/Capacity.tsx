// The capacity of a device card (06-web.md section 7.3, contracts/changes/DEVICE-CPU.md): two bars of one style, one
// under the other – the memory the host really uses of the RAM above its reserve (`memory_use`), and the CPU load of
// its cores with the bound up to which the device starts new VMs (`cpu_use`) – each red while the hub says that input is
// short, and the capacity-low badge with the hub's reasons (`capacity_low_reasons`) and its (i): the rule, with the
// device's numbers. Every figure is the hub's (03-api.md section 4.5); the client only formats them. The texts of the
// CPU, the reasons and the (i) are the lazily added area `capacity`.
import { useEffect, useRef, useState } from 'react';
import '../../../core/i18n/lazy/capacity';
import { useI18n } from '../../i18n';
import { count } from '../../../core/org/capacity';
import { cpuDigits, type CpuUse, type HubDevice } from '../../../core/org/devices';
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

/** `cpu_use` with its load and bound in cores (null without the reported cores). */
type CpuCores = CpuUse & { readonly cores: number; readonly load_cores: number; readonly bound_cores: number };
const inCores = (cpu: CpuUse | null): CpuCores | null =>
  cpu === null || cpu.cores === null ? null : (cpu as CpuCores);

/** The memory in whole GiB (formatting of the hub's MiB). */
export const wholeGib = (mib: number): number => Math.round(mib / 1024);

/** The load and the bound of `cpu` in cores, with the decimals `cpuDigits` chose ("0.5 of 8 cores"). */
function useCores() {
  const { locale } = useI18n();
  return (cpu: CpuCores) => {
    const digits = cpuDigits(cpu.load_cores, cpu.bound_cores);
    const format = new Intl.NumberFormat(locale, { maximumFractionDigits: digits });
    return { load: format.format(cpu.load_cores), cores: cpu.cores, bound: format.format(cpu.bound_cores) };
  };
}

/** The memory bar and, when the runner reports its load and cores, the CPU bar, each red while the hub says it is
 *  short (an older runner's memory by its VM slots, `Capacity.memory_short`). */
export function CapacityBars({ hub }: { readonly hub: HubDevice }) {
  const { t } = useI18n();
  const cores = useCores();
  const memory = hub.memory_use;
  const used = wholeGib(memory.used_mib);
  const total = wholeGib(memory.budget_mib);
  const cpu = inCores(hub.cpu_use);
  return (
    <div className="flex flex-col gap-2" data-testid="devices.item.capacity">
      <Bar
        testId="devices.item.memory"
        text={t('devices.capacity', { used, total })}
        share={memory.share}
        short={memory.short}
        now={used}
        max={total}
      />
      {cpu !== null && (
        <Bar
          testId="devices.item.cpu"
          text={t('capacity.cpu', cores(cpu))}
          share={cpu.share}
          short={cpu.short}
          now={Math.min(cpu.load_cores, cpu.cores)}
          max={cpu.cores}
        />
      )}
      {hub.serves !== undefined && (
        <span className="text-sm text-gray-700" data-testid="devices.item.serves">
          {/* only the organizations: its sessions and VMs are the details "Running VMs" and "Active sessions" */}
          {t('devices.serves', { orgs: hub.serves.orgs })}
          {hub.serves.joined_by_itself && (
            <span className="block" data-testid="devices.item.serves.joined">
              {t('devices.serves.joined')}
            </span>
          )}
        </span>
      )}
    </div>
  );
}

/** The badge's text per reason (`capacity_low_reasons` joined); any other (an older runner's `slots`) the plain
 *  "Capacity low". */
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
  const reasons = hub.capacity_low_reasons;
  const badge = t(BADGE[reasons.join(' ')] ?? 'devices.capacity-low');
  const load = hub.cpu_use;
  const cpu = inCores(load);
  const memory = hub.memory_use;
  // the memory's own sentence only for a runner that reports its free memory (an older one is judged by its slots)
  const free = count(hub.capacity.memory_free_mib) ? hub.capacity.memory_free_mib : null;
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
        {cpu !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.cpu">
            {t(cpu.short ? 'capacity.why.cpu.short' : 'capacity.why.cpu.ok', cores(cpu))}
          </p>
        )}
        {cpu === null && load !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.cpu">
            {t(load.short ? 'capacity.why.cpu.short.percent' : 'capacity.why.cpu.ok.percent', {
              load: load.load_pct,
              bound: load.bound_pct,
            })}
          </p>
        )}
        {free !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.memory">
            {t(memory.short ? 'capacity.why.memory.short' : 'capacity.why.memory.ok', {
              free: gib(free),
              total: gib(memory.budget_mib),
              threshold: gib(memory.low_below_mib),
            })}
          </p>
        )}
        {hub.capacity_low && load === null && free === null && (
          <p data-testid="devices.capacity-low.why.unknown">{t('capacity.why.unknown')}</p>
        )}
      </Explain>
    </span>
  );
}
