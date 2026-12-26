// The platform overview of every device and VM (06-web.md section 7.6, right platform:admin; 03-api.md section 4.11,
// 08-monitoring.md section 6.2), as a calm page with its sub-pages (ADR-796):
//
// - `/platform/fleet` (`PlatformFleetScreen`), the landing page in the prototype's layout ("Fleet"): the card of tiles -
//   devices, online (with the paused ones), active sessions (with the active VMs), every VM (the inventory, with
//   reserve, stopped and set aside), the test VMs and the devices with low capacity -, the filter card (search, sort
//   incl. "most VMs", state, kind, needs attention; each applies on change to the rows the page has) and the card table
//   of the devices: the live values first (name, state as the ring with its word, capacity, CPU, last seen), then the
//   active work, every VM with its groups in neutral words and the notice of the host, then the hardware in columns of
//   their own (type, model, chip and variant of the hardware name, the logical CPUs, the installed RAM and the size of
//   the VM volume), ordered by a click on a head; the table scrolls sideways inside its card from `md` on, so the name
//   is never cut; a phone shows the first `PHONE_ROWS` rows as cards with a "Hardware" disclosure, at most ten rows
//   from `md` on, with "Show all {n}"; a line "Total" below holds the hub's sums of the logical CPUs and the installed
//   RAM of the listed devices (`hardware_total`). While the hub has the switch `fleet_device_hardware`
//   on (FLEET-HARDWARE), the column "RAM" shows the physical RAM of the host in use (`mem_share`, `mem_used_bytes` of
//   `mem_limit_bytes` of its newest sample) in place of "Capacity", the VM budget; the column "Disk" after "CPU" shows
//   the share of the volume the VMs write to (`disk_share`) and the hub's free space (`disk_free_bytes`), both ordered
//   by a click; the total line adds the hub's free space of the disks of their size; a device without a value shows a
//   dash;
// - `/platform/fleet/all` (`PlatformFleetAllScreen`), every device with search, order and filters, its hardware in a
//   line of its row;
// - `/platform/fleet/:device` (`PlatformFleetDeviceScreen`), one device: its values (kind, state, reachability,
//   version, uptime, last contact, CPU and memory as used / present, disk, network, the organizations it serves) and
//   its VMs in the hub's six groups – agent VMs, reserve (pool), work VMs, CI VMs, stopped and set aside
//   (`runner.vm_broken`) –, each group closed unless it needs attention, with a search and a filter by state. Each VM
//   shows its state in words, size (vCPU / RAM / disk), actual CPU and memory, uptime, organization and workgroup,
//   its sessions or, for a work VM, its session.
//
// A device whose runner the hub judged below the minimum runner version (KONZEPT E-89, ADR-1299, `runner_version`) is
// marked "Outdated" ("Veraltet") beside its presence on every page, with its running and its minimum version, or
// "unknown" where its runner reported none of the form - also while it is online; the hub gives it no new work. The
// page of one device names the runner version of every device. The client compares no numbers: the state is the hub's.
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
// a page is visible; values the hub marks stale (`stale_at`) are greyed with their age, counted every second in their
// own cells. The groups and their counts, every share (CPU, memory, disk), the network rates and the summary are the
// hub's (`core/platform/fleet.ts`).
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/platform-fleet';
import '../../../core/i18n/lazy/vm-memory';
import { type ReactNode, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import { SEARCH_KEY, searchMatches } from '../../../core/calm/query';
import { freshness, netRates } from '../../../core/monitoring/overview';
import { actionErrorCode } from '../../../core/org/batch';
import { DEVICE_PROFILE, memoryFigures } from '../../../core/org/devices';
import type { MeetsMinimum } from '../../../core/org/runner-version';
import {
  type CiPull,
  ciPullKey,
  decertifyCommand,
  DEVICE_RETIREMENT,
  FLEET_DEVICE_HARDWARE,
  type Fleet,
  type FleetDevice,
  type FleetVm,
  GROUPS,
  groupsOf,
  type HardwareTotal,
  type KnownNames,
  orgName,
  readFleet,
  readRetired,
  type Retired,
  retireDevice,
  retireReasonValid,
  runnerOutdated,
  type VmGroupEntry,
} from '../../../core/platform/fleet';
import { selectKnownNames } from '../../../core/platform/fleet-names';
import {
  type DeviceName as ShownName,
  deviceNames,
  DEVICE_SORTS,
  deviceNeedsAttention,
  deviceOrder,
  type DeviceSort,
  fleetCounts,
  groupNeedsAttention,
  type Hardware,
  hardwareHint,
  hardwareOf,
  hardwareTotals,
  type HardwareTotals,
  hostValues,
  NUMERIC_SORTS,
  vmCount,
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
import { Card } from '../../calm/Card';
import { Meter } from '../../calm/Meter';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { type Column, ResponsiveTable, ROW_HIT, type TableFooter, type TableSort } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import { type Tone, TONE_TEXT } from '../../calm/tone';
import { UsageBar } from '../../calm/UsageBar';
import { useUrlFilters } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { type RowProps, WindowedList } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { CapacityBadge } from '../devices/CapacityBadge';
import { wholeGib } from '../devices/Capacity';
import { LoadFigure } from '../devices/LoadFigure';
import { RunnerBelow } from '../devices/RunnerBelow';
import { StartFailing } from '../devices/StartFailing';
import { NotAvailable } from '../errors/pages';
import { ActionDialog, BUTTON, DANGER } from '../members/ActionDialog';
import { MemoryBadge, MemoryInside } from '../monitoring/memory';
import { useSecond } from '../monitoring/clock';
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

/** The overview is read again this often while the page is visible (the runners sample every 15 s). */
export const POLL_MS = 15_000;

/** The VMs of one group shown at first – few, so a device whose groups need attention still fits the height of a
 *  calm page (ADR-796) –, added per move, and the most rendered (ADR-086 section 1). */
export const VM_FIRST = 3;
export const VM_PAGE = 10;
export const VM_MAX_ROWS = 100;

const NAME_KINDS = [...PROFILE_KINDS, DEVICE_PROFILE];
const MAIN = PAGE;
const LINK = 'inline-flex min-h-11 min-w-0 items-center font-medium text-blue-800 underline [overflow-wrap:anywhere]';
const FLEET = '/platform/fleet';

/** Verifies the log of one of the admin's orgs, reads its names once and labels its devices once by their host names
 *  (`device-names.ts`, ADR-3033; a lazy chunk as in the shell, a failure is tried at the next open) (renders nothing). */
function NameSource({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  useEffect(() => {
    if (!verified) {
      app.tasks.refreshLog(org).catch(() => false);
      return;
    }
    pullOnce(app.tasks, org, org, { kinds: NAME_KINDS }).catch(() => 0);
    void import('../../../core/org/device-names')
      .then((names) => names.labelUnnamedDevicesOnce(app.tasks, org))
      .catch(() => null);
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

/** What every page of the overview reads: the admin right (null while the platform log is not verified yet), the
 *  overview and the names the admin's client knows. */
function useFleetPage() {
  const { app } = useAppEnv();
  const admin = usePlatformAdmin();
  // the platform log is verified by the log job of an org; a fresh session may not have run it yet
  const activeOrg = useStore((state) => state.session.activeOrg, app.store);
  useEffect(() => {
    if (admin === null && activeOrg !== null) app.tasks.refreshLog(activeOrg).catch(() => false);
  }, [app, admin, activeOrg]);
  const loaded = useFleet(admin === true);
  const known = useKnownNames();
  return { admin, ...loaded, ...known };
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

/** What stands above the content of every page: the names being read, the "live" mark, a failed read (the sentence;
 *  its code is a detail on request) and, until the first read, "Loading". */
function Status({ page }: { readonly page: FleetPage }) {
  const { t } = useI18n();
  const { fleet, code } = page;
  return (
    <>
      {page.orgs.map((org) => (
        <NameSource key={org} org={org} />
      ))}
      <p className="text-xs text-gray-600" data-testid="platform-fleet.live">
        {t('platform-fleet.live', { seconds: String(POLL_MS / 1000) })}
      </p>
      {code !== null && (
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
      )}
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
function OrgLabel(props: { readonly fleet: Fleet; readonly names: KnownNames; readonly org: string }) {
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

/** A share of the host as a bar, a dash where the hub gives none. One colour: the page has no level of its own (rule
 *  E-58) – what is tight the hub says with `capacity_low`, shown as the notice of the device. A share of a sample that
 *  is no longer current is greyed as the last report (`HostValue`). */
function ShareBar({
  device,
  share,
  label,
  testId,
}: {
  readonly device: FleetDevice;
  readonly share: number | null;
  readonly label: string;
  readonly testId: string;
}) {
  if (share === null) return <span data-testid={testId}>–</span>;
  return (
    <HostValue device={device} shown>
      <UsageBar share={share} label={label} tone="neutral" testId={testId} />
    </HostValue>
  );
}

/** A value of the host that may no longer be current (08-monitoring.md section 1.2, "Missing data"): greyed with the
 *  words "last report" while the device is offline or, for a value of its sample (`sampled`), while the sample is past
 *  the hub's `stale_at` (§6) – never an older value shown as current. Nothing is added to a value the device never
 *  reported (`shown` false: a dash stays a dash). The only part of a row that counts the second. */
function HostValue(props: {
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

const DEVICE_STATES: readonly string[] = ['pending_certification', 'active', 'decertified'];

/** KONZEPT E-89: "Outdated" for a device whose runner the hub judged below the minimum runner version, with the
 *  running and the minimum version in words - the one badge of the device card (`devices/RunnerBelow.tsx`); nothing
 *  for any other device. */
function RunnerOutdated({ device }: { readonly device: FleetDevice }) {
  return <RunnerBelow version={device.runner_version} testId="platform-fleet.device.outdated" />;
}

/** The runner version of a device that is not outdated, in words (the page of one device): the running and the minimum
 *  version of a device that meets the minimum, "not known" when the hub sent none. An outdated device shows both
 *  numbers once, in its badge (`RunnerOutdated`), so the page renders no value for it (06-web.md section 12.3b). */
function RunnerVersion({ version }: { readonly version: MeetsMinimum | null }) {
  const { t } = useI18n();
  if (version === null) return <>{t('platform-fleet.runner.version.not-reported')}</>;
  return (
    <>
      {t('platform-fleet.runner.version.value', {
        running: String(version.running),
        expected: String(version.expected),
      })}
    </>
  );
}

/** The runner version the value "Runner version" names: one that meets the minimum, null when the hub sent none;
 *  undefined for an outdated device, whose badge names its versions (`RunnerOutdated`). */
const versionValue = (device: FleetDevice): MeetsMinimum | null | undefined => {
  const found = device.runner_version;
  return found === null || found.state === 'ok' ? found : undefined;
};

/** The state of a device in words: online or offline, paused for new sessions (beside its presence: a paused device
 *  still runs what it has), outdated (its runner is below the minimum runner version) and – unless it is active – its
 *  certification state. */
function DeviceState({ device }: { readonly device: FleetDevice }) {
  const { t } = useI18n();
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-4">
      <StateLabel
        label={t(device.online ? 'platform-fleet.online' : 'platform-fleet.offline')}
        tone={device.online ? 'good' : 'bad'}
        testId="platform-fleet.device.online"
      />
      {device.pause !== null && (
        <StateLabel label={t('platform-fleet.paused')} tone="warn" testId="platform-fleet.device.paused" />
      )}
      <RunnerOutdated device={device} />
      {/* rule E-78 point 6: its starts keep failing, the hub places no new session there - the device card's badge */}
      <StartFailing failures={device.start_failures} testId="platform-fleet.device.start-failing" />
      {device.state !== 'active' && (
        <StateLabel
          label={t(
            DEVICE_STATES.includes(device.state)
              ? `platform-fleet.state.${device.state}`
              : 'platform-fleet.state.other',
          )}
          tone="warn"
          testId="platform-fleet.device.state"
        />
      )}
    </span>
  );
}

/** What is wrong with the host of a device, in words: its hub cannot reach it, its capacity is low. Nothing for a
 *  device without either, so its card on a phone has no line "Notice" with nothing beside it. A VM set aside is no
 *  notice of its device (08-monitoring.md section 1.2): the row counts it among its VMs in neutral words (`VmTotal`). */
function DeviceWarnings({ device }: { readonly device: FleetDevice }) {
  const { t } = useI18n();
  const reachable = device.latest?.reachable ?? null;
  if (reachable !== false && !device.capacity_low) return null;
  return (
    <span
      className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm"
      data-testid="platform-fleet.device.warnings"
    >
      {reachable === false && (
        // a value of the sample: red while current, greyed as the last report once the sample is old
        <span data-testid="platform-fleet.device.unreachable">
          <HostValue device={device} shown current="text-red-800">
            {t('monitoring.unreachable')}
          </HostValue>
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
    </span>
  );
}

/** Where the values of the device lists come from (08-monitoring.md section 1.2): the state, notice and bars of a row
 *  are its host's, measured by its runner; a VM's own values are on the page of its device. */
function HostSource() {
  const { t } = useI18n();
  return (
    <p className="text-sm text-gray-700" data-testid="platform-fleet.devices.source">
      {t('platform-fleet.devices.source')}
    </p>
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
  /** The parts of the hardware name (`hardwareOf`), null for a name that is not of a Mac's form or none. */
  readonly hardware: Hardware | null;
  /** A hardware name that is not of a Mac's form, whole, where the shown name does not already say it: it stands in
   *  the column of the model, so no reported name is lost; null otherwise. */
  readonly rawHardware: string | null;
  /** The figures of the hardware (`hardwareTotals`). */
  readonly totals: HardwareTotals;
}

const deviceKey = (item: DeviceItem): string => item.device.device_id;
const devicePath = (device: FleetDevice): string => `${FLEET}/${encodeURIComponent(device.device_id)}`;
const deviceAttributes = (item: DeviceItem) => ({
  'data-testid': 'platform-fleet.device',
  'data-device': item.device.device_id,
  'data-kind': item.device.kind,
  'data-online': String(item.device.online),
  'data-paused': String(item.device.pause !== null),
  'data-outdated': String(runnerOutdated(item.device) !== null),
});

/** The devices of the overview with their shown names: computed over every listed device, so the same device reads the
 *  same on every page, and again whenever a label the admin's client decrypts changes. */
function useDeviceItems(fleet: Fleet | null, names: KnownNames): readonly DeviceItem[] {
  const { t } = useI18n();
  const units = useUnits();
  return useMemo(() => {
    const devices = fleet?.devices ?? [];
    const all = deviceNames(devices, names.devices);
    return devices.map((device) => {
      const shown = all.get(device.device_id)!;
      const base = shown.base ?? t('platform-fleet.device.unnamed');
      const name =
        shown.number === null
          ? base
          : t('platform-fleet.device.name-number', { name: base, number: units.number(shown.number) });
      // a hardware name that is only the host name (ADR-3033) is no hardware: the name stands once
      const hardware = hardwareOf(hardwareHint(device));
      const hint = hardwareHint(device)?.trim() ?? '';
      const rawHardware = hardware === null && hint !== '' && shown.source !== 'hint' ? hint : null;
      return { device, name, shown, hardware, rawHardware, totals: hardwareTotals(device) };
    });
  }, [fleet, names, t, units]);
}

/** The name of a device as the way to its page, in the plain look of a table's title (the copy control of its ID is
 *  the row menu's "Copy ID"). A label shown without the hardware it also writes (`shortLabel`) keeps its whole text as
 *  the link's title. */
function DeviceName({ item }: { readonly item: DeviceItem }) {
  const { full } = item.shown;
  return (
    <span data-testid="platform-fleet.device.name">
      <Link
        className={ROW_HIT}
        to={devicePath(item.device)}
        data-testid="platform-fleet.device.link"
        data-source={item.shown.source}
        {...(item.shown.number !== null && { 'data-number': item.shown.number })}
        {...(full !== undefined && { title: full })}
      >
        {item.name}
      </Link>
    </span>
  );
}

/** The CPU of a device in percent: the newest sample of its host (`cpu_share`), else the CPU use of the hub's load
 *  measurement (`load.cpu_pct`); null where the hub has neither. */
const cpuPercent = (device: FleetDevice): number | null =>
  device.cpu_share !== null ? Math.round(device.cpu_share * 100) : (device.load?.cpu_pct ?? null);

/** FLEET-HARDWARE: the physical RAM of the host - the hub's share of its newest sample (`mem_share`) as the bar, the RAM
 *  in use of the RAM installed (`mem_used_bytes` of `mem_limit_bytes`, measured on the host as macOS counts it, ADR-953)
 *  below it; a dash where the hub gives no share (no sample, no size). Never the VM budget of the scheduler. Greyed as
 *  the last report while the device is offline or its sample is old (`HostValue`), never an old value as current. */
function RamUse({ item }: { readonly item: DeviceItem }) {
  const { t } = useI18n();
  const units = useUnits();
  const latest = item.device.latest;
  const used = latest?.mem_used_bytes ?? null;
  const total = latest?.mem_limit_bytes ?? null;
  const part = latest?.mem_share ?? null;
  if (part === null || used === null || total === null) return <span data-testid="platform-fleet.device.ram">–</span>;
  return (
    <span data-testid="platform-fleet.device.ram">
      <HostValue device={item.device} shown>
        <span className="flex min-w-0 flex-col">
          <Meter
            value={Math.round(part * 100)}
            max={100}
            label={t('platform-fleet.bar.memory', { name: item.name })}
            testId="platform-fleet.device.ram.bar"
          />
          <span className="text-xs" data-testid="platform-fleet.device.ram.value">
            {t('platform-fleet.ram.value', { used: units.bytes(used), total: units.bytes(total) })}
          </span>
        </span>
      </HostValue>
    </span>
  );
}

/** FLEET-HARDWARE: the volume the VMs write to - the hub's share of the newest sample (`disk_share`) as the bar and the
 *  hub's free space (`disk_free_bytes`) below it, the size in the bar's title; a dash where the hub gives neither (no
 *  sample, a size of zero), never a full disk it did not measure. Greyed as the last report like the RAM (`RamUse`). */
function DiskUse({ item }: { readonly item: DeviceItem }) {
  const { t } = useI18n();
  const units = useUnits();
  const { device } = item;
  const part = device.latest?.disk_share ?? null;
  const free = device.disk_free_bytes;
  const total = device.latest?.disk_limit_bytes ?? null;
  if (part === null || free === null || total === null) return <span data-testid="platform-fleet.device.disk">–</span>;
  return (
    <span
      title={t('platform-fleet.total.disk', { free: units.bytes(free), total: units.bytes(total) })}
      data-testid="platform-fleet.device.disk"
    >
      <HostValue device={device} shown>
        <span className="flex min-w-0 flex-col">
          <Meter
            value={Math.round(part * 100)}
            max={100}
            label={t('platform-fleet.bar.disk', { name: item.name })}
            testId="platform-fleet.device.disk.bar"
          />
          <span className="text-xs" data-testid="platform-fleet.device.disk.free">
            {t('platform-fleet.disk.free', { free: units.bytes(free) })}
          </span>
        </span>
      </HostValue>
    </span>
  );
}

/** The CPU of a device in the landing table (`cpuPercent`): a dash where the hub has none; greyed as the last report
 *  while the device is offline or, for the share of its sample (`cpu_share`), while that sample is old (`HostValue`). */
function CpuUse({ item }: { readonly item: DeviceItem }) {
  const { t } = useI18n();
  const percent = cpuPercent(item.device);
  if (percent === null) return <span data-testid="platform-fleet.device.cpu">–</span>;
  return (
    <HostValue device={item.device} shown sampled={item.device.cpu_share !== null}>
      <Meter
        value={percent}
        max={100}
        label={t('platform-fleet.bar.cpu', { name: item.name })}
        testId="platform-fleet.device.cpu"
      />
    </HostValue>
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
function ActiveWork({ device }: { readonly device: FleetDevice }) {
  const { t } = useI18n();
  const units = useUnits();
  const { active } = device;
  if (active === null) return <span data-testid="platform-fleet.device.active">–</span>;
  return (
    <span
      className="flex min-w-0 flex-col"
      data-testid="platform-fleet.device.active"
      data-sessions={active.sessions}
      data-vms={active.vms}
    >
      <span>
        {active.sessions === 1
          ? t('platform-fleet.active.sessions.one')
          : t('platform-fleet.active.sessions.many', { count: units.number(active.sessions) })}
      </span>
      <span className="text-xs text-gray-600">
        {active.vms === 1
          ? t('platform-fleet.active.vms.one')
          : t('platform-fleet.active.vms.many', { count: units.number(active.vms) })}
      </span>
    </span>
  );
}

// --- the hardware of a device ---

/** The parts of the hardware name in their columns (`fleet-view.ts`, "the hardware of a device"). */
const PARTS = ['type', 'model', 'chip', 'variant'] as const;
type Part = (typeof PARTS)[number];

/** A part of the hardware name, a dash where the name holds none. A name that is not of a Mac's form stands whole in
 *  the column of the model (`rawHardware`), marked `data-raw`. */
function HardwarePart({ item, part }: { readonly item: DeviceItem; readonly part: Part }) {
  const raw = part === 'model' && item.hardware === null ? item.rawHardware : null;
  const value = raw ?? item.hardware?.[part] ?? null;
  return (
    <span
      className="whitespace-nowrap"
      data-testid={`platform-fleet.device.${part}`}
      {...(raw !== null && { 'data-raw': '' })}
    >
      {value ?? '–'}
    </span>
  );
}

/** A figure of the hardware in the monospace of numbers, a dash where the device reported none. */
function HardwareFigure(props: { readonly value: number | null; readonly format: (value: number) => string }) {
  return <span className="whitespace-nowrap font-mono tabular-nums">{orNone(props.value, props.format)}</span>;
}

/** The hardware of a device on a phone, where its columns are left out of the row (priority 2): a "Hardware"
 *  disclosure below the name with the line of the full list (`HardwareLine`); nothing for a device that reported none
 *  and nothing from `md` on, where the columns stand in the table. */
function PhoneHardware({ item }: { readonly item: DeviceItem }) {
  const { t } = useI18n();
  if (item.hardware === null && item.rawHardware === null && Object.values(item.totals).every((v) => v === null))
    return null;
  return (
    // above the row's link (`ROW_HIT` covers the row), so the disclosure opens instead of leading to the device
    <span className="relative z-[1] mt-1 flex min-w-0 flex-wrap font-normal md:hidden">
      <Disclosure summary={t('platform-fleet.hardware')} inline testId="platform-fleet.device.hardware-more">
        <HardwareLine item={item} />
      </Disclosure>
    </span>
  );
}

/** The model a row shows (`HardwarePart`): the model of the hardware name, else a whole name that is not of a Mac's
 *  form, else nothing. */
const shownModel = (item: DeviceItem): string => item.hardware?.model ?? item.rawHardware ?? '';

/** The ascending order of the rows by a column (`deviceOrder`), by the name and the model as the rows show them. */
function itemOrder(column: DeviceSort, items: readonly DeviceItem[], locale: string) {
  const byDevice = new Map(items.map((item) => [item.device, item]));
  return deviceOrder(
    column,
    (device) => byDevice.get(device)!.name,
    locale,
    (device) => shownModel(byDevice.get(device)!),
  );
}

/** The catalog keys of the hardware columns, in their order. */
const HARDWARE_HEADERS = {
  type: 'platform-fleet.col.type',
  model: 'platform-fleet.col.model',
  chip: 'platform-fleet.col.chip',
  variant: 'platform-fleet.col.variant',
  cores: 'platform-fleet.col.cores',
  ram: 'platform-fleet.col.ram',
  disk: 'platform-fleet.col.disk',
} as const;
/** The hardware columns in their order, each also a choice of the landing page's sort select. */
const HARDWARE_SORTS = ['type', 'model', 'chip', 'variant', 'cores', 'ram', 'disk'] as const;

/** The hardware of a device in one line of the full list: each known part and figure with its column's name; nothing
 *  for a device that reported none. */
function HardwareLine({ item }: { readonly item: DeviceItem }) {
  const { t } = useI18n();
  const units = useUnits();
  const { hardware, rawHardware, totals } = item;
  const parts: [string, string | null][] = [
    [HARDWARE_HEADERS.type, hardware?.type ?? null],
    [HARDWARE_HEADERS.model, hardware?.model ?? rawHardware],
    [HARDWARE_HEADERS.chip, hardware?.chip ?? null],
    [HARDWARE_HEADERS.variant, hardware?.variant ?? null],
    [HARDWARE_HEADERS.cores, totals.cores === null ? null : units.number(totals.cores)],
    [HARDWARE_HEADERS.ram, totals.memoryBytes === null ? null : units.bytes(totals.memoryBytes)],
    [HARDWARE_HEADERS.disk, totals.diskBytes === null ? null : units.bytes(totals.diskBytes)],
  ];
  const known = parts.filter((entry): entry is [string, string] => entry[1] !== null);
  if (known.length === 0) return null;
  return (
    <span className="text-sm text-gray-700 [overflow-wrap:anywhere]" data-testid="platform-fleet.device.hardware-line">
      {known.map(([key, value]) => t('platform-fleet.hardware.part', { name: t(key), value })).join(' · ')}
    </span>
  );
}

/** Installed RAM in MiB as GiB, the unit the devices are bought in ("1,376 GiB"), rounded to one decimal. */
const gibOf = (mib: number, number: (value: number) => string): string =>
  `${number(Math.round((mib / 1024) * 10) / 10)} GiB`;

/** While not every listed device reported a figure of a sum, the hub's two counts as they came ("reported by 8 of 9
 *  devices", rule E-58: no difference of the page's own); nothing otherwise. */
function Reported(props: { readonly reported: number; readonly devices: number; readonly testId: string }) {
  const { t } = useI18n();
  const units = useUnits();
  const { reported, devices, testId } = props;
  if (reported >= devices) return null;
  return (
    <span className="text-xs font-normal text-gray-600" data-testid={testId}>
      {t('platform-fleet.total.reported', { reported: units.number(reported), devices: units.number(devices) })}
    </span>
  );
}

/** One known sum below the word "Total" from `md` on, with the hub's counts below it while not every device reported
 *  it; nothing for a sum no device reported (its dash stays in its column, `TotalFigure`). */
function GlanceSum(props: {
  readonly id: 'cores' | 'ram' | 'disk';
  readonly text: string | null;
  readonly reported: number;
  readonly devices: number;
}) {
  const { id, text, reported, devices } = props;
  if (text === null) return null;
  return (
    <span className="flex flex-col" data-testid={`platform-fleet.total.glance.${id}`}>
      <span className="whitespace-nowrap">{text}</span>
      <Reported reported={reported} devices={devices} testId={`platform-fleet.total.glance.${id}.reported`} />
    </span>
  );
}

// --- the landing page ---

/** The presence of a device in the design's words (`deviceRing` of the prototype): online, limited (online while the
 *  hub finds its capacity low), offline. */
type Presence = 'online' | 'limited' | 'offline';
const PRESENCE_TONE: Readonly<Record<Presence, Tone>> = { online: 'good', limited: 'warn', offline: 'bad' };
export const presenceOf = (device: FleetDevice): Presence =>
  !device.online ? 'offline' : device.capacity_low ? 'limited' : 'online';

const PRESENCES: readonly Presence[] = ['online', 'limited', 'offline'];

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

/** A tile of the fleet card: its word, a figure of the hub's `summary` (or, for the devices with low capacity, the
 *  number of listed devices the hub flags) in its tone, and, where given, a quiet line below it with a second figure
 *  of the hub. */
function Tile(props: {
  readonly id: string;
  readonly label: string;
  /** null: a figure the hub did not send (an older hub), shown as a dash, never a zero it did not count. */
  readonly value: number | null;
  /** null or absent: no line (FLEET-ASSIGNMENT: `hints` gives null when the hub sent none of its parts). */
  readonly hint?: string | null;
  readonly tone?: Tone;
}) {
  const units = useUnits();
  const tone = props.tone ?? 'neutral';
  return (
    <div className={TILE} data-testid={`platform-fleet.tile.${props.id}`}>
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

/** The last row of the device table: the hub's sums of the logical CPUs and the installed RAM of the listed devices
 *  (`hardware_total`, rule E-58: no sum of the page's own), below the word "Total" at every width; with the switch
 *  `fleet_device_hardware` (`hardware`) also the hub's free space of the disks of total size (FLEET-HARDWARE). */
function useTotalFooter(total: HardwareTotal | null, hardware: boolean): TableFooter | undefined {
  const { t } = useI18n();
  const units = useUnits();
  if (total === null) return undefined;
  const cores = total.cpus === null ? null : t('platform-fleet.total.cores', { count: units.number(total.cpus) });
  const ram =
    total.memory_total_mib === null
      ? null
      : t('platform-fleet.total.ram', { value: gibOf(total.memory_total_mib, units.number) });
  const disk =
    !hardware || total.disk_total_bytes === null || total.disk_free_bytes === null
      ? null
      : t('platform-fleet.total.disk', {
          free: units.bytes(total.disk_free_bytes),
          total: units.bytes(total.disk_total_bytes),
        });
  return {
    label: t('platform-fleet.total'),
    cells: {
      name: (
        <span className="flex min-w-0 flex-wrap items-baseline gap-x-4" data-testid="platform-fleet.total.name">
          <span className="font-semibold">{t('platform-fleet.total')}</span>
          <span>
            {total.devices === 1
              ? t('platform-fleet.total.devices.one')
              : t('platform-fleet.total.devices.many', { count: units.number(total.devices) })}
          </span>
          <span className="flex flex-wrap gap-x-4" data-testid="platform-fleet.total.glance">
            <GlanceSum id="cores" text={cores} reported={total.cpus_devices} devices={total.devices} />
            <GlanceSum id="ram" text={ram} reported={total.memory_devices} devices={total.devices} />
            <GlanceSum id="disk" text={disk} reported={total.disk_devices ?? 0} devices={total.devices} />
          </span>
        </span>
      ),
    },
    attributes: { 'data-testid': 'platform-fleet.total' },
  };
}

/** The rows of the landing page a phone shows (06-web.md section 7.6: at most ten devices; "Show all" leads to every
 *  one). Below `md` each row is a card of its lines (name, state, active work, VMs, notice), and ten of them with the
 *  figures made the page higher than a phone's landing page (§12.3c C2); from `md` on the table shows all ten rows. */
export const PHONE_ROWS = 5;

/** The landing page in the prototype's layout: the card of tiles with the hub's figures of the whole platform (devices,
 *  online, paused and active sessions while the hub sends them, VMs), the filter card (search, sort, state, kind, needs attention - each
 *  applies on change to the rows the page has, without a count of them), the card table of the devices (name, state,
 *  capacity, CPU, last seen) with the hub's total, "Show all" with the hub's number of devices, and the work starts. */
function Landing({ fleet, names }: { readonly fleet: Fleet; readonly names: KnownNames }) {
  const { t, locale } = useI18n();
  const units = useUnits();
  const items = useDeviceItems(fleet, names);
  const { app } = useAppEnv();
  // FLEET-HARDWARE: the real RAM and disk of the hosts while the hub has the switch on; off, the table as before
  const hardware = useStore((state) => featureOn(state.config.config, FLEET_DEVICE_HARDWARE), app.store);
  const footer = useTotalFooter(fleet.hardware_total, hardware);
  const ids = { search: useId(), sort: useId(), presence: useId(), kind: useId(), attention: useId() };
  const namedDevices = useMemo(
    () => items.map((item) => ({ device: item.device, name: item.name, path: devicePath(item.device) })),
    [items],
  );
  const [presence, setPresence] = useState<Presence | null>(null);
  const [search, setSearch] = useState('');
  const [kind, setKind] = useState('');
  const [attention, setAttention] = useState('');
  // the hub's order until a sort is chosen; a click on a head turns the order of its column round
  const [sort, setSort] = useState<TableSort | null>(null);
  const firstOf = (column: string): TableSort['direction'] =>
    NUMERIC_SORTS.includes(column as DeviceSort) ? 'desc' : 'asc';
  const rows = useMemo(() => {
    const kept = items.filter(
      (item) =>
        (presence === null || presenceOf(item.device) === presence) &&
        (kind === '' || item.device.kind === kind) &&
        (attention === '' || deviceNeedsAttention(item.device)) &&
        searchMatches(deviceText(item), search, locale),
    );
    if (sort === null) return kept;
    const compare = itemOrder(sort.column as DeviceSort, kept, locale);
    const turn = sort.direction === 'asc' ? 1 : -1;
    return [...kept].sort((a, b) => turn * compare(a.device, b.device));
  }, [items, presence, kind, attention, search, sort, locale]);
  const counts = fleetCounts(fleet);
  // FLEET-ASSIGNMENT: what the work and test VMs do now and the starts that wait, shown as lines of the summary's
  // tiles (C14: the summary keeps its six figures); null from an older hub
  const work = fleet.work_state;
  // a phone shows the first `PHONE_ROWS` of the rows in their order: each is a card there; "Show all" reaches the rest
  const onPhone = useMemo(() => new Set(rows.slice(0, PHONE_ROWS).map(deviceKey)), [rows]);
  const landingAttributes = (item: DeviceItem) => {
    const phone = onPhone.has(deviceKey(item));
    return {
      ...deviceAttributes(item),
      'data-presence': presenceOf(item.device),
      'data-phone': String(phone),
      ...(!phone && { className: 'max-md:hidden' }),
    };
  };
  // the hardware from `md` on, in columns of its own after the live values and the inventory (priority 2: left out of
  // a phone's row, which has the "Hardware" disclosure below the name instead); the table scrolls sideways inside its
  // card, so every column keeps its width and the name is never cut
  const parts = PARTS.map((part): Column<DeviceItem> => ({
    id: part,
    header: t(HARDWARE_HEADERS[part]),
    cell: (item) => <HardwarePart item={item} part={part} />,
    priority: 2,
    sortable: true,
  }));
  const figuresOf = (
    id: 'cores' | 'ram' | 'disk',
    value: (totals: HardwareTotals) => number | null,
    format: (value: number) => string,
  ): Column<DeviceItem> => ({
    id,
    header: t(HARDWARE_HEADERS[id]),
    cell: (item) => <HardwareFigure value={value(item.totals)} format={format} />,
    align: 'end',
    priority: 2,
    sortable: true,
  });
  const columns: Column<DeviceItem>[] = [
    {
      id: 'name',
      header: t('platform-fleet.col.device'),
      kind: 'title',
      cell: (item) => (
        <span className="flex min-w-0 flex-col whitespace-nowrap max-md:whitespace-normal">
          <DeviceName item={item} />
          <PhoneHardware item={item} />
        </span>
      ),
      sortable: true,
    },
    {
      id: 'state',
      header: t('platform-fleet.col.state'),
      kind: 'status',
      cell: (item) => {
        const shown = presenceOf(item.device);
        return (
          <span className="flex min-w-0 flex-wrap items-center gap-x-4">
            <StateLabel
              label={t(`platform-fleet.presence.${shown}`)}
              tone={PRESENCE_TONE[shown]}
              code={shown}
              testId="platform-fleet.device.online"
            />
            {item.device.pause !== null && (
              <StateLabel label={t('platform-fleet.paused')} tone="warn" testId="platform-fleet.device.paused" />
            )}
            <RunnerOutdated device={item.device} />
            {item.device.state !== 'active' && (
              <StateLabel
                label={t(
                  DEVICE_STATES.includes(item.device.state)
                    ? `platform-fleet.state.${item.device.state}`
                    : 'platform-fleet.state.other',
                )}
                tone="warn"
                testId="platform-fleet.device.state"
              />
            )}
          </span>
        );
      },
      sortable: true,
    },
    hardware
      ? {
          id: 'memory',
          header: t('platform-fleet.col.ram-use'),
          kind: 'extra',
          cell: (item) => <RamUse item={item} />,
          sortable: true,
        }
      : {
          id: 'capacity',
          header: t('platform-fleet.col.capacity'),
          kind: 'extra',
          cell: (item) => (
            <Meter
              value={wholeGib(item.device.memory_use.used_mib)}
              max={wholeGib(item.device.memory_use.budget_mib)}
              unit={t('platform-fleet.capacity.unit')}
              label={t('platform-fleet.col.capacity')}
              testId="platform-fleet.device.capacity"
            />
          ),
        },
    {
      id: 'cpu',
      header: t('monitoring.cpu'),
      kind: 'extra',
      cell: (item) => <CpuUse item={item} />,
      sortable: true,
    },
    ...(hardware
      ? [
          {
            id: 'disk_use',
            header: t('platform-fleet.col.disk-use'),
            kind: 'extra',
            cell: (item) => <DiskUse item={item} />,
            sortable: true,
          } satisfies Column<DeviceItem>,
        ]
      : []),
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
    // the work the device carries now apart from its inventory, then the inventory with its groups, then what is
    // wrong with its host (empty for a calm host, so a phone's row has nothing there)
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
    { id: 'warning', header: t('platform-fleet.col.warning'), cell: (item) => <DeviceWarnings device={item.device} /> },
    ...parts,
    figuresOf('cores', (totals) => totals.cores, units.number),
    figuresOf('ram', (totals) => totals.memoryBytes, units.bytes),
    figuresOf('disk', (totals) => totals.diskBytes, units.bytes),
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
  const filtered = presence !== null || search !== '' || kind !== '' || attention !== '' || sort !== null;
  return (
    <>
      <Truncated fleet={fleet} />
      {/* from `lg` every tile in one row (as many columns as the hub sends figures): six tiles of 180 px did not fit the
          card and broke into a second row, which made the page higher than ADR-796 C2 allows */}
      <Card title={t('platform-fleet.devices')} testId="platform-fleet.tiles">
        <div className="grid min-w-0 grid-cols-[repeat(auto-fit,minmax(140px,1fr))] gap-4 px-4 pb-4 md:grid-cols-[repeat(auto-fit,minmax(180px,1fr))] lg:grid-flow-col lg:grid-cols-none lg:auto-cols-fr">
          <Tile id="devices" label={t('platform-fleet.figure.devices')} value={counts.devices} />
          {/* the paused devices beside the presence: a paused device may well be online, it only takes no new
              sessions; an older hub sends no figure of them */}
          <Tile
            id="online"
            label={t('platform-fleet.figure.online')}
            value={counts.online}
            {...(counts.paused !== null &&
              counts.paused > 0 && {
                hint: t('platform-fleet.figure.paused', { count: units.number(counts.paused) }),
              })}
            {...(counts.online < counts.devices && { tone: 'warn' as const })}
          />
          {/* the work the devices carry now, apart from the inventory of VMs beside it (pool, stopped and set aside
              included): the hub's occupying sessions with its active VMs below them; from an older hub that sends
              neither a dash, not known, never zero */}
          <Tile
            id="active"
            label={t('platform-fleet.figure.active')}
            value={counts.activeSessions}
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
          <Tile
            id="vms"
            label={t('platform-fleet.figure.vms')}
            value={counts.vms}
            hint={hints(
              t('platform-fleet.figure.vms.hint'),
              // FLEET-ASSIGNMENT: the ready warm pool VMs of the online devices with a fresh report
              fleet.hardware_total?.pool_ready == null
                ? null
                : t('platform-fleet.summary.pool-ready', { count: units.number(fleet.hardware_total.pool_ready) }),
            )}
          />
          {/* ADR-1836: the test VMs (part of the inventory above, each once) per kind, apart from the ordinary work;
              an older hub sends none */}
          {counts.testVms !== null && (
            <Tile
              id="tests"
              label={t('platform-fleet.figure.tests')}
              value={counts.testVms.ci + counts.testVms.test_run}
              hint={hints(
                t('platform-fleet.summary.tests', {
                  ci: units.number(counts.testVms.ci),
                  test_run: units.number(counts.testVms.test_run),
                  active_ci: units.number(counts.activeTestVms?.ci ?? 0),
                  active_test_run: units.number(counts.activeTestVms?.test_run ?? 0),
                }),
                // FLEET-ASSIGNMENT: the test VMs executing now, never counted as work
                work === null
                  ? null
                  : t('platform-fleet.summary.tests-executing', {
                      ci: units.number(work.vms.ci.executing),
                      test_run: units.number(work.vms.test_run.executing),
                    }),
              )}
            />
          )}
          {/* no figure of VMs with a memory alarm: that is VM monitoring, shown at the VM on the device's page
              (08-monitoring.md section 1.2) */}
          <Tile
            id="low"
            label={t('platform-fleet.figure.low')}
            value={counts.low}
            {...(counts.low > 0 && { tone: 'warn' as const })}
          />
        </div>
      </Card>
      {/* no number beside the title: the rows are the loaded devices (the hub may cut them) after the filters; the
          hub's total is the tile "Devices". The filters stand in the card of the table they filter, below its head (a
          card of their own above it made the page higher than ADR-796 C2 allows) */}
      <Card title={t('platform-fleet.devices')} testId="platform-fleet.devices.section">
        <div className="flex min-w-0 flex-wrap items-end gap-4 px-4 pb-4" data-testid="platform-fleet.filters">
          <label htmlFor={ids.search} className={`${FIELD_LABEL} basis-80 grow-[2]`}>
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
          <label htmlFor={ids.sort} className={`${FIELD_LABEL} min-w-40 max-w-72 grow basis-44`}>
            {t('platform-fleet.filter.sort')}
            <select
              id={ids.sort}
              className={FIELD}
              value={sort?.column ?? ''}
              onChange={(event) => {
                const column = event.target.value;
                setSort(column === '' ? null : { column, direction: firstOf(column) });
              }}
              data-testid="platform-fleet.filter.sort"
            >
              <option value="">{t('platform-fleet.sort.hub')}</option>
              <option value="name">{t('platform-fleet.landing.sort.name')}</option>
              <option value="state">{t('platform-fleet.landing.sort.state')}</option>
              {hardware && <option value="memory">{t('platform-fleet.landing.sort.memory')}</option>}
              <option value="cpu">{t('platform-fleet.landing.sort.cpu')}</option>
              {hardware && <option value="disk_use">{t('platform-fleet.landing.sort.disk_use')}</option>}
              <option value="active">{t('platform-fleet.landing.sort.active')}</option>
              <option value="vms">{t('platform-fleet.landing.sort.vms')}</option>
              {/* every sortable head of the table has its option, so the select always names the order shown */}
              {HARDWARE_SORTS.map((column) => (
                <option key={column} value={column}>
                  {t(HARDWARE_HEADERS[column])}
                </option>
              ))}
            </select>
          </label>
          <label htmlFor={ids.presence} className={`${FIELD_LABEL} min-w-40 max-w-72 grow basis-44`}>
            {t('platform-fleet.col.state')}
            <select
              id={ids.presence}
              className={FIELD}
              value={presence ?? ''}
              onChange={(event) => {
                const value = event.target.value;
                setPresence(PRESENCES.find((shown) => shown === value) ?? null);
              }}
              data-testid="platform-fleet.filter.presence"
            >
              <option value="">{t('platform-fleet.filter.all')}</option>
              {PRESENCES.map((shown) => (
                <option key={shown} value={shown}>
                  {t(`platform-fleet.presence.${shown}`)}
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
              onChange={(event) => setKind(event.target.value)}
              data-testid="platform-fleet.filter.kind"
            >
              <option value="">{t('platform-fleet.filter.all')}</option>
              <option value="platform">{t('platform-fleet.kind.platform')}</option>
              <option value="org">{t('platform-fleet.kind.org')}</option>
            </select>
          </label>
          <label htmlFor={ids.attention} className={`${FIELD_LABEL} min-w-40 max-w-72 grow basis-44`}>
            {t('platform-fleet.landing.attention')}
            <select
              id={ids.attention}
              className={FIELD}
              value={attention}
              onChange={(event) => setAttention(event.target.value)}
              data-testid="platform-fleet.filter.attention"
            >
              <option value="">{t('platform-fleet.filter.all')}</option>
              <option value="yes">{t('platform-fleet.landing.attention')}</option>
            </select>
          </label>
          {filtered && (
            <button
              type="button"
              className={`${BUTTON} shrink-0`}
              onClick={() => {
                setPresence(null);
                setSearch('');
                setKind('');
                setAttention('');
                setSort(null);
              }}
              data-testid="platform-fleet.filter.reset"
            >
              {t('platform-fleet.filter.reset')}
            </button>
          )}
        </div>
        <div className="px-4 pb-2">
          <HostSource />
        </div>
        <ResponsiveTable
          label={t('platform-fleet.devices')}
          columns={columns}
          rows={rows}
          getKey={deviceKey}
          rowAttributes={landingAttributes}
          scroll
          empty={items.length === 0 ? t('platform-fleet.empty') : t('platform-fleet.filter.none')}
          {...(sort !== null && { sort })}
          onSort={(column) =>
            setSort({
              column,
              direction: sort?.column === column ? (sort.direction === 'asc' ? 'desc' : 'asc') : firstOf(column),
            })
          }
          testId="platform-fleet.devices"
        />
        {/* the hub's sums of the listed devices (no row of the prototype's table, a quiet line below it) and "Show all"
            share one line where both fit, so the card keeps the page within its height (ADR-796 C2). "Show all" once a
            phone shows fewer rows than there are (`PHONE_ROWS`), from `md` once the table does (`OVERVIEW_LIMIT`):
            every device stays reachable. Without the sums the line holds only "Show all", so it is hidden from `md` as
            long as the table shows every row: no empty strip below the table */}
        {(footer !== undefined || rows.length > PHONE_ROWS) && (
          <div
            className={`flex min-w-0 flex-wrap items-center justify-between gap-x-6 border-t border-gray-200 px-4 py-2${
              footer === undefined && rows.length <= OVERVIEW_LIMIT ? ' md:hidden' : ''
            }`}
            data-testid="platform-fleet.devices.footer"
          >
            {footer !== undefined && (
              <div
                className="min-w-0 text-sm text-gray-600"
                aria-label={footer.label}
                data-testid="platform-fleet.total"
              >
                {footer.cells.name}
              </div>
            )}
            {rows.length > PHONE_ROWS && (
              <Link
                className={`${LINK}${rows.length > OVERVIEW_LIMIT ? '' : ' md:hidden'}`}
                to={`${FLEET}/all`}
                data-testid="platform-fleet.show-all"
              >
                {t('platform-fleet.show-all', { count: units.number(counts.devices) })}
              </Link>
            )}
          </div>
        )}
      </Card>
      {/* scheduling, apart from the devices' host values (08-monitoring.md sections 1.2 and 4.3) */}
      <WorkStartsSection devices={namedDevices} />
    </>
  );
}

/** What the hub cut: it lists the newest devices only, not every VM, or did not describe every organization. The page
 *  of one device (`devices` false) says only what its own lists miss: VMs and organizations. */
function Truncated({ fleet, devices = true }: { readonly fleet: Fleet; readonly devices?: boolean }) {
  const { t } = useI18n();
  const units = useUnits();
  const shown = fleet.devices.length;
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
  const page = useFleetPage();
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
      {page.fleet !== null && <Landing fleet={page.fleet} names={page.names} />}
    </Page>
  );
}

// --- every device ---

/** One device as a row of the full list: what a row of the landing page's table shows. */
function DeviceLine({ item }: RowProps<DeviceItem>) {
  const { t } = useI18n();
  const { device } = item;
  return (
    <div className="grid min-w-0 grid-cols-1 items-center gap-x-4 gap-y-1 md:grid-cols-[minmax(0,4fr)_minmax(0,3fr)_minmax(0,2fr)_minmax(0,3fr)_minmax(7rem,3fr)_minmax(7rem,3fr)_minmax(7rem,3fr)]">
      <DeviceName item={item} />
      <DeviceState device={device} />
      <span className="flex min-w-0 items-start gap-1 text-sm text-gray-700">
        {t('platform-fleet.col.active')}: <ActiveWork device={device} />
      </span>
      <span className="flex min-w-0 items-start gap-1 text-sm text-gray-700">
        {t('platform-fleet.col.vms')}: <VmTotal device={device} />
      </span>
      <span className="flex min-w-0 items-center gap-2 text-sm text-gray-700">
        {t('monitoring.cpu')}
        <ShareBar
          device={device}
          share={device.cpu_share}
          label={t('platform-fleet.bar.cpu', { name: item.name })}
          testId="platform-fleet.device.cpu"
        />
      </span>
      <span className="flex min-w-0 items-center gap-2 text-sm text-gray-700">
        {t('monitoring.memory')}
        <ShareBar
          device={device}
          share={device.latest?.mem_share ?? null}
          label={t('platform-fleet.bar.memory', { name: item.name })}
          testId="platform-fleet.device.memory"
        />
      </span>
      <span className="flex min-w-0 items-center gap-2 text-sm text-gray-700">
        {t('monitoring.disk')}
        <ShareBar
          device={device}
          share={device.latest?.disk_share ?? null}
          label={t('platform-fleet.bar.disk', { name: item.name })}
          testId="platform-fleet.device.disk-use"
        />
      </span>
      <span className="md:col-span-7">
        <HardwareLine item={item} />
      </span>
      <span className="md:col-span-7">
        <DeviceWarnings device={device} />
      </span>
    </div>
  );
}

/** What the search of the full list matches: the shown name, the whole label, the hardware name and the whole ID of
 *  the device. */
const deviceText = (item: DeviceItem): string =>
  [item.name, item.shown.full ?? '', item.device.name_hint ?? '', item.device.device_id].join(' ');
const matchesDevice = (item: DeviceItem, values: Readonly<Record<string, string>>): boolean =>
  (values.online === '' ||
    (values.online === 'paused' ? item.device.pause !== null : (values.online === 'online') === item.device.online)) &&
  (values.kind === '' || item.device.kind === values.kind) &&
  (values.attention === '' || deviceNeedsAttention(item.device));

export function PlatformFleetAllScreen() {
  const { t, locale } = useI18n();
  const page = useFleetPage();
  const { fleet } = page;
  const items = useDeviceItems(fleet, page.names);
  const sorts = useMemo<readonly SortDef<DeviceItem>[]>(
    () => [
      // the default (ADR-796 C4, 06-web.md section 7.6): the hub's order, the newest enrolment first, as it is
      { id: 'newest', label: t('platform-fleet.sort.newest'), compare: () => 0 },
      // then the choices: the devices that need attention first, and the columns – a number with the most first
      ...(['state', ...DEVICE_SORTS.filter((column) => column !== 'state')] as const).map((column) => {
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
        key: 'online',
        label: t('platform-fleet.col.state'),
        options: [
          { value: 'online', label: t('platform-fleet.online') },
          { value: 'offline', label: t('platform-fleet.offline') },
          { value: 'paused', label: t('platform-fleet.paused') },
        ],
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
          <Status page={page} />
          {fleet !== null && <Truncated fleet={fleet} />}
          {fleet !== null && <HostSource />}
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
  const items = useDeviceItems(fleet, page.names);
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
          {fleet !== null && <WorkStartsSource />}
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
  readonly fleet: Fleet;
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
          {vm.session_id === null ? (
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
const pullOf = (fleet: Fleet, vm: FleetVm): CiPull | null => {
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
  readonly entry: VmGroupEntry;
  /** The VMs of the group that pass the search and the filter. */
  readonly shown: readonly FleetVm[];
  readonly filtered: boolean;
  readonly fleet: Fleet;
  readonly names: KnownNames;
}) {
  const { device, entry, shown, filtered, fleet, names } = props;
  const { t } = useI18n();
  const units = useUnits();
  const items = useMemo(() => shown.map((vm): VmItem => ({ vm, fleet, names })), [shown, fleet, names]);
  const attention = groupNeedsAttention(entry);
  return (
    <div
      className="min-w-0 rounded-lg border border-gray-200 bg-white px-4 lg:has-[[data-open=true]]:col-span-2"
      data-testid="platform-fleet.group"
      data-group={entry.group}
      data-count={entry.count}
      data-attention={String(attention)}
    >
      {/* closed while calm, open by itself while the group needs attention - also when that comes with a later read -
          or the filter finds something in it; its lock pins it per device (`calm/Disclosure.tsx`) */}
      <Disclosure
        summary={t(`platform-fleet.group.${entry.group}`)}
        hint={
          filtered
            ? t('platform-fleet.group.found', { shown: units.number(shown.length), count: units.number(entry.count) })
            : units.number(entry.count)
        }
        attention={attention}
        defaultOpen={filtered && shown.length > 0}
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
          <WindowedList
            listId="platform.fleet.vms"
            items={items}
            getKey={vmKey}
            Row={VmRow}
            same={sameVm}
            newest="start"
            size={VM_FIRST}
            page={VM_PAGE}
            maxRows={VM_MAX_ROWS}
            testId={`platform-fleet.vms.${entry.group}`}
            className="flex min-w-0 flex-col divide-y divide-gray-100"
            rowClassName="min-w-0 py-2"
            rowAttributes={vmAttributes}
            rowHeight="lg"
            empty={
              <p className="text-sm text-gray-600" data-testid="platform-fleet.group.none">
                {t('calm.list.none')}
              </p>
            }
          />
        )}
      </Disclosure>
    </div>
  );
}

const DEVICE_KEYS = [SEARCH_KEY, 'state'];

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

/** The values of a device (what its card showed) and its VMs in their groups. */
function DeviceDetail({
  device,
  name,
  shown,
  fleet,
  names,
}: Pick<DeviceItem, 'device' | 'name' | 'shown'> & { readonly fleet: Fleet; readonly names: KnownNames }) {
  const { t, locale } = useI18n();
  const units = useUnits();
  const latest = device.latest;
  const reachable = latest?.reachable ?? null;
  const cores = device.capacity.cpus ?? null;
  const cpu = device.cpu_share;
  const cpuText = t('platform-fleet.cpu.value', {
    used: orNone(latest?.cpu_ratio ?? null, (value) => units.number(Math.round(value * 100) / 100)),
    total: orNone(cores, units.number),
  });
  const groups = useMemo(() => groupsOf(fleet, device), [fleet, device]);
  const { values, set, reset } = useUrlFilters(DEVICE_KEYS);
  const query = values[SEARCH_KEY]!;
  const wanted = values.state!;
  const filtered = query !== '' || wanted !== '';
  // what the search matches: what the row of a VM says – its kind, its state, its organization and its workgroup
  const text = (vm: FleetVm): string => {
    const org = vm.org_id === null ? null : orgName(fleet, names, vm.org_id);
    return [
      t(`platform-fleet.vm.kind.${vm.kind}`),
      t(vmStateKey(vm.state)),
      org?.kind === 'named' ? org.name : org?.kind === 'private-of' ? org.member : '',
      vm.wg_id === null ? '' : (names.workgroups.get(vm.wg_id) ?? ''),
      vm.vm_id,
    ].join(' ');
  };
  const passes = (vm: FleetVm): boolean =>
    (wanted === '' || vm.state === wanted) && searchMatches(text(vm), query, locale);
  const states = useMemo(
    () => [...new Set(fleet.vms.filter((vm) => vm.device_id === device.device_id).map((vm) => vm.state))].sort(),
    [fleet, device],
  );
  const filters: FilterDef[] = [
    {
      key: 'state',
      label: t('platform-fleet.col.state'),
      options: states.map((state) => ({ value: state, label: t(vmStateKey(state)) })),
    },
  ];
  return (
    <>
      {/* the VMs and the organizations the hub cut are listed only here: its notes stand above them, as above the
          devices of the landing page and of the full list */}
      <Truncated fleet={fleet} devices={false} />
      <section
        className="flex min-w-0 flex-col gap-4"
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
          <DeviceState device={device} />
          {reachable !== null && (
            // the reachability of the newest sample: greyed as the last report like the other host values
            <span className="text-sm" data-testid="platform-fleet.device.reachable" data-reachable={String(reachable)}>
              <HostValue device={device} shown>
                {t(reachable ? 'monitoring.reachable' : 'monitoring.unreachable')}
              </HostValue>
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
        {/* the values as a collapsible monitoring section with its lock, per device: the states and warnings above
            stay in sight; closed while the device is calm, open by itself while it needs attention */}
        <Disclosure
          summary={t('platform-fleet.device.values')}
          heading={2}
          attention={deviceNeedsAttention(device)}
          lockId={deviceSection(device.device_id, 'values')}
          testId="platform-fleet.device.values"
        >
          <p className="text-sm text-gray-700" data-testid="platform-fleet.device.host-note">
            {t('platform-fleet.host.note')}
          </p>
          <dl className="grid min-w-0 grid-cols-2 gap-2 sm:grid-cols-4">
            <Metric label={t('platform-fleet.col.active')} testId="platform-fleet.device.work">
              <ActiveWork device={device} />
            </Metric>
            <Metric label={t('platform-fleet.col.vms')} testId="platform-fleet.device.inventory">
              <VmTotal device={device} groups={false} />
            </Metric>
            {/* the hardware name the runner proposed, beside a label or a host name: alone it is the page's title, and
                one that is only the host name is no hardware (`hardwareHint`) */}
            {shown.source !== 'hint' && hardwareHint(device) !== undefined && (
              <Metric label={t('platform-fleet.hardware')} testId="platform-fleet.device.hardware">
                {hardwareHint(device)}
              </Metric>
            )}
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
            {versionValue(device) !== undefined && (
              <Metric label={t('platform-fleet.runner.version')} testId="platform-fleet.device.runner-version">
                <RunnerVersion version={versionValue(device)!} />
              </Metric>
            )}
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
            <Metric label={t('monitoring.cpu')} testId="platform-fleet.device.cpu">
              <HostValue device={device} shown={latest?.cpu_ratio != null}>
                {cpu === null ? cpuText : t('platform-fleet.share', { value: cpuText, percent: units.percent(cpu) })}
              </HostValue>
            </Metric>
            <Metric label={t('monitoring.memory')} testId="platform-fleet.device.memory">
              <HostValue device={device} shown={latest?.mem_used_bytes != null || latest?.mem_limit_bytes != null}>
                {usedOf(
                  units,
                  t,
                  latest?.mem_used_bytes ?? null,
                  latest?.mem_limit_bytes ?? null,
                  latest?.mem_share ?? null,
                )}
              </HostValue>
            </Metric>
            <Metric label={t('monitoring.disk')} testId="platform-fleet.device.disk">
              <HostValue device={device} shown={latest?.disk_used_bytes != null || latest?.disk_limit_bytes != null}>
                {usedOf(
                  units,
                  t,
                  latest?.disk_used_bytes ?? null,
                  latest?.disk_limit_bytes ?? null,
                  latest?.disk_share ?? null,
                )}
              </HostValue>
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
                <span className="flex min-w-0 flex-col">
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
          <VmRoom device={device} />
        </Disclosure>
      </section>
      {/* scheduling, apart from the host values above (08-monitoring.md sections 1.2 and 4.3) */}
      <DeviceWorkStarts device={device} />

      <h2 className="font-semibold">{t('platform-fleet.vms')}</h2>
      <FilterBar
        search={{ label: t('platform-fleet.vms.search') }}
        filters={filters}
        values={values}
        onChange={set}
        onReset={reset}
        testId="platform-fleet.vms.filter"
      />
      {/* from `lg` the closed groups stand two by two and an opened one takes the whole width below its row, in the order
          of the hub (no dense packing: the order on screen is the order of reading); one below the other the closed
          groups made the page higher than ADR-796 C2 allows */}
      <div className="grid min-w-0 gap-2 lg:grid-cols-2 lg:items-start" data-testid="platform-fleet.groups">
        {groups.map((entry) => (
          <Group
            key={entry.group}
            device={device.device_id}
            entry={entry}
            shown={filtered ? entry.vms.filter(passes) : entry.vms}
            filtered={filtered}
            fleet={fleet}
            names={names}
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
  const page = useFleetPage();
  const items = useDeviceItems(page.fleet, page.names);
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
        />
      )}
      {page.fleet !== null && found !== null && retire && <RetireSection device={found.device} name={found.name} />}
    </main>
  );
}
