// The capacity of a device card (06-web.md section 7.3, contracts/changes/DEVICE-CPU.md): two bars of one style, one
// under the other – the memory the host really uses of the RAM above its reserve, and the CPU load of its cores with the
// bound up to which the device starts new VMs – each red while that input is short by the runner's rule (`lowReasons`),
// and the capacity-low badge with its reason and its (i): the rule, with the device's numbers.
import { useI18n } from '../../i18n';
import {
  capacityUse,
  cpuUse,
  type HubDevice,
  LOW_DIVISOR,
  type LowReason,
  lowReasons,
  memoryShort,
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

/** A number of cores as the card shows it: whole from 10 on, else with one decimal ("0.5 of 8 cores"). */
function useCores() {
  const { locale } = useI18n();
  const whole = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
  const tenth = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
  return (value: number) => (value >= 10 ? whole : tenth).format(value);
}

/** The memory bar and, when the runner reports its load, the CPU bar. A runner that does not report its free memory
 *  colours the memory bar by the hub's warning, as before. */
export function CapacityBars({ hub }: { readonly hub: HubDevice }) {
  const { t } = useI18n();
  const cores = useCores();
  const use = capacityUse(hub.capacity);
  const cpu = cpuUse(hub.capacity);
  const memory = t('devices.capacity', { used: use.used, total: use.total });
  return (
    <div className="flex flex-col gap-2" data-testid="devices.item.capacity">
      <Bar
        testId="devices.item.memory"
        text={memory}
        share={use.share}
        short={memoryShort(hub.capacity) ?? hub.capacity_low}
        now={use.used}
        max={use.total}
      />
      {cpu !== null && (
        <Bar
          testId="devices.item.cpu"
          text={t('devices.cpu', { load: cores(cpu.load), cores: cpu.cores, bound: cores(cpu.bound) })}
          share={cpu.share}
          short={cpu.short}
          now={Math.min(cpu.load, cpu.cores)}
          max={cpu.cores}
        />
      )}
    </div>
  );
}

const BADGE: Record<string, string> = {
  cpu: 'devices.capacity-low.cpu',
  memory: 'devices.capacity-low.memory',
  'cpu memory': 'devices.capacity-low.both',
};

/** The capacity-low badge (`capacity_low`) with its reason and its (i). */
export function CapacityLow({ hub }: { readonly hub: HubDevice }) {
  const { t, locale } = useI18n();
  const cores = useCores();
  const gib = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
  const reasons: readonly LowReason[] = lowReasons(hub.capacity);
  const badge = t(BADGE[reasons.join(' ')] ?? 'devices.capacity-low');
  const cpu = cpuUse(hub.capacity);
  const short = memoryShort(hub.capacity);
  const budget = hub.capacity.vm_memory_budget_mib;
  const free = hub.capacity.memory_free_mib ?? 0;
  return (
    <span className="inline-flex items-center gap-1">
      <span
        className="rounded bg-red-100 px-2 text-sm text-red-900"
        data-testid="devices.item.capacity-low"
        data-reasons={reasons.join(' ')}
      >
        {badge}
      </span>
      <Explain
        label={t('devices.capacity-low.why.open', { badge })}
        closeLabel={t('devices.capacity-low.why.close')}
        title={t('devices.capacity-low.why.title')}
        testId="devices.item.capacity-low.why"
      >
        <p>{t('devices.capacity-low.why.rule')}</p>
        {cpu !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.cpu">
            {t(cpu.short ? 'devices.capacity-low.why.cpu.short' : 'devices.capacity-low.why.cpu.ok', {
              load: cores(cpu.load),
              cores: cpu.cores,
              bound: cores(cpu.bound),
            })}
          </p>
        )}
        {short !== null && (
          <p className="tabular-nums" data-testid="devices.capacity-low.why.memory">
            {t(short ? 'devices.capacity-low.why.memory.short' : 'devices.capacity-low.why.memory.ok', {
              free: gib.format(free / 1024),
              total: gib.format(budget / 1024),
              threshold: gib.format(budget / LOW_DIVISOR / 1024),
            })}
          </p>
        )}
        {cpu === null && short === null && (
          <p data-testid="devices.capacity-low.why.unknown">{t('devices.capacity-low.why.unknown')}</p>
        )}
      </Explain>
    </span>
  );
}
