// The platform overview of every device and VM (06-web.md section 7.6, route `/platform/fleet`, right platform:admin;
// 03-api.md section 4.11, 08-monitoring.md section 6.2). Platform admins – the verified platform log grants them the
// role `operator` or `inviter` – see every device of the platform (platform and org devices of every org) with name,
// online state, reachability, version, uptime, CPU and memory as used / present, disk and network, and per device its
// VMs in groups: agent VMs, reserve (pool), work VMs, CI VMs, stopped and set aside (`runner.vm_broken`). Each VM shows
// its ID, state, size (vCPU / RAM / disk), actual CPU and memory, uptime, org and workgroup, its sessions or, for a work
// VM, its session. Anyone else gets the neutral "not available" page (06-web.md section 12.6); the hub refuses them too
// and records every read (`read.platform.fleet`).
//
// Names are end-to-end encrypted: the hub sends none. A name is shown only where the admin's own client decrypts it
// (the admin's orgs, `selectKnownNames`); any other org is its ID with "private" or "Team", and the private org of a
// member the admin knows from a shared org reads "Private – <name>" (`orgName`). No task, no title, no text of another
// org is ever read.
//
// Live (like the monitoring): the overview is read again every `POLL_MS` (the sampling interval of the runners) while
// the page is visible; values the hub marks stale (`stale_at`) are greyed with their age, counted every second in their
// own cells. The groups and their counts, every share (CPU, memory, disk), the network rates and the summary are the
// hub's (`core/platform/fleet.ts`).
import '../../../core/i18n/lazy/platform-fleet';
import '../../../core/i18n/lazy/vm-memory';
import { useEffect, useMemo, useState } from 'react';
import { meOrgs } from '../../../core/account/session';
import { netRates } from '../../../core/monitoring/overview';
import { actionErrorCode } from '../../../core/org/batch';
import { DEVICE_PROFILE } from '../../../core/org/devices';
import {
  type Fleet,
  type FleetDevice,
  type FleetVm,
  groupsOf,
  type KnownNames,
  orgName,
  readFleet,
  type VmGroupEntry,
} from '../../../core/platform/fleet';
import { selectKnownNames } from '../../../core/platform/fleet-names';
import { orgEntry } from '../../../core/store/slices/orgs';
import { PROFILE_KINDS } from '../../../core/tasks/directory';
import { pullOnce } from '../../../core/tasks/pull';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { type RowProps, WindowedList } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { CapacityBadge } from '../devices/CapacityBadge';
import { LoadFigure } from '../devices/LoadFigure';
import { NotAvailable } from '../errors/pages';
import { MemoryBadge, MemoryInside } from '../monitoring/memory';
import { Age, Metric, orNone } from '../monitoring/parts';
import { type Units, useUnits } from '../monitoring/units';
import { usePlatformAdmin } from './usePlatformAdmin';

/** The overview is read again this often while the page is visible (the runners sample every 15 s). */
export const POLL_MS = 15_000;

/** Device rows added per move and rendered at most (ADR-086 section 1; a device row carries its VMs). */
export const DEVICE_PAGE = 20;
export const DEVICE_MAX_ROWS = 50;

const NAME_KINDS = [...PROFILE_KINDS, DEVICE_PROFILE];

/** Verifies the log of one of the admin's orgs and reads its names once (renders nothing). */
function NameSource({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  useEffect(() => {
    if (!verified) app.tasks.refreshLog(org).catch(() => false);
    else pullOnce(app.tasks, org, org, { kinds: NAME_KINDS }).catch(() => 0);
  }, [app, org, verified]);
  return null;
}

/** The admin's own orgs and what their client decrypts there. */
function useKnownNames(): { readonly orgs: readonly string[]; readonly names: KnownNames } {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  const key = meOrgs(profile)
    .map((item) => item.org_id)
    .join(' ');
  const orgs = useMemo(() => (key === '' ? [] : key.split(' ')), [key]);
  const select = useMemo(() => selectKnownNames(orgs), [orgs]);
  return { orgs, names: useStore(select, app.store) };
}

interface Loaded {
  readonly fleet: Fleet | null;
  readonly code: string | null;
}

/** The overview, read now and every `POLL_MS` while the page is visible. */
function useFleet(enabled: boolean): Loaded {
  const { app } = useAppEnv();
  const [loaded, setLoaded] = useState<Loaded>({ fleet: null, code: null });
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    const load = () => {
      if (document.visibilityState === 'hidden') return;
      readFleet(app.client).then(
        (next) => alive && setLoaded({ fleet: next, code: null }),
        (failure: unknown) => alive && setLoaded((before) => ({ ...before, code: actionErrorCode(failure) })),
      );
    };
    load();
    const timer = setInterval(load, POLL_MS);
    document.addEventListener('visibilitychange', load);
    return () => {
      alive = false;
      clearInterval(timer);
      document.removeEventListener('visibilitychange', load);
    };
  }, [app, enabled]);
  return loaded;
}

