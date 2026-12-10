// The capacity of a device card (06-web.md section 7.3, contracts/changes/DEVICE-CPU.md, CAPACITY-STATE.md): two bars
// of one style, one under the other – the memory the host really uses of the RAM above its reserve (`memory_use`), with
// the memory promised to the VMs and the VMs waiting in the device's queue beside it, and the CPU load of its cores with
// the bound up to which the device starts new VMs (`cpu_use`) – each red while the hub says that input is short, and the
// capacity-low badge with what the hub found short (`capacity_reasons`) and its (i): the rule, with the device's
// numbers. Every figure and verdict is the hub's (03-api.md section 4.5); the client only formats them. The texts of
// the CPU, the reasons and the (i) are the lazily added area `capacity`.
import '../../../core/i18n/lazy/device-card';
import { useEffect, useRef, useState } from 'react';
import '../../../core/i18n/lazy/capacity';
import { useI18n } from '../../i18n';
import { capacityReasons, count } from '../../../core/org/capacity';
import { cpuDigits, type CpuUse, type HubDevice, memoryFigures } from '../../../core/org/devices';
import { Explain } from '../../responsive/Explain';
import { CapacityBadge, useCapacityText } from './CapacityBadge';

/** One bar of the card: the busy share of a resource, red while it is short, and its text below it; greyed (fill and
 *  text) while its value is `stale` (a bar of the monitoring sample, ADR-760). */
