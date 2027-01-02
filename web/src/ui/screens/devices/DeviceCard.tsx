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
// sight. In the DFX Work design the presence is the ring with its word (online, limited, offline), the kind a quiet
// word, the workgroups one quiet line, and the admin's controls the card's row menu at its top right; controls the
// user's verified rights do not allow are not rendered.
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/device-card';
import { deviceSection } from '../../../core/calm/collapse';
import { type MonitoredDevice, netRates } from '../../../core/monitoring/overview';
import { capacityDetails, type DeviceRow, type HubDevice, runnerBelow } from '../../../core/org/devices';
import type { Retired } from '../../../core/platform/fleet';
import { Disclosure } from '../../calm/Disclosure';
import { Info } from '../../calm/Info';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import type { RowAttributes } from '../../lists/WindowedList';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { OperationsWaiting } from './OperationsWaiting';
import { RunnerBelow } from './RunnerBelow';
import { StartFailing } from './StartFailing';
import { StateLabel } from '../../calm/StateLabel';
import { TimeSentence } from '../../calm/TimeSentence';
import type { Tone } from '../../calm/tone';
import { Age, Toggle } from '../monitoring/parts';
import { Charts, Reachable, useTree } from '../monitoring/rows';
import { vmsKey } from '../monitoring/tree';
import { useUnits } from '../monitoring/units';
import { Bar, CapacityBars, CapacityLow } from './Capacity';
import { deviceName } from './parts';

export type Open =
  | { readonly kind: 'add' }
  | { readonly kind: 'assign' }
  | { readonly kind: 'to-wg'; readonly row: DeviceRow }
  | { readonly kind: 'rename'; readonly row: DeviceRow }
  | { readonly kind: 'unpair'; readonly row: DeviceRow }
  | { readonly kind: 'assign-org'; readonly row: DeviceRow }
  | { readonly kind: 'unassign-org'; readonly row: DeviceRow }
  | { readonly kind: 'unassign'; readonly row: DeviceRow; readonly wg: string }
  | { readonly kind: 'retire'; readonly row: DeviceRow }
  // what the hub answered to the retirement of a device, under the name the page showed
  | { readonly kind: 'retired'; readonly name: string; readonly result: Retired };

/** What a card shows besides its device: the viewer's rights, the workgroup names, the dialog opener (one object for
 *  the list, so a row compares by identity). */
export interface CardContext {
  readonly admin: boolean;
  /** The user may give devices to the whole organization (admin holding the current `OK`). */
  readonly toOrg: boolean;
  /** The user may retire the organization's own devices (an admin, while the hub offers the retirement; ADR-5845). */
  readonly retire?: boolean;
  readonly names: ReadonlyMap<string, string>;
  readonly onOpen: (open: Open) => void;
  /** The page of the device: the first VMs always follow the card, which has no drill-down to them of its own. */
  readonly whole?: boolean;
}

