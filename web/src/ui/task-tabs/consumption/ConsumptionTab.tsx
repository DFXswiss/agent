// Tab "Consumption" of a task (06-web.md section 5.2c, ADR-477): what the task has consumed, in one presentation of
// three levels - the summary of the whole task (AI tokens and requests, the comparison value with its bases - never
// money spent -, the runtime of the sessions, work VMs and dedicated Macs, the CPU core time with
// mean and peak, the memory with mean, peak and GiB-hours, the time of the last measurement), the split per model and
// the sessions. As the design's card "What this task has consumed" (the prototype's `pages/task.js`): "Reload" in its
// head, the figures as its facts list (the label beside the value), then the sessions as its table - Session (the role
// and the short ID), Model, State (ring and word), Tokens, Runtime - whose row menu opens the sheet with every figure of
// the session in words and the subscriptions that served it; below the card the breakdown of the work VMs and test
// runs, one row each, newest first. Both lists show the ten newest (`limit` of the read) and link to their pages
// (`screens/task/ConsumptionScreen.tsx`): the sessions with the hub's number, the breakdown without one, because its
// test runs are sealed events the hub cannot count. Read from
// `GET /v1/tasks/{task}/consumption` when the tab opens, when the task changes its state, every minute while it works
// (the figures grow), after a reconnect and with "Reload"; the runtime of the work VMs is what the hub measured of them
// (a work VM is not logged, ADR-3022), that of the Macs comes from their sealed state
// events, which the tab pulls itself (`core/consumption/runtime.ts`; "loading" until they are read, never 0) and,
// while it is open, receives live: it shows the task (`core/store/focus.ts`), so the live channel also stores the
// task's test runs, and a resync or "Reload" pulls them anew. From the
// same pull come the test runs (ADR-477 section 6, `core/consumption/machines.ts`): in the summary
// their number by result, the waiting and the run time, and a note on the capacity the task's VMs reserved - its
// vCPU-hours and GiB-hours stand once, in the USD equivalent: a reservation, not use, and where the use was not
// measured -, in the breakdown one row per test run. A task that ran jobs in work VMs before these stopped being
// logged (ADR-3022) also shows those stored jobs as one figure, their number by result and their run time, with
// the note that they end with that release; every other task shows nothing of them. Their rows are no part of the
// breakdown (the chat of their session shows each). The pull reads at most `MACHINE_PAGES` pages; when older events
// remain, a line says the figures miss them. The stored jobs have a pull of their own (`JOB_PAGES`) and are the first
// the event store drops, so they never displace a test run or a Mac; they show once that pull is done, with a line
// when older ones are missing and one for the events this browser could not read. A figure that was never measured
// says "not measured", never 0. Every session row also names the subscriptions that served it with their figures (ADR-103 section 5,
// `ui/subscriptions/served.ts`). The real charges of the task (its total and per session) are on the tab "Costs" only
// (rule E-61, ADR-642: until then this tab repeated them).
import { Card } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { ShortId } from '../../calm/ShortId';
import { TimeLabel } from '../../calm/TimeLabel';
import { Sheet } from '../../responsive/Sheet';
import { SessionState } from '../sessions/SessionsTab';
import { BUTTON, CARD_BODY, FACT_VALUE } from '../../screens/task/look';
import { type ReactNode, useEffect, useId, useMemo, useState } from 'react';
import { logTime } from '../../../core/calm/time';
import { rowModel } from '../../../core/chat/claude';
import { formatRuntime, formatUsd } from '../../../core/billing/billing';
import {
  type Cpu,
  type Equivalent,
  loadTaskConsumption,
  type Memory,
  type SessionRow,
  type Sizes,
  type TaskConsumption,
  type WorkvmRow,
} from '../../../core/consumption/consumption';
import { type ServedName, servedText, useServedName } from '../../subscriptions/served';
import {
  machineClock,
  type Machines,
  storedJobs,
  type StoredJobs,
  stillRunning,
  type TestRunRow,
} from '../../../core/consumption/machines';
import {
  JOB_KINDS,
  JOB_PAGES,
  MACHINE_KINDS,
  MACHINE_PAGES,
  type MachineStates,
  macRuntime,
  selectMachineStates,
} from '../../../core/consumption/runtime';
import { PAGE_MAX } from '../../../core/net/pages';
import { show } from '../../../core/store/focus';
import { boundaryOf, setPage } from '../../../core/store/slices/pages';
import { pullPages } from '../../../core/tasks/pull';
import { parseTime } from '../../../core/encoding/time';
import { eventDay, formatNumber, localTimeZone } from '../../../core/i18n';
import '../../../core/i18n/lazy/consumption';
import { formatBytes, formatCores, formatDuration } from '../../../core/monitoring/units';
import { sendErrorCode } from '../../../core/tasks/send';
import { useNow } from '../../countdown/useNow';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useShownState } from '../../hooks/useShownState';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';

