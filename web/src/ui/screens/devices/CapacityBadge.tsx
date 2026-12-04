// The badge of a device's capacity warning (contracts/changes/CAPACITY-STATE.md) on the devices, monitoring and fleet
// pages: it names what the hub found short (`capacity_reasons`, the hub's `Capacity.reasons`) with its number - red
// while the host itself is short (CPU, really free memory, an older runner's slots), amber while RAM is really free but
// promised or about to be taken by the device's queue. Without reasons (an older hub) it says the plain warning. The
// texts are the lazily added area `capacity`.
import '../../../core/i18n/lazy/capacity';
import { type Capacity, type CapacityReason, hostShort } from '../../../core/org/capacity';
import { useI18n } from '../../i18n';

const TEXT: Readonly<Record<CapacityReason, string>> = {
  cpu: 'capacity.low.cpu',
  memory: 'capacity.low.memory',
  promised: 'capacity.low.promised',
  queued: 'capacity.low.queued',
  slots: 'capacity.low.slots',
};

/** The badge's text for `reasons`: the CPU and the memory together in one sentence, else each reason's own text
 *  (the queue with its number of waiting VMs) joined by " · "; `plain` (a catalog key) without a reason. */
export function useCapacityText(): (
  capacity: Capacity | null,
  reasons: readonly CapacityReason[] | null,
  plain: string,
) => string {
  const { t } = useI18n();
  return (capacity, reasons, plain) => {
    if (reasons === null || reasons.length === 0) return t(plain);
    if (reasons.join(' ') === 'cpu memory') return t('capacity.low.both');
    return reasons.map((reason) => t(TEXT[reason], { count: capacity?.vms_queued ?? 0 })).join(' · ');
  };
}

export function CapacityBadge(props: {
  readonly capacity: Capacity;
  readonly reasons: readonly CapacityReason[] | null;
  /** The catalog key of the plain warning (each page keeps its own words). */
  readonly plain: string;
  readonly testId: string;
}) {
  const { capacity, reasons, plain, testId } = props;
  const text = useCapacityText();
  const red = hostShort(reasons);
  return (
    <span
      className={`rounded px-2 text-sm ${red ? 'bg-red-100 text-red-900' : 'bg-amber-100 text-amber-900'}`}
      data-testid={testId}
      data-reasons={(reasons ?? []).join(' ')}
      data-tone={red ? 'red' : 'amber'}
    >
      {text(capacity, reasons, plain)}
    </span>
  );
}
