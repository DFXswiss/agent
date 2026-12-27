// The badge of a device's capacity warning (contracts/changes/CAPACITY-STATE.md) on the devices and fleet pages
// (ADR-760): it names what the hub found short (`capacity_reasons`, the hub's `Capacity.reasons`) - red while the host
// itself is short (really free memory), amber while RAM is really free but promised or about to be taken by the
// device's queue, or while the runner reports no free memory. Without reasons (an older hub) it says the plain warning.
// The warning is about room for a new VM; the device's load is `LoadFigure` (ADR-819). The texts are the lazily added area
// `capacity`. (`MemoryBadge` of the monitoring page has another job: the memory inside one VM.)
import '../../../core/i18n/lazy/capacity';
import { type Capacity, type CapacityReason, count, hostShort } from '../../../core/org/capacity';
import { useI18n } from '../../i18n';

/**
 * The badge's text for `reasons`, in the hub's order: "Capacity low: memory" while the host itself is short, then "All
 * memory for VMs promised", the queue - with its number of waiting VMs while `counted` and the number is known, else
 * without it (the device card shows the number beside its memory bar) - and that the runner reports no free memory;
 * `plain` (a catalog key) without a reason.
 */
export function useCapacityText(): (
  capacity: Capacity | null,
  reasons: readonly CapacityReason[] | null,
  plain: string,
  counted?: boolean,
) => string {
  const { t } = useI18n();
  return (capacity, reasons, plain, counted = true) => {
    if (reasons === null || reasons.length === 0) return t(plain);
    const parts: string[] = [];
    if (reasons.includes('memory')) parts.push(t('capacity.low.memory'));
    if (reasons.includes('promised')) parts.push(t('capacity.low.promised'));
    if (reasons.includes('queued')) {
      const waiting = capacity?.vms_queued;
      parts.push(
        counted && count(waiting) ? t('capacity.low.queued', { count: waiting }) : t('capacity.low.queued.plain'),
      );
    }
    if (reasons.includes('unreported')) parts.push(t('capacity.low.unreported'));
    return parts.join(' · ');
  };
}

export function CapacityBadge(props: {
  readonly capacity: Capacity;
  readonly reasons: readonly CapacityReason[] | null;
  /** The catalog key of the plain warning (each page keeps its own words). */
  readonly plain: string;
  readonly testId: string;
  /** Name the number of waiting VMs (not where the page shows it beside the memory already). */
  readonly counted?: boolean;
}) {
  const { capacity, reasons, plain, testId, counted = true } = props;
  const text = useCapacityText();
  const red = hostShort(reasons);
  return (
    <span
      className={`rounded px-2 text-sm ${red ? 'bg-red-100 text-red-900' : 'bg-amber-100 text-amber-900'}`}
      data-testid={testId}
      data-reasons={(reasons ?? []).join(' ')}
      data-tone={red ? 'red' : 'amber'}
    >
      {text(capacity, reasons, plain, counted)}
    </span>
  );
}