type Translate = ReturnType<typeof useI18n>['t'];
type Locale = ReturnType<typeof useI18n>['locale'];
export type Item =
  | {
      readonly kind: 'session';
      readonly row: SessionRow;
      /** The task of the session, whose waits say how its state is shown (`core/sessions/shown.ts`). */
      readonly task: string;
      readonly name: ServedName;
      readonly now: number;
    }
  | { readonly kind: 'workvm'; readonly row: WorkvmRow }
  | { readonly kind: 'test'; readonly row: TestRunRow; readonly now: number };

export function itemKey(item: Item): string {
  switch (item.kind) {
    case 'session':
      return item.row.sessionId;
    case 'workvm':
      return item.row.workvmId;
    case 'test':
      return item.row.runId;
  }
}

/** The time of a row in the breakdown: a session's creation, a work VM's newest measurement, a test run's request. */
function itemTime(item: Item): number {
  switch (item.kind) {
    case 'session':
      return item.row.createdAt;
    case 'workvm':
      return item.row.lastAt;
    case 'test':
      return item.row.requestedAt;
  }
}

/** One newest-first order over all rows (06-web.md section 5.2c), the (unique) key breaking a tie. */
export function newestFirst(a: Item, b: Item): number {
  return itemTime(b) - itemTime(a) || (itemKey(a) < itemKey(b) ? 1 : -1);
}

/** "passed: 2, lost: 1" of the counts per result. */
export function resultsText(t: Translate, locale: Locale, results: Readonly<Record<string, number>>): string {
  return Object.entries(results)
    .map(([result, count]) =>
      t('consumption.result.count', { count: formatNumber(count, locale), result: t(`consumption.result.${result}`) }),
    )
    .join(', ');
}

/** The size a VM reserved: "4 × package (4 cores, 8.0 GiB)" for one of the packages of 1 CPU core, 2 GiB RAM, 15 GiB disk,
 * "standard (4 cores, 8.0 GiB)" for an older one (history); the old size alone when the hub's `sizes` do not name it
 * (a run names exactly one of the two, `parseTestRun`). */
function sizeText(t: Translate, locale: Locale, row: TestRunRow): string {
  if (row.cpus === null || row.memoryMib === null) return row.size!;
  if (row.size === null)
    return t('consumption.size.package', {
      cpus: formatNumber(row.cpus, locale),
      memory: formatBytes(row.memoryMib * 1024 * 1024, locale),
    });
  return t('consumption.size.value', {
    size: row.size,
    cpus: formatNumber(row.cpus, locale),
    memory: formatBytes(row.memoryMib * 1024 * 1024, locale),
  });
}

function MachineRow({ item }: { readonly item: Extract<Item, { kind: 'test' }> }) {
  const { t, locale } = useI18n();
  const row = item.row;
  const figures = {
    // a line of the record: the log time without milliseconds (calm pages C7)
    requested: logTime(row.requestedAt, { locale, timeZone: localTimeZone(), now: item.now }),
    waiting: formatRuntime(row.waitingMs),
    run: formatRuntime(row.runMs),
    result: t(`consumption.result.${row.result}`),
    size: sizeText(t, locale, row),
  };
  return (
    <span data-testid="consumption.test-run" data-run={row.runId} data-result={row.result}>
      {t('consumption.test-run.row', { testrun: row.runId, ...figures })}
    </span>
  );
}

export function cpuText(t: Translate, locale: Locale, cpu: Cpu | null): string {
  if (cpu === null) return t('consumption.not-measured');
  return t('consumption.cpu.short', {
    core: formatDuration(cpu.coreSeconds),
    peak: formatCores(cpu.peakCores, locale),
  });
}

/** The USD equivalent at market prices with its parts per resource (ADR-477 section 7): what had no price is named and
 * left out of the total, and so is the egress nobody measures. That it is a comparison value, never money spent, and
 * what the egress figure counts stand behind the (i) of the card. */
