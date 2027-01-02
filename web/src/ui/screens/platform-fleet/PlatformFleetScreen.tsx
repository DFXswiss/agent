// The platform overview of every device and VM (06-web.md section 7.6, right platform:admin; 03-api.md section 4.11,
// 08-monitoring.md section 6.2), as a calm page with its sub-pages (ADR-796):
//
// - `/platform/fleet` (`PlatformFleetScreen`), the landing page in the prototype's layout ("Fleet"): the card of tiles -
//   first how much of the platform is still free (`FreeCapacity.tsx`), then the devices per state (the hub's `summary.states`, the four adding up to its devices), active sessions (with the
//   active VMs) and every VM (the inventory, with reserve, stopped and set aside, and the test VMs) -, the charts of the
//   platform's free capacity and work over time (`FleetChartsSection.tsx`, open at load), the filters (sort, state,
//   kind: the hub applies each on change; the search opens the full list, since only the client knows the sealed
//   labels) and the card table of the devices: the device's own name with its hardware model below it, exactly one
//   state (the hub's `status`, its reasons in the hint), its free capacity (the hub's `load_use`, the binding resource
//   in the hint), the last contact, the active work and every VM with
//   its groups in neutral words, ordered by a click on a head; the page shows the first `LANDING_ROWS` rows of that
//   order at every size (as cards on a phone), with "Show all {n}". The page reads at most ten devices of either list
//   and no VM (`overviewTarget`). CPU, memory and disk of a device and its hardware
//   sizes are details of the page of one device;
// - `/platform/fleet/all` (`PlatformFleetAllScreen`), every device with search, order and filters, in the same row;
// - `/platform/fleet/:device` (`PlatformFleetDeviceScreen`), one device: its one state with its reasons in words, its
//   free capacity with the binding resource, CPU, memory and disk with their absolute values and the time of the
//   measurement, its hardware sizes and their course over time (`DeviceResources.tsx`, `FleetChartsSection.tsx`), its
//   further values (kind, version, uptime, last contact, network, the organizations it serves) and
//   its VMs in the hub's six groups – agent VMs, reserve (pool), work VMs, CI VMs, stopped and set aside
//   (`runner.vm_broken`) –, each group closed unless it needs attention, with a filter by state; it reads the device
//   and the first VMs of each group alone (`deviceTarget`), and the search over the VMs is on their list page. Each VM
//   shows its state in words, size (vCPU / RAM / disk), actual CPU and memory, uptime, organization and workgroup,
//   its sessions per state with what keeps it on the device and what it costs there (`VmStand.tsx`) or, for a work VM,
//   its session. A group shows its first `VM_FIRST` VMs with "Show all {n}"; the device's further values also name
//   its golden images with the VMs that keep each;
// - `/platform/fleet/:device/orgs` (`PlatformFleetOrgsScreen`), the organizations one device serves (`?part=orgs`);
// - `/platform/fleet/:device/vms` (`PlatformFleetVmsScreen`), the VMs of one device, read from the hub page by page
//   (`?part=vms`) under the group and the state chosen, with the same search and the same row.
//
// A device has exactly one state, the hub's (`status`, `core/platform/fleet-status.ts`): offline, paused, restricted or
// online. What used to stand beside the presence as labels of their own - paused, a runner below the minimum runner
// version (KONZEPT E-89, ADR-1299), starts that keep failing, a certification state other than active, unreachable,
// low capacity - are the hub's reasons of that state, in the hint of the label and in words on the page of one device,
// which also names the running and the minimum runner version of every device. The client compares no numbers and
// computes no state: an older hub without `status` reads "Not known".
//
// Device monitoring judges the physical host only (08-monitoring.md section 1.2): what these pages say about a device -
// its figures, notice, bars, "needs attention", order and filters - comes from its host. A VM's memory light and alarms
// and a VM set aside are VM monitoring: they show only on the page of one device, in the VM's group and line (the
// drill-down), never on the landing page or the full list, never as a value of the device. The page of one device
// names each host value as measured on the host, the macOS memory pressure and the host's swap as not measured (no
// runner reports them), and the room for VMs apart from what the hub promised and queued for them (`hostValues`).
// The central work starts that wait for a device are scheduling, not device monitoring: the landing page and the page
// of one device show them in a section of their own after the host values (`WorkStarts.tsx`, 08-monitoring.md
// section 4.3), never in a row, notice, figure, order or filter of the devices.
//
// Platform admins – the verified platform log grants them the role `operator` or `inviter` – see every device of the
// platform (platform and org devices of every org). Anyone else gets the neutral "not available" page (06-web.md
// section 12.6); the hub refuses them too and records every read (`read.platform.fleet`).
//
// Names are end-to-end encrypted: the hub sends none. A name is shown only where the admin's own client decrypts it
// (the admin's orgs, `selectKnownNames`); any other organization, workgroup or device is named by what it is in words
// ("a private organization of another person"), and the private org of a member the admin knows from a shared org
// reads "Private – <name>" (`orgName`). A device reads by its label, else by its hardware name; where that name is
// missing or more than one listed device shows it, its number among the devices of that name in the order of their
// enrolment follows the name ("Mac mini M4 · no. 2", `deviceNames`). No ID is on the page: the ID of a device, a VM, a
// session, an organization or a workgroup is handed out by its copy control. No title and no text of another org is
// ever read: a task only by its ID (behind its copy control), beside the check names and work images the hub sends.
//
// Live (like the monitoring): the overview is read again every `POLL_MS` (the sampling interval of the runners) while
// a page is visible (`useFleet.ts`: an answer the hub is still building is no failure, one it marks outdated is read
// again soon and shown as not live, `LiveLine.tsx`); values the hub marks stale (`stale_at`) are greyed with their age, counted every second in their
// own cells. The groups and their counts, every share (CPU, memory, disk), the network rates and the summary are the
// hub's (`core/platform/fleet.ts`).
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/platform-fleet';
import '../../../core/i18n/lazy/vm-memory';
import { type ReactNode, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import { addressWith, SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { OLDEST } from '../../../core/lists/view';
import { netRates } from '../../../core/monitoring/overview';
import { labelUnnamedDevicesOnce } from '../../../core/org/device-names';
import { DEVICE_PROFILE, memoryFigures } from '../../../core/org/devices';
import type { DeviceRunnerVersion } from '../../../core/org/runner-version';
import {
  type CiPull,
  ciPullKey,
  decertifyCommand,
  deviceTarget,
  DEVICE_RETIREMENT,
  type Fleet,
  type FleetDevice,
  type FleetVm,
  type HardwareTotal,
  type FirstFilter,
  type FleetVmFilter,
  type FleetVmRow,
  type FleetVmSort,
  type FleetOrg,
  readFleetOrgs,
  GROUPS,
  groupsOf,
  type KnownNames,
  orgName,
  overviewTarget,
  readFleetVms,
  readRetired,
  type Retired,
  retireDevice,
  retireReasonValid,
  type VmGroupEntry,
  type VmSource,
} from '../../../core/platform/fleet';
import { selectKnownNames } from '../../../core/platform/fleet-names';
import { type DeviceState as HubState, STATES } from '../../../core/platform/fleet-status';
import {
  type DeviceName as ShownName,
  deviceNames,
  deviceNeedsAttention,
  deviceOrder,
  type DeviceSort,
  fleetCounts,
  FULL_LIST_SORTS,
  groupNeedsAttention,
  hardwareHint,
  hostValues,
  LANDING_SORTS,
  NUMERIC_SORTS,
  vmCount,
  VM_STATES,
  vmStateKey,
} from '../../../core/platform/fleet-view';
import { isRecord } from '../../../core/registry';
import { orgEntry } from '../../../core/store/slices/orgs';
import { PROFILE_KINDS } from '../../../core/tasks/directory';
import { pullOnce } from '../../../core/tasks/pull';
import { deviceSection } from '../../../core/calm/collapse';
import { featureOn } from '../../../core/work/features';
import { CopyButton } from '../../calm/CopyButton';
import { Disclosure } from '../../calm/Disclosure';
import { FilterBar, type FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { NameWithId } from '../../calm/NameWithId';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { Card } from '../../calm/Card';
import { type Column, ResponsiveTable, ROW_HIT, type TableSort } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { StateLabel } from '../../calm/StateLabel';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { TimeLabel } from '../../calm/TimeLabel';
import { type Tone, TONE_TEXT } from '../../calm/tone';
import { asGiven } from '../../calm/orders';
import { useHubView } from '../../calm/useHubView';
import { useQueryParam, useUrlFilters } from '../../calm/useQuery';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { FeaturesDiffer } from '../devices/FeaturesDiffer';
import { OperationsWaiting } from '../devices/OperationsWaiting';
import { StorageWarning } from '../devices/StorageWarning';
import { NotAvailable } from '../errors/pages';
import { ActionDialog, BUTTON, DANGER } from '../members/ActionDialog';
import { usePagedList } from '../members/usePagedList';
import { MemoryBadge, MemoryInside } from '../monitoring/memory';
import { Age, Metric, orNone } from '../monitoring/parts';
import { type Units, useUnits } from '../monitoring/units';
import { usePlatformAdmin, usePlatformOperator } from './usePlatformAdmin';
import {
  DeviceWorkStarts,
  Unreported,
  WorkStartsLine,
  type WorkStartsRow,
  workStartsRows,
  WorkStartsSection,
  WorkStartsSource,
} from './WorkStarts';
import { Info } from '../../calm/Info';
import { PAGE, Page, PageHead } from '../../calm/Page';
import { DeviceResources } from './DeviceResources';
import { DeviceChartsSection, PlatformChartsSection } from './FleetChartsSection';
import { FreeOf, HostValue, STATE_TONE, StartsInfo, StateOf, useStartsText } from './FleetState';
import { FreeCapacity, FreeInfo } from './FreeCapacity';
import { LiveLine } from './LiveLine';
import { POLL_MS, useBuiltRead, useFleet, useFleetPulse } from './useFleet';
import { Goldens, VmStandValues } from './VmStand';

/** The overview is read again this often while the page is visible (`useFleet.ts`). */
export { POLL_MS };

/** The VMs of one group the page of a device shows: few, so a device whose groups need attention still fits the height
 *  of a calm page (ADR-796); "Show all" leads to the list page of them. */
export const VM_FIRST = 3;

const NAME_KINDS = [...PROFILE_KINDS, DEVICE_PROFILE];
const MAIN = PAGE;
const LINK = 'inline-flex min-h-11 min-w-0 items-center font-medium text-blue-800 underline [overflow-wrap:anywhere]';
const FLEET = '/platform/fleet';

/** Verifies the log of one of the admin's orgs and reads its names once; with `label` (the full list alone) it also
 *  labels its devices without a label once (`device-names.ts`, ADR-3033; a static import of this lazy screen, since the
 *  release build admits no unchecked `import()`; a failure is tried at the next open): that job reads the org's whole
 *  device list, which no other page of the overview asks for (ADR-796) (renders nothing). */
function NameSource({ org, label }: { readonly org: string; readonly label: boolean }) {
  const { app } = useAppEnv();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  useEffect(() => {
    if (!verified) {
      app.tasks.refreshLog(org).catch(() => false);
      return;
    }
    pullOnce(app.tasks, org, org, { kinds: NAME_KINDS }).catch(() => 0);
    if (label) void labelUnnamedDevicesOnce(app.tasks, org);
  }, [app, org, verified, label]);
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

/** What every page of the overview needs: the admin right (null while the platform log is not verified yet) and the
 *  names the admin's client knows; `useFleetPage` reads the overview as well. */
function useFleetAccess() {
  const { app } = useAppEnv();
  const admin = usePlatformAdmin();
  const known = useKnownNames();
  // the platform log is verified by the log job of an org; a fresh session may not have run it yet
  const activeOrg = useStore((state) => state.session.activeOrg, app.store);
  useEffect(() => {
    if (admin === null && activeOrg !== null) app.tasks.refreshLog(activeOrg).catch(() => false);
  }, [app, admin, activeOrg]);
  return { admin, ...known };
}

function useFleetPage(target?: string) {
  const access = useFleetAccess();
  return { ...access, ...useFleet(access.admin === true, target) };
}

type FleetPage = ReturnType<typeof useFleetPage>;

/** While the right is not known, and for anyone without it: the loading line or the neutral "not available" page
 *  (06-web.md section 12.6). A platform admin never gets here. */
function Gate({ admin }: { readonly admin: false | null }) {
  const { t } = useI18n();
  if (admin === null)
    return (
      <p className="p-4" data-testid="platform-fleet.loading">
        {t('platform-fleet.loading')}
      </p>
    );
  return <NotAvailable testId="platform-fleet.forbidden" />;
}

/** A failed read: the sentence, its code a detail on request. */
function Failed({ code }: { readonly code: string }) {
  const { t } = useI18n();
  return (
    <div
      role="alert"
      className="flex min-w-0 flex-wrap items-center gap-x-4 text-red-800"
      data-testid="platform-fleet.error"
      data-code={code}
    >
      <span>{t('platform-fleet.failed')}</span>
      <Disclosure summary={t('platform-fleet.failed.detail')} inline testId="platform-fleet.error.detail">
        <code className="text-sm">{code}</code>
      </Disclosure>
    </div>
  );
}

/** What stands above the content of every page: the names being read, the "live" mark, a failed read (the sentence;
 *  its code is a detail on request) and, until the first read, "Loading". `label`: the page also labels the devices
 *  without a label (`NameSource`). */
function Status({ page, label = false }: { readonly page: FleetPage; readonly label?: boolean }) {
  const { t } = useI18n();
  const { fleet, code } = page;
  return (
    <>
      {page.orgs.map((org) => (
        <NameSource key={org} org={org} label={label} />
      ))}
      <LiveLine fleet={fleet} />
      {code !== null && <Failed code={code} />}
      {fleet === null && code === null && (
        <p className="text-gray-600" role="status" data-testid="platform-fleet.loading-list">
          {t('platform-fleet.loading')}
        </p>
      )}
    </>
  );
}

// --- names ---

/** An organization: its name where the admin decrypts it, "Private – <name>" for the private org of a known member,
 *  else what it is in words with the copy control of its ID. */
function OrgLabel(props: { readonly fleet: Pick<Fleet, 'orgs'>; readonly names: KnownNames; readonly org: string }) {
  const { t } = useI18n();
  const name = orgName(props.fleet, props.names, props.org);
  const attributes = { 'data-testid': 'platform-fleet.org', 'data-org': props.org, 'data-kind': name.kind };
  if (name.kind === 'named') return <span {...attributes}>{name.name}</span>;
  if (name.kind === 'private-of')
    return <span {...attributes}>{t('platform-fleet.org.private-of', { name: name.member })}</span>;
  return (
    <span {...attributes}>
      <NameWithId
        name={t(name.kind === 'private' ? 'platform-fleet.org.private' : 'platform-fleet.org.team')}
        id={name.id}
        testId="platform-fleet.org.name"
      />
    </span>
  );
}

// --- values ---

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

/** The network of a device or VM; of a device (`host`) a host value, greyed as the last report while it is no longer
 *  current (`HostValue`). */
function Network(props: {
  readonly item: FleetDevice | FleetVm;
  readonly testId: string;
  readonly host?: FleetDevice;
}) {
  const { item, testId, host } = props;
  const { t } = useI18n();
  const units = useUnits();
  const rates = netRates(item);
  const latest = item.latest;
  const rx = latest?.net_rx_bytes ?? null;
  const tx = latest?.net_tx_bytes ?? null;
  const text =
    rates === null
      ? t('monitoring.network.total', { rx: orNone(rx, units.bytes), tx: orNone(tx, units.bytes) })
      : t('monitoring.network.rate', { rx: units.rate(rates.rx), tx: units.rate(rates.tx) });
  return (
    <Metric label={t('monitoring.network')} testId={testId}>
      {host === undefined ? (
        text
      ) : (
        <HostValue device={host} shown={rates !== null || rx !== null || tx !== null}>
          {text}
        </HostValue>
      )}
    </Metric>
  );
}

/** The runner version of a device in words (the page of one device): the running and the minimum version as the hub
 *  judged them - a runner below the minimum with "gets no new work" (KONZEPT E-89, ADR-1299) -, "not known" when the hub
 *  sent none. The state's reason names that it is outdated; the two numbers stand only here (06-web.md section 12.3b). */
function RunnerVersion({ version }: { readonly version: DeviceRunnerVersion | null }) {
  const { t } = useI18n();
  if (version === null) return <>{t('platform-fleet.runner.version.not-reported')}</>;
  const expected = String(version.expected);
  if (version.state === 'ok') {
    return <>{t('platform-fleet.runner.version.value', { running: String(version.running), expected })}</>;
  }
  return (
    <span
      data-testid="platform-fleet.device.outdated"
      data-running={String(version.running ?? '')}
      data-expected={expected}
    >
      {version.running === null
        ? t('platform-fleet.runner.version.below-unknown', { expected })
        : t('platform-fleet.runner.version.below', { running: String(version.running), expected })}
    </span>
  );
}

/** Installed RAM in MiB as GiB, the unit the devices are bought in ("1,376 GiB"), rounded to one decimal. */
const gibOf = (mib: number, number: (value: number) => string): string =>
  `${number(Math.round((mib / 1024) * 10) / 10)} GiB`;

/** The installed hardware of the listed devices as the hub sums it (`hardware_total`, rule E-58: no sum of the page's
 *  own): the logical CPU cores, the RAM and the free disk, each with the hub's "reported by n of m" while not every
 *  listed device reported it; a sum no device reported is left out. Nothing without the hub's sums. */
export function HardwareTotals({ total }: { readonly total: HardwareTotal | null }) {
  const { t } = useI18n();
  const units = useUnits();
  if (total === null) return null;
  const all = units.number(total.devices);
  const reported = (count: number | null) =>
    count === null || count >= total.devices
      ? ''
      : ` (${t('platform-fleet.total.reported', { reported: units.number(count), devices: all })})`;
  const sums = [
    total.cpus === null
      ? null
      : {
          id: 'cores',
          text: t('platform-fleet.total.cores', { count: units.number(total.cpus) }),
          by: total.cpus_devices,
        },
    total.memory_total_mib === null
      ? null
      : {
          id: 'ram',
          text: t('platform-fleet.total.ram', { value: gibOf(total.memory_total_mib, units.number) }),
          by: total.memory_devices,
        },
    total.disk_total_bytes === null || total.disk_free_bytes === null
      ? null
      : {
          id: 'disk',
          text: t('platform-fleet.total.disk', {
            free: units.bytes(total.disk_free_bytes),
            total: units.bytes(total.disk_total_bytes),
          }),
          by: total.disk_devices,
        },
  ].filter((sum): sum is NonNullable<typeof sum> => sum !== null);
  if (sums.length === 0) return null;
  const devices =
    total.devices === 1
      ? t('platform-fleet.total.devices.one')
      : t('platform-fleet.total.devices.many', { count: units.number(total.devices) });
  return (
    <div className="mt-2" data-testid="platform-fleet.total">
      <p>{t('platform-fleet.total.title', { devices })}</p>
      <ul className="list-disc pl-5">
        {sums.map((sum) => (
          <li key={sum.id} data-testid={`platform-fleet.total.${sum.id}`}>
            {sum.text}
            {reported(sum.by)}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Where the values of the device lists come from (08-monitoring.md section 1.2): the state, notice and bars of a row
 *  are its host's, measured by its runner; a VM's own values are on the page of its device. On the landing page below
 *  it the installed hardware of the listed devices (`HardwareTotals`, `total`), which the page shows in no row or tile
 *  of its own; the full list names the source alone, so each sum stands in one place only (rule E-61). Below `md`,
 *  where the table has no head row and so no (i) of its load column, the same sentence of what the load figure is
 *  (Review 2 of #3035); from `md` it stands beside the column's head alone. */
function HostSource({ total }: { readonly total?: HardwareTotal | null }) {
  const { t } = useI18n();
  return (
    <Info topic={t('platform-fleet.devices')} testId="platform-fleet.devices.info">
      {t('platform-fleet.devices.source')}
      <span className="mt-2 block md:hidden" data-testid="platform-fleet.devices.info.load">
        {t('platform-fleet.col.load.info')}
      </span>
      {total !== undefined && <HardwareTotals total={total} />}
    </Info>
  );
}

/** One device of a list with what its row needs. */
interface DeviceItem {
  readonly device: FleetDevice;
  /** The name the page shows: the label the admin reads, else the hardware name, else what the device is in words;
   *  with its number among the devices of that name where the name alone does not tell it apart (`deviceNames`). */
  readonly name: string;
  /** Where the name comes from and the number it carries. */
  readonly shown: ShownName;
  /** The hardware model below the name (the runner's hardware name, whole), null where the name already is it or the
   *  runner reported none. */
  readonly model: string | null;
}

const deviceKey = (item: DeviceItem): string => item.device.device_id;
const devicePath = (device: FleetDevice): string => `${FLEET}/${encodeURIComponent(device.device_id)}`;
const deviceAttributes = (item: DeviceItem) => ({
  'data-testid': 'platform-fleet.device',
  'data-device': item.device.device_id,
  'data-kind': item.device.kind,
  'data-online': String(item.device.online),
  'data-state': item.device.status?.state ?? 'unknown',
});

/** No device, one array for every render. */
const NO_DEVICES: readonly FleetDevice[] = [];

/** The devices with their shown names, computed again whenever a label the admin's client decrypts changes; the number
 *  of a device among those of one name is the hub's, so it reads the same on every page. */
function useDeviceItems(devices: readonly FleetDevice[], names: KnownNames): readonly DeviceItem[] {
  const { t, locale } = useI18n();
  const units = useUnits();
  return useMemo(() => {
    const all = deviceNames(devices, names.devices);
    return devices.map((device) => {
      const shown = all.get(device.device_id)!;
      const base = shown.base ?? t('platform-fleet.device.unnamed');
      const name =
        shown.number === null
          ? base
          : t('platform-fleet.device.name-number', { name: base, number: units.number(shown.number) });
      // the hardware model below the name, where the name does not already say it; a hardware name that is
      // only the host name (ADR-3033) is no hardware, so the name stands once
      const hint = hardwareHint(device)?.trim() ?? '';
      const model =
        shown.base !== null &&
        hint !== '' &&
        !shown.base.toLocaleLowerCase(locale).includes(hint.toLocaleLowerCase(locale))
          ? hint
          : null;
      return { device, name, shown, model };
    });
  }, [devices, names, t, units, locale]);
}

/** The name of a device as the way to its page, in the plain look of a table's title (the copy control of its ID is
 *  the row menu's "Copy ID"), with its hardware model smaller below it where the name is not already the hardware
 *  name, and below that the features by which it differs from the other runner devices (rule E-78). A label shown without the hardware it also writes (`shortLabel`) keeps its whole text as the link's title. */
function DeviceName({ item }: { readonly item: DeviceItem }) {
  const { full } = item.shown;
  return (
    <span className="flex min-w-0 flex-col" data-testid="platform-fleet.device.name">
      <Link
        className={`${ROW_HIT} [overflow-wrap:anywhere]`}
        to={devicePath(item.device)}
        data-testid="platform-fleet.device.link"
        data-source={item.shown.source}
        {...(item.shown.number !== null && { 'data-number': item.shown.number })}
        {...(full !== undefined && { title: full })}
      >
        {item.name}
      </Link>
      {item.model !== null && (
        <span
          className="text-xs font-normal text-gray-600 [overflow-wrap:anywhere]"
          data-testid="platform-fleet.device.model"
        >
          {item.model}
        </span>
      )}
      {/* rule E-78: the hub names the features by which this runner device differs from the others; that describes the
          device and is no state, so it stands with its name, never beside its one state */}
      <FeaturesDiffer difference={item.device.feature_difference} testId="platform-fleet.device.features-differ" />
      {/* what fills its disk, no state either: in short here, with the causes on its page */}
      <StorageWarning notice={item.device.storage_notice} testId="platform-fleet.device.storage" />
    </span>
  );
}

/** The device's VMs as the hub lists them – the whole inventory (`vmCount`, the number of the hub's listed VMs over its
 *  groups) – with its groups that hold any, in words; without them (`groups` false) on the device page, whose group
 *  disclosures carry the same counts (06-web.md §12.3b). */
function VmTotal({
  device,
  groups = true,
  word = false,
}: {
  readonly device: FleetDevice;
  readonly groups?: boolean;
  /** The word "VMs" after the number below `md`: only where no label names the number (the landing table's row). */
  readonly word?: boolean;
}) {
  const { t } = useI18n();
  const units = useUnits();
  const held = groups ? GROUPS.filter((group) => device.group_counts[group] > 0) : [];
  return (
    <span className="flex min-w-0 flex-col" data-testid="platform-fleet.device.vms" data-total={vmCount(device)}>
      <span>
        <span className="font-mono tabular-nums">{units.number(vmCount(device))}</span>
        {/* a phone's row of the landing table has no head: the word says what the number counts (the full list and
            the device page name it with their own label) */}
        {word && (
          <span className="md:hidden" data-testid="platform-fleet.device.vms.word">
            {' '}
            {t(vmCount(device) === 1 ? 'platform-fleet.inventory.word.one' : 'platform-fleet.inventory.word.many')}
          </span>
        )}
      </span>
      {held.length > 0 && (
        <span className="text-xs text-gray-600" data-testid="platform-fleet.device.vms.groups">
          {held
            .map((group) => {
              const count = device.group_counts[group];
              return count === 1
                ? t(`platform-fleet.inventory.${group}.one`)
                : t(`platform-fleet.inventory.${group}.many`, { count: units.number(count) });
            })
            .join(' · ')}
        </span>
      )}
    </span>
  );
}

/** The work the device carries now, as the hub counts it: the occupying sessions of its active agent VMs, and its
 *  active VMs - those agent VMs and its running work VMs, which run no session of their own, so the two figures stand
 *  side by side and neither is a part of the other; a dash where the hub sent none (an older hub), never a zero it did
 *  not count. */
function ActiveWork({ device, starts = true }: { readonly device: FleetDevice; readonly starts?: boolean }) {
  const { t } = useI18n();
  const units = useUnits();
  const { active } = device;
  // the starts that did not come up are a detail of the scheduling beside the work, never a reason of the state
  // (`StartsInfo`); the page of one device names them in a value of their own (`starts` false)
  const info = starts ? <StartsInfo starts={device.start_failures} /> : null;
  if (active === null) {
    return (
      <span className="inline-flex min-w-0 items-center gap-x-1" data-testid="platform-fleet.device.active">
        <span>–</span>
        {info}
      </span>
    );
  }
  return (
    <span
      className="flex min-w-0 flex-col"
      data-testid="platform-fleet.device.active"
      data-sessions={active.sessions}
      data-vms={active.vms}
    >
      <span className="inline-flex min-w-0 items-center gap-x-1">
        <span>
          {active.sessions === 1
            ? t('platform-fleet.active.sessions.one')
            : t('platform-fleet.active.sessions.many', { count: units.number(active.sessions) })}
        </span>
        {info}
      </span>
      <span className="text-xs text-gray-600">
        {active.vms === 1
          ? t('platform-fleet.active.vms.one')
          : t('platform-fleet.active.vms.many', { count: units.number(active.vms) })}
      </span>
    </span>
  );
}

/** The ascending order of the rows by a column (`deviceOrder`), by the name as the rows show it. */
function itemOrder(column: DeviceSort, items: readonly DeviceItem[], locale: string) {
  const byDevice = new Map(items.map((item) => [item.device, item]));
  return deviceOrder(column, (device) => byDevice.get(device)!.name, locale);
}

// --- the landing page ---

const TILE =
  'grid min-h-11 min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 rounded-lg border border-gray-200 ' +
  'bg-white px-4 py-2 text-left md:min-h-24 md:grid-cols-1 md:grid-rows-[auto_1fr] md:items-stretch md:p-4';
const FIELD = 'min-h-11 w-full min-w-0 rounded-[10px] border border-gray-300 px-3 text-sm md:min-h-10';
const FIELD_LABEL = 'flex min-w-0 flex-col gap-1 text-xs font-medium text-gray-600';

/** The quiet line of a tile from its parts that are known (null: not sent by the hub), joined like the summary's
 *  other lines; nothing when none is known. */
const hints = (...parts: readonly (string | null)[]): string | null => {
  const known = parts.filter((part): part is string => part !== null);
  return known.length === 0 ? null : known.join(' · ');
};

/** A tile of the fleet card: its word, a figure of the hub's `summary` in its tone, and, where given, a quiet line
 *  below it with a further figure of the hub. */
function Tile(props: {
  readonly id: string;
  readonly label: string;
  /** null: a figure the hub did not send (an older hub), shown as a dash, never a zero it did not count. */
  readonly value: number | null;
  /** null or absent: no line (FLEET-ASSIGNMENT: `hints` gives null when the hub sent none of its parts). */
  readonly hint?: string | null;
  readonly tone?: Tone;
  /** From `lg` the tile takes two columns of the row, for a long line below its figure. */
  readonly wide?: boolean;
}) {
  const units = useUnits();
  const tone = props.tone ?? 'neutral';
  return (
    <div className={props.wide ? `${TILE} lg:col-span-2` : TILE} data-testid={`platform-fleet.tile.${props.id}`}>
      <span className="min-w-0 text-xs leading-4 text-gray-600">{props.label}</span>
      <span
        className={`justify-self-end text-xl font-bold tabular-nums tracking-tight md:justify-self-start md:self-end md:text-[32px] md:leading-none ${TONE_TEXT[tone]}`}
        data-tone={tone}
      >
        {props.value === null ? '–' : units.number(props.value)}
      </span>
      {/* the quiet second figure on a line of its own across the tile below `md`, so a long hint never squeezes the
          label's track to nothing; below the figure from `md` on */}
      {props.hint != null && (
        <span
          className="col-span-2 min-w-0 text-right text-xs text-gray-600 md:col-span-1 md:-mt-1 md:text-left"
          data-testid={`platform-fleet.tile.${props.id}.hint`}
        >
          {props.hint}
        </span>
      )}
    </div>
  );
}

/** The tone of a tile of a state: its own tone while it counts a device, calm at zero. */
const stateTileTone = (state: HubState, count: number | null): Tone =>
  count === null || count === 0 || state === 'online' ? 'neutral' : STATE_TONE[state];

/** The rows of the landing page (06-web.md section 7.6; "Show all" leads to every device): the first five of the
 *  chosen order, at every size, as the table's own bound (`ResponsiveTable`'s `limit`), so no further row is rendered.
 *  Below `md` each row is a card of its lines, and ten of them made the page higher than a phone's landing page (§12.3c
 *  C2); from `md` on ten rows with the charts open made it 1 572 px high in the volume gate, over the 1 385 px of C2,
 *  and five kept it within while the charts stood side by side (ADR-3035); one below the other (ADR-3757) the page is
 *  above C2 on the desktop, an accepted exception by ADR-3757 point 9 (`C2_ACCEPTED`), and five keep it as low as the
 *  rows can. The hub applies the filters and the order to every device before it gives the first ten. */
export const LANDING_ROWS = 5;

/** The address of "Show all" with the landing page's filters and order taken along (ADR-796 C4: a link leads to the
 *  same view): the search text in the fragment (`#q=`), the state, the kind and the column of the order in the query
 *  under the full list's own keys (`state`, `kind`, `sort`), each only while it is chosen. The full list orders a
 *  column in one direction (a number with the most first, the free capacity with the least first), so a landing order turned round opens there in that one
 *  direction. */
export function showAllAddress(chosen: {
  readonly search: string;
  readonly state: HubState | null;
  readonly kind: string;
  readonly sort: TableSort | null;
}): string {
  return addressWith(`${FLEET}/all`, {
    [SEARCH_KEY]: chosen.search.trim(),
    state: chosen.state,
    kind: chosen.kind,
    [SORT_KEY]: chosen.sort?.column ?? null,
  });
}

/** What the landing page asks of the devices; nothing chosen gives the newest enrolled ones. */
interface Chosen {
  readonly state: HubState | null;
  readonly kind: string;
  readonly sort: TableSort | null;
}
const NOTHING_CHOSEN: Chosen = { state: null, kind: '', sort: null };
const filterOf = ({ state, kind, sort }: Chosen): FirstFilter => ({ state: state ?? '', kind, sort });

/** The landing page in the prototype's layout: the card of tiles with the hub's figures of the whole platform (the
 *  devices per state, active sessions, VMs), the charts of the platform (open at load, the C6 exception of the owner's
 *  order of 2026-12-26; a click closes them, kept in the address), the filters (sort, state, kind - the hub applies
 *  each on change to every device - and the search, which opens the full list: a label is sealed, so the hub cannot
 *  search it), the card table of the devices (name with its model, one state, one load figure, last seen, active work,
 *  VMs), "Show all" with the hub's number of devices, and the work starts. `pending`: the rows are those of the choice
 *  before, until the hub has answered this one; `failed`: its newest read failed, which `Status` says. */
function Landing(props: {
  readonly fleet: Fleet;
  readonly names: KnownNames;
  readonly chosen: Chosen;
  readonly onChosen: (chosen: Chosen) => void;
  readonly pending: boolean;
  readonly failed: boolean;
}) {
  const { fleet, names, chosen, onChosen, pending, failed } = props;
  const { state, kind, sort } = chosen;
  const { t } = useI18n();
  const units = useUnits();
  const navigate = useNavigate();
  const rows = useDeviceItems(fleet.devices, names);
  const waiting = useDeviceItems(fleet.first?.waiting ?? NO_DEVICES, names);
  const ids = { search: useId(), sort: useId(), state: useId(), kind: useId() };
  const namedDevices = useMemo(
    () => waiting.map((item) => ({ device: item.device, name: item.name, path: devicePath(item.device) })),
    [waiting],
  );
  const [search, setSearch] = useState('');
  // the hub's order until a sort is chosen; a click on a head turns the order of its column round
  const setSort = (next: TableSort | null) => onChosen({ ...chosen, sort: next });
  const firstOf = (column: string): TableSort['direction'] =>
    NUMERIC_SORTS.includes(column as DeviceSort) ? 'desc' : 'asc';
  const counts = fleetCounts(fleet);
  // FLEET-ASSIGNMENT: what the work and test VMs do now and the starts that wait, shown as lines of the summary's
  // tiles (C14: the summary keeps at most six figures); null from an older hub
  const work = fleet.work_state;
  const columns: Column<DeviceItem>[] = [
    {
      id: 'name',
      header: t('platform-fleet.col.device'),
      kind: 'title',
      cell: (item) => <DeviceName item={item} />,
    },
    {
      id: 'state',
      header: t('platform-fleet.col.state'),
      kind: 'status',
      cell: (item) => (
        <StateOf status={item.device.status} device={item.device} testId="platform-fleet.device.status" />
      ),
      sortable: true,
    },
    {
      id: 'load',
      header: t('platform-fleet.col.load'),
      info: (
        <Info topic={t('platform-fleet.col.load')} testId="platform-fleet.col.load.info">
          {t('platform-fleet.col.load.info')}
        </Info>
      ),
      cell: (item) => <FreeOf device={item.device} name={item.name} />,
      numeric: true,
      sortable: true,
    },
    {
      id: 'seen',
      header: t('platform-fleet.col.seen'),
      kind: 'time',
      cell: (item) =>
        item.device.last_seen_at === null ? (
          <span>–</span>
        ) : (
          <TimeLabel at={Date.parse(item.device.last_seen_at)} testId="platform-fleet.device.seen" />
        ),
    },
    // the work the device carries now apart from its inventory, then the inventory with its groups
    {
      id: 'active',
      header: t('platform-fleet.col.active'),
      cell: (item) => <ActiveWork device={item.device} />,
      align: 'end',
      sortable: true,
    },
    {
      id: 'vms',
      header: t('platform-fleet.col.vms'),
      cell: (item) => <VmTotal device={item.device} word />,
      align: 'end',
      sortable: true,
    },
    {
      id: 'menu',
      header: t('platform-fleet.col.actions'),
      kind: 'menu',
      cell: (item) => (
        <RowMenu
          name={item.name}
          items={[
            {
              id: 'copy-id',
              label: t('calm.copy-id'),
              onSelect: () => void navigator.clipboard.writeText(item.device.device_id).catch(() => undefined),
              testId: 'platform-fleet.device.copy-id',
            },
          ]}
          testId="platform-fleet.device.menu"
        />
      ),
    },
  ];
  // Reset where the prototype shows it: while a filter or an order is chosen
  const filtered = state !== null || search !== '' || kind !== '' || sort !== null;
  const states = counts.states;
  // the number of "Show all", always one the hub counted (CONTRIBUTING.md: the client computes no count): its devices
  // while no state or kind narrows them (an order alone changes no count); with the state alone, the hub's count of
  // that state (`summary.states`); with a kind, its number of the devices under the filters. That one counts the listed
  // devices, so there is no number while the hub cut its list, nor until it answered the filter just chosen
  const narrowed = state !== null || kind !== '';
  const listed = pending || fleet.devices_truncated === true ? null : (fleet.first?.total ?? null);
  const matches = kind === '' && state !== null ? (states?.[state] ?? listed) : listed;
  // "Show all" while the full list holds more than the page shows; else the plain way to the full list, which every
  // fleet keeps for its filter "needs attention" and its orders by hardware (Review 2 of #3035)
  const total = narrowed ? matches : counts.devices;
  const more = total === null ? !pending : total > Math.min(rows.length, LANDING_ROWS);
  return (
    <>
      <Truncated fleet={fleet} />
      {/* from `lg` every tile in one row: the four states of the hub, adding up to its devices, then the work and the
          inventory (six figures, C14) */}
      <Card title={t('platform-fleet.devices')} info={<FreeInfo fleet={fleet} />} testId="platform-fleet.tiles">
        {/* the first thing of the page: how much of the platform is still free, the hub's figure */}
        <FreeCapacity fleet={fleet} />
        {/* on a phone the tiles stand 8 px apart, which makes up for the height of the figure above them (C2) */}
        <div className="grid min-w-0 grid-cols-[repeat(auto-fit,minmax(140px,1fr))] gap-2 px-4 pb-4 md:gap-4 md:grid-cols-[repeat(auto-fit,minmax(150px,1fr))] lg:grid-flow-col lg:grid-cols-none lg:auto-cols-fr">
          {STATES.map((shown) => (
            <Tile
              key={shown}
              id={shown}
              label={t(`platform-fleet.status.${shown}`)}
              value={states?.[shown] ?? null}
              tone={stateTileTone(shown, states?.[shown] ?? null)}
              // the hub's number of devices, to which the four counts add up, once on the card: the line of the free
              // capacity names it ("10 of 14 devices usable"), and without that count it stands below the first state
              // (named twice it made a phone's page higher than ADR-796 C2 allows)
              {...(shown === STATES[0] &&
                counts.usable === null && {
                  hint:
                    counts.devices === 1
                      ? t('platform-fleet.figure.of-devices.one')
                      : t('platform-fleet.figure.of-devices.many', { count: units.number(counts.devices) }),
                })}
              // FLEET-SUMMARY-TOTALS: the hub's devices low on capacity below "Restricted", the figure the page had
              // before the one state - whatever their state, so no part of the restricted ones; an older hub sends none
              {...(shown === 'restricted' &&
                counts.capacityLow !== null && {
                  hint:
                    counts.capacityLow === 1
                      ? t('platform-fleet.figure.capacity-low.one')
                      : t('platform-fleet.figure.capacity-low.many', { count: units.number(counts.capacityLow) }),
                })}
            />
          ))}
          {/* the work the devices carry now, apart from the inventory of VMs beside it (pool, stopped and set aside
              included): the hub's occupying sessions with its active VMs below them; from an older hub that sends
              neither a dash, not known, never zero */}
          <Tile
            id="active"
            label={t('platform-fleet.figure.active')}
            value={counts.activeSessions}
            // the work and what waits stand below the figure: in one column that line had six rows and made every tile,
            // and so the page, higher than ADR-796 C2 allows
            wide={work !== null}
            hint={hints(
              counts.activeVms === null
                ? null
                : counts.activeVms === 1
                  ? t('platform-fleet.active.vms.one')
                  : t('platform-fleet.active.vms.many', { count: units.number(counts.activeVms) }),
              // FLEET-ASSIGNMENT: the ordinary work executing now, the starts queued at the hub and those waiting on
              // a device for a VM (the hub's counts over the listed rows); an older hub sends none
              work === null
                ? null
                : t('platform-fleet.summary.work', {
                    executing: units.number(work.vms.work.executing),
                    queued: units.number(work.queued),
                    // the hub's three counts as it sends them: the page adds nothing up (E-58)
                    work: units.number(work.waiting_for_vm.work),
                    ci: units.number(work.waiting_for_vm.ci),
                    session: units.number(work.waiting_for_vm.session),
                  }),
              // the listed devices without a fresh queue: their waiting starts are not in the counts above, so the
              // line names them instead of reading as a complete count (never shown as zero)
              work === null || work.queues_unknown === 0
                ? null
                : work.queues_unknown === 1
                  ? t('platform-fleet.summary.queues-unknown.one')
                  : t('platform-fleet.summary.queues-unknown.many', { count: units.number(work.queues_unknown) }),
            )}
          />
          {/* the whole inventory; ADR-1836: the test VMs (part of it, each once) per kind in its line, apart from the
              ordinary work; an older hub sends none */}
          <Tile
            id="vms"
            label={t('platform-fleet.figure.vms')}
            value={counts.vms}
            hint={hints(
              // FLEET-ASSIGNMENT: the ready warm pool VMs of the online devices with a fresh report
              fleet.hardware_total?.pool_ready == null
                ? null
                : t('platform-fleet.summary.pool-ready', { count: units.number(fleet.hardware_total.pool_ready) }),
              // FLEET-SUMMARY-TOTALS: the hub's test VMs of both kinds together, the figure the page had before the
              // one state; never added up here (E-58)
              counts.testVmsTotal === null
                ? null
                : counts.testVmsTotal === 1
                  ? t('platform-fleet.figure.test-vms.one')
                  : t('platform-fleet.figure.test-vms.many', { count: units.number(counts.testVmsTotal) }),
              counts.testVms === null
                ? null
                : t('platform-fleet.summary.tests', {
                    ci: units.number(counts.testVms.ci),
                    test_run: units.number(counts.testVms.test_run),
                    active_ci: units.number(counts.activeTestVms?.ci ?? 0),
                    active_test_run: units.number(counts.activeTestVms?.test_run ?? 0),
                  }),
              // FLEET-ASSIGNMENT: the test VMs executing now, never counted as work
              work === null || counts.testVms === null
                ? null
                : t('platform-fleet.summary.tests-executing', {
                    ci: units.number(work.vms.ci.executing),
                    test_run: units.number(work.vms.test_run.executing),
                  }),
            )}
          />
        </div>
      </Card>
      {/* the platform's free capacity and the work it carries over time, open at load (06-web.md 7.6, a C6 exception) */}
      <PlatformChartsSection />
      {/* no number beside the title: the rows are the loaded devices (the hub may cut them) after the filters; the
          hub's total stands below the first tile. The filters stand in the card of the table they filter, below its
          head (a card of their own above it made the page higher than ADR-796 C2 allows) */}
      <Card
        title={t('platform-fleet.devices')}
        info={<HostSource total={fleet.hardware_total} />}
        testId="platform-fleet.devices.section"
      >
        <div className="flex min-w-0 flex-wrap items-end gap-4 px-4 pb-4" data-testid="platform-fleet.filters">
          {/* the search opens the full list with its text, the filters and the order: that list holds every label */}
          <form
            role="search"
            className="flex min-w-0 grow-[2] basis-80 items-end gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              void navigate(showAllAddress({ search, state, kind, sort }));
            }}
            data-testid="platform-fleet.filter.search-form"
          >
            <label htmlFor={ids.search} className={`${FIELD_LABEL} grow`}>
              {t('platform-fleet.filter.search')}
              <input
                id={ids.search}
                type="search"
                className={FIELD}
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                data-testid="platform-fleet.filter.search"
              />
            </label>
            <button type="submit" className={`${BUTTON} shrink-0`} data-testid="platform-fleet.filter.search-open">
              {t('platform-fleet.all.search')}
            </button>
          </form>
          <div className={`${FIELD_LABEL} min-w-40 max-w-72 grow basis-44`}>
            <label htmlFor={ids.sort}>{t('platform-fleet.filter.sort')}</label>
            <PickerSelect
              id={ids.sort}
              className={FIELD}
              options={[
                { value: '', label: t('platform-fleet.sort.hub') },
                // every sortable head of the table has its option, so the field always names the order shown
                ...LANDING_SORTS.map((column) => ({
                  value: column,
                  label: t(`platform-fleet.landing.sort.${column}`),
                })),
              ]}
              value={sort?.column ?? ''}
              onChange={(column) => setSort(column === '' ? null : { column, direction: firstOf(column) })}
              testId="platform-fleet.filter.sort"
              overlay
            />
          </div>
          <label htmlFor={ids.state} className={`${FIELD_LABEL} min-w-40 max-w-72 grow basis-44`}>
            {t('platform-fleet.col.state')}
            <select
              id={ids.state}
              className={FIELD}
              value={state ?? ''}
              onChange={(event) => {
                const value = event.target.value;
                onChosen({ ...chosen, state: STATES.find((shown) => shown === value) ?? null });
              }}
              data-testid="platform-fleet.filter.state"
            >
              <option value="">{t('platform-fleet.filter.all')}</option>
              {STATES.map((shown) => (
                <option key={shown} value={shown}>
                  {t(`platform-fleet.status.${shown}`)}
                </option>
              ))}
            </select>
          </label>
          <label htmlFor={ids.kind} className={`${FIELD_LABEL} min-w-40 max-w-72 grow basis-44`}>
            {t('platform-fleet.filter.kind')}
            <select
              id={ids.kind}
              className={FIELD}
              value={kind}
              onChange={(event) => onChosen({ ...chosen, kind: event.target.value })}
              data-testid="platform-fleet.filter.kind"
            >
              <option value="">{t('platform-fleet.filter.all')}</option>
              <option value="platform">{t('platform-fleet.kind.platform')}</option>
              <option value="org">{t('platform-fleet.kind.org')}</option>
            </select>
          </label>
          {filtered && (
            <button
              type="button"
              className={`${BUTTON} shrink-0`}
              onClick={() => {
                setSearch('');
                onChosen(NOTHING_CHOSEN);
              }}
              data-testid="platform-fleet.filter.reset"
            >
              {t('platform-fleet.filter.reset')}
            </button>
          )}
        </div>
        {/* the first `LANDING_ROWS` of the rows in their order, at every size (the table renders no more); "Show all"
            reaches the rest. While the hub has not answered the choice (a slow or a failed read), the rows are marked as
            busy and said to be those of the choice before - outside of the busy part, whose changes a screen reader may
            hold back until it is no longer busy -; without a row nothing is said of the matches yet, and of a failed
            read only its error above */}
        {pending && rows.length > 0 && (
          <p className="px-4 pb-2 text-sm text-gray-600" role="status" data-testid="platform-fleet.devices.pending">
            {t('platform-fleet.filter.pending')}
          </p>
        )}
        <div className="min-w-0" aria-busy={pending} data-testid="platform-fleet.devices.body">
          <ResponsiveTable
            label={t('platform-fleet.devices')}
            columns={columns}
            rows={rows}
            limit={LANDING_ROWS}
            getKey={deviceKey}
            rowAttributes={deviceAttributes}
            {...(!(pending && failed) && {
              empty: t(
                pending ? 'platform-fleet.loading' : narrowed ? 'platform-fleet.filter.none' : 'platform-fleet.empty',
              ),
            })}
            {...(sort !== null && { sort })}
            onSort={(column) =>
              setSort({
                column,
                direction: sort?.column === column ? (sort.direction === 'asc' ? 'desc' : 'asc') : firstOf(column),
              })
            }
            testId="platform-fleet.devices"
          />
        </div>
        {/* the way to the full list at every size of the fleet, taking the typed search, the state, the kind and the
            order along, so it opens with the same rows (`showAllAddress`): "Show all" while it holds more than the page
            shows (`more`), so every device stays reachable; else "Open the full list", the way to its filter "needs
            attention" and its orders by hardware, which the landing page does not offer */}
        <div
          className="flex min-w-0 flex-wrap items-center justify-end border-t border-gray-200 px-4 py-2"
          data-testid="platform-fleet.devices.footer"
        >
          <Link
            className={LINK}
            to={showAllAddress({ search, state, kind, sort })}
            data-testid={more ? 'platform-fleet.show-all' : 'platform-fleet.full-list'}
          >
            {!more
              ? t('platform-fleet.full-list')
              : !narrowed
                ? t('platform-fleet.show-all', { count: units.number(counts.devices) })
                : matches === null
                  ? t('platform-fleet.show-all.matches.uncounted')
                  : t('platform-fleet.show-all.matches', { count: units.number(matches) })}
          </Link>
        </div>
      </Card>
      {/* scheduling, apart from the devices' host values (08-monitoring.md sections 1.2 and 4.3) */}
      <WorkStartsSection devices={namedDevices} total={fleet.first?.waitingTotal ?? null} />
    </>
  );
}

/** What the hub cut: it lists the newest devices only, not every VM, or did not describe every organization. The page
 *  of one device (`devices` false) says only what its own lists miss: VMs and organizations. */
function Truncated({ fleet, devices = true }: { readonly fleet: Fleet; readonly devices?: boolean }) {
  const { t } = useI18n();
  const units = useUnits();
  const shown = fleet.devices_total ?? fleet.devices.length;
  return (
    <>
      {devices && fleet.devices_truncated === true && (
        <p className="rounded bg-gray-100 p-4 text-gray-800" data-testid="platform-fleet.devices-truncated">
          {shown === 1
            ? t('platform-fleet.devices-truncated.one')
            : t('platform-fleet.devices-truncated', { shown: units.number(shown) })}
        </p>
      )}
      {fleet.vms_truncated === true && (
        <p className="rounded bg-gray-100 p-4 text-gray-800" data-testid="platform-fleet.vms-truncated">
          {t('platform-fleet.vms-truncated')}
        </p>
      )}
      {fleet.orgs_truncated === true && (
        <p className="rounded bg-gray-100 p-4 text-gray-800" data-testid="platform-fleet.orgs-truncated">
          {t('platform-fleet.orgs-truncated')}
        </p>
      )}
    </>
  );
}

// --- the notice after a retirement (ADR-1006 C9) ---

/** What the device page hands to the landing page after a retirement: the name it showed and the hub's answer. */
interface RetiredNoticeState {
  readonly name: string;
  readonly result: Retired;
}

/** The notice a navigation hands over, when it is well-formed (any other navigation state is no notice). */
function retiredNoticeOf(state: unknown): RetiredNoticeState | null {
  const notice = isRecord(state) ? state.retired : null;
  if (!isRecord(notice) || typeof notice.name !== 'string') return null;
  const result = readRetired(notice.result);
  return result === null ? null : { name: notice.name, result };
}

/** What the retirement left owed, said to the operator: for a platform device the root's decertification (its command
 *  collapsed below the sentence, §12.3c C11), for an org device the removal by an admin of its organization. */
function RetiredNotice({ notice, onClose }: { readonly notice: RetiredNoticeState; readonly onClose: () => void }) {
  const { t } = useI18n();
  const { origin } = useAppEnv();
  const { name, result } = notice;
  const command = decertifyCommand(origin, result.device_id);
  const owesNothing = !result.owed.platform_decertify && result.owed.org_removal.length === 0;
  return (
    <div
      role="status"
      className="flex min-w-0 flex-col gap-2 rounded bg-gray-100 p-4 text-gray-800"
      data-testid="platform-fleet.retired"
      data-device={result.device_id}
      data-changed={String(result.changed)}
    >
      <p className="font-medium">
        {t(result.changed ? 'platform-fleet.retired.done' : 'platform-fleet.retired.already', { name })}
      </p>
      {result.owed.platform_decertify && (
        <>
          <p data-testid="platform-fleet.retired.decertify">{t('platform-fleet.retired.decertify')}</p>
          <Disclosure summary={t('platform-fleet.retired.command')} testId="platform-fleet.retired.command">
            <div className="flex min-w-0 flex-col gap-2">
              <pre className="overflow-x-auto rounded bg-white p-2 text-sm">
                <code data-testid="platform-fleet.retired.command.text">{command}</code>
              </pre>
              <span className="flex min-w-0 flex-wrap items-center gap-2">
                <CopyButton
                  text={command}
                  label={t('platform-fleet.retired.copy')}
                  copiedLabel={t('platform-fleet.retired.copied')}
                  testId="platform-fleet.retired.copy"
                />
              </span>
            </div>
          </Disclosure>
        </>
      )}
      {result.owed.org_removal.length > 0 && (
        <p data-testid="platform-fleet.retired.org">{t('platform-fleet.retired.org')}</p>
      )}
      {owesNothing && <p data-testid="platform-fleet.retired.nothing">{t('platform-fleet.retired.nothing')}</p>}
      <button
        type="button"
        className={`${BUTTON} self-start`}
        onClick={onClose}
        data-testid="platform-fleet.retired.close"
      >
        {t('platform-fleet.retired.close')}
      </button>
    </div>
  );
}

/**
 * The notice the device page handed over with its navigation, read once into this page's own state: the history entry
 * is replaced at once without it, so no copy of the hub's answer outlives the page - a reload, Back or Forward shows
 * no notice (CONTRIBUTING, "The frontend shows what the database holds"). Closing it ends it.
 */
function useRetiredNotice(): readonly [RetiredNoticeState | null, () => void] {
  const location = useLocation();
  const navigate = useNavigate();
  const [notice, setNotice] = useState<RetiredNoticeState | null>(null);
  const [taken, setTaken] = useState<unknown>(null);
  const handed: unknown = location.state ?? null;
  const { pathname } = location;
  // a newly handed state is taken over once, while rendering (state derived from a changed input)
  if (handed !== taken) {
    setTaken(handed);
    const found = retiredNoticeOf(handed);
    if (found !== null) setNotice(found);
  }
  // and the history entry drops it at once
  useEffect(() => {
    if (handed !== null) void navigate(pathname, { replace: true, state: null });
  }, [handed, pathname, navigate]);
  return [notice, () => setNotice(null)];
}

export function PlatformFleetScreen() {
  const { t } = useI18n();
  const [chosen, setChosen] = useState<Chosen>(NOTHING_CHOSEN);
  const target = overviewTarget(filterOf(chosen));
  const page = useFleetPage(target);
  const [notice, closeNotice] = useRetiredNotice();
  if (page.admin !== true) return <Gate admin={page.admin} />;
  return (
    <Page
      head={
        <PageHead
          title={t('platform-fleet.title')}
          info={
            <Info topic={t('platform-fleet.title')} testId="platform-fleet.info">
              <p>{t('platform-fleet.intro')}</p>
              <p>{t('platform-fleet.live', { seconds: String(POLL_MS / 1000) })}</p>
              <p>{t('platform-fleet.figure.vms.hint')}</p>
            </Info>
          }
        />
      }
      testId="platform-fleet.screen"
    >
      {notice !== null && <RetiredNotice notice={notice} onClose={closeNotice} />}
      <Status page={page} />
      {page.fleet !== null && (
        <Landing
          fleet={page.fleet}
          names={page.names}
          chosen={chosen}
          onChosen={setChosen}
          pending={page.asked !== target}
          failed={page.code !== null}
        />
      )}
    </Page>
  );
}

// --- every device ---

/** One device as a row of the full list: what a row of the landing page's table shows. */
function DeviceLine({ item }: RowProps<DeviceItem>) {
  const { t } = useI18n();
  const { device } = item;
  return (
    <div className="grid min-w-0 grid-cols-1 items-center gap-x-4 gap-y-1 md:grid-cols-[minmax(0,4fr)_minmax(0,2fr)_minmax(7rem,2fr)_minmax(0,3fr)_minmax(0,3fr)]">
      <DeviceName item={item} />
      <StateOf status={device.status} device={device} testId="platform-fleet.device.status" />
      <span className="flex min-w-0 items-center gap-2 text-sm text-gray-700">
        {t('platform-fleet.col.load')}
        <FreeOf device={device} name={item.name} />
      </span>
      <span className="flex min-w-0 items-start gap-1 text-sm text-gray-700">
        {t('platform-fleet.col.active')}: <ActiveWork device={device} />
      </span>
      <span className="flex min-w-0 items-start gap-1 text-sm text-gray-700">
        {t('platform-fleet.col.vms')}: <VmTotal device={device} />
      </span>
    </div>
  );
}

/** What the search of the full list matches: the shown name, the whole label, the hardware name and the whole ID of
 *  the device. */
const deviceText = (item: DeviceItem): string =>
  [item.name, item.shown.full ?? '', item.device.name_hint ?? '', item.device.device_id].join(' ');
const matchesDevice = (item: DeviceItem, values: Readonly<Record<string, string>>): boolean =>
  (values.state === '' || item.device.status?.state === values.state) &&
  (values.kind === '' || item.device.kind === values.kind) &&
  (values.attention === '' || deviceNeedsAttention(item.device));

/** The keys of an older address of the full list: its filter `online` (online, offline or paused) became the filter of
 *  the one state (`state`). */
const OLDER_KEYS = ['online', 'state'];

/** An older address of the full list (`?online=offline`, a bookmark or a link from before the one state) opens with the
 *  matching filter of the one state; the old key leaves the address. */
function useOlderAddress(): void {
  const { values, write } = useUrlFilters(OLDER_KEYS);
  const older = values.online!;
  useEffect(() => {
    if (older === '') return;
    const state = STATES.find((shown) => shown === older);
    write({ online: null, ...(values.state === '' && state !== undefined && { state }) }, 'effect');
  }, [older, values.state, write]);
}

export function PlatformFleetAllScreen() {
  const { t, locale } = useI18n();
  const page = useFleetPage();
  const { fleet } = page;
  const items = useDeviceItems(fleet?.devices ?? NO_DEVICES, page.names);
  useOlderAddress();
  const sorts = useMemo<readonly SortDef<DeviceItem>[]>(
    () => [
      // the default (ADR-796 C4, 06-web.md section 7.6): the hub's order, the newest enrolment first, as it is
      { id: 'newest', label: t('platform-fleet.sort.newest'), compare: () => 0 },
      // then the choices: by state in the hub's precedence first, the columns of the rows, and the orders the list had
      // before the one state with their address values (`FULL_LIST_SORTS`) – a number with the most first
      ...(['state', ...FULL_LIST_SORTS.filter((column) => column !== 'state')] as const).map((column) => {
        const compare = itemOrder(column, items, locale);
        const turn = NUMERIC_SORTS.includes(column) ? -1 : 1;
        return {
          id: column,
          label: t(`platform-fleet.sort.${column}`),
          compare: (a: DeviceItem, b: DeviceItem) => turn * compare(a.device, b.device),
        };
      }),
    ],
    [t, locale, items],
  );
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        // exactly the hub's four states, in its precedence
        key: 'state',
        label: t('platform-fleet.col.state'),
        options: STATES.map((state) => ({ value: state, label: t(`platform-fleet.status.${state}`) })),
      },
      {
        key: 'kind',
        label: t('platform-fleet.filter.kind'),
        options: [
          { value: 'platform', label: t('platform-fleet.kind.platform') },
          { value: 'org', label: t('platform-fleet.kind.org') },
        ],
      },
      {
        // the devices whose host needs attention (`deviceNeedsAttention`), as before the one state (`?attention=yes`)
        key: 'attention',
        label: t('platform-fleet.col.warning'),
        options: [{ value: 'yes', label: t('platform-fleet.filter.attention') }],
      },
    ],
    [t],
  );
  if (page.admin !== true) return <Gate admin={page.admin} />;
  return (
    <FullListPage<DeviceItem>
      title={t('platform-fleet.all.title')}
      // the source alone: the hardware totals stand in the landing page's (i) only (rule E-61)
      info={<HostSource />}
      back={{ to: FLEET, label: t('platform-fleet.title') }}
      listId="platform.fleet"
      items={items}
      getKey={deviceKey}
      Row={DeviceLine}
      rowAttributes={deviceAttributes}
      text={deviceText}
      searchLabel={t('platform-fleet.all.search')}
      sorts={sorts}
      filters={filters}
      matches={matchesDevice}
      ready={fleet !== null}
      intro={
        <>
          <Status page={page} label />
          {fleet !== null && <Truncated fleet={fleet} />}
        </>
      }
      empty={
        fleet === null ? null : (
          <p className="text-gray-600" data-testid="platform-fleet.empty">
            {t('platform-fleet.empty')}
          </p>
        )
      }
      testId="platform-fleet.all"
    />
  );
}

// --- every device with central work starts (WORK-DISK, `WorkStarts.tsx`) ---

const workStartsKey = (row: WorkStartsRow): string => row.device.device_id;
const workStartsAttributes = (row: WorkStartsRow) => ({
  'data-testid': 'platform-fleet.work-starts.row',
  'data-device': row.device.device_id,
});
const workStartsText = (row: WorkStartsRow): string =>
  [row.named.name, row.device.name_hint ?? '', row.device.device_id].join(' ');

/** Every device with central waits (the sub-page of the section "Scheduling", ADR-796): scheduling, not a list of
 *  hosts - its rows are the hub's figures of each device, apart from its host values. */
export function PlatformFleetWorkStartsScreen() {
  const { t, locale } = useI18n();
  const page = useFleetPage();
  const { fleet } = page;
  const items = useDeviceItems(fleet?.devices ?? NO_DEVICES, page.names);
  const { view, rows } = useMemo(
    () =>
      workStartsRows(items.map((item) => ({ device: item.device, name: item.name, path: devicePath(item.device) }))),
    [items],
  );
  const sorts = useMemo<readonly SortDef<WorkStartsRow>[]>(
    () => [
      // the default: the oldest wait first, as the section of the landing page
      { id: 'oldest', label: t('platform-fleet.work-starts.sort.oldest'), compare: () => 0 },
      {
        id: 'waiting',
        label: t('platform-fleet.work-starts.sort.waiting'),
        compare: (a, b) => b.starts.waiting - a.starts.waiting,
      },
      {
        id: 'name',
        label: t('platform-fleet.work-starts.sort.name'),
        compare: (a, b) => a.named.name.localeCompare(b.named.name, locale),
      },
    ],
    [t, locale],
  );
  if (page.admin !== true) return <Gate admin={page.admin} />;
  return (
    <FullListPage<WorkStartsRow>
      title={t('platform-fleet.work-starts.title')}
      info={<WorkStartsSource />}
      back={{ to: FLEET, label: t('platform-fleet.title') }}
      listId="platform.fleet.work-starts"
      items={rows}
      getKey={workStartsKey}
      Row={WorkStartsLine}
      rowAttributes={workStartsAttributes}
      text={workStartsText}
      searchLabel={t('platform-fleet.all.search')}
      sorts={sorts}
      ready={fleet !== null}
      intro={
        <>
          <Status page={page} />
          {fleet !== null && <Truncated fleet={fleet} />}
          {fleet !== null && <Unreported view={view} />}
        </>
      }
      empty={
        fleet === null ? null : (
          <p className="text-gray-600" data-testid="platform-fleet.work-starts.empty">
            {/* no device listed: nothing to say of the hub's report; else "not reported" only while no listed device
                carries one */}
            {t(
              items.length === 0
                ? 'platform-fleet.empty'
                : view.reported === 0
                  ? 'platform-fleet.work-starts.unreported'
                  : 'platform-fleet.work-starts.none',
            )}
          </p>
        )
      }
      testId="platform-fleet.work-starts.all"
    />
  );
}

// --- one device ---

/** One VM of a group with what its row needs. */
interface VmItem {
  readonly vm: FleetVm;
  readonly fleet: VmSource;
  readonly names: KnownNames;
}

const vmKey = (item: VmItem): string => item.vm.vm_id;
const sameVm = (a: VmItem, b: VmItem): boolean => a.vm === b.vm && a.names === b.names && a.fleet.orgs === b.fleet.orgs;
const vmAttributes = (item: VmItem) => ({
  'data-testid': 'platform-fleet.vm',
  'data-vm': item.vm.vm_id,
  'data-kind': item.vm.kind,
  'data-state': item.vm.state,
  'data-broken': String(item.vm.broken),
});

/** What the search of the VMs matches: what the row of a VM says – its kind, its state, its organization and its
 *  workgroup – and its ID. The names are sealed, so the client searches the rows it holds, on both pages alike. */
function vmText(item: VmItem, t: ReturnType<typeof useI18n>['t']): string {
  const { vm, fleet, names } = item;
  const org = vm.org_id === null ? null : orgName(fleet, names, vm.org_id);
  return [
    t(`platform-fleet.vm.kind.${vm.kind}`),
    t(vmStateKey(vm.state)),
    org?.kind === 'named' ? org.name : org?.kind === 'private-of' ? org.member : '',
    vm.wg_id === null ? '' : (names.workgroups.get(vm.wg_id) ?? ''),
    vm.vm_id,
  ].join(' ');
}

const VM_TONE: Readonly<Record<string, Tone>> = { running: 'good', assigning: 'busy', stopping: 'warn' };

function VmRow({ item }: RowProps<VmItem>) {
  const { vm, fleet, names } = item;
  const { t } = useI18n();
  const units = useUnits();
  const latest = vm.latest;
  const { cpus, memory_bytes: memory, disk_bytes: disk } = vm.size;
  const wgName = vm.wg_id === null ? null : (names.workgroups.get(vm.wg_id) ?? null);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
      {/* a VM has no name: what it is in words, its ID behind the copy control */}
      <NameWithId name={t(`platform-fleet.vm.kind.${vm.kind}`)} id={vm.vm_id} testId="platform-fleet.vm.id" />
      <StateLabel
        label={t(vmStateKey(vm.state))}
        tone={vm.broken ? 'bad' : (VM_TONE[vm.state] ?? 'neutral')}
        code={vm.state}
        testId="platform-fleet.vm.state"
      />
      {vm.stand?.outdated === true && (
        <StateLabel label={t('platform-fleet.vm.outdated')} tone="warn" testId="platform-fleet.vm.outdated" />
      )}
      <MemoryBadge sample={latest} prefix="platform-fleet.vm" />
      <Age item={vm} testId="platform-fleet.vm.age" />
      <Assignment vm={vm} pull={pullOf(fleet, vm)} />
      {vm.broken && (
        <span className="text-sm text-red-800" data-testid="platform-fleet.vm.broken">
          {t('platform-fleet.broken.note')}
        </span>
      )}
      {/* the row stays one line: size, CPU, memory, uptime, organization, workgroup, sessions and network on request */}
      <Disclosure summary={t('platform-fleet.vm.values')} inline testId="platform-fleet.vm.details">
        <dl className="grid min-w-0 grid-cols-2 gap-2 sm:grid-cols-4">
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
            {vm.org_id === null ? (
              t('platform-fleet.vm.none')
            ) : (
              <OrgLabel fleet={fleet} names={names} org={vm.org_id} />
            )}
          </Metric>
          <Metric label={t('platform-fleet.vm.wg')} testId="platform-fleet.vm.wg">
            {vm.wg_id === null ? (
              t('platform-fleet.vm.none')
            ) : wgName !== null ? (
              wgName
            ) : (
              <NameWithId name={t('platform-fleet.wg.unnamed')} id={vm.wg_id} testId="platform-fleet.vm.wg.name" />
            )}
          </Metric>
          {/* every bound session per state, what the VM costs and what holds it; an older hub names only the number of
              sessions that take a place on it */}
          {vm.stand != null ? (
            <VmStandValues stand={vm.stand} />
          ) : vm.session_id === null ? (
            <Metric label={t('platform-fleet.vm.sessions')} testId="platform-fleet.vm.sessions">
              {orNone(vm.sessions, units.number)}
            </Metric>
          ) : (
            <Metric label={t('platform-fleet.vm.session')} testId="platform-fleet.vm.session">
              <NameWithId
                name={t('platform-fleet.vm.session.one')}
                id={vm.session_id}
                testId="platform-fleet.vm.session.id"
              />
            </Metric>
          )}
          <Network item={vm} testId="platform-fleet.vm.network" />
          {vm.assignment !== null && (
            <>
              <Metric label={t('platform-fleet.vm.role')} testId="platform-fleet.vm.role">
                {vm.assignment.role === null
                  ? t('platform-fleet.vm.unknown')
                  : t(`platform-fleet.vm.role.${vm.assignment.role}`)}
              </Metric>
              <Metric label={t('platform-fleet.vm.image')} testId="platform-fleet.vm.image">
                {vm.assignment.image ?? t('platform-fleet.vm.unknown')}
              </Metric>
              <Metric label={t('platform-fleet.vm.cpus-max')} testId="platform-fleet.vm.cpus-max">
                {orNone(vm.assignment.cpus_max, units.number)}
              </Metric>
              {/* the time of the report the values above come from (the VM's newest sample when the hub sent none) */}
              <Metric label={t('platform-fleet.vm.reported')} testId="platform-fleet.vm.reported">
                {vm.assignment.reported_at === null ? (
                  t('platform-fleet.vm.unknown')
                ) : (
                  <TimeLabel at={Date.parse(vm.assignment.reported_at)} testId="platform-fleet.vm.reported.time" />
                )}
              </Metric>
            </>
          )}
          {vm.task_id !== null && (
            <Metric label={t('platform-fleet.vm.task')} testId="platform-fleet.vm.task">
              <NameWithId name={t('platform-fleet.vm.task.one')} id={vm.task_id} testId="platform-fleet.vm.task.id" />
            </Metric>
          )}
        </dl>
      </Disclosure>
    </div>
  );
}

const ACTIVITY_TONE: Readonly<Record<string, Tone>> = { executing: 'busy', idle: 'good', starting: 'warn' };

/** What a work, CI or test VM does now and, for a CI VM, the check it carries (the hub's `assignment`; the repository
 *  and pull request only as the hub names them). Nothing for an agent or pool VM or from an older hub. */
/** The pull request of a CI VM's check from the hub's `ci_pulls`, by the VM's ID and session (`ciPullKey`): a random
 *  VM ID may repeat, so a VM of another session with the same ID never shows this one's pull request. */
const pullOf = (fleet: VmSource, vm: FleetVm): CiPull | null => {
  const key = ciPullKey(vm.vm_id, vm.session_id);
  return key === null ? null : (fleet.ci_pulls.get(key) ?? null);
};

function Assignment({ vm, pull }: { readonly vm: FleetVm; readonly pull: CiPull | null }) {
  const { t } = useI18n();
  const given = vm.assignment;
  if (given === null) return null;
  const check = given.ci;
  // the pull request only where the hub named it for the reader's own organization
  const repo = pull?.repo ?? null;
  const number = pull?.number ?? null;
  return (
    <>
      <StateLabel
        label={t(`platform-fleet.vm.activity.${given.activity}`)}
        tone={ACTIVITY_TONE[given.activity] ?? 'neutral'}
        code={given.activity}
        testId="platform-fleet.vm.activity"
      />
      {check !== null && (
        <span className="text-sm" data-testid="platform-fleet.vm.check">
          {repo !== null && number !== null
            ? t('platform-fleet.vm.check.pull', { repo, number, check: check.check })
            : t('platform-fleet.vm.check.only', { check: check.check })}
        </span>
      )}
    </>
  );
}

/** One of the six groups of a device's VMs: closed unless it needs attention (or the filter finds something in it);
 *  `?<group>=1` opens it. */
function Group(props: {
  /** The device the group belongs to (its lock is the device's). */
  readonly device: string;
  /** The group with its first VMs in the state of the filter. */
  readonly entry: VmGroupEntry;
  readonly filtered: boolean;
  /** The filter chosen on the page, taken along to the list page. */
  readonly filters: Readonly<Record<string, string>>;
  readonly fleet: Fleet;
  readonly names: KnownNames;
  /** The VMs and their number are those of the filter before, until the hub has answered this one: the group names that
   *  number no more and opens for no find of it; how many VMs it has at all is no matter of the filter. */
  readonly pending: boolean;
}) {
  const { device, entry, filtered, filters, fleet, names, pending } = props;
  const { t } = useI18n();
  const units = useUnits();
  const items = useMemo(() => entry.vms.map((vm): VmItem => ({ vm, fleet, names })), [entry, fleet, names]);
  const attention = groupNeedsAttention(entry);
  return (
    <div
      className="min-w-0 rounded-lg border border-gray-200 bg-white px-4 lg:has-[[data-open=true]]:col-span-2"
      data-testid="platform-fleet.group"
      data-group={entry.group}
      data-count={entry.count}
      data-attention={String(attention)}
      aria-busy={pending}
    >
      {/* closed while calm, open by itself while the group needs attention - also when that comes with a later read -
          or the filter finds something in it; its lock pins it per device (`calm/Disclosure.tsx`) */}
      <Disclosure
        summary={t(`platform-fleet.group.${entry.group}`)}
        hint={
          filtered && !pending
            ? t('platform-fleet.group.found', { shown: units.number(entry.total), count: units.number(entry.count) })
            : units.number(entry.count)
        }
        attention={attention}
        defaultOpen={filtered && !pending && entry.total > 0}
        urlKey={entry.group}
        heading={3}
        lockId={deviceSection(device, `group.${entry.group}`)}
        testId="platform-fleet.group.vms"
      >
        {entry.count === 0 ? (
          <p className="text-sm text-gray-600" data-testid="platform-fleet.group.empty">
            {t(entry.group === 'ci' ? 'platform-fleet.group.ci.none' : 'platform-fleet.group.empty')}
          </p>
        ) : (
          <Overview
            limit={VM_FIRST}
            // the hub counts the group, also in the state of the filter
            total={pending ? null : entry.total}
            allTo={vmsPath(device)}
            filters={{ ...filters, group: entry.group }}
            testId={`platform-fleet.vms.${entry.group}`}
          >
            {pending ? (
              // the VMs of the filter before are no find of this one
              <p className="text-sm text-gray-600" role="status" data-testid="platform-fleet.group.pending">
                {t('platform-fleet.loading')}
              </p>
            ) : items.length === 0 ? (
              <p className="text-sm text-gray-600" data-testid="platform-fleet.group.none">
                {t('calm.list.none')}
              </p>
            ) : (
              <OverviewList<VmItem>
                items={items}
                getKey={vmKey}
                Row={VmRow}
                label={t(`platform-fleet.group.${entry.group}`)}
                limit={VM_FIRST}
                rowAttributes={vmAttributes}
                framed={false}
                testId={`platform-fleet.vms.${entry.group}.list`}
              />
            )}
          </Overview>
        )}
      </Disclosure>
    </div>
  );
}

const vmsPath = (device: string): string => `${FLEET}/${encodeURIComponent(device)}/vms`;

/** The list page of the organizations a device serves. */
const orgsPath = (device: string): string => `${FLEET}/${encodeURIComponent(device)}/orgs`;

const DEVICE_KEYS = ['state'];

/** The host values beside CPU, memory and disk (`hostValues`, 08-monitoring.md section 1.2): the free disk of the VM
 *  volume the runner reports, only while the sample names no disk (the volume shows once), and the macOS memory
 *  pressure and the host's swap as not measured – never a value of a VM in their place. */
function HostOnly({ device }: { readonly device: FleetDevice }) {
  const { t } = useI18n();
  const units = useUnits();
  const host = hostValues(device);
  return (
    <>
      {host.diskFreeBytes !== null && (
        <Metric label={t('platform-fleet.host.disk-free')} testId="platform-fleet.device.disk-free">
          {/* a figure of the runner's last heartbeat, not of the sample: old only while the device is offline */}
          <HostValue device={device} shown sampled={false}>
            {units.bytes(host.diskFreeBytes)}
          </HostValue>
        </Metric>
      )}
      <Metric label={t('platform-fleet.host.pressure')} testId="platform-fleet.device.pressure">
        <span className="text-gray-600" data-measured="false">
          {t('platform-fleet.host.not-measured')}
        </span>
      </Metric>
      <Metric label={t('platform-fleet.host.swap')} testId="platform-fleet.device.swap">
        <span className="text-gray-600" data-measured="false">
          {t('platform-fleet.host.not-measured')}
        </span>
      </Metric>
    </>
  );
}

/** MiB of the hub's capacity figures as bytes. */
const mibBytes = (mib: number): number => mib * 1024 * 1024;

/** The room for VMs on the host as the runner reports it and the hub judges it (CAPACITY-STATE): the RAM really free
 *  for VMs (a measurement) apart from the RAM promised to the VMs and the VMs waiting in the queue (reservations, not
 *  use). A runner before CAPACITY-STATE reports one figure instead of the measured free RAM: the room for new VMs
 *  already less its queue, shown under its own name and never as a measurement. Each figure only where the runner
 *  reports it; nothing at all for a runner that reports none. An offline device's figures are its last report, and
 *  the block says so. */
function VmRoom({ device }: { readonly device: FleetDevice }) {
  const { t } = useI18n();
  const units = useUnits();
  const headingId = useId();
  const figures = memoryFigures(device.capacity);
  const { measuredFree, roomFree } = figures;
  // FLEET-ASSIGNMENT: the device's fresh VM start queue, per kind and reason, beside its queued VMs (one place)
  const queue = device.vm_queue;
  if (
    measuredFree === null &&
    roomFree === null &&
    figures.promised === null &&
    figures.queued === null &&
    queue === null
  ) {
    return null;
  }
  const reasons = queue === null ? [] : Object.entries(queue.reasons);
  return (
    <section
      className="flex min-w-0 flex-col gap-2"
      aria-labelledby={headingId}
      data-testid="platform-fleet.device.room"
    >
      <h3 id={headingId} className="text-sm font-semibold">
        {t('platform-fleet.room.title')}
      </h3>
      {!device.online && (
        <p className="text-sm text-gray-700" data-testid="platform-fleet.device.room.offline">
          {t('platform-fleet.room.offline')}
        </p>
      )}
      <dl className="grid min-w-0 grid-cols-2 gap-2 sm:grid-cols-4">
        {measuredFree !== null && (
          <Metric label={t('platform-fleet.room.free')} testId="platform-fleet.device.room.free">
            <span data-kind="measured">{units.bytes(mibBytes(measuredFree))}</span>
          </Metric>
        )}
        {roomFree !== null && (
          // a runner before CAPACITY-STATE: its one figure is the room for new VMs already less its queue, no
          // measurement of the free RAM
          <Metric label={t('platform-fleet.room.left')} testId="platform-fleet.device.room.left">
            <span data-kind="room">{units.bytes(mibBytes(roomFree))}</span>
          </Metric>
        )}
        {figures.promised !== null && (
          <Metric label={t('platform-fleet.room.promised')} testId="platform-fleet.device.room.promised">
            <span data-kind="reserved">
              {t('platform-fleet.memory.value', {
                used: units.bytes(mibBytes(figures.promised.used)),
                total: units.bytes(mibBytes(figures.promised.max)),
              })}
            </span>
          </Metric>
        )}
        {(figures.queued !== null || queue !== null) && (
          <Metric label={t('platform-fleet.room.queued')} testId="platform-fleet.device.room.queued">
            {figures.queued !== null && (
              <span data-kind="reserved">
                {t('platform-fleet.room.queued.value', {
                  count: units.number(figures.queued.vms),
                  memory: units.bytes(mibBytes(figures.queued.memory)),
                })}
              </span>
            )}
            {/* FLEET-ASSIGNMENT: the starts waiting on the device for a VM per kind and why, from its fresh queue;
                absent while it reported none (never shown as zero) */}
            {queue !== null && (
              <span className="block text-xs text-gray-600" data-testid="platform-fleet.device.room.queued.kinds">
                {t('platform-fleet.room.queued.kinds', {
                  work: units.number(queue.waiting.work),
                  ci: units.number(queue.waiting.ci),
                  session: units.number(queue.waiting.session),
                })}
                {reasons.length > 0 &&
                  ` · ${t('platform-fleet.room.queued.reasons', {
                    reasons: reasons
                      .map(([reason, found]) => `${t(`platform-fleet.queue.reason.${reason}`)}: ${units.number(found)}`)
                      .join(', '),
                  })}`}
              </span>
            )}
            {/* the queue's two times as the hub sends them: since when its oldest start waits, and its report */}
            {queue !== null && queue.oldest_since !== null && (
              <span className="block text-xs text-gray-600" data-testid="platform-fleet.device.room.queued.oldest">
                {t('platform-fleet.room.queued.oldest')}{' '}
                <TimeLabel at={Date.parse(queue.oldest_since)} testId="platform-fleet.device.room.queued.oldest.time" />
              </span>
            )}
            {queue !== null && (
              <span className="block text-xs text-gray-600" data-testid="platform-fleet.device.room.queued.reported">
                {t('platform-fleet.room.queued.reported')}{' '}
                <TimeLabel
                  at={Date.parse(queue.reported_at)}
                  testId="platform-fleet.device.room.queued.reported.time"
                />
              </span>
            )}
          </Metric>
        )}
      </dl>
    </section>
  );
}

/** The values of a device (what its card showed) and the first VMs of its groups, those in the state `values` names
 *  (`set`, `reset`: the filter in the address). */
function DeviceDetail(
  props: Pick<DeviceItem, 'device' | 'name' | 'shown'> &
    Pick<ReturnType<typeof useUrlFilters>, 'values' | 'set' | 'reset'> & {
      readonly fleet: Fleet;
      readonly names: KnownNames;
      /** `fleet` answers the filter before, not yet the one in the address. */
      readonly pending: boolean;
    },
) {
  const { device, name, shown, fleet, names, values, set, reset, pending } = props;
  const { t } = useI18n();
  const units = useUnits();
  const startsText = useStartsText();
  const latest = device.latest;
  const groups = useMemo(() => groupsOf(fleet, device), [fleet, device]);
  const filtered = values.state !== '';
  const filters: FilterDef[] = [
    {
      key: 'state',
      label: t('platform-fleet.col.state'),
      options: VM_STATES.map((state) => ({ value: state, label: t(vmStateKey(state)) })),
    },
  ];
  return (
    <>
      {/* the VMs and the organizations the hub cut are listed only here: its notes stand above them, as above the
          devices of the landing page and of the full list */}
      <Truncated fleet={fleet} devices={false} />
      <section
        className="flex min-w-0 flex-col gap-3"
        data-testid="platform-fleet.device"
        data-device={device.device_id}
        data-kind={device.kind}
        data-online={String(device.online)}
      >
        <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
          <NameWithId name={name} id={device.device_id} testId="platform-fleet.device.id">
            <span className="text-sm text-gray-700">{t('platform-fleet.device.id')}</span>
          </NameWithId>
          <span className="rounded bg-gray-100 px-2 text-sm" data-testid="platform-fleet.device.kind">
            {t(`platform-fleet.kind.${device.kind}`)}
          </span>
          {/* the one state of the hub; its reasons stand in words below (`DeviceResources`) */}
          <StateOf status={device.status} device={device} testId="platform-fleet.device.status" />
          <Age item={device} testId="platform-fleet.device.age" />
        </div>
        {/* rule E-78: the features by which this runner device differs describe the device and are no state, so they
            stand below its name, apart from its one state, as in its row */}
        <FeaturesDiffer difference={device.feature_difference} testId="platform-fleet.device.features-differ" />
        {/* the hub's backlog of the device: no state either, so it stands with them */}
        <OperationsWaiting
          device={device.device_id}
          waiting={device.operations_waiting}
          testId="platform-fleet.device.operations-waiting"
        />
        <StorageWarning notice={device.storage_notice} detail testId="platform-fleet.device.storage" />
        {/* the details the overview leaves out: the reasons of the state, the load with what binds, CPU, memory and
            disk with their values and the time of the measurement, the hardware sizes, and their course over time */}
        <DeviceResources device={device} />
        <DeviceChartsSection device={device.device_id} />
        {/* the further values as a collapsible monitoring section with its lock, per device: the state and the
            resources above stay in sight; closed while the device is calm, open by itself while it needs attention */}
        <Disclosure
          summary={t('platform-fleet.device.values')}
          heading={2}
          attention={deviceNeedsAttention(device)}
          lockId={deviceSection(device.device_id, 'values')}
          aside={
            <Info topic={t('platform-fleet.device.values')} testId="platform-fleet.device.values.info">
              {t('platform-fleet.host.note')}
            </Info>
          }
          testId="platform-fleet.device.values"
        >
          <dl className="grid min-w-0 grid-cols-2 gap-2 sm:grid-cols-4">
            <Metric label={t('platform-fleet.col.active')} testId="platform-fleet.device.work">
              <ActiveWork device={device} starts={false} />
            </Metric>
            {/* a detail of the scheduling beside the work, apart from the state (08-monitoring.md section 1.2) */}
            {device.start_failures != null && (
              <Metric label={t('platform-fleet.starts.title')} testId="platform-fleet.device.starts.detail">
                <span className="[overflow-wrap:anywhere]">{startsText(device.start_failures)}</span>
              </Metric>
            )}
            <Metric label={t('platform-fleet.col.vms')} testId="platform-fleet.device.inventory">
              <VmTotal device={device} groups={false} />
            </Metric>
            {/* the whole label where the title shows it without the hardware it also writes (`shortLabel`) */}
            {shown.full !== undefined && (
              <Metric label={t('platform-fleet.label')} testId="platform-fleet.device.label">
                <span className="[overflow-wrap:anywhere]">{shown.full}</span>
              </Metric>
            )}
            {device.pause !== null && (
              <Metric label={t('platform-fleet.paused')} testId="platform-fleet.device.pause">
                <span className="flex min-w-0 flex-col">
                  <TimeLabel at={Date.parse(device.pause.at)} testId="platform-fleet.device.pause.time" />
                  <span className="[overflow-wrap:anywhere]" data-testid="platform-fleet.device.pause.reason">
                    {device.pause.reason}
                  </span>
                </span>
              </Metric>
            )}
            <Metric label={t('platform-fleet.version')} testId="platform-fleet.device.version">
              {device.agent_version}
            </Metric>
            <Metric label={t('platform-fleet.runner.version')} testId="platform-fleet.device.runner-version">
              <RunnerVersion version={device.runner_version} />
            </Metric>
            <Metric label={t('monitoring.uptime')} testId="platform-fleet.device.uptime">
              <HostValue device={device} shown={latest?.uptime_seconds != null}>
                {orNone(latest?.uptime_seconds ?? null, units.duration)}
              </HostValue>
            </Metric>
            <Metric label={t('platform-fleet.last-seen')} testId="platform-fleet.device.last-seen">
              {device.last_seen_at === null ? (
                t('platform-fleet.never-seen')
              ) : (
                <TimeLabel at={Date.parse(device.last_seen_at)} testId="platform-fleet.device.last-seen.time" />
              )}
            </Metric>
            <HostOnly device={device} />
            <Network item={device} host={device} testId="platform-fleet.device.network" />
            <Metric
              label={t(device.owner_org === null ? 'platform-fleet.orgs' : 'platform-fleet.owner')}
              testId="platform-fleet.device.orgs"
            >
              {device.owner_org !== null ? (
                <OrgLabel fleet={fleet} names={names} org={device.owner_org} />
              ) : device.org_ids.length === 0 ? (
                t('platform-fleet.orgs.none')
              ) : (
                <Overview
                  total={device.orgs_total ?? null}
                  more={device.org_ids_truncated === true || device.org_ids.length > OVERVIEW_LIMIT}
                  allTo={orgsPath(device.device_id)}
                  testId="platform-fleet.device.orgs-list"
                >
                  <span className="flex min-w-0 flex-col">
                    {device.org_ids.slice(0, OVERVIEW_LIMIT).map((org) => (
                      <OrgLabel key={org} fleet={fleet} names={names} org={org} />
                    ))}
                  </span>
                </Overview>
              )}
            </Metric>
          </dl>
          <VmRoom device={device} />
          <Goldens goldens={device.goldens} />
        </Disclosure>
      </section>
      {/* scheduling, apart from the host values above (08-monitoring.md sections 1.2 and 4.3) */}
      <DeviceWorkStarts device={device} />

      <h2 className="font-semibold">{t('platform-fleet.vms')}</h2>
      {/* the page reads the first VMs of each group alone, so the search over all of them is on their list page: its link
          stands beside the filter, since a line of its own made the page higher than ADR-796 C2 allows */}
      <div className="flex min-w-0 flex-wrap items-end gap-x-4 gap-y-2" data-testid="platform-fleet.vms.tools">
        <FilterBar
          filters={filters}
          values={values}
          onChange={set}
          onReset={reset}
          testId="platform-fleet.vms.filter"
        />
        <Link
          className={LINK}
          to={addressWith(vmsPath(device.device_id), { state: values.state! })}
          data-testid="platform-fleet.vms.search-all"
        >
          {t('platform-fleet.vms.search')}
        </Link>
      </div>
      {/* from `lg` the closed groups stand two by two and an opened one takes the whole width below its row, in the order
          of the hub (no dense packing: the order on screen is the order of reading); one below the other the closed
          groups made the page higher than ADR-796 C2 allows */}
      <div className="grid min-w-0 gap-2 lg:grid-cols-2 lg:items-start" data-testid="platform-fleet.groups">
        {groups.map((entry) => (
          <Group
            key={entry.group}
            device={device.device_id}
            entry={entry}
            filtered={filtered}
            filters={values}
            fleet={fleet}
            names={names}
            pending={pending}
          />
        ))}
      </div>
    </>
  );
}

// --- retiring a device (ADR-1006 C9) ---

/** The refusals of the retirement the page says in a sentence of its own; any other code reads "could not". */
const RETIRE_ERRORS: readonly string[] = ['forbidden', 'not_found', 'device_online', 'request_invalid'];

/** The sentence of a refusal of the retirement, its code on request. */
function RetireError({ code }: { readonly code: string }) {
  const { t } = useI18n();
  return (
    <>
      <span>{t(`platform-fleet.retire.error.${RETIRE_ERRORS.includes(code) ? code : 'other'}`)}</span>
      <Disclosure summary={t('platform-fleet.failed.detail')} inline testId="platform-fleet.retire.error.detail">
        <code className="text-sm">{code}</code>
      </Disclosure>
    </>
  );
}

/** The confirmation of the retirement (the shared confirmation dialog, `ActionDialog`): what happens, what stays owed
 *  for this kind of device, the reason and the box "I understand"; only both enable "Retire for good". After the hub's
 *  answer the page goes to the landing page, which shows what is owed once; a refusal is a sentence with its code on
 *  request. */
function RetireDialog(props: { readonly device: FleetDevice; readonly name: string; readonly onClose: () => void }) {
  const { device, name, onClose } = props;
  const { t } = useI18n();
  const { app } = useAppEnv();
  const navigate = useNavigate();
  const reasonId = useId();
  const [reason, setReason] = useState('');
  const [understood, setUnderstood] = useState(false);
  // the hub's answer of this confirmation, handed to the landing page with the navigation
  const answer = useRef<Retired | null>(null);
  const valid = retireReasonValid(reason);
  return (
    <ActionDialog
      title={t('platform-fleet.retire.title', { name })}
      testId="platform-fleet.retire.dialog"
      confirmLabel={t('platform-fleet.retire.confirm')}
      danger
      ready={valid && understood}
      run={async () => {
        answer.current = await retireDevice(app.client, device.device_id, reason);
      }}
      onDone={() => void navigate(FLEET, { state: { retired: { name, result: answer.current } } })}
      onClose={onClose}
      errorText={(code) => <RetireError code={code} />}
    >
      <p>{t('platform-fleet.retire.what')}</p>
      <p data-testid="platform-fleet.retire.owed">
        {t(device.kind === 'platform' ? 'platform-fleet.retire.owed.platform' : 'platform-fleet.retire.owed.org')}
      </p>
      <label htmlFor={reasonId} className="flex flex-col gap-1">
        <span>{t('platform-fleet.retire.reason')}</span>
        <input
          id={reasonId}
          className="min-h-11 rounded border border-gray-300 px-2"
          value={reason}
          aria-invalid={reason !== '' && !valid}
          onChange={(event) => setReason(event.target.value)}
          data-testid="platform-fleet.retire.reason"
        />
      </label>
      {reason !== '' && !valid && (
        <p className="text-sm text-red-800" data-testid="platform-fleet.retire.reason.invalid">
          {t('platform-fleet.retire.reason.invalid')}
        </p>
      )}
      <label className="flex min-h-11 items-center gap-2">
        <input
          type="checkbox"
          checked={understood}
          onChange={(event) => setUnderstood(event.target.checked)}
          data-testid="platform-fleet.retire.understood"
        />
        <span>{t('platform-fleet.retire.understood')}</span>
      </label>
    </ActionDialog>
  );
}

/** The one place of the retirement: at the end of the device's page, apart from every harmless control (§12.3c C13);
 *  disabled with its reason for an online device. */
function RetireSection({ device, name }: { readonly device: FleetDevice; readonly name: string }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const hintId = useId();
  return (
    <section
      className="flex min-w-0 flex-col gap-2 border-t border-gray-200 pt-4"
      aria-labelledby={`${hintId}-title`}
      data-testid="platform-fleet.retire"
    >
      <h2 id={`${hintId}-title`} className="font-semibold text-red-800">
        {t('platform-fleet.retire.heading')}
      </h2>
      <p className="text-sm text-gray-700">{t('platform-fleet.retire.intro')}</p>
      {device.online && (
        <p id={hintId} className="text-sm text-gray-700" data-testid="platform-fleet.retire.online">
          {t('platform-fleet.retire.online')}
        </p>
      )}
      <button
        type="button"
        className={`${DANGER} self-start`}
        disabled={device.online}
        {...(device.online && { 'aria-describedby': hintId })}
        onClick={() => setOpen(true)}
        data-testid="platform-fleet.retire.open"
      >
        {t('platform-fleet.retire.open')}
      </button>
      {open && <RetireDialog device={device} name={name} onClose={() => setOpen(false)} />}
    </section>
  );
}

/** The retirement is offered while the hub has its feature on and the verified platform log grants `operator`. */
function useRetireAllowed(): boolean {
  const { app } = useAppEnv();
  const on = useStore((state) => featureOn(state.config.config, DEVICE_RETIREMENT), app.store);
  const operator = usePlatformOperator();
  return on && operator;
}

export function PlatformFleetDeviceScreen() {
  const { t } = useI18n();
  // the route names the device
  const { device: id } = useParams() as { device: string };
  const { values, set, reset } = useUrlFilters(DEVICE_KEYS);
  // a state the hub has no VM in is no filter it takes
  const state = VM_STATES.find((known) => known === values.state) ?? '';
  const target = deviceTarget(id, state, VM_FIRST);
  const read = useFleetPage(target);
  // what the page showed of another device is no answer for this one
  const holds = read.asked === target || read.fleet?.devices[0]?.device_id === id;
  const page = holds ? read : { ...read, fleet: null };
  const items = useDeviceItems(page.fleet?.devices ?? NO_DEVICES, page.names);
  const retire = useRetireAllowed();
  if (page.admin !== true) return <Gate admin={page.admin} />;
  const found = items.find((item) => item.device.device_id === id) ?? null;
  const back: ReactNode = (
    <Link
      className="inline-flex min-h-11 items-center gap-1 self-start text-sm text-blue-800 underline"
      to={FLEET}
      data-testid="platform-fleet.back"
    >
      <span aria-hidden="true">←</span>
      {t('platform-fleet.title')}
    </Link>
  );
  return (
    <main className={MAIN} data-testid="platform-fleet.device.screen">
      <header className="flex flex-col gap-1">
        {back}
        <h1
          className="text-[26px] leading-8 font-bold [overflow-wrap:anywhere] tracking-tight"
          data-testid="platform-fleet.device.title"
        >
          {found === null ? t('platform-fleet.device.title') : found.name}
        </h1>
      </header>
      <Status page={page} />
      {page.fleet !== null && found === null && (
        <p className="text-gray-700" data-testid="platform-fleet.device.gone">
          {t('platform-fleet.device.gone')}
        </p>
      )}
      {page.fleet !== null && found !== null && (
        <DeviceDetail
          device={found.device}
          name={found.name}
          shown={found.shown}
          fleet={page.fleet}
          names={page.names}
          values={{ state }}
          set={set}
          reset={reset}
          pending={read.asked !== target}
        />
      )}
      {page.fleet !== null && found !== null && retire && <RetireSection device={found.device} name={found.name} />}
    </main>
  );
}

// --- the VMs of one device ---

const vmRowKey = (row: FleetVmRow): string => row.vm.vm_id;

/** Every VM of one device, or of one of its groups (`?group=`, `?state=`): the hub filters, orders and pages them, by
 *  kind or the most of its memory in use first (`?sort=memory`; an older hub knows no order, and then none is offered);
 *  the search matches the rows read so far and reads on (module comment). */
export function PlatformFleetVmsScreen() {
  const { device } = useParams() as { device: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { admin, orgs, names } = useFleetAccess();
  const [group] = useQueryParam('group');
  const [state] = useQueryParam('state');
  const sort: FleetVmSort = useQueryParam(SORT_KEY)[0] === 'memory' ? 'memory' : 'kind';
  const [offered, setOffered] = useState(false);
  const [turn, setTurn] = useState(0);
  const read = useCallback(
    async (before: string | null) => {
      const filter: FleetVmFilter = { device, group, state };
      const page = await readFleetVms(app.client, filter, before, sort);
      setOffered(page.viewed === true);
      return page;
    },
    [app, device, group, state, sort],
  );
  const sorts = useMemo(
    () =>
      (['kind', 'memory'] as const).map((id): SortDef<VmItem> => ({
        id,
        label: t(`platform-fleet.vms.sort.${id}`),
        compare: asGiven,
      })),
    [t],
  );
  const list = usePagedList(useBuiltRead(read), vmRowKey, turn, admin === true);
  useFreshReload(app.store, () => setTurn((value) => value + 1), POLL_MS);
  useFleetPulse(() => setTurn((value) => value + 1));
  const { rows, code } = list;
  const items = useMemo(
    () => (rows ?? []).map((row): VmItem => ({ vm: row.vm, fleet: row.source, names })),
    [rows, names],
  );
  const text = useCallback((item: VmItem) => vmText(item, t), [t]);
  const failure = { answer: rows, error: code, reload: () => setTurn((value) => value + 1) };
  const filters = useMemo(
    (): readonly FilterDef[] => [
      {
        key: 'group',
        label: t('platform-fleet.vms.group'),
        options: GROUPS.map((value) => ({ value, label: t(`platform-fleet.group.${value}`) })),
      },
      {
        key: 'state',
        label: t('platform-fleet.col.state'),
        options: VM_STATES.map((value) => ({ value, label: t(vmStateKey(value)) })),
      },
    ],
    [t],
  );
  if (admin !== true) return <Gate admin={admin} />;
  return (
    <FullListPage<VmItem>
      title={t('platform-fleet.vms')}
      back={{
        to: `${FLEET}/${encodeURIComponent(device)}`,
        label: names.devices.get(device) ?? t('platform-fleet.device.title'),
      }}
      listId="platform.fleet.vms"
      intro={
        <>
          {orgs.map((org) => (
            <NameSource key={org} org={org} label={false} />
          ))}
          <StaleFailure
            read={failure}
            failed="platform-fleet.vms.failed"
            loading="platform-fleet.loading"
            testId="platform-fleet.vms"
          />
        </>
      }
      searchLabel={t('platform-fleet.vms.search')}
      text={text}
      filters={filters}
      {...(offered && { sorts })}
      sortStays
      items={items}
      getKey={vmKey}
      Row={VmRow}
      same={sameVm}
      rowAttributes={vmAttributes}
      ready={rows !== null}
      empty={
        rows === null ? (
          <ReadState
            read={failure}
            failed="platform-fleet.vms.failed"
            loading="platform-fleet.loading"
            testId="platform-fleet.vms"
          />
        ) : (
          <p className="text-gray-600" data-testid="platform-fleet.vms.none">
            {t('platform-fleet.group.empty')}
          </p>
        )
      }
      hasMore={list.paging.hasMore}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="platform-fleet.vms.all"
    />
  );
}

// --- the organizations of one device ---

interface OrgItem {
  readonly org: FleetOrg;
  readonly names: KnownNames;
}

const orgItemKey = (item: OrgItem): string => item.org.org_id;
const sameOrgItem = (one: OrgItem, two: OrgItem): boolean =>
  one.org.org_id === two.org.org_id && one.names === two.names;
const fleetOrgKey = (org: FleetOrg): string => org.org_id;

function OrgRow({ item }: { readonly item: OrgItem }) {
  return (
    <span className="block min-w-0 p-3 [overflow-wrap:anywhere]" data-testid="platform-fleet.org-row">
      <OrgLabel fleet={{ orgs: [item.org] }} names={item.names} org={item.org.org_id} />
    </span>
  );
}

/** Every organization one device serves, read from the hub page by page in its order of time; the search matches the
 *  names this admin reads and the IDs, which the hub does not compare. */
export function PlatformFleetOrgsScreen() {
  const { device } = useParams() as { device: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { admin, orgs, names } = useFleetAccess();
  const { view, took, controls } = useHubView<OrgItem>(false, undefined, OLDEST);
  const read = useCallback(
    (before: string | null) => readFleetOrgs(app.client, device, before, view).then(took),
    [app, device, view, took],
  );
  const [turn, setTurn] = useState(0);
  const list = usePagedList(useBuiltRead(read), fleetOrgKey, turn, admin === true);
  useFreshReload(app.store, () => setTurn((value) => value + 1), POLL_MS);
  const { rows, code } = list;
  const items = useMemo(() => (rows ?? []).map((org): OrgItem => ({ org, names })), [rows, names]);
  const text = useCallback(
    (item: OrgItem) => {
      const name = orgName({ orgs: [item.org] }, names, item.org.org_id);
      const words = name.kind === 'named' ? name.name : name.kind === 'private-of' ? name.member : '';
      return `${words} ${item.org.org_id}`;
    },
    [names],
  );
  const failure = { answer: rows, error: code, reload: () => setTurn((value) => value + 1) };
  if (admin !== true) return <Gate admin={admin} />;
  return (
    <FullListPage<OrgItem>
      title={t('platform-fleet.orgs')}
      back={{
        to: `${FLEET}/${encodeURIComponent(device)}`,
        label: names.devices.get(device) ?? t('platform-fleet.device.title'),
      }}
      listId="platform.fleet.orgs"
      intro={
        <>
          {orgs.map((org) => (
            <NameSource key={org} org={org} label={false} />
          ))}
          <StaleFailure
            read={failure}
            failed="platform-fleet.orgs.failed"
            loading="platform-fleet.loading"
            testId="platform-fleet.orgs"
          />
        </>
      }
      searchLabel={t('platform-fleet.orgs.search')}
      text={text}
      {...(controls.sorts !== undefined && { sorts: controls.sorts })}
      sortStays
      items={items}
      getKey={orgItemKey}
      Row={OrgRow}
      same={sameOrgItem}
      ready={rows !== null}
      empty={
        rows === null ? (
          <ReadState
            read={failure}
            failed="platform-fleet.orgs.failed"
            loading="platform-fleet.loading"
            testId="platform-fleet.orgs"
          />
        ) : (
          <p className="text-gray-600" data-testid="platform-fleet.orgs.none">
            {t('platform-fleet.orgs.none')}
          </p>
        )
      }
      hasMore={list.paging.hasMore}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="platform-fleet.orgs.all"
    />
  );
}
