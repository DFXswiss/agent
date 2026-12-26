// The capacity of a device card (06-web.md section 7.3, contracts/changes/E-71.md, CAPACITY-STATE.md): first the
// device's load – its one score in percent (`LoadFigure`: "Load 63%", the number the hub places new sessions by) with
// its two inputs as bars of one style, the CPU use and the RAM use of the whole device (`load`), each percentage
// written for the reader's locale (`formatPercent`) – then the memory the
// host really uses of the RAM above its reserve (`memory_use`: the room for VMs, not load), with the memory promised to
// the VMs and the VMs waiting in the device's queue beside it, red while the hub says the memory is short, and the
// capacity-low badge with what the hub found short (`capacity_reasons`) and its (i): the rule, with the device's
// numbers. Every figure and verdict is the hub's (03-api.md section 4.5); the client only formats them. The texts of
// the load, the reasons and the (i) are the lazily added area `capacity`.
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/device-card';
import { useEffect, useRef, useState } from 'react';
import '../../../core/i18n/lazy/capacity';
import { useI18n } from '../../i18n';
import { formatPercent } from '../../../core/monitoring/units';
import { capacityReasons, count, hostShort } from '../../../core/org/capacity';
import { type HubDevice, memoryFigures } from '../../../core/org/devices';
import { StateLabel } from '../../calm/StateLabel';
import { Explain } from '../../responsive/Explain';
import { useCapacityText } from './CapacityBadge';
import { LoadFigure } from './LoadFigure';

/** One meter of the card in the design's look (`calm/Meter.tsx`): a 96 px track 4 px high with the busy share of a
 *  resource, at least 2 px while it is above 0, and its text on the same line. Its colour is the hub's verdict only –
 *  the accent while the hub says the resource is short, else the primary colour (the load's bars carry no verdict, so
 *  the client draws none from the share); greyed (fill and text) while its value is `stale` (a bar of the monitoring
 *  sample, ADR-760). */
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
  const part = Number.isFinite(share) ? Math.min(1, Math.max(0, share)) : 0;
  const fill = stale ? 'bg-gray-400' : short ? 'bg-red-700' : 'bg-blue-700';
  return (
    <div
      className="flex min-w-0 flex-wrap items-center gap-x-2"
      data-testid={testId}
      data-short={String(short)}
      data-stale={String(stale)}
    >
      <div
        role="meter"
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={now}
        aria-label={text}
        className="h-1 w-24 shrink-0 overflow-hidden rounded-sm bg-gray-100"
      >
        <div
          className={`h-1 rounded-sm ${fill}${part > 0 ? ' min-w-[2px]' : ''}`}
          style={{ width: `${Math.round(part * 100)}%` }}
        />
      </div>
      <span className={`min-w-0 text-sm tabular-nums ${stale ? 'text-gray-600' : 'text-gray-700'}`}>{text}</span>
    </div>
  );
}

/** The memory in whole GiB (formatting of the hub's MiB). */
export const wholeGib = (mib: number): number => Math.round(mib / 1024);

/** MiB as GiB with at most one decimal. */
function useGib() {
  const { locale } = useI18n();
  return (mib: number) => new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(mib / 1024);
}

/** The device's load – its score and, where the hub serves them, the CPU use and the RAM use of the whole device as
 *  two bars (they carry no verdict: the score orders the devices, nothing is "short") – and the memory bar of the VM
 *  budget with the promised and the queued memory beside it, red while the hub says the memory is short (the really
 *  free memory or an older runner's VM slots, `capacity_reasons`). */
export function CapacityBars({ hub }: { readonly hub: HubDevice }) {
  const { t, locale } = useI18n();
  const gib = useGib();
  const memory = hub.memory_use;
  const used = wholeGib(memory.used_mib);
  const total = wholeGib(memory.budget_mib);
  const load = hub.load;
  const figures = memoryFigures(hub.capacity);
  // an empty queue says nothing: the line names it only while VMs wait
  const queued = figures.queued !== null && figures.queued.vms > 0 ? figures.queued : null;
  // the installed RAM the runner reports (`memory_total_mib`); that the bar counts the RAM above the reserve the system
  // keeps, so its smaller total is not read as a second figure (ADR-760), stands behind the (i) of the card's values;
  // the client computes no reserve (E-58)
  const installed = (hub.capacity as unknown as Record<string, unknown>).memory_total_mib;
  const physical = count(installed) ? installed : null;
  return (
    <div className="flex flex-col gap-2" data-testid="devices.item.capacity">
      <div className="flex flex-col gap-1" data-testid="devices.item.load.block">
        <LoadFigure load={load} testId="devices.item.load" />
        {load !== null && load.cpu_pct !== null && (
          <Bar
            testId="devices.item.cpu"
            text={t('capacity.load.cpu', { percent: formatPercent(load.cpu_pct / 100, locale) })}
            share={load.cpu_pct / 100}
            short={false}
            now={load.cpu_pct}
            max={100}
          />
        )}
        {load !== null && load.memory_pct !== null && (
          <Bar
            testId="devices.item.ram"
            text={t('capacity.load.memory', { percent: formatPercent(load.memory_pct / 100, locale) })}
            share={load.memory_pct / 100}
            short={false}
            now={load.memory_pct}
            max={100}
          />
        )}
      </div>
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
 * warning lasts); closed, it goes with the badge. The warning is about room for a new VM; the device's load is the
 * figure above the bars, not a reason of the warning (E-71).
 */
export function CapacityLow({ hub }: { readonly hub: HubDevice }) {
  const [open, setOpen] = useState(false);
  return hub.capacity_low || open ? <LowBadge hub={hub} onOpenChange={setOpen} /> : null;
}

function LowBadge({ hub, onOpenChange }: { readonly hub: HubDevice; readonly onOpenChange: (open: boolean) => void }) {
  const { t } = useI18n();
  const gib = useGib();
  const text = useCapacityText();
  const reasons = capacityReasons(hub.capacity_reasons);
  const named = reasons ?? [];
  // the number of waiting VMs stands beside the memory bar of the card, not a second time in its badge (12.3b)
  const badge = text(hub.capacity, reasons, 'devices.capacity-low', false);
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
        // what the hub found short, as the ring with its words beside the device's Limited ring (no chip): the bad ring
        // while the host itself is short, the waiting ring while RAM is free but promised or queued
        <StateLabel
          label={badge}
          tone={hostShort(reasons) ? 'bad' : 'warn'}
          wrap
          testId="devices.item.capacity-low"
          data={{ 'data-reasons': named.join(' ') }}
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