export function equivalentText(t: Translate, locale: Locale, equivalent: Equivalent): string {
  const amount = (micro: number) => formatUsd(micro, locale);
  // a quantity of hours or months may be tiny: three significant digits, never rounded to 0
  const quantity = (value: number) => new Intl.NumberFormat(locale, { maximumSignificantDigits: 3 }).format(value);
  const parts = [
    t('consumption.equivalent.value', {
      amount: amount(equivalent.totalMicroUsd),
      tokens: amount(equivalent.tokensMicroUsd),
    }),
  ];
  for (const item of equivalent.resources) {
    const named = { resource: t(`consumption.resource.${item.resource}`), unit: t(`consumption.unit.${item.unit}`) };
    const priced = item.quantity - item.unpricedQuantity;
    if (priced > 0 || item.amountMicroUsd > 0)
      parts.push(
        t('consumption.equivalent.resource', {
          ...named,
          quantity: quantity(priced),
          amount: amount(item.amountMicroUsd),
        }),
      );
    if (item.unpricedQuantity > 0)
      parts.push(t('consumption.equivalent.unpriced', { ...named, quantity: quantity(item.unpricedQuantity) }));
  }
  if (equivalent.heldMs > 0) parts.push(t('consumption.equivalent.held', { held: formatRuntime(equivalent.heldMs) }));
  // what the egress figure does not cover (ADR-477 section 7): never a complete-looking 0
  parts.push(t('consumption.equivalent.egress-scope'));
  return parts.join(' · ');
}

export function memoryText(t: Translate, locale: Locale, memory: Memory | null): string {
  return memory === null
    ? t('consumption.not-measured')
    : t('consumption.memory.short', { peak: formatBytes(memory.peakBytes, locale) });
}

/** A row of the session table: a session with what the sheet of its row shows (module comment). */
export type SessionItem = Extract<Item, { kind: 'session' }>;

/** All figures of a session in words with the subscriptions that served it: the sheet of its row ("Details"). */
export function SessionText({ item }: { readonly item: SessionItem }) {
  const { t, locale } = useI18n();
  const row = item.row;
  const shown = useShownState(row.sessionId, row.state, item.task);
  return (
    <span data-testid="consumption.session" data-session={row.sessionId} data-role={row.role}>
      {t('consumption.session.row', {
        role: roleName(t, row),
        session: row.sessionId.slice(0, 8),
        model: rowModel(row, t('consumption.model.none')),
        state: t(`task.state.${shown}`),
        runtime: formatRuntime(row.runtimeMs),
        equivalent: formatUsd(row.equivalent.totalMicroUsd, locale),
        tokens: formatNumber(row.tokens, locale),
        value: formatUsd(row.valueMicroUsd, locale),
        cpu: cpuText(t, locale, row.cpu),
        memory: memoryText(t, locale, row.memory),
      })}{' '}
      <span
        data-testid="consumption.session.subscriptions"
        data-current={row.subscriptions?.current?.subscriptionId ?? ''}
      >
        {servedText(t, locale, row.subscriptions, item.name, item.now)}
      </span>
    </span>
  );
}

/** "Main session", "Subagent (level 2)". */
export function roleName(t: Translate, row: SessionRow): string {
  return row.role === 'main' ? t('consumption.role.main') : t('consumption.role.subagent', { depth: row.depth });
}

/** The columns of the session table, as the prototype's: Session, Model, State, Tokens, Runtime and the row menu. */
function sessionColumns(t: Translate, locale: Locale, open: (id: string) => void): readonly Column<SessionItem>[] {
  return [
    {
      id: 'session',
      header: t('consumption.col.session'),
      kind: 'title',
      cell: (item) => (
        <span className="flex min-w-0 flex-wrap items-center gap-2" data-testid="consumption.session.name">
          {roleName(t, item.row)}
          <ShortId id={item.row.sessionId} testId="consumption.session.id" />
        </span>
      ),
    },
    {
      id: 'model',
      header: t('consumption.col.model'),
      kind: 'extra',
      cell: (item) => <span className="font-normal">{rowModel(item.row, t('consumption.model.none'))}</span>,
    },
    {
      id: 'state',
      header: t('consumption.col.state'),
      kind: 'status',
      cell: (item) => <SessionState session={item.row.sessionId} state={item.row.state} task={item.task} />,
    },
    {
      id: 'tokens',
      header: t('consumption.col.tokens'),
      kind: 'num',
      cell: (item) => <span data-testid="consumption.session.tokens">{formatNumber(item.row.tokens, locale)}</span>,
    },
    {
      id: 'runtime',
      header: t('consumption.col.runtime'),
      kind: 'num',
      cell: (item) => <span data-testid="consumption.session.runtime">{formatRuntime(item.row.runtimeMs)}</span>,
    },
    {
      id: 'menu',
      header: t('consumption.col.menu'),
      kind: 'menu',
      cell: (item) => (
        <RowMenu
          name={roleName(t, item.row)}
          items={[
            {
              id: 'details',
              label: t('consumption.session.details'),
              onSelect: () => open(item.row.sessionId),
              testId: 'consumption.session.details',
            },
          ]}
          testId="consumption.session.menu"
        />
      ),
    },
  ];
}

/** The ten newest sessions of the task as the design's table below the figures, every figure of a session in its sheet;
 *  `total`: how many the task has, as the hub counts them. */