function OrgLabel(props: { readonly fleet: Fleet; readonly names: KnownNames; readonly org: string }) {
  const { t } = useI18n();
  const name = orgName(props.fleet, props.names, props.org);
  const attributes = { 'data-testid': 'platform-fleet.org', 'data-org': props.org, 'data-kind': name.kind };
  if (name.kind === 'named') return <span {...attributes}>{name.name}</span>;
  if (name.kind === 'private-of')
    return <span {...attributes}>{t('platform-fleet.org.private-of', { name: name.member })}</span>;
  return (
    <span {...attributes}>
      <span className="font-mono text-xs">{name.id}</span>{' '}
      <span className="rounded bg-gray-100 px-1 text-xs">
        {t(name.kind === 'private' ? 'platform-fleet.org.private' : 'platform-fleet.org.team')}
      </span>
    </span>
  );
}

/** `used of total (share)` with the hub's share (null when the values do not fit together: none shown). */
function usedOf(
  units: Units,
  t: ReturnType<typeof useI18n>['t'],
  used: number | null,
  total: number | null,
  part: number | null,
): string {
  const text = t('platform-fleet.memory.value', { used: orNone(used, units.bytes), total: orNone(total, units.bytes) });
  return part === null ? text : t('platform-fleet.share', { value: text, percent: units.percent(part) });
}

function Network({ item, testId }: { readonly item: FleetDevice | FleetVm; readonly testId: string }) {
  const { t } = useI18n();
  const units = useUnits();
  const rates = netRates(item);
  const latest = item.latest;
  return (
    <Metric label={t('monitoring.network')} testId={testId}>
      {rates === null
        ? t('monitoring.network.total', {
            rx: orNone(latest?.net_rx_bytes ?? null, units.bytes),
            tx: orNone(latest?.net_tx_bytes ?? null, units.bytes),
          })
        : t('monitoring.network.rate', { rx: units.rate(rates.rx), tx: units.rate(rates.tx) })}
    </Metric>
  );
}