export function Bar(props: {
  readonly testId: string;
  readonly text: string;
  readonly share: number;
  readonly short: boolean;
  readonly now: number;
  readonly max: number;
  readonly stale?: boolean;
}) {
  const { testId, text, share, short, now, max } = props;
  const stale = props.stale === true;
  const fill = stale ? 'bg-gray-400' : short ? 'bg-red-700' : 'bg-blue-700';
  return (
    <div className="flex flex-col gap-1" data-testid={testId} data-short={String(short)} data-stale={String(stale)}>
      <div
        role="meter"
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={now}
        aria-label={text}
        className="h-2 w-full max-w-xs overflow-hidden rounded bg-gray-200"
      >
        <div className={`h-full ${fill}`} style={{ width: `${Math.round(share * 100)}%` }} />
      </div>
      <span className={stale ? 'text-sm text-gray-600' : 'text-sm text-gray-700'}>{text}</span>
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

/** MiB as GiB with at most one decimal. */
function useGib() {
  const { locale } = useI18n();
  return (mib: number) => new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(mib / 1024);
}

/** The memory bar with the promised and the queued memory beside it and, when the runner reports its load and cores,
 *  the CPU bar, each red while the hub says it is short (the memory: the really free memory or an older runner's VM
 *  slots, `capacity_reasons`). */
export function CapacityBars({ hub }: { readonly hub: HubDevice }) {
  const { t } = useI18n();
  const cores = useCores();
  const gib = useGib();
  const memory = hub.memory_use;
  const used = wholeGib(memory.used_mib);
  const total = wholeGib(memory.budget_mib);
  const cpu = inCores(hub.cpu_use);
  const figures = memoryFigures(hub.capacity);
  // an empty queue says nothing: the line names it only while VMs wait
  const queued = figures.queued !== null && figures.queued.vms > 0 ? figures.queued : null;
  // the installed RAM the runner reports (`memory_total_mib`), with the words that the bar counts the RAM above the
  // reserve the system keeps, so its smaller total is not read as a second figure (ADR-760); the client computes no
  // reserve (E-58)
  const installed = (hub.capacity as unknown as Record<string, unknown>).memory_total_mib;
  const physical = count(installed) ? installed : null;
  return (
    <div className="flex flex-col gap-2" data-testid="devices.item.capacity">
      <div className="flex flex-col gap-1" data-testid="devices.item.memory.block">
        <Bar
          testId="devices.item.memory"
          text={t('devices.capacity', { used, total })}
          share={memory.share}
          short={memory.short}
          now={used}
          max={total}
        />
        {physical !== null && (
          <span className="text-sm text-gray-700 tabular-nums" data-testid="devices.item.memory.reserve">
            {t('device-card.reserve', { installed: wholeGib(physical) })}
          </span>
        )}
        {(figures.promised !== null || queued !== null) && (
          // the promise and the queue beside the measured use: RAM promised or waited for is not RAM in use
          <span className="text-sm text-gray-700 tabular-nums" data-testid="devices.item.memory.promise">
            {figures.promised !== null && (
              <span data-testid="devices.item.memory.promised">
                {t('capacity.promised', { promised: gib(figures.promised.used), max: gib(figures.promised.max) })}
              </span>
            )}
            {figures.promised !== null && queued !== null && ' · '}
            {queued !== null && (
              <span data-testid="devices.item.memory.queued">
                {t('capacity.queued', { count: queued.vms, memory: gib(queued.memory) })}
              </span>
            )}
          </span>
        )}
      </div>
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

/**
 * The capacity-low badge (`capacity_low`) with what the hub found short and its (i). The (i) stays while its sheet is
 * open, also when a poll ends the warning meanwhile: the badge is gone and the sheet says that the warning has ended
 * (with the current figures of a runner that reports them; the sentence on an older runner's slots only while the
 * warning lasts); closed, it goes with the badge. Without the cores the (i) gives the CPU load per core in percent, as
 * the runner reports it.
 */
export function CapacityLow({ hub }: { readonly hub: HubDevice }) {
  const [open, setOpen] = useState(false);
  return hub.capacity_low || open ? <LowBadge hub={hub} onOpenChange={setOpen} /> : null;
}

function LowBadge({ hub, onOpenChange }: { readonly hub: HubDevice; readonly onOpenChange: (open: boolean) => void }) {
  const { t } = useI18n();
  const cores = useCores();
  const gib = useGib();
  const text = useCapacityText();
  const reasons = capacityReasons(hub.capacity_reasons);
  const named = reasons ?? [];
  // the number of waiting VMs stands beside the memory bar of the card, not a second time in its badge (12.3b)
  const badge = text(hub.capacity, reasons, 'devices.capacity-low', false);
  const load = hub.cpu_use;
  const cpu = inCores(load);
  const memory = hub.memory_use;
  const figures = memoryFigures(hub.capacity);
  const threshold = gib(memory.low_below_mib);
  // the figures of a runner that reports them, with the hub's verdict; an older runner (`slots`) and an older hub (no
  // reasons, so no verdict) each say so instead
  const unknown = reasons === null || named.includes('slots');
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
        <CapacityBadge
          capacity={hub.capacity}
          reasons={reasons}
          plain="devices.capacity-low"
          testId="devices.item.capacity-low"
          counted={false}
        />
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
        {!unknown && cpu !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.cpu">
            {t(named.includes('cpu') ? 'capacity.why.cpu.short' : 'capacity.why.cpu.ok', cores(cpu))}
          </p>
        )}
        {!unknown && cpu === null && load !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.cpu">
            {t(named.includes('cpu') ? 'capacity.why.cpu.short.percent' : 'capacity.why.cpu.ok.percent', {
              load: load.load_pct,
              bound: load.bound_pct,
            })}
          </p>
        )}
        {!unknown && figures.measuredFree !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.memory">
            {t(named.includes('memory') ? 'capacity.why.memory.short' : 'capacity.why.memory.ok', {
              free: gib(figures.measuredFree),
              total: gib(memory.budget_mib),
              threshold,
            })}
          </p>
        )}
        {!unknown && figures.roomFree !== null && (
          // a runner before CAPACITY-STATE: its one figure, the room for new VMs less its queue
          <p className="tabular-nums" data-testid="devices.capacity-low.why.memory">
            {t(named.includes('memory') ? 'capacity.why.room.short' : 'capacity.why.room.ok', {
              free: gib(figures.roomFree),
              total: gib(memory.budget_mib),
              threshold,
            })}
          </p>
        )}
        {!unknown && figures.promised !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.promised">
            {t(named.includes('promised') ? 'capacity.why.promised.short' : 'capacity.why.promised.ok', {
              promised: gib(figures.promised.used),
              max: gib(figures.promised.max),
              free: gib(figures.promised.free),
              threshold,
            })}
          </p>
        )}
        {!unknown && figures.queued !== null && figures.queued.vms > 0 && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.queued">
            {t(named.includes('queued') ? 'capacity.why.queued.short' : 'capacity.why.queued.ok', {
              count: figures.queued.vms,
              memory: gib(figures.queued.memory),
              threshold,
            })}
          </p>
        )}
        {hub.capacity_low && named.includes('slots') && (
          <p data-testid="devices.capacity-low.why.unknown">{t('capacity.why.unknown')}</p>
        )}
        {hub.capacity_low && reasons === null && (
          <p data-testid="devices.capacity-low.why.hub">{t('capacity.why.hub')}</p>
        )}
      </Explain>
    </span>
  );
}