function SessionTable({
  items,
  total,
  allTo,
}: {
  readonly items: readonly SessionItem[];
  readonly total: number;
  readonly allTo: string;
}) {
  const { t, locale } = useI18n();
  const [open, setOpen] = useState<string | null>(null);
  const shown = open === null ? undefined : items.find((item) => item.row.sessionId === open);
  return (
    <div className="-mx-4 -mb-4 min-w-0 border-t border-gray-200 px-4" data-testid="consumption.sessions">
      <Overview total={total} allTo={allTo} testId="consumption.sessions.overview">
        <div className="-mx-4">
          <ResponsiveTable
            label={t('consumption.sessions')}
            columns={sessionColumns(t, locale, setOpen)}
            rows={items}
            getKey={itemKey}
            rowAttributes={(item) => ({
              'data-testid': 'consumption.session.row',
              'data-session': item.row.sessionId,
              'data-role': item.row.role,
            })}
            testId="consumption.sessions.table"
          />
        </div>
      </Overview>
      {shown !== undefined && (
        <Sheet
          title={roleName(t, shown.row)}
          testId="consumption.session.sheet"
          onClose={() => setOpen(null)}
          dismiss={t('consumption.session.close')}
        >
          <p className="text-sm text-gray-900">
            <SessionText item={shown} />
          </p>
        </Sheet>
      )}
    </div>
  );
}

/** A row of the breakdown below the sessions: a work VM or a test run. */
export type MachineItem = Exclude<Item, { kind: 'session' }>;

export function BreakdownRow({ item }: RowProps<MachineItem>) {
  const { t, locale } = useI18n();
  if (item.kind === 'test') return <MachineRow item={item} />;
  const vm = item.row;
  return (
    <span data-testid="consumption.workvm" data-workvm={vm.workvmId}>
      {t('consumption.workvm.row', {
        workvm: vm.workvmId,
        session: vm.sessionId.slice(0, 8),
        runtime: formatRuntime(vm.measuredMs),
        cpu: cpuText(t, locale, vm.cpu),
        memory: memoryText(t, locale, vm.memory),
      })}
    </span>
  );
}

/** A fact of the design's facts list (`PROTO.facts`): the label beside its value from a small screen, a hairline
 *  between the facts. */