/** The card of a device as a row of its detail (its VMs follow it while it is open). */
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
    <ul className="flex flex-wrap gap-x-4 text-sm text-gray-700" data-testid="devices.item.details">
      {details.map(([field, value]) => {
        const text = t(`devices.detail.${field}`, {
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
    <ul className="flex flex-wrap gap-x-4 text-sm text-gray-700 tabular-nums" data-testid="devices.item.facts">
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
    <ul className="flex flex-wrap gap-x-4 text-sm text-gray-600" data-testid="devices.item.not-measured">
      <li data-testid="devices.item.pressure" data-measured="false">
        {t('device-card.host.pressure')}
      </li>
      <li data-testid="devices.item.swap" data-measured="false">
        {t('device-card.host.swap')}
      </li>
    </ul>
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

/** The card of one device (module comment). It has no name line of its own: the dialog the device table opens and the page
 *  of the device are titled by the device's name; its actions are the same menu as the table's row. */
export function DeviceCard({ card }: { readonly card: CardRow }) {
  const { row, context, monitored } = card;
  const { names } = context;
  const { t } = useI18n();
  const { flip } = useTree();
  const now = useNow(false);
  const name = deviceName(t, row);
  const hub = row.hub;
  const wgName = (wg: string) => names.get(wg) ?? t('devices.wg.unnamed');
  const state = monitored?.latest?.state ?? null;
  // the capacity the measured values show: the hub's device list, else the overview's; none without either
  const capacity = hub?.capacity ?? monitored?.capacity ?? null;
  const presence = devicePresence(hub);
  const items = deviceActions(t, row, context);
  const wgs = row.explicit.map(wgName);
  return (
    <>
      <div className="flex min-w-0 items-start gap-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-4 gap-y-1">
          <StateLabel
            label={t(`devices.presence.${presence}`)}
            tone={PRESENCE_TONE[presence]}
            code={presence}
            testId="devices.item.online"
            data={{ 'data-online': String(hub?.online ?? false) }}
          />
          <span className="text-sm text-gray-600" data-testid="devices.item.kind">
            {t(`devices.kind.${row.kind}`)}
          </span>
          {monitored !== null && (
            <Reachable sample={monitored} prefix="devices.item" onlyUnreachable stale={card.stale} />
          )}
          {state === 'sync_fatal' && (
            // a value of the sample: its ring greyed with it while it is stale
            <StateLabel
              label={t('device-card.sync-fatal')}
              tone={card.stale ? 'neutral' : 'bad'}
              code={state}
              testId="devices.item.state"
            />
          )}
          {hub !== null && <CapacityLow hub={hub} />}
          {row.decertified && (
            <StateLabel label={t('devices.decertified')} tone="bad" testId="devices.item.decertified" />
          )}
          {/* KONZEPT E-89: the one badge of the device lists (`RunnerBelow.tsx`); the platform overview names it as a
              reason of the device's one state instead */}
          {hub !== null && <RunnerBelow version={hub.runner_version} testId="devices.item.runner-below" />}
          {/* rule E-78 point 6: the device's starts keep failing, the hub places no new session there (`StartFailing.tsx`) */}
          {hub !== null && <StartFailing failures={hub.start_failures} testId="devices.item.start-failing" />}
          {hub !== null && (
            <OperationsWaiting
              device={row.id}
              waiting={hub.operations_waiting}
              testId="devices.item.operations-waiting"
            />
          )}
        </div>
        {items.length > 0 && <RowMenu name={name} items={items} testId="devices.item.menu" />}
      </div>
      {(hub !== null || monitored !== null) && (
        <div className="flex flex-wrap items-center gap-4 text-sm text-gray-700">
          {hub !== null && (
            <span data-testid="devices.item.last-seen">
              {hub.last_seen_at === null ? (
                t('devices.never-seen')
              ) : (
                <TimeSentence
                  text={(time) => t('devices.last-seen', { time })}
                  at={Date.parse(hub.last_seen_at)}
                  now={now}
                  testId="devices.item.last-seen.time"
                />
              )}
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
          aside={
            <Info topic={t('device-card.values')} testId="devices.item.values.info">
              {t('device-card.host.source')}
            </Info>
          }
          testId="devices.item.values"
        >
          <div className="flex min-w-0 flex-col gap-2">
            {hub !== null && <CapacityBars hub={hub} />}
            {monitored !== null && <DiskBar device={monitored} stale={card.stale} />}
            <Facts card={card} pool={capacity.pool_ready} />
            {hub !== null && <CapacityDetails hub={hub} diskBar={hasDiskBar(monitored)} />}
            <NotMeasured />
          </div>
        </Disclosure>
      )}
      <p className="min-w-0 text-sm text-gray-600 [overflow-wrap:anywhere]" data-testid="devices.item.wgs">
        <span className="sr-only">{`${t('devices.workgroups')}: `}</span>
        {row.org && <span data-testid="devices.item.org">{t('devices.whole-org')}</span>}
        {row.org && wgs.length > 0 && ', '}
        {wgs.length > 0 && <span data-testid="devices.item.wg-names">{wgs.join(', ')}</span>}
        {!row.org && wgs.length === 0 && t('devices.no-workgroups')}
      </p>
      {card.count !== null && (
        <div className="flex flex-wrap gap-2">
          {context.whole !== true && (
            <Toggle open={card.open} onToggle={() => flip(vmsKey(row.id))} testId="devices.item.vms-toggle">
              {t('device-card.vms', { count: card.count })}
            </Toggle>
          )}
          <Charts kind="device" id={row.id} open={card.charts} />
        </div>
      )}
    </>
  );
}

type T = (key: string, params?: Record<string, string>) => string;

/** The admin's actions on a device (its row menu): assign to a workgroup or the organization, rename, and the
 *  destructive ones - remove from the organization or a workgroup, unpair, and retire one of the organization's own
 *  devices for good, online or offline. None for a member who is no admin. */
export function deviceActions(t: T, row: DeviceRow, context: CardContext): RowMenuItem[] {
  const { admin, toOrg, retire, names, onOpen } = context;
  const wgName = (wg: string) => names.get(wg) ?? t('devices.wg.unnamed');
  const items: RowMenuItem[] = [];
  if (admin) {
    if (row.kind === 'org' && !row.org)
      items.push({
        id: 'to-wg',
        label: t('devices.to-wg.open'),
        onSelect: () => onOpen({ kind: 'to-wg', row }),
        testId: 'devices.item.to-wg',
      });
    if (!row.org && toOrg && !row.decertified)
      items.push({
        id: 'assign-org',
        label: t('devices.assign-org.open'),
        onSelect: () => onOpen({ kind: 'assign-org', row }),
        testId: 'devices.item.assign-org',
      });
    items.push({
      id: 'rename',
      label: t('devices.rename.open'),
      onSelect: () => onOpen({ kind: 'rename', row }),
      testId: 'devices.item.rename',
    });
    // a device that joined by itself would join again (ADR-471): "Unpair" keeps it out
    if (row.org && !row.selfJoined)
      items.push({
        id: 'unassign-org',
        label: t('devices.unassign-org.open'),
        onSelect: () => onOpen({ kind: 'unassign-org', row }),
        danger: true,
        testId: 'devices.unassign-org',
      });
    for (const wg of row.explicit)
      items.push({
        id: `unassign-${wg}`,
        label: t('devices.unassign.item', { wg: wgName(wg) }),
        onSelect: () => onOpen({ kind: 'unassign', row, wg }),
        danger: true,
        testId: 'devices.item.unassign',
      });
    items.push({
      id: 'unpair',
      label: t('devices.unpair.open'),
      onSelect: () => onOpen({ kind: 'unpair', row }),
      danger: true,
      testId: 'devices.item.unpair',
    });
    // a platform device is the platform operator's to retire (the page of the device in the platform overview)
    if (retire === true && row.kind === 'org')
      items.push({
        id: 'retire',
        label: t('devices.retire.open'),
        onSelect: () => onOpen({ kind: 'retire', row }),
        danger: true,
        testId: 'devices.item.retire',
      });
  }
  return items;
}

/** The presence of a device in the design's words (README of the prototype, `deviceRing`): online, limited (online
 *  while the hub finds its capacity low), offline, or unknown before the hub's list is read. */
export type Presence = 'online' | 'limited' | 'offline' | 'unknown';

export function devicePresence(hub: HubDevice | null): Presence {
  if (hub === null) return 'unknown';
  if (!hub.online) return 'offline';
  // the hub decides: limited only while it marks the capacity low (`capacity_low`), no threshold of the client's own
  return hub.capacity_low ? 'limited' : 'online';
}

/** The ring of each presence: ok, wait, bad (the design's device rings), idle while unknown. */
export const PRESENCE_TONE: Readonly<Record<Presence, Tone>> = {
  online: 'good',
  limited: 'warn',
  offline: 'bad',
  unknown: 'neutral',
};

/** The `<li>` of a card. */
export const cardAttributes = (card: CardRow): RowAttributes => ({
  className: 'flex flex-col gap-2 border-b border-gray-200 p-4 last:border-b-0',
  'data-testid': 'devices.item',
  'data-device': card.row.id,
  'data-assigned-org': String(card.row.org),
  'data-stale': String(card.stale),
  // the card is always the detail of its device, never the device's row of a list
  'data-detail': 'true',
});