function VmView(props: { readonly vm: FleetVm; readonly fleet: Fleet; readonly names: KnownNames }) {
  const { vm, fleet, names } = props;
  const { t } = useI18n();
  const units = useUnits();
  const latest = vm.latest;
  const { cpus, memory_bytes: memory, disk_bytes: disk } = vm.size;
  const wgName = vm.wg_id === null ? null : (names.workgroups.get(vm.wg_id) ?? null);
  return (
    <li
      className="flex flex-col gap-2 border-t border-gray-200 py-2"
      data-testid="platform-fleet.vm"
      data-vm={vm.vm_id}
      data-kind={vm.kind}
      data-state={vm.state}
      data-broken={String(vm.broken)}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-sm" data-testid="platform-fleet.vm.id">
          {vm.vm_id}
        </span>
        <span className="rounded bg-gray-100 px-2 text-sm" data-testid="platform-fleet.vm.state">
          {vm.state}
        </span>
        <MemoryBadge sample={latest} prefix="platform-fleet.vm" />
        <Age item={vm} testId="platform-fleet.vm.age" />
      </div>
      {vm.broken && (
        <p className="text-sm text-red-800" data-testid="platform-fleet.vm.broken">
          {t('platform-fleet.broken.note')}
        </p>
      )}
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Metric label={t('platform-fleet.size')} testId="platform-fleet.vm.size">
          {t('platform-fleet.size.value', {
            cpus: orNone(cpus, units.number),
            memory: orNone(memory, units.bytes),
            disk: orNone(disk, units.bytes),
          })}
        </Metric>
        <Metric label={t('platform-fleet.vm.cpu')} testId="platform-fleet.vm.cpu">
          {orNone(latest?.cpu_ratio ?? null, units.cores)}
        </Metric>
        <MemoryInside sample={latest} prefix="platform-fleet.vm.memory" />
        <Metric label={t('vm-memory.host')} testId="platform-fleet.vm.memory">
          {usedOf(units, t, latest?.mem_used_bytes ?? null, memory, vm.memory_share)}
        </Metric>
        <Metric label={t('platform-fleet.vm.uptime')} testId="platform-fleet.vm.uptime">
          {orNone(latest?.uptime_seconds ?? null, units.duration)}
        </Metric>
        <Metric label={t('platform-fleet.vm.org')} testId="platform-fleet.vm.org">
          {vm.org_id === null ? t('platform-fleet.vm.none') : <OrgLabel fleet={fleet} names={names} org={vm.org_id} />}
        </Metric>
        <Metric label={t('platform-fleet.vm.wg')} testId="platform-fleet.vm.wg">
          {vm.wg_id === null
            ? t('platform-fleet.vm.none')
            : (wgName ?? <span className="font-mono text-xs">{vm.wg_id}</span>)}
        </Metric>
        {vm.session_id === null ? (
          <Metric label={t('platform-fleet.vm.sessions')} testId="platform-fleet.vm.sessions">
            {orNone(vm.sessions, units.number)}
          </Metric>
        ) : (
          <Metric label={t('platform-fleet.vm.session')} testId="platform-fleet.vm.session">
            <span className="font-mono text-xs">{vm.session_id}</span>
          </Metric>
        )}
        <Network item={vm} testId="platform-fleet.vm.network" />
      </dl>
    </li>
  );
}

function Group(props: { readonly entry: VmGroupEntry; readonly fleet: Fleet; readonly names: KnownNames }) {
  const { entry } = props;
  const { t } = useI18n();
  const count = entry.count;
  return (
    <details
      className="rounded border border-gray-200 px-3 py-1"
      open={count > 0}
      data-testid="platform-fleet.group"
      data-group={entry.group}
      data-count={count}
    >
      <summary className="flex min-h-11 cursor-pointer items-center font-medium">
        {t(`platform-fleet.group.${entry.group}`, { count: String(count) })}
      </summary>
      {count === 0 ? (
        <p className="pb-2 text-sm text-gray-600" data-testid="platform-fleet.group.empty">
          {t(entry.group === 'ci' ? 'platform-fleet.group.ci.none' : 'platform-fleet.group.empty')}
        </p>
      ) : (
        <ul className="flex flex-col">
          {entry.vms.map((vm) => (
            <VmView key={vm.vm_id} vm={vm} fleet={props.fleet} names={props.names} />
          ))}
        </ul>
      )}
    </details>
  );
}