function Figure({
  label,
  testId,
  children,
}: {
  readonly label: string;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  return (
    <div className="grid min-w-0 grid-cols-1 gap-1 border-b border-gray-200 py-2 last:border-b-0 sm:grid-cols-[160px_minmax(0,1fr)] sm:gap-4">
      <dt className="text-sm text-gray-600">{label}</dt>
      <dd className={FACT_VALUE} data-testid={testId}>
        {children}
      </dd>
    </div>
  );
}

/** The events of the task's machines and what follows from them at `now` (module comment). */
export interface MachineView {
  readonly states: MachineStates;
  /** Null until the events are read, false when they could not be read: then nothing of them is known (never 0). */
  readonly known: boolean | null;
  /** The page limit left older events out: the figures of the machines miss them (a note says so). */
  readonly cut: boolean;
  /** The bounded event store dropped events of the machines while the tab was open: the figures miss them (a note). */
  readonly evicted: boolean;
  readonly now: number;
  readonly figures: Machines;
  /** The stored jobs, none until their own pull is done. */
  readonly jobs: StoredJobs;
  /** Whether the pull of the stored jobs could not be read. */
  readonly jobsFailed: boolean;
  /** Older stored jobs were left out by the page limit or dropped by the event store (a note says so). */
  readonly jobsCut: boolean;
  /** The events of stored jobs this browser could not read: the figure misses them (a note says so). */
  readonly jobsUnread: number;
}

const NO_SESSIONS: readonly SessionRow[] = [];
const NO_MACHINES: MachineStates = { macs: [], testRuns: [], jobs: [], jobsUnread: 0 };
const NO_SIZES: Sizes = {};

/**
 * Pulls at most `pages` pages of the task's events of `kinds`, whichever page of the chat is loaded, as the paged list
 * `key`: whether they are read (null: not yet, false: they could not be), whether the page limit left older ones out
 * (`cut`, ADR-086 section 1: never every page) and whether the bounded event store dropped some (`evicted`, kept until
 * the next read is done: that read starts the boundary of the list anew while the figures still miss the events).
 */
function usePulled(
  org: string,
  wg: string | undefined,
  task: string,
  key: string,
  kinds: readonly string[],
  pages: number,
  attempt: number,
): Pick<MachineView, 'known' | 'cut' | 'evicted'> {
  const { app } = useAppEnv();
  const [pulled, setPulled] = useState<{
    readonly task: string;
    readonly ok: boolean;
    readonly cut: boolean;
    readonly dropped: boolean;
  } | null>(null);
  const page = useStore((state) => state.pages[key], app.store);
  useEffect(() => {
    if (wg === undefined) return undefined;
    let live = true;
    const done = (ok: boolean, cut: boolean) => {
      if (live) setPulled({ task, ok, cut, dropped: false });
    };
    // the list of the events, from the bottom (boundary 0) again for each read
    setPage(app.store, key, { status: 'ready', before: null, list: { scope: wg, query: { kinds, task } } });
    // every opening of the tab, "Reload" and a resync read anew: while the tab was closed the live channel skipped the
    // task's test runs (`attempt` only counts the rounds)
    pullPages(app.tasks, org, wg, { kinds, task, pages }).then(
      (read) => done(true, read.cut),
      () => done(false, false),
    );
    return () => {
      live = false;
      if (boundaryOf(app.store.getState().pages[key]) > 0)
        setPulled((last) => (last === null ? null : { ...last, dropped: true }));
    };
  }, [app, org, wg, task, key, kinds, pages, attempt]);
  return {
    known: pulled?.task === task ? pulled.ok : null,
    cut: pulled?.task === task && pulled.cut,
    evicted: boundaryOf(page) > 0 || (pulled?.task === task && pulled.dropped),
  };
}

/** The machines of `task`; `withJobs` false: the stored jobs are not read (the page of the breakdown shows none). */
export function useMachines(
  org: string,
  wg: string | undefined,
  task: string,
  found: TaskConsumption | null,
  retry: number,
  withJobs = true,
): MachineView {
  const { app } = useAppEnv();
  const select = useMemo(() => (wg === undefined ? () => NO_MACHINES : selectMachineStates(wg, task)), [wg, task]);
  const states = useStore(select, app.store);
  // while the tab is mounted it shows the task and its machine events as a paged list (core/store/focus.ts,
  // slices/pages.ts): the live channel stores the task's test runs (a bulk kind it skips for a task no view
  // shows), the bounded event store keeps the list's events before everything else and raises its boundary when it
  // still drops one (then a note says so), and a resync of the channel reads the events again
  const [resynced, setResynced] = useState(0);
  const key = `consumption ${wg ?? ''} ${task}`;
  // the list of the stored jobs is never shown (`focus.ts`): the event store drops them before the machine events and
  // still raises the boundary of their list
  const jobsKey = `consumption jobs ${wg ?? ''} ${task}`;
  useEffect(() => {
    if (wg === undefined) return undefined;
    const release = show(app.store, { scope: wg, task, key, refresh: () => setResynced((n) => n + 1) });
    return () => {
      release();
      app.store.update('pages', (pages) => {
        const rest = { ...pages };
        delete rest[key];
        delete rest[jobsKey];
        return rest;
      });
    };
  }, [app, wg, task, key, jobsKey]);
  const attempt = retry + resynced;
  const { known, cut, evicted } = usePulled(org, wg, task, key, MACHINE_KINDS, MACHINE_PAGES, attempt);
  const stored = usePulled(org, withJobs ? wg : undefined, task, jobsKey, JOB_KINDS, JOB_PAGES, attempt);
  // by the newest state of each machine: the clock stops once everything has ended (a Mac's running flag does not
  // depend on the time); read once per change of the events, not at every tick
  const running = useMemo(() => stillRunning(states.testRuns) || macRuntime(states.macs, 0).running, [states]);
  const now = useNow(running, 1000);
  const sizes = found?.sizes ?? NO_SIZES;
  // the events are read once per change; a tick only applies the time to what grows with it (KOR-35, `machineClock`)
  const clock = useMemo(() => machineClock(states.testRuns, sizes), [states, sizes]);
  const figures = useMemo(() => clock(now), [clock, now]);
  // a job the chat had read before shows only with the others and the note on where they end
  const jobs = useMemo(() => storedJobs(stored.known === true ? states.jobs : []), [states, stored.known]);
  const jobsFailed = stored.known === false;
  const jobsCut = stored.known === true && (stored.cut || stored.evicted);
  const jobsUnread = stored.known === true ? states.jobsUnread : 0;
  return useMemo(
    () => ({ states, known, cut, evicted, now, figures, jobs, jobsFailed, jobsCut, jobsUnread }),
    [states, known, cut, evicted, now, figures, jobs, jobsFailed, jobsCut, jobsUnread],
  );
}

/** The test runs of the summary: their number by result, waiting and run time (ADR-477 section 6). */
function machineText(t: Translate, locale: Locale, view: MachineView): string {
  const { testRuns, testResults, testWaitingMs, testRunMs } = view.figures.summary;
  if (view.known !== true)
    return t(view.known === null ? 'consumption.machines.loading' : 'consumption.machines.unknown');
  if (testRuns === 0) return t('consumption.machines.none');
  return t('consumption.machines.value', {
    count: formatNumber(testRuns, locale),
    results: resultsText(t, locale, testResults),
    waiting: formatRuntime(testWaitingMs),
    run: formatRuntime(testRunMs),
  });
}

/** What the machine events miss: older ones the page limit left out, and those the event store dropped. */
export function MachineNotes({ machines }: { readonly machines: MachineView }) {
  const { t, locale } = useI18n();
  if (machines.known !== true) return null;
  return (
    <>
      {machines.cut && (
        <p className="text-sm text-gray-700" data-testid="consumption.machines-cut">
          {t('consumption.machines.cut', { events: formatNumber(MACHINE_PAGES * PAGE_MAX, locale) })}
        </p>
      )}
      {machines.evicted && (
        <p className="text-sm text-gray-700" data-testid="consumption.machines-evicted">
          {t('consumption.machines.evicted')}
        </p>
      )}
    </>
  );
}

/** The summary and the split per model (module comment). */
function Summary({
  found,
  machines,
  sessions,
  pages,
  reload,
}: {
  readonly found: TaskConsumption;
  readonly machines: MachineView;
  readonly sessions: readonly SessionItem[];
  /** The address the pages of the two lists stand below. */
  readonly pages: string;
  readonly reload: ReactNode;
}) {
  const { t, locale } = useI18n();
  const id = useId();
  const machinesKnown = machines.known;
  const now = machines.now;
  const testRuns = machines.figures.summary.testRuns;
  const jobs = machines.jobs;
  const total = found.total;
  const bases = total.valueBases.map((basis) => t(`consumption.basis.${basis}`)).join(', ');
  return (
    <Card
      title={t('consumption.heading')}
      info={
        <Info topic={t('consumption.heading')} testId="consumption.info">
          {t('consumption.intro')}
          {t('consumption.reserved.info')}
          {t('consumption.equivalent.egress-info')}
        </Info>
      }
      titleId={id}
      headBelow={8}
      tools={reload}
    >
      <div className={CARD_BODY}>
        <dl className="flex min-w-0 flex-col" data-testid="consumption.summary">
          <Figure label={t('consumption.equivalent')} testId="consumption.equivalent">
            {equivalentText(t, locale, total.equivalent)}
          </Figure>
          <Figure label={t('consumption.tokens')} testId="consumption.tokens">
            {t('consumption.tokens.value', {
              tokens: formatNumber(total.tokens, locale),
              input: formatNumber(total.inputTokens, locale),
              output: formatNumber(total.outputTokens, locale),
              cacheRead: formatNumber(total.cacheReadTokens, locale),
              cacheWrite: formatNumber(total.cacheWriteTokens, locale),
              thinking: formatNumber(total.thinkingTokens, locale),
              requests: formatNumber(total.requests, locale),
            })}
          </Figure>
          <Figure label={t('consumption.value')} testId="consumption.value">
            {total.valueBases.length === 0
              ? t('consumption.value.none')
              : t('consumption.value.value', { amount: formatUsd(total.valueMicroUsd, locale), bases })}
          </Figure>
          <Figure label={t('consumption.runtime')} testId="consumption.runtime">
            {machinesKnown === true
              ? t('consumption.runtime.value', {
                  sessions: formatRuntime(total.runtimeMs),
                  workvms: formatRuntime(total.workvmMeasuredMs),
                  macs: formatRuntime(macRuntime(machines.states.macs, now).ms),
                })
              : t(
                  machinesKnown === null
                    ? 'consumption.runtime.machines-loading'
                    : 'consumption.runtime.machines-unknown',
                  {
                    sessions: formatRuntime(total.runtimeMs),
                    workvms: formatRuntime(total.workvmMeasuredMs),
                  },
                )}
          </Figure>
          <Figure label={t('consumption.cpu')} testId="consumption.cpu">
            {total.cpu === null
              ? t('consumption.not-measured')
              : t('consumption.cpu.value', {
                  core: formatDuration(total.cpu.coreSeconds),
                  mean: formatCores(total.cpu.meanCores, locale),
                  peak: formatCores(total.cpu.peakCores, locale),
                })}
          </Figure>
          <Figure label={t('consumption.memory')} testId="consumption.memory">
            {total.memory === null
              ? t('consumption.not-measured')
              : t('consumption.memory.value', {
                  mean: formatBytes(total.memory.meanBytes, locale),
                  peak: formatBytes(total.memory.peakBytes, locale),
                  gibHours: formatCores(total.memory.gibHours, locale),
                })}
          </Figure>
          <Figure label={t('consumption.test-runs')} testId="consumption.test-runs">
            {machineText(t, locale, machines)}
          </Figure>
          {/* only a task with jobs stored before work VMs stopped being logged (ADR-3022) shows them */}
          {(machines.jobsFailed || jobs.count > 0 || machines.jobsUnread > 0) && (
            <Figure label={t('consumption.jobs')} testId="consumption.jobs">
              {machines.jobsFailed || jobs.count === 0
                ? t('consumption.machines.unknown')
                : t('consumption.jobs.value', {
                    count: formatNumber(jobs.count, locale),
                    results: resultsText(t, locale, jobs.results),
                    run: formatRuntime(jobs.runMs),
                  })}
            </Figure>
          )}
          <Figure label={t('consumption.reserved')} testId="consumption.reserved">
            {machinesKnown !== true
              ? t(machinesKnown === null ? 'consumption.machines.loading' : 'consumption.machines.unknown')
              : t('consumption.reserved.value', {
                  unmeasured:
                    testRuns === 0
                      ? t('consumption.reserved.measured')
                      : t('consumption.reserved.unmeasured', { tests: formatNumber(testRuns, locale) }),
                })}
          </Figure>
          <Figure label={t('consumption.measured-at')} testId="consumption.measured-at">
            {found.measuredAt === null ? (
              t('consumption.measured-at.none')
            ) : (
              <TimeLabel at={parseTime(found.measuredAt)} now={now} testId="consumption.measured-at.time" />
            )}
          </Figure>
        </dl>
        <MachineNotes machines={machines} />
        {machines.jobsCut && (
          <p className="text-sm text-gray-700" data-testid="consumption.jobs-cut">
            {t('consumption.jobs.cut')}
          </p>
        )}
        {machines.jobsUnread > 0 && (
          <p className="text-sm text-gray-700" data-testid="consumption.jobs-unread">
            {t('consumption.jobs.unread', { events: formatNumber(machines.jobsUnread, locale) })}
          </p>
        )}
        {found.models.length > 0 && (
          <>
            <h3 className="border-t border-gray-200 pt-4 text-sm font-semibold text-gray-900">
              {t('consumption.models')}
            </h3>
            <dl className="flex min-w-0 flex-col" data-testid="consumption.models">
              {found.models.map((model) => (
                <Figure
                  key={model.modelId ?? ''}
                  label={rowModel(model, t('consumption.model.unknown'))}
                  testId="consumption.model"
                >
                  {t('consumption.model.row', {
                    tokens: formatNumber(model.tokens, locale),
                    requests: formatNumber(model.requests, locale),
                    value: formatUsd(model.valueMicroUsd, locale),
                  })}
                </Figure>
              ))}
            </dl>
          </>
        )}
        {sessions.length > 0 && <SessionTable items={sessions} total={total.sessions} allTo={`${pages}/sessions`} />}
      </div>
    </Card>
  );
}

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly found: TaskConsumption }
  | { readonly status: 'error'; readonly code: string };

