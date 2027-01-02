// The one state and the one figure of the free capacity of a device of the platform overview (06-web.md section 7.6,
// `core/platform/fleet-status.ts`), as the rows of the landing page and the full list and the page of one device show
// them:
//
// - the state (`StateOf`): exactly one label in words from the hub's `status.state` - online, restricted, paused or
//   offline -, never a second label beside it; what made it so (paused by an operator, the runner below the minimum
//   version, a device state other than active named as waiting for certification or decertified, the capacity with
//   what is short in the words of the devices pages' capacity badge, not reachable) and since when are the hint of the
//   label (its title, read by a screen reader after it) and the words of the page of one device (`StateReasons`);
// - the starts that did not come up (`StartsInfo`, `StartsText`): a detail of the scheduling, never a reason of the
//   state (08-monitoring.md section 1.2), so they stand apart from it, in the row's active work and on the page of one
//   device;
// - the free capacity (`FreeOf`): the free share of the hub's `load_use` as one percentage with one bar ("38% free",
//   the bar the free part), the resource that binds in its hint, greyed as the last report while the measurement is not
//   current or the device is offline (as the host values are).
//
// An older hub that sends neither reads "Not known" and a dash, never a state or a figure of the page's own (rule E-58).
import '../../../core/i18n/lazy/device-card';
import '../../../core/i18n/lazy/platform-fleet';
import type { ReactNode } from 'react';
import { logTime } from '../../../core/calm/time';
import { localTimeZone } from '../../../core/i18n';
import { freshness } from '../../../core/monitoring/overview';
import { formatCores, formatPercent, formatPercentFixed } from '../../../core/monitoring/units';
import type { DeviceStartFailures } from '../../../core/org/start-failures';
import type { CpuSplit, FleetDevice } from '../../../core/platform/fleet';
import type { DeviceState, DeviceStatus, LoadUse, StateReason } from '../../../core/platform/fleet-status';
import { Info } from '../../calm/Info';
import { Meter } from '../../calm/Meter';
import { StateLabel } from '../../calm/StateLabel';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import { useCapacityText } from '../devices/CapacityBadge';
import { useSecond } from '../monitoring/clock';

/** The look of an old value: grey text, the fill of a Meter grey, and its figure too where it is red (nothing free). */
const OLD_VALUE =
  'text-gray-600 [&_[role=img]>span>span]:!bg-gray-400 [&_[role=img][data-tone=full]>span]:!text-gray-600';

/** The tone of each state: online calm, restricted and paused a warning, offline bad. */
export const STATE_TONE: Readonly<Record<DeviceState, Tone>> = {
  online: 'good',
  restricted: 'warn',
  paused: 'warn',
  offline: 'bad',
};

/** The reasons the page says in words (`platform-fleet.reason.<code>`, the codes of `$defs/status_reason` of
 *  contracts/api/platform-fleet.response.json); any other - of a newer hub, or `start_failures` of a hub before
 *  FLEET-STATE-STARTS - reads "another reason". */
export const REASONS: readonly string[] = [
  'offline',
  'paused',
  'capacity_low',
  'below_minimum_version',
  'not_active',
  'not_reachable',
];

/** The fields of a device the hub serves that tell what lies behind a reason (`useReasonTexts`): what it found short on
 *  the host (`capacity_reasons`, CAPACITY-STATE) with its capacity figures and its device state (`state`). */
export type ReasonsOf = Pick<FleetDevice, 'capacity' | 'capacity_reasons' | 'state'>;

/** The device states other than `active` the page names in words (`platform-fleet.state.<state>`); any other reads
 *  "another state", never its code. */
const DEVICE_STATES: readonly string[] = ['pending_certification', 'decertified'];

/** The words of the reasons with their time ("Paused by an operator, since 08:00"), in the hub's order, each with what
 *  lies behind it where the hub serves it (`device`):
 *
 *  - `capacity_low` names what is short in the words of the capacity badge of the devices pages (`useCapacityText`: the
 *    memory of the host, all memory for VMs promised, the VMs queued with their number, free memory not reported),
 *    else its plain words;
 *  - `not_active` names the device state: waiting for certification apart from decertified (the words of the device
 *    state of the page before the one state). */
export function useReasonTexts(): (reasons: readonly StateReason[], device?: ReasonsOf) => string[] {
  const { t, locale } = useI18n();
  const capacityText = useCapacityText();
  const detail = (reason: string, words: string) => t('platform-fleet.reason.detail', { reason, detail: words });
  const behind = (code: string, device: ReasonsOf): string | null => {
    if (code === 'capacity_low') {
      return capacityText(device.capacity, device.capacity_reasons, 'platform-fleet.reason.capacity_low');
    }
    const plain = t(`platform-fleet.reason.${code}`);
    if (code === 'not_active') {
      const state = DEVICE_STATES.includes(device.state) ? device.state : 'other';
      return detail(plain, t(`platform-fleet.state.${state}`));
    }
    return null;
  };
  return (reasons, device) =>
    reasons.map((reason) => {
      const known = REASONS.includes(reason.code);
      const words =
        (known && device !== undefined ? behind(reason.code, device) : null) ??
        t(known ? `platform-fleet.reason.${reason.code}` : 'platform-fleet.reason.other');
      if (reason.since === null) return words;
      const since = logTime(Date.parse(reason.since), { locale, timeZone: localTimeZone(), now: Date.now() });
      return t('platform-fleet.reason.since', { reason: words, since });
    });
}

