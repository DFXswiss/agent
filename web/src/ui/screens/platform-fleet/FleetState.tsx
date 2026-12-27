// The one state and the one load figure of a device of the platform overview (06-web.md section 7.6,
// `core/platform/fleet-status.ts`), as the rows of the landing page and the full list and the page of one device show
// them:
//
// - the state (`StateOf`): exactly one label in words from the hub's `status.state` - online, restricted, paused or
//   offline -, never a second label beside it; what made it so (paused by an operator, the runner below the minimum
//   version, its starts failing, a device state other than active, the capacity with what is short in the words of the
//   devices pages' capacity badge, not reachable) and since when are
//   the hint of the label (its title, read by a screen reader after it) and the words of the page of one device (`StateReasons`);
// - the load (`LoadOf`): the hub's `load_use` as one percentage with one bar, the resource that binds in its hint,
//   greyed as the last report while the measurement is not current or the device is offline (as the host values are).
//
// An older hub that sends neither reads "Not known" and a dash, never a state or a figure of the page's own (rule E-58).
import '../../../core/i18n/lazy/platform-fleet';
import type { ReactNode } from 'react';
import { logTime } from '../../../core/calm/time';
import { localTimeZone } from '../../../core/i18n';
import { freshness } from '../../../core/monitoring/overview';
import type { FleetDevice } from '../../../core/platform/fleet';
import type { DeviceState, DeviceStatus, LoadUse, StateReason } from '../../../core/platform/fleet-status';
import { Meter } from '../../calm/Meter';
import { StateLabel } from '../../calm/StateLabel';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import { useCapacityText } from '../devices/CapacityBadge';
import { useSecond } from '../monitoring/clock';

/** The tone of each state: online calm, restricted and paused a warning, offline bad. */
export const STATE_TONE: Readonly<Record<DeviceState, Tone>> = {
  online: 'good',
  restricted: 'warn',
  paused: 'warn',
  offline: 'bad',
};

/** The reasons the page says in words (`platform-fleet.reason.<code>`, the codes of `$defs/status_reason` of
 *  contracts/api/platform-fleet.response.json); any other, of a newer hub, reads "another reason". */
export const REASONS: readonly string[] = [
  'offline',
  'paused',
  'capacity_low',
  'below_minimum_version',
  'start_failures',
  'not_active',
  'not_reachable',
];

/** What the hub found short on the host of a device (`capacity_reasons`, CAPACITY-STATE) with its capacity figures:
 *  the words of the reason `capacity_low`. */
export type CapacityOf = Pick<FleetDevice, 'capacity' | 'capacity_reasons'>;

/** The words of the reasons with their time ("Paused by an operator, since 08:00"), in the hub's order. The reason
 *  `capacity_low` names what is short in the words of the capacity badge of the devices pages (`useCapacityText`:
 *  the memory or the slots of the host, all VM places promised, the VMs queued with their number) when the hub names it
 *  (`capacity`), else its plain words. */
export function useReasonTexts(): (reasons: readonly StateReason[], capacity?: CapacityOf) => string[] {
  const { t, locale } = useI18n();
  const capacityText = useCapacityText();
  return (reasons, capacity) =>
    reasons.map((reason) => {
      const words =
        reason.code === 'capacity_low' && capacity !== undefined
          ? capacityText(capacity.capacity, capacity.capacity_reasons, 'platform-fleet.reason.capacity_low')
          : t(REASONS.includes(reason.code) ? `platform-fleet.reason.${reason.code}` : 'platform-fleet.reason.other');
      if (reason.since === null) return words;
      const since = logTime(Date.parse(reason.since), { locale, timeZone: localTimeZone(), now: Date.now() });
      return t('platform-fleet.reason.since', { reason: words, since });
    });
}

/** The one state of a device: its label, its reasons as the label's hint (a low capacity with what is short,
 *  `capacity`). */
