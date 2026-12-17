// The one presentation of a device (06-web.md section 7.3, ADR-760, ADR-642): the card of the page "Devices". It shows
// what the verified log says of the device (name, kind, workgroups or "Whole organization", decertified), what the
// hub's device list adds (presence, last seen, version, a runner below the minimum version (KONZEPT E-89), the load
// score with its bars, the memory bar, the capacity-low badge and its (i),
// the capacity details, whom a platform device serves) and what the monitoring overview measured (06-web.md section
// 9.1: the age of the newest value, reachability, the disk as a third bar of the same style, network, uptime), with the
// prepared VMs, the drill-down "VMs of your workgroups (n)" (their rows follow the card in the same windowed list,
// `monitoring/tree.ts`) and "Charts". Every figure is shown once: the memory only as the bar of the hub's `memory_use`
// (the measured use against the RAM above the device's reserve, the installed RAM the runner reports named beside it in
// words, no computed reserve, E-58), the device's load only as its score with the CPU and the RAM use of the whole
// device as two bars (`load`, ADR-819; the measured CPU series in the charts), the free disk only while no disk bar
// names it. The
// measured values (the bars, the facts and the capacity details) are a collapsible section with its lock
// (`calm/Disclosure.tsx`), closed while the card shows no warning and open by itself while it shows one
// (`cardNeedsAttention`, host signals only: 08-monitoring.md section 1.2); the measured values name their source (the
// host, measured by its runner) and the macOS memory pressure and the host's swap as not measured (`NotMeasured`, no
// runner reports them); the name, the states and warnings, the workgroups, the drill-downs and the controls stay in
// sight. The admin's controls stand on the card; controls the user's verified rights do not allow are not rendered.
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/device-card';
import { deviceSection } from '../../../core/calm/collapse';
import { formatEventTime, localTimeZone } from '../../../core/i18n';
import { type MonitoredDevice, netRates } from '../../../core/monitoring/overview';
import { capacityDetails, type DeviceRow, type HubDevice, runnerBelow } from '../../../core/org/devices';
import { Disclosure } from '../../calm/Disclosure';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import type { RowAttributes } from '../../lists/WindowedList';
import { Chips } from '../members/Chips';
import { BUTTON } from '../members/ActionDialog';
import { Age, Toggle } from '../monitoring/parts';
import { Charts, Reachable, useTree } from '../monitoring/rows';
import { vmsKey } from '../monitoring/tree';
import { useUnits } from '../monitoring/units';
import { Bar, CapacityBars, CapacityLow } from './Capacity';
import { deviceName } from './parts';

export type Open =
  | { readonly kind: 'assign' }
  | { readonly kind: 'to-wg'; readonly row: DeviceRow }
  | { readonly kind: 'rename'; readonly row: DeviceRow }
  | { readonly kind: 'unpair'; readonly row: DeviceRow }
  | { readonly kind: 'assign-org'; readonly row: DeviceRow }
  | { readonly kind: 'unassign-org'; readonly row: DeviceRow }
  | { readonly kind: 'unassign'; readonly row: DeviceRow; readonly wg: string };

/** What a card shows besides its device: the viewer's rights, the workgroup names, the dialog opener (one object for
 *  the list, so a row compares by identity). */
export interface CardContext {
  readonly admin: boolean;
  /** The user may give devices to the whole organization (admin holding the current `OK`). */
  readonly toOrg: boolean;
  readonly names: ReadonlyMap<string, string>;
  readonly onOpen: (open: Open) => void;
}

/** The card of a device as a row of the page's windowed list (its VMs follow it while it is open). */
export interface CardRow {
  readonly kind: 'card';
  readonly key: string;
  readonly level: 0;
  readonly row: DeviceRow;
  readonly context: CardContext;
  /** The device in the monitoring overview; null while the overview is not loaded or does not list it. */
  readonly monitored: MonitoredDevice | null;
  /** The VMs of the user's workgroups on the device (the overview's), null without the overview. */
  readonly count: number | null;
  readonly open: boolean;
  readonly charts: boolean;
  /** The measured values are older than the hub's `stale_at` (greyed with their age). */
  readonly stale: boolean;
}

