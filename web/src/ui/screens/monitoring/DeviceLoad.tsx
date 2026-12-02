// The admin page "Device load" (DEVICE-LOAD, 08-monitoring.md section 6; `/o/:org/monitoring?view=load`, only for
// admins of the organization, like every admin control of the client: `OrgState.isAdmin` of the verified log). Per
// device of the monitoring overview: a switch RAM | CPU at the top, one stacked bar of the device's RAM (or cores) and
// the list of its categories with GiB (cores) and percent; work VMs and workgroup ("session") VMs open on click into
// one row per VM: what it holds on the device, what it was given, and its status badge with the values measured inside
// it - for a work VM its task and what runs in it now, for a workgroup VM the tasks of its sessions. Every value comes
// from the overview's newest samples (live through the same `metrics` frames as the monitoring page) with the time it
// was measured; a VM without a fresh sample shows "unavailable", never 0. A footnote says that a VM keeps the host RAM
// it once used and that the status inside the VM shows the real headroom.
//
// The page is a view of the monitoring route (`?view=load`): a route of its own would need a view type of the UI
// health report, which is a closed list of the contracts (`contracts/enums/ui-views.json`); as a view of the
// monitoring route it is reported as `monitoring`. Volume: the rows are the windowed list `monitoring.load`.
import { createContext, useCallback, useContext, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { isFresh, type LoadMode, loadParts, loadTotal, runningJob, vmCpu, vmRam } from '../../../core/monitoring/load';
import type { MonitoredVm, MonitoredWorkvm, RamPart } from '../../../core/monitoring/overview';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { WindowedList, type RowAttributes, type RowProps } from '../../lists/WindowedList';
import { NoName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { deviceName } from '../devices/parts';
import { useOrgView } from '../tasks/hooks';
import {
  type LoadDeviceRow,
  type LoadPartRow,
  type LoadRow,
  loadRowKey,
  loadRows,
  type LoadVmRow,
  partKey,
  sameLoadRow,
} from './load';
import { Choices } from '../../charts/RangeSwitch';
import { Age, BackToMonitoring, Metric, Toggle } from './parts';
import { LevelBadge } from './status';
import { useUnits } from './units';
import { OverviewNotes, selectTitles, TREE_MAX_ROWS, TREE_PAGE, TREE_SIZE, useMonitoringView } from './view';
import '../../../core/i18n/lazy/deviceload';
import '../../../core/i18n/lazy/identities';
import '../../../core/i18n/lazy/pulls';
import '../../../core/i18n/lazy/testrun';

/** The text of each kind of work VM job: a command and a browser job are the chat's `workvm.run` kinds. */
const JOB_KINDS = {
  exec: 'workvm.run.kind.exec',
  browse: 'workvm.run.kind.browse',
  test: 'deviceload.job.test',
  ci: 'deviceload.job.ci',
} as const;

/** The options of the RAM | CPU switch; CPU is the monitoring page's own word. */
const MODES = { ram: 'deviceload.mode.ram', cpu: 'monitoring.cpu' } as const;

/** The colour of each category in the bar and on its row (static classes: Tailwind compiles them from the source). */
const PART_COLORS: Readonly<Record<RamPart, string>> = {
  wired: 'bg-gray-700',
  workvm: 'bg-blue-700',
  sessionvm: 'bg-indigo-400',
  lima: 'bg-purple-500',
  runner: 'bg-amber-500',
  system: 'bg-gray-400',
  unassigned: 'bg-red-300',
  cache: 'bg-green-300',
  free: 'bg-gray-100',
};

const LoadContext = createContext<{ readonly org: string; readonly flip: (key: string) => void } | null>(null);
const useLoad = () => useContext(LoadContext)!;

/** The amount of a category: bytes (RAM) or cores (CPU). */
function useAmount(mode: LoadMode): (value: number) => string {
  const units = useUnits();
  return mode === 'ram' ? units.bytes : units.cores;
}

/** A value or "unavailable" (never 0 for a value that was not measured). */
function useOrUnavailable(): (value: number | null, format: (value: number) => string) => string {
  const { t } = useI18n();
  return (value, format) => (value === null ? t('deviceload.unavailable') : format(value));
}

/**
 * The stacked bar of a device's RAM or cores: one segment per category, its width the category's share. It carries no
 * figure: the amounts and shares stand once, on the category rows below, whose colour keys match the segments.
 */
function Bar({ row }: { readonly row: LoadDeviceRow }) {
  const { t } = useI18n();
  const parts = loadParts(row.load!, row.mode);
  return (
    <div
      className="flex h-6 w-full overflow-hidden rounded border border-gray-300"
      role="img"
      aria-label={t(row.mode === 'ram' ? 'deviceload.bar.ram' : 'deviceload.bar.cpu')}
      data-testid="load.bar"
    >
      {parts.map((part) => (
        <div
          key={part.part}
          className={PART_COLORS[part.part]}
          style={{ width: `${(part.share ?? 0) * 100}%` }}
          title={t(`deviceload.part.${part.part}`)}
          data-testid={`load.bar.${part.part}`}
        />
      ))}
    </div>
  );
}

function DeviceView({ row }: { readonly row: LoadDeviceRow }) {
  const { t } = useI18n();
  const units = useUnits();
  const amount = useAmount(row.mode);
  const { item, load } = row;
  return (
    <>
      <div className="flex flex-wrap items-baseline gap-2">
        <h2 className="font-medium" data-testid="load.device.name">
          {deviceName(t, { id: item.device_id, label: row.label, hint: item.name_hint ?? null })}
        </h2>
        {load !== null && (
          <span className="text-sm text-gray-700" data-testid="load.device.total">
            {t(row.mode === 'ram' ? 'deviceload.total.ram' : 'deviceload.total.cpu', {
              total: amount(loadTotal(load, row.mode)),
            })}
          </span>
        )}
        {item.latest !== null && (
          <span className="text-xs text-gray-600" data-testid="load.device.measured">
            {t('deviceload.measured', { time: units.time(Date.parse(item.latest.ts)) })}
          </span>
        )}
      </div>
      {load === null ? (
        <p className="text-sm text-gray-600" data-testid="load.device.unavailable">
          {t('deviceload.device.unavailable')}
        </p>
      ) : (
        <Bar row={row} />
      )}
    </>
  );
}

function PartView({ row }: { readonly row: LoadPartRow }) {
  const { t } = useI18n();
  const { flip } = useLoad();
  const units = useUnits();
  const amount = useAmount(row.mode);
  const label = t(`deviceload.part.${row.part}`);
  const value = t('deviceload.value', {
    amount: amount(row.amount),
    share: row.share === null ? t('deviceload.unavailable') : units.percent(row.share),
  });
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span aria-hidden="true" className={`h-3 w-3 shrink-0 rounded-sm ${PART_COLORS[row.part]}`} />
      <span className="min-w-40 font-medium">{label}</span>
      <span className="tabular-nums" data-testid="load.part.value">
        {value}
      </span>
      {row.count !== null && (
        <Toggle
          open={row.open}
          onToggle={() => flip(partKey(row.device, row.part as 'workvm' | 'sessionvm'))}
          testId="load.part.toggle"
        >
          {t(row.open ? 'deviceload.vms.hide' : 'deviceload.vms.show', { count: row.count })}
        </Toggle>
      )}
    </div>
  );
}

/** The task of a work VM or the tasks of a workgroup VM's sessions, each a link to its task page. */
function Tasks({ row }: { readonly row: LoadVmRow }) {
  const { t } = useI18n();
  const { org } = useLoad();
  // the existing words: a pull request's link to its task, the task list's title
  const label = t(row.of === 'workvm' ? 'pulls.link.task' : 'tasks.nav');
  return (
    <Metric label={label} testId="load.vm.tasks">
      {row.tasks.length === 0
        ? t('monitoring.sessions.none')
        : row.tasks.map((task, index) => (
            <span key={task.task_id}>
              {index > 0 && ', '}
              <Link
                className="underline"
                to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task.task_id)}`}
                data-testid="load.vm.task"
              >
                {task.title ?? <NoName t={t} text={t('names.task.unknown')} id={task.task_id} />}
              </Link>
            </span>
          ))}
    </Metric>
  );
}

/**
 * What runs in a work VM now: the kind of job, since when, and the job ID of a command; "Nothing runs" only from a
 * fresh sample, "unavailable" without one.
 */
function Job({ item, now }: { readonly item: MonitoredWorkvm; readonly now: number }) {
  const { t } = useI18n();
  const units = useUnits();
  const job = runningJob(item, now);
  return (
    <Metric label={t('deviceload.vm.job')} testId="load.vm.job">
      {job === undefined
        ? t('deviceload.unavailable')
        : job === null
          ? t('deviceload.vm.job.none')
          : t('deviceload.vm.job.value', {
              kind: t(JOB_KINDS[job.kind]),
              time: job.since === null ? t('deviceload.unavailable') : units.time(Date.parse(job.since)),
            })}
      {job !== undefined && job !== null && job.id !== null && (
        <span className="ml-1 font-mono text-xs" data-testid="load.vm.job-id">
          {job.id}
        </span>
      )}
    </Metric>
  );
}

/**
 * The RAM cells of a VM row of the device load. Unlike the monitoring tree's `MemoryValues` (`memory.tsx`), which shows
 * the newest sample as it is (greyed when stale) and leaves out what was not measured, every cell here is always
 * present - what the VM holds on the device and what it was given beside the in-VM values - and reads "unavailable"
 * without a fresh sample (`vmRam`), so the rows of one category line up.
 */
function LoadRamValues({ row }: { readonly row: LoadVmRow }) {
  const { t } = useI18n();
  const units = useUnits();
  const or = useOrUnavailable();
  const ram = vmRam(row.item, row.now);
  return (
    <>
      <Metric label={t('deviceload.vm.host-ram')} testId="load.vm.host">
        {or(ram.host, units.bytes)}
      </Metric>
      <Metric label={t('deviceload.vm.assigned-ram')} testId="load.vm.assigned">
        {or(ram.assigned, units.bytes)}
      </Metric>
      <Metric label={t('testrun.memory.available')} testId="load.vm.available">
        {ram.available === null
          ? t('deviceload.unavailable')
          : t('deviceload.value', {
              amount: units.bytes(ram.available),
              share: or(ram.availableShare, units.percent),
            })}
      </Metric>
      <Metric label={t('deviceload.vm.oom')} testId="load.vm.oom">
        {or(ram.oomKills, units.number)}
      </Metric>
    </>
  );
}

/** The CPU cells of a VM row of the device load: always present, "unavailable" without a fresh sample (`vmCpu`), like
 * `LoadRamValues` beside the tree's `CpuValues` (`memory.tsx`). */
function LoadCpuValues({ row }: { readonly row: LoadVmRow }) {
  const { t } = useI18n();
  const units = useUnits();
  const or = useOrUnavailable();
  const cpu = vmCpu(row.item, row.now);
  return (
    <>
      <Metric label={t('deviceload.vm.host-cpu')} testId="load.vm.host">
        {or(cpu.host, units.cores)}
      </Metric>
      <Metric label={t('monitoring.metric.vcpus')} testId="load.vm.assigned">
        {or(cpu.vcpus, units.number)}
      </Metric>
      <Metric label={t('monitoring.metric.cpu_busy_ratio')} testId="load.vm.busy">
        {or(cpu.busy, units.percent)}
      </Metric>
      {row.of === 'workvm' && (
        <Metric label={t('deviceload.vm.job-busy')} testId="load.vm.job-busy">
          {or(cpu.jobBusy, units.percent)}
        </Metric>
      )}
      <Metric label={t('monitoring.metric.cpu_psi_some_avg10')} testId="load.vm.cpu-wait">
        {or(cpu.wait, units.percent)}
      </Metric>
      <Metric label={t('monitoring.metric.load1')} testId="load.vm.load">
        {or(cpu.load1, units.load)}
      </Metric>
    </>
  );
}

function VmView({ row }: { readonly row: LoadVmRow }) {
  const { t } = useI18n();
  const work = row.of === 'workvm' ? (row.item as MonitoredWorkvm) : null;
  const id = work?.workvm_id ?? (row.item as MonitoredVm).vm_id;
  const level = row.mode === 'ram' ? vmRam(row.item, row.now).status : vmCpu(row.item, row.now).status;
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-sm" data-testid="load.vm.name">
          {work === null ? id : <NoName t={t} text={t('monitoring.workvm')} id={id} showId />}
        </span>
        <LevelBadge of={row.mode === 'ram' ? 'memory' : 'cpu'} level={level} testId="load.vm.status" />
        <Age item={row.item} testId="load.vm.age" />
      </div>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {row.mode === 'ram' ? <LoadRamValues row={row} /> : <LoadCpuValues row={row} />}
        <Tasks row={row} />
        {work !== null && <Job item={work} now={row.now} />}
      </dl>
    </>
  );
}

function NoneView() {
  const { t } = useI18n();
  return <>{t('deviceload.vms.none')}</>;
}

/** One row of the device load (the `Row` of `WindowedList`). */
function LoadRowView({ item: row }: RowProps<LoadRow>) {
  switch (row.kind) {
    case 'device':
      return <DeviceView row={row} />;
    case 'part':
      return <PartView row={row} />;
    case 'vm':
      return <VmView row={row} />;
    case 'none':
      return <NoneView />;
  }
}

/** The `<li>` of a row: its classes and test hooks. */
export function loadRowAttributes(row: LoadRow): RowAttributes {
  switch (row.kind) {
    case 'device':
      return {
        className: `mt-3 flex flex-col gap-2 ${row.stale ? 'text-gray-600' : ''}`,
        'data-testid': 'load.device',
        'data-device': row.item.device_id,
        'data-stale': String(row.stale),
      };
    case 'part':
      return {
        className: 'border-b border-gray-100 py-1',
        'data-testid': 'load.part',
        'data-device': row.device,
        'data-part': row.part,
      };
    case 'vm':
      return {
        className: `ml-4 flex flex-col gap-2 border-l-2 border-blue-200 py-2 pl-3 sm:ml-8 ${isFresh(row.item, row.now) ? '' : 'text-gray-600'}`,
        'data-testid': 'load.vm',
        'data-of': row.of,
        'data-vm': (row.item as MonitoredWorkvm).workvm_id ?? (row.item as MonitoredVm).vm_id,
      };
    case 'none':
      return {
        className: 'ml-4 py-1 text-sm text-gray-600 sm:ml-8',
        'data-testid': 'load.no-vms',
        'data-device': row.device,
        'data-part': row.part,
      };
  }
}

/** The page's content for an admin: the switch, the windowed rows and the footnote. */
function DeviceLoadView() {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const view = useMonitoringView('assigned');
  const { org, overview, now, labels } = view;
  const [mode, setMode] = useState<LoadMode>('ram');
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set());
  const flip = useCallback(
    (key: string) =>
      setOpened((previous) => {
        const next = new Set(previous);
        if (!next.delete(key)) next.add(key);
        return next;
      }),
    [],
  );
  const context = useMemo(() => ({ org, flip }), [org, flip]);
  // the titles of the tasks of sessions and work VMs: one selector for the whole list
  const tasks = useMemo(() => (overview === null ? [] : [...overview.sessions, ...overview.workvms]), [overview]);
  const select = useMemo(() => selectTitles(tasks), [tasks]);
  const titles = useStore(select, app.store);
  const rows = useMemo(
    () => (overview === null ? [] : loadRows({ overview, mode, opened, labels, titles, now })),
    [overview, mode, opened, labels, titles, now],
  );
  const options = useMemo(
    () => (['ram', 'cpu'] as const).map((id) => ({ id, label: t(MODES[id]), testId: `load.mode.${id}` })),
    [t],
  );
  return (
    <>
      <Choices label={t('deviceload.mode.label')} options={options} value={mode} onChange={setMode} />
      <OverviewNotes view={view} />
      {overview === null ? (
        view.entry.status === 'loading' && (
          <p className="text-gray-600" role="status" data-testid="monitoring.loading">
            {t('monitoring.loading')}
          </p>
        )
      ) : (
        <LoadContext.Provider value={context}>
          <WindowedList
            listId="monitoring.load"
            items={rows}
            getKey={loadRowKey}
            Row={LoadRowView}
            same={sameLoadRow}
            newest="start"
            size={TREE_SIZE}
            page={TREE_PAGE}
            maxRows={TREE_MAX_ROWS}
            testId="load.list"
            labels={{ older: 'monitoring.tree.more', newer: 'monitoring.tree.above', newest: 'monitoring.tree.top' }}
            className="flex flex-col"
            rowAttributes={loadRowAttributes}
            rowHeight="md"
            empty={
              <p className="text-gray-600" data-testid="load.empty">
                {t('monitoring.empty')}
              </p>
            }
          />
        </LoadContext.Provider>
      )}
      <p className="text-sm text-gray-700" data-testid="load.footnote">
        {t('deviceload.footnote')}
      </p>
    </>
  );
}

/** The page: its frame for everyone, the content only for an admin of the organization (verified log). */
export function DeviceLoadPage({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  return (
    <section className="flex flex-col gap-4 p-4" data-testid="load.screen">
      <BackToMonitoring org={org} testId="load.back" />
      <h1 className="text-xl font-semibold" data-testid="load.title">
        {t('monitoring.load.link')}
      </h1>
      {state === null ? (
        <p className="text-gray-600" role="status" data-testid="load.checking">
          {t('identities.unverified')}
        </p>
      ) : admin ? (
        <>
          <p className="text-sm text-gray-700">{t('deviceload.intro')}</p>
          <DeviceLoadView />
        </>
      ) : (
        <p className="text-gray-700" data-testid="load.forbidden">
          {t('deviceload.forbidden')}
        </p>
      )}
    </section>
  );
}