export function StateOf({
  status,
  capacity,
  testId,
}: {
  readonly status: DeviceStatus | null | undefined;
  readonly capacity?: CapacityOf;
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
  const hint = texts(status.reasons, capacity).join(' · ');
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

/** The reasons of a device's state in words, one per line, each with since when (the page of one device; a low
 *  capacity with what is short, `capacity`). */
export function StateReasons({
  status,
  capacity,
}: {
  readonly status: DeviceStatus | null | undefined;
  readonly capacity?: CapacityOf;
}) {
  const { t } = useI18n();
  const texts = useReasonTexts();
  if (status == null) return null;
  const lines = texts(status.reasons, capacity);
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

/** A value of the host that may no longer be current (08-monitoring.md section 1.2, "Missing data"): greyed with the
 *  words "last report" while the device is offline or, for a value of its sample (`sampled`), while the sample is past
 *  the hub's `stale_at` (§6) – never an older value shown as current. Nothing is added to a value the device never
 *  reported (`shown` false: a dash stays a dash). */
export function HostValue(props: {
  readonly device: FleetDevice;
  readonly shown: boolean;
  readonly sampled?: boolean;
  /** The colour of the value while it is current (a red notice); greyed like every value once it is old. */
  readonly current?: string;
  readonly children: ReactNode;
}) {
  const { device, shown, sampled = true, current = '', children } = props;
  const { t } = useI18n();
  const now = useSecond();
  const old = shown && (!device.online || (sampled && freshness(device, now).stale));
  return (
    <span
      // greyed like the stale values of the monitoring pages: the text colour and a grey bar fill, no opacity, so the
      // words keep their contrast (06-web.md section 12.3); the fill of a UsageBar (role meter) and of a Meter (role img)
      className={`flex min-w-0 grow flex-wrap items-center gap-x-2 ${old ? 'text-gray-600 [&_[role=meter]>span]:!bg-gray-400 [&_[role=img]>span>span]:!bg-gray-400' : current}`}
      data-testid="platform-fleet.host-value"
      data-stale={String(old)}
    >
      {children}
      {old && <span className="text-xs">{t('platform-fleet.host.last-report')}</span>}
    </span>
  );
}

/** Whether the load figure is the last report: its measurement is no longer current or the device is offline. */
export const loadIsOld = (device: FleetDevice, load: LoadUse): boolean =>
  !load.fresh || !device.online || device.status?.state === 'offline';

/** A value greyed as the last report (the look of the host values: grey text and a grey fill, no opacity, so the
 *  words keep their contrast, 06-web.md section 12.3), with the words "(last report)". */
export function LastReport({ old, children }: { readonly old: boolean; readonly children: ReactNode }) {
  const { t } = useI18n();
  return (
    <span
      className={`flex min-w-0 flex-wrap items-center gap-x-2 ${old ? 'text-gray-600 [&_[role=img]>span>span]:!bg-gray-400' : ''}`}
      data-testid="platform-fleet.load.value"
      data-stale={String(old)}
    >
      {children}
      {old && <span className="text-xs">{t('platform-fleet.host.last-report')}</span>}
    </span>
  );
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

/** The load of a device in a row: one percentage with one bar, what binds in its hint; a dash without a figure. */
export function LoadOf({ device, name }: { readonly device: FleetDevice; readonly name: string }) {
  const { t } = useI18n();
  const hint = useLoadHint();
  const load = device.load_use ?? null;
  if (load === null) return <span data-testid="platform-fleet.device.load-use">–</span>;
  const words = hint(load);
  return (
    <span
      className="inline-flex min-w-0"
      title={words}
      data-testid="platform-fleet.device.load-use"
      data-binding={load.binding}
      data-pct={load.pct}
    >
      <LastReport old={loadIsOld(device, load)}>
        <Meter
          value={Math.round(load.pct)}
          max={100}
          label={t('platform-fleet.bar.load', { name })}
          testId="platform-fleet.device.load-use.bar"
        />
        <span className="sr-only">{words}</span>
      </LastReport>
    </span>
  );
}