function DeviceView(props: { readonly device: FleetDevice; readonly fleet: Fleet; readonly names: KnownNames }) {
  const { device, fleet, names } = props;
  const { t } = useI18n();
  const units = useUnits();
  const latest = device.latest;
  const reachable = latest?.reachable ?? null;
  const cores = device.capacity.cpus ?? null;
  const cpu = device.cpu_share;
  const cpuText = t('platform-fleet.cpu.value', {
    used: orNone(latest?.cpu_ratio ?? null, (value) => units.number(Math.round(value * 100) / 100)),
    total: orNone(cores, units.number),
  });
  const groups = groupsOf(fleet, device);
  const name = names.devices.get(device.device_id) ?? device.name_hint ?? null;
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="font-semibold" data-testid="platform-fleet.device.name">
          {name ?? <span className="font-mono text-sm">{device.device_id}</span>}
        </h2>
        <span className="rounded bg-gray-100 px-2 text-sm" data-testid="platform-fleet.device.kind">
          {t(`platform-fleet.kind.${device.kind}`)}
        </span>
        {device.state !== 'active' && (
          <span className="rounded bg-amber-100 px-2 text-sm" data-testid="platform-fleet.device.state">
            {t(`platform-fleet.state.${device.state}`)}
          </span>
        )}
        <span
          className={`rounded px-2 text-sm ${device.online ? 'bg-green-100 text-green-900' : 'bg-gray-200 text-gray-800'}`}
          data-testid="platform-fleet.device.online"
        >
          {t(device.online ? 'platform-fleet.online' : 'platform-fleet.offline')}
        </span>
        {reachable !== null && (
          <span className="text-sm" data-testid="platform-fleet.device.reachable" data-reachable={String(reachable)}>
            {t(reachable ? 'monitoring.reachable' : 'monitoring.unreachable')}
          </span>
        )}
        {device.capacity_low && (
          <CapacityBadge
            capacity={device.capacity}
            reasons={device.capacity_reasons}
            plain="monitoring.capacity-low"
            testId="platform-fleet.device.capacity-low"
          />
        )}
        {/* the device's load score, through the device card's own component (ADR-819 section 10) */}
        <LoadFigure load={device.load} testId="platform-fleet.device.load" />
        <Age item={device} testId="platform-fleet.device.age" />
      </div>
      {name !== null && <p className="font-mono text-xs text-gray-600">{device.device_id}</p>}
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Metric label={t('platform-fleet.version')} testId="platform-fleet.device.version">
          {device.agent_version}
        </Metric>
        <Metric label={t('monitoring.uptime')} testId="platform-fleet.device.uptime">
          {orNone(latest?.uptime_seconds ?? null, units.duration)}
        </Metric>
        <Metric label={t('platform-fleet.last-seen')} testId="platform-fleet.device.last-seen">
          {device.last_seen_at === null ? t('platform-fleet.never-seen') : units.time(Date.parse(device.last_seen_at))}
        </Metric>
        <Metric label={t('monitoring.cpu')} testId="platform-fleet.device.cpu">
          {cpu === null ? cpuText : t('platform-fleet.share', { value: cpuText, percent: units.percent(cpu) })}
        </Metric>
        <Metric label={t('monitoring.memory')} testId="platform-fleet.device.memory">
          {usedOf(units, t, latest?.mem_used_bytes ?? null, latest?.mem_limit_bytes ?? null, latest?.mem_share ?? null)}
        </Metric>
        <Metric label={t('monitoring.disk')} testId="platform-fleet.device.disk">
          {usedOf(
            units,
            t,
            latest?.disk_used_bytes ?? null,
            latest?.disk_limit_bytes ?? null,
            latest?.disk_share ?? null,
          )}
        </Metric>
        <Network item={device} testId="platform-fleet.device.network" />
        <Metric
          label={t(device.owner_org === null ? 'platform-fleet.orgs' : 'platform-fleet.owner')}
          testId="platform-fleet.device.orgs"
        >
          {device.owner_org !== null ? (
            <OrgLabel fleet={fleet} names={names} org={device.owner_org} />
          ) : device.org_ids.length === 0 ? (
            t('platform-fleet.orgs.none')
          ) : (
            <span className="flex flex-col">
              {device.org_ids.map((org) => (
                <OrgLabel key={org} fleet={fleet} names={names} org={org} />
              ))}
              {device.org_ids_truncated === true && (
                <span className="text-gray-700" data-testid="platform-fleet.device.orgs-truncated">
                  {t('platform-fleet.orgs.truncated')}
                </span>
              )}
            </span>
          )}
        </Metric>
      </dl>
      <div className="flex flex-col gap-2" data-testid="platform-fleet.groups">
        {groups.map((entry) => (
          <Group key={entry.group} entry={entry} fleet={fleet} names={names} />
        ))}
      </div>
    </>
  );
}

/** What a device row of the windowed list shows. */
interface DeviceEntry {
  readonly device: FleetDevice;
  readonly fleet: Fleet;
  readonly names: KnownNames;
}

function DeviceRow({ item }: RowProps<DeviceEntry>) {
  return <DeviceView device={item.device} fleet={item.fleet} names={item.names} />;
}

const deviceKey = (entry: DeviceEntry) => entry.device.device_id;
const deviceAttributes = (entry: DeviceEntry) => ({
  'data-testid': 'platform-fleet.device',
  'data-device': entry.device.device_id,
  'data-kind': entry.device.kind,
  'data-online': String(entry.device.online),
});