/** How often the figures are read again while the task works: the tokens come with every request, CPU and memory
 * with every rollup pass (5 minutes). */
export const REFRESH_MS = 60_000;

/**
 * The consumption of the task, read again when its state changes, every `REFRESH_MS` while it works (`working`), after
 * a reconnect and on request (module comment).
 */
export function useConsumption(
  taskId: string,
  stateAt: string | undefined,
  working: boolean,
): readonly [Read, () => void] {
  const { app } = useAppEnv();
  const [reload, setReload] = useState(0);
  useLiveReload(app.store, () => setReload((n) => n + 1));
  const tick = useNow(working, REFRESH_MS);
  // a new tick every `REFRESH_MS` while the task works (the time of the tick only marks the round)
  const round = working ? tick : 0;
  const [read, setRead] = useState<{ readonly task: string; readonly value: Read } | null>(null);
  useEffect(() => {
    let live = true;
    // a failed re-read shows its failure: the figures of an earlier read are no longer what the database holds (owner
    // rule 2026-12-10)
    const done = (value: Read) => {
      if (live) setRead({ task: taskId, value });
    };
    loadTaskConsumption(app.tasks, taskId, OVERVIEW_LIMIT).then(
      (found) => done({ status: 'ready', found }),
      (failure: unknown) => done({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, taskId, stateAt, reload, round]);
  return [read?.task === taskId ? read.value : { status: 'loading' }, () => setReload((n) => n + 1)];
}

/**
 * The time the test-run rows are built with: such a row shows its times with the date unless it is today
 * (`formatEventTime` through `logTime`), so its text changes with the clock only when the local date does. A tick within
 * the day keeps those rows as they are, and the list renders none of them anew (KOR-35). The session rows are not such
 * rows: their "first … / last …" are relative words (`servedText`) and take the clock of every tick.
 */
export function useDayNow(now: number): number {
  const { locale } = useI18n();
  const [kept, setKept] = useState(now);
  const options = { locale, timeZone: localTimeZone() };
  if (eventDay(kept, options) === eventDay(now, options)) return kept;
  setKept(now);
  return now;
}

/** The breakdown of the work VMs and test runs in its one order. */
export const machineItems = (vms: readonly WorkvmRow[], runs: readonly TestRunRow[], now: number): MachineItem[] =>
  [
    ...vms.map((vm): MachineItem => ({ kind: 'workvm', row: vm })),
    ...runs.map((run): MachineItem => ({ kind: 'test', row: run, now })),
  ].sort(newestFirst);

export function ConsumptionTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const breakdownId = useId();
  // its own title ID: the sessions card and the machines breakdown may show at once (a work VM while the row is unknown)
  const sessionsId = useId();
  const row = useStore((state) => state.tasks.tasks[taskId], app.store);
  const [read, again] = useConsumption(taskId, row?.state_at, row?.state === 'working');
  const [retry, setRetry] = useState(0);
  const machines = useMachines(orgId, row?.wg_id, taskId, read.status === 'ready' ? read.found : null, retry);
  const sessions = read.status === 'ready' ? read.found.sessions : NO_SESSIONS;
  const blocks = useMemo(() => sessions.map((row) => row.subscriptions), [sessions]);
  const name = useServedName(blocks);
  const reload = () => {
    again();
    setRetry((n) => n + 1);
  };
  const pages = `/o/${encodeURIComponent(orgId)}/t/${encodeURIComponent(taskId)}/consumption`;
  const rowNow = useDayNow(machines.now);
  const { testRuns } = machines.figures;
  // the session rows say "first … / last …" in relative words (`servedText`), so they take the clock of every tick
  const sessionItems = useMemo<readonly SessionItem[]>(
    () =>
      read.status === 'ready'
        ? read.found.sessions
            .map((session): SessionItem => ({ kind: 'session', row: session, task: taskId, name, now: machines.now }))
            .sort(newestFirst)
        : [],
    [read, taskId, name, machines.now],
  );
  // the test-run rows are rebuilt only when a row changes: a tick within the day keeps their arrays unless one
  // of them grows (KOR-35, `useDayNow`)
  const items = useMemo<readonly MachineItem[]>(
    () => (read.status === 'ready' ? machineItems(read.found.workvms, testRuns, rowNow) : []),
    [read, testRuns, rowNow],
  );
  const workvms = read.status === 'ready' ? read.found.total.workvms : 0;
  const button = (
    <button type="button" className={`${BUTTON} min-h-11 md:min-h-8`} onClick={reload} data-testid="consumption.reload">
      {t('consumption.reload')}
    </button>
  );
  return (
    <div className="flex min-w-0 flex-col gap-6" data-testid="consumption.tab" data-state={read.status}>
      {read.status === 'loading' && <p className="text-sm text-gray-500">{t('consumption.loading')}</p>}
      {read.status === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="consumption.load-failed" data-code={read.code}>
          {t('consumption.load-failed', { reason: reason(read.code) })}
        </p>
      )}
      {read.status === 'ready' && row !== undefined ? (
        // the design's card: "Reload" in its head, the figures as its facts list, the sessions as its table
        <Summary found={read.found} machines={machines} sessions={sessionItems} pages={pages} reload={button} />
      ) : (
        <span className="self-start">{button}</span>
      )}
      {/* the task row not known yet: no figures of its machines, its sessions already */}
      {read.status === 'ready' && row === undefined && sessionItems.length > 0 && (
        <Card title={t('consumption.sessions')} titleId={sessionsId} headBelow={8}>
          <div className={CARD_BODY}>
            <SessionTable items={sessionItems} total={read.found.total.sessions} allTo={`${pages}/sessions`} />
          </div>
        </Card>
      )}
      {items.length > 0 && (
        <Card
          title={t('consumption.machines-breakdown')}
          titleId={breakdownId}
          // no number beside the title: the test runs are sealed, so nobody counts the breakdown (rule E-58)
          headBelow={16}
        >
          <div className={CARD_BODY}>
            <Overview
              total={null}
              more={Math.max(workvms, items.length) > OVERVIEW_LIMIT}
              allTo={`${pages}/machines`}
              testId="consumption.breakdown.overview"
            >
              <OverviewList
                items={items}
                getKey={itemKey}
                Row={BreakdownRow}
                label={t('consumption.machines-breakdown')}
                framed={false}
                testId="consumption.breakdown"
              />
            </Overview>
          </div>
        </Card>
      )}
    </div>
  );
}