/** The capacity details the runner reports (ADR-075 section 2); memory and disk in GiB. */
function CapacityDetails({ hub, diskBar }: { readonly hub: HubDevice; readonly diskBar: boolean }) {
  const { t, locale } = useI18n();
  const gib = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
  const details = capacityDetails(hub, diskBar);
  if (details.length === 0) return null;
  return (
    <ul className="flex flex-wrap gap-x-3 text-sm text-gray-700" data-testid="devices.item.details">
      {details.map(([field, value]) => {
        const text =
          (field === 'sessions_per_vm' || field === 'vms_max') && value === 0
            ? t(`devices.detail.${field}.none`)
            : t(`devices.detail.${field}`, {
                value: field.endsWith('_mib') ? gib.format(value / 1024) : String(value),
              });
        return (
          <li key={field} data-detail={field}>
            {text}
          </li>
        );
      })}
    </ul>
  );
}

/** The disk bar of the measured volume (used of its size) with the hub's share of the sample (`disk_share`; the client
 *  computes no share, 08-monitoring.md section 6, E-58); none while the hub gives no share (its values do not fit
 *  together, or an older hub), and the free disk stays a detail then (`hasDiskBar`). */
function DiskBar({ device, stale }: { readonly device: MonitoredDevice; readonly stale: boolean }) {
  const { t } = useI18n();
  const units = useUnits();
  const latest = device.latest;
  if (!hasDiskBar(device)) return null;
  const used = latest!.disk_used_bytes!;
  const size = latest!.disk_limit_bytes!;
  const share = latest!.disk_share!;
  return (
    <Bar
      testId="devices.item.disk"
      text={t('device-card.disk', { used: units.bytes(used), total: units.bytes(size) })}
      share={share}
      short={false}
      now={Math.min(used, size)}
      max={size}
      stale={stale}
    />
  );
}

/** Whether the overview's newest sample names a disk bar (`DiskBar`): both byte counts and the hub's share. */
function hasDiskBar(device: MonitoredDevice | null): boolean {
  const latest = device?.latest ?? null;
  return (
    latest !== null &&
    latest.disk_used_bytes !== null &&
    latest.disk_limit_bytes !== null &&
    latest.disk_limit_bytes > 0 &&
    latest.disk_share !== null
  );
}

/** The facts in plain sentences: network and uptime of the newest sample (greyed while it is stale), the prepared VMs
 *  of the capacity the card shows (`pool`: the hub's device list, else the overview's). The prepared VMs are always
 *  named, so the list is never empty. */
function Facts({ card, pool }: { readonly card: CardRow; readonly pool: number }) {
  const { t } = useI18n();
  const units = useUnits();
  const latest = card.monitored?.latest ?? null;
  const rates = card.monitored === null ? null : netRates(card.monitored);
  const rx = latest?.net_rx_bytes ?? null;
  const tx = latest?.net_tx_bytes ?? null;
  const uptime = latest?.uptime_seconds ?? null;
  // [field, text, of the sample]
  const items: [string, string, boolean][] = [];
  if (rates !== null)
    items.push([
      'network',
      t('device-card.network.rate', { rx: units.rate(rates.rx), tx: units.rate(rates.tx) }),
      true,
    ]);
  else if (rx !== null && tx !== null)
    items.push(['network', t('device-card.network.total', { rx: units.bytes(rx), tx: units.bytes(tx) }), true]);
  if (uptime !== null) items.push(['uptime', t('device-card.uptime', { value: units.duration(uptime) }), true]);
  items.push(['pool', t('device-card.pool', { count: pool }), false]);
  return (
    <ul className="flex flex-wrap gap-x-3 text-sm text-gray-700 tabular-nums" data-testid="devices.item.facts">
      {items.map(([field, text, sampled]) => (
        <li
          key={field}
          className={sampled && card.stale ? 'text-gray-600' : undefined}
          data-testid={`devices.item.${field}`}
        >
          {text}
        </li>
      ))}
    </ul>
  );
}

/** The host values no runner reports today (08-monitoring.md section 1.2): the macOS memory pressure and the host's swap,
 *  named as not measured – never 0 and never the pressure or swap inside a VM in their place. */
function NotMeasured() {
  const { t } = useI18n();
  return (
    <ul className="flex flex-wrap gap-x-3 text-sm text-gray-600" data-testid="devices.item.not-measured">
      <li data-testid="devices.item.pressure" data-measured="false">
        {t('device-card.host.pressure')}
      </li>
      <li data-testid="devices.item.swap" data-measured="false">
        {t('device-card.host.swap')}
      </li>
    </ul>
  );
}