function FleetView({ fleet }: { readonly fleet: Fleet }) {
  const { t } = useI18n();
  const units = useUnits();
  const { orgs, names } = useKnownNames();
  // the hub's counts over the whole platform, before any cap
  const { summary } = fleet;
  const pressed = summary.memory_alarms;
  const entries = useMemo(() => fleet.devices.map((device): DeviceEntry => ({ device, fleet, names })), [fleet, names]);
  return (
    <>
      {orgs.map((org) => (
        <NameSource key={org} org={org} />
      ))}
      <p className="text-sm text-gray-700" data-testid="platform-fleet.summary">
        {t('platform-fleet.summary', {
          devices: units.number(summary.devices),
          online: units.number(summary.online),
          vms: units.number(summary.vms),
        })}
      </p>
      {pressed > 0 && (
        <p className="rounded bg-red-50 p-3 text-red-900" role="status" data-testid="platform-fleet.memory-warning">
          {t('vm-memory.warning', { count: units.number(pressed) })}
        </p>
      )}
      {fleet.devices_truncated === true && (
        <p className="rounded bg-gray-100 p-3 text-gray-800" data-testid="platform-fleet.devices-truncated">
          {t('platform-fleet.devices-truncated', { shown: units.number(fleet.devices.length) })}
        </p>
      )}
      {fleet.vms_truncated === true && (
        <p className="rounded bg-gray-100 p-3 text-gray-800" data-testid="platform-fleet.vms-truncated">
          {t('platform-fleet.vms-truncated')}
        </p>
      )}
      {fleet.orgs_truncated === true && (
        <p className="rounded bg-gray-100 p-3 text-gray-800" data-testid="platform-fleet.orgs-truncated">
          {t('platform-fleet.orgs-truncated')}
        </p>
      )}
      <WindowedList
        listId="platform.fleet"
        items={entries}
        getKey={deviceKey}
        Row={DeviceRow}
        newest="start"
        page={DEVICE_PAGE}
        maxRows={DEVICE_MAX_ROWS}
        testId="platform-fleet.devices"
        className="flex flex-col gap-4"
        rowClassName="flex flex-col gap-3 rounded border border-gray-300 p-3"
        rowAttributes={deviceAttributes}
        rowHeight="lg"
        empty={
          <p className="text-gray-600" data-testid="platform-fleet.empty">
            {t('platform-fleet.empty')}
          </p>
        }
      />
    </>
  );
}

export function PlatformFleetScreen() {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const admin = usePlatformAdmin();
  // the platform log is verified by the log job of an org; a fresh session may not have run it yet
  const activeOrg = useStore((state) => state.session.activeOrg, app.store);
  useEffect(() => {
    if (admin === null && activeOrg !== null) app.tasks.refreshLog(activeOrg).catch(() => false);
  }, [app, admin, activeOrg]);
  const { fleet, code } = useFleet(admin === true);
  if (admin === null)
    return (
      <p className="p-4" data-testid="platform-fleet.loading">
        {t('platform-fleet.loading')}
      </p>
    );
  // anyone without the right sees the neutral "not available" page (06-web.md section 12.6)
  if (!admin) return <NotAvailable testId="platform-fleet.forbidden" />;
  return (
    <main className="mx-auto flex w-full max-w-5xl flex-col gap-4 p-4" data-testid="platform-fleet.screen">
      <h1 className="text-xl font-semibold">{t('platform-fleet.title')}</h1>
      <p className="text-sm text-gray-700">{t('platform-fleet.intro')}</p>
      <p className="text-xs text-gray-600" data-testid="platform-fleet.live">
        {t('platform-fleet.live', { seconds: String(POLL_MS / 1000) })}
      </p>
      {code !== null && (
        <p role="alert" className="text-red-800" data-testid="platform-fleet.error" data-code={code}>
          {t('platform-fleet.failed', { code })}
        </p>
      )}
      {fleet === null ? (
        code === null && (
          <p className="text-gray-600" role="status" data-testid="platform-fleet.loading-list">
            {t('platform-fleet.loading')}
          </p>
        )
      ) : (
        <FleetView fleet={fleet} />
      )}
    </main>
  );
}