/** The one state of a device: its label, its reasons as the label's hint (with what lies behind them, `device`). */
export function StateOf({
  status,
  device,
  testId,
}: {
  readonly status: DeviceStatus | null | undefined;
  readonly device?: ReasonsOf;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const texts = useReasonTexts();
  if (status == null) {
    return (
      <span data-testid={testId} data-state="unknown">
        <StateLabel label={t('platform-fleet.status.unknown')} tone="neutral" testId={`${testId}.label`} />
      </span>
    );
  }
  const hint = texts(status.reasons, device).join(' · ');
  return (
    <span
      className="inline-flex min-w-0 items-center"
      data-testid={testId}
      data-state={status.state}
      data-reasons={status.reasons.map((reason) => reason.code).join(' ')}
      {...(hint !== '' && { title: hint })}
    >
      <StateLabel
        label={t(`platform-fleet.status.${status.state}`)}
        tone={STATE_TONE[status.state]}
        code={status.state}
        testId={`${testId}.label`}
      />
      {hint !== '' && (
        <span className="sr-only" data-testid={`${testId}.hint`}>
          {`: ${hint}`}
        </span>
      )}
    </span>
  );
}

/** The reasons of a device's state in words, one per line, each with since when and what lies behind it (the page of
 *  one device, `device`). */
export function StateReasons({
  status,
  device,
}: {
  readonly status: DeviceStatus | null | undefined;
  readonly device?: ReasonsOf;
}) {
  const { t } = useI18n();
  const texts = useReasonTexts();
  if (status == null) return null;
  const lines = texts(status.reasons, device);
  if (lines.length === 0) return null;
  return (
    <ul
      className="flex min-w-0 flex-col text-sm text-gray-700"
      aria-label={t('platform-fleet.reasons')}
      data-testid="platform-fleet.device.reasons"
    >
      {lines.map((line, index) => (
        <li
          key={`${status.reasons[index]!.code}-${index}`}
          className="[overflow-wrap:anywhere]"
          data-code={status.reasons[index]!.code}
        >
          {line}
        </li>
      ))}
    </ul>
  );
}

/** The words of the starts that did not come up on a device in the hub's window (`start_failures`, rule E-78 point 6):
 *  their count, the window and what they mean for new work - new sessions go elsewhere while the hub takes the device
 *  out of the placement (`failing`), else it keeps getting them below the threshold -, or that there were none. Neutral
 *  words: the hub also counts starts without a model access because of the device (`agent_hub.scheduler.health`), so
 *  they never say that its VMs fail. Never a reason of the state and never "needs attention" (08-monitoring.md section
 *  1.2). */
export function useStartsText(): (starts: DeviceStartFailures) => string {
  const { t } = useI18n();
  return (starts) => {
    const minutes = String(Math.round(starts.window_seconds / 60));
    const values = { count: String(starts.count), minutes, threshold: String(starts.threshold) };
    if (starts.count === 0) return t('platform-fleet.starts.none', values);
    if (starts.failing) {
      return starts.count === 1
        ? t('platform-fleet.starts.failing.one', values)
        : t('platform-fleet.starts.failing.many', values);
    }
    return starts.count === 1
      ? t('platform-fleet.starts.counted.one', values)
      : t('platform-fleet.starts.counted.many', values);
  };
}

/** The starts that did not come up as the info of a device's row, beside its active work: only while the hub counted
 *  any in its window; nothing from an older hub or without one. */
export function StartsInfo({ starts }: { readonly starts: DeviceStartFailures | null | undefined }) {
  const { t } = useI18n();
  const text = useStartsText();
  if (starts == null || starts.count === 0) return null;
  return (
    // above the row's link, which covers the row (`ROW_HIT`), as the row menu is
    <span
      className="relative z-[1] inline-flex"
      data-testid="platform-fleet.device.starts"
      data-failing={String(starts.failing)}
    >
      <Info topic={t('platform-fleet.starts.title')} testId="platform-fleet.device.starts.info">
        {text(starts)}
      </Info>
    </span>
  );
}

/** A value of the host that may no longer be current (08-monitoring.md section 1.2, "Missing data"): greyed with the
 *  words "last report" while the device is offline or, for a value of its sample (`sampled`), while the sample is past
 *  the hub's `stale_at` (§6), or while a value of another measurement says it is no longer current (`stale`: the CPU of
 *  the load measurement while `load.fresh` is false) – never an older value shown as current. Nothing is added to a
 *  value the device never reported (`shown` false: a dash stays a dash). An old value of the sample names the time of that
 *  sample with the words, unless the value shows it itself (`dated`). */
export function HostValue(props: {
  readonly device: FleetDevice;
  readonly shown: boolean;
  readonly sampled?: boolean;
  /** The value is of a measurement that is no longer current (its own freshness, not the sample's). */
  readonly stale?: boolean;
  /** The colour of the value while it is current (a red notice); greyed like every value once it is old. */
  readonly current?: string;
  /** The value shows the time of its sample itself: the words name it no second time. */
  readonly dated?: boolean;
  readonly children: ReactNode;
}) {
  const { device, shown, sampled = true, stale = false, current = '', dated = false, children } = props;
  const { t } = useI18n();
  const timeOf = useMeasuredTime();
  const now = useSecond();
  const old = shown && (!device.online || stale || (sampled && freshness(device, now).stale));
  const at = sampled && !dated ? (device.latest?.ts ?? null) : null;
  return (
    <span
      // greyed like the stale values of the monitoring pages: the text colour and a grey bar fill, no opacity, so the
      // words keep their contrast (06-web.md section 12.3); the fill of a UsageBar (role meter) and of a Meter (role
      // img), whose red figure at 0 % free is grey then as well
      className={`flex min-w-0 grow flex-wrap items-center gap-x-2 ${old ? `${OLD_VALUE} [&_[role=meter]>span]:!bg-gray-400` : current}`}
      data-testid="platform-fleet.host-value"
      data-stale={String(old)}
    >
      {children}
      {old && (
        <span className="text-xs">
          {at === null
            ? t('platform-fleet.host.last-report')
            : t('platform-fleet.host.last-report.at', { at: timeOf(at) })}
        </span>
      )}
    </span>
  );
}

/** Whether the figure of the free capacity is the last report: its measurement is no longer current or the device is
 *  offline. */
export const loadIsOld = (device: FleetDevice, load: LoadUse): boolean =>
  !load.fresh || !device.online || device.status?.state === 'offline';

/** A value greyed as the last report (the look of the host values: grey text and a grey fill, no opacity, so the
 *  words keep their contrast, 06-web.md section 12.3), with the words "(last report)". */
export function LastReport({ old, children }: { readonly old: boolean; readonly children: ReactNode }) {
  const { t } = useI18n();
  return (
    <span
      className={`flex min-w-0 flex-wrap items-center gap-x-2 ${old ? OLD_VALUE : ''}`}
      data-testid="platform-fleet.load.value"
      data-stale={String(old)}
    >
      {children}
      {old && <span className="text-xs">{t('platform-fleet.host.last-report')}</span>}
    </span>
  );
}

/** A time of a measurement as the page writes it ("08:00", the date in front when it is not today). */
export function useMeasuredTime(): (at: string) => string {
  const { locale } = useI18n();
  return (at) => logTime(Date.parse(at), { locale, timeZone: localTimeZone(), now: Date.now() });
}

/** The words of a CPU split in cores ("VMs 3.20 · Platform 0.40 · Rest of the host 0.60 cores"), of a device or of the
 *  hub's sums. */
export function useCpuSplitText(): (split: CpuSplit) => string {
  const { t, locale } = useI18n();
  return (split) =>
    t('platform-fleet.cpu-split.value', {
      vms: formatCores(split.vms, locale),
      platform: formatCores(split.platform, locale),
      rest: formatCores(split.rest, locale),
    });
}

/** The words of what binds and when it was measured ("Bound by memory · measured 08:00"). */
export function useLoadHint(): (load: LoadUse) => string {
  const { t, locale } = useI18n();
  return (load) =>
    t('platform-fleet.load.hint', {
      resource: t(`platform-fleet.resource.${load.binding}`),
      at: logTime(Date.parse(load.measured_at), { locale, timeZone: localTimeZone(), now: Date.now() }),
    });
}

/** The words of a free share in percent (0-100): "38% free", as the hub sends a device's whole percent; the figure of
 *  the whole platform always with its one decimal place (`fixed`: "38.0% free"). */
export function useFreeText(fixed = false): (percent: number) => string {
  const { t, locale } = useI18n();
  const format = fixed ? formatPercentFixed : formatPercent;
  return (percent) => t('platform-fleet.free', { percent: format(percent / 100, locale) });
}

/** The free capacity of a device in a row: one percentage with one bar, what binds in its hint; a dash without a
 *  figure. */
export function FreeOf({ device, name }: { readonly device: FleetDevice; readonly name: string }) {
  const { t } = useI18n();
  const hint = useLoadHint();
  const freeText = useFreeText();
  const load = device.load_use ?? null;
  if (load === null) return <span data-testid="platform-fleet.device.load-use">–</span>;
  const words = hint(load);
  return (
    <span
      className="inline-flex min-w-0"
      title={words}
      data-testid="platform-fleet.device.load-use"
      data-binding={load.binding}
      data-free={load.free_pct}
    >
      <LastReport old={loadIsOld(device, load)}>
        <Meter
          value={load.free_pct}
          max={100}
          free={freeText(load.free_pct)}
          label={t('platform-fleet.bar.load', { name })}
          testId="platform-fleet.device.load-use.bar"
        />
        <span className="sr-only">{words}</span>
      </LastReport>
    </span>
  );
}