/** KONZEPT E-89: the badge of a device whose runner is below the minimum version, with the running and the expected
 *  version as the hub judged them (`runner_version`; the client judges nothing); none otherwise. */
function RunnerBelow({ hub }: { readonly hub: HubDevice }) {
  const { t } = useI18n();
  const below = runnerBelow(hub);
  if (below === null) return null;
  return (
    <span
      className="rounded bg-red-100 px-2 text-sm text-red-900"
      data-testid="devices.item.runner-below"
      data-running={below.running ?? ''}
      data-expected={below.expected}
    >
      {below.running === null
        ? t('device-card.runner-below.unknown', { expected: String(below.expected) })
        : t('device-card.runner-below', { running: String(below.running), expected: String(below.expected) })}
    </span>
  );
}

/** Whether the card shows a warning beside the name: the hub cannot reach the device, its synchronisation stopped, its
 *  capacity is low, it is decertified or its runner is below the minimum version (the badges of the card; the client
 *  judges nothing of its own). It opens the measured values by themselves. Host signals only (08-monitoring.md section
 *  1.2): a VM's memory alarm or a VM set aside never opens the device's own values; they show in the VM rows. */
export function cardNeedsAttention(card: CardRow): boolean {
  const { row, monitored } = card;
  const hub = row.hub;
  return (
    monitored?.latest?.reachable === false ||
    monitored?.latest?.state === 'sync_fatal' ||
    hub?.capacity_low === true ||
    row.decertified ||
    (hub !== null && runnerBelow(hub) !== null)
  );
}

/** The card of one device (module comment). */
export function DeviceCard({ card }: { readonly card: CardRow }) {
  const { row, context, monitored } = card;
  const { admin, toOrg, names, onOpen } = context;
  const { t, locale } = useI18n();
  const { flip } = useTree();
  const now = useNow(false);
  const name = deviceName(t, row);
  const hub = row.hub;
  const wgName = (wg: string) => names.get(wg) ?? t('devices.wg.unnamed');
  const state = monitored?.latest?.state ?? null;
  // the capacity the measured values show: the hub's device list, else the overview's; none without either
  const capacity = hub?.capacity ?? monitored?.capacity ?? null;
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="font-medium" data-testid="devices.item.name">
          {name}
        </h2>
        <span className="rounded bg-gray-100 px-2 text-sm" data-testid="devices.item.kind">
          {t(`devices.kind.${row.kind}`)}
        </span>
        <span className="text-sm" data-testid="devices.item.online" data-online={String(hub?.online ?? false)}>
          {hub === null ? t('devices.presence.unknown') : hub.online ? t('devices.online') : t('devices.offline')}
        </span>
        {monitored !== null && (
          <Reachable sample={monitored} prefix="devices.item" onlyUnreachable stale={card.stale} />
        )}
        {state === 'sync_fatal' && (
          // a value of the sample: greyed with it while it is stale
          <span
            className={`rounded px-2 text-sm ${card.stale ? 'bg-gray-100 text-gray-600' : 'bg-red-100 text-red-900'}`}
            data-testid="devices.item.state"
            data-state={state}
          >
            {t('device-card.sync-fatal')}
          </span>
        )}
        {hub !== null && <CapacityLow hub={hub} />}
        {row.decertified && (
          <span className="rounded bg-red-100 px-2 text-sm text-red-900" data-testid="devices.item.decertified">
            {t('devices.decertified')}
          </span>
        )}
        {hub !== null && <RunnerBelow hub={hub} />}
      </div>
      {(hub !== null || monitored !== null) && (
        <div className="flex flex-wrap items-center gap-3 text-sm text-gray-700">
          {hub !== null && (
            <span data-testid="devices.item.last-seen">
              {hub.last_seen_at === null
                ? t('devices.never-seen')
                : t('devices.last-seen', {
                    time: formatEventTime(Date.parse(hub.last_seen_at), { locale, timeZone: localTimeZone(), now }),
                  })}
            </span>
          )}
          {hub !== null && (
            <span data-testid="devices.item.version">{t('devices.version', { version: hub.agent_version })}</span>
          )}
          {monitored !== null && <Age item={monitored} testId="devices.item.age" />}
        </div>
      )}
      {capacity !== null && (
        // the measured values as a collapsible section with its lock, per device (`calm/Disclosure.tsx`): the name,
        // the states and warnings above stay in sight; closed while the card shows no warning, open by itself while it
        // shows one
        <Disclosure
          summary={t('device-card.values')}
          attention={cardNeedsAttention(card)}
          lockId={deviceSection(row.id, 'card.values')}
          testId="devices.item.values"
        >
          <div className="flex min-w-0 flex-col gap-2">
            <p className="text-sm text-gray-700" data-testid="devices.item.host-source">
              {t('device-card.host.source')}
            </p>
            {hub !== null && <CapacityBars hub={hub} />}
            {monitored !== null && <DiskBar device={monitored} stale={card.stale} />}
            <Facts card={card} pool={capacity.pool_ready} />
            {hub !== null && <CapacityDetails hub={hub} diskBar={hasDiskBar(monitored)} />}
            <NotMeasured />
          </div>
        </Disclosure>
      )}
      <Chips
        items={row.explicit}
        wgOf={sameWg}
        testId="devices.item.wgs"
        label={t('devices.workgroups')}
        more="devices.wgs.more"
        {...(row.workgroups.length === 0 && {
          empty: <li className="text-gray-600">{t('devices.no-workgroups')}</li>,
        })}
        {...(row.org && {
          lead: (
            <li className="rounded border border-gray-200 px-2 font-medium" data-testid="devices.item.org">
              {t('devices.whole-org')}
            </li>
          ),
        })}
        render={(wg) => (
          <>
            <span>{wgName(wg)}</span>
            {admin && (
              <button
                type="button"
                className="min-h-11 min-w-11 underline"
                onClick={() => onOpen({ kind: 'unassign', row, wg })}
                aria-label={t('devices.unassign.label', { name, wg: wgName(wg) })}
                data-testid="devices.item.unassign"
              >
                ×
              </button>
            )}
          </>
        )}
      />
      {card.count !== null && (
        <div className="flex flex-wrap gap-2">
          <Toggle open={card.open} onToggle={() => flip(vmsKey(row.id))} testId="devices.item.vms-toggle">
            {t('device-card.vms', { count: card.count })}
          </Toggle>
          <Charts kind="device" id={row.id} open={card.charts} />
        </div>
      )}
      {admin && (
        <div className="flex flex-wrap gap-2">
          {row.kind === 'org' && !row.org && (
            <button
              type="button"
              className={BUTTON}
              onClick={() => onOpen({ kind: 'to-wg', row })}
              data-testid="devices.item.to-wg"
            >
              {t('devices.to-wg.open')}
            </button>
          )}
          {!row.org && toOrg && !row.decertified && (
            <button
              type="button"
              className={BUTTON}
              onClick={() => onOpen({ kind: 'assign-org', row })}
              data-testid="devices.item.assign-org"
            >
              {t('devices.assign-org.open')}
            </button>
          )}
          {/* a device that joined by itself would join again (ADR-471): "Unpair" keeps it out */}
          {row.org && !row.selfJoined && (
            <button
              type="button"
              className={BUTTON}
              onClick={() => onOpen({ kind: 'unassign-org', row })}
              data-testid="devices.unassign-org"
            >
              {t('devices.unassign-org.open')}
            </button>
          )}
          <button
            type="button"
            className={BUTTON}
            onClick={() => onOpen({ kind: 'rename', row })}
            data-testid="devices.item.rename"
          >
            {t('devices.rename.open')}
          </button>
          <button
            type="button"
            className={BUTTON}
            onClick={() => onOpen({ kind: 'unpair', row })}
            data-testid="devices.item.unpair"
          >
            {t('devices.unpair.open')}
          </button>
        </div>
      )}
    </>
  );
}

const sameWg = (wg: string) => wg;

/** The `<li>` of a card. */
export const cardAttributes = (card: CardRow): RowAttributes => ({
  className: 'flex flex-col gap-2 border-b border-gray-200 py-3',
  'data-testid': 'devices.item',
  'data-device': card.row.id,
  'data-assigned-org': String(card.row.org),
  'data-stale': String(card.stale),
});
