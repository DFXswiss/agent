// Tab "Consumption" of a task (06-web.md section 5.2c, ADR-477): what the task has consumed, in one presentation of
// three levels - the summary of the whole task (AI tokens and requests, the comparison value with its bases - never
// money spent -, the real charges, the runtime of the sessions, work VMs and dedicated Macs, the CPU core time with
// mean and peak, the memory with mean, peak and GiB-hours, the time of the last measurement), the split per model and
// the breakdown, one row per session and per work VM (a `WindowedList`, newest first). Read from
// `GET /v1/tasks/{task}/consumption` when the tab opens, when the task changes its state, every minute while it works
// (the figures grow), after a reconnect and with "Reload"; the work VM and Mac runtime comes from their sealed state
// events, which the tab pulls itself (`core/consumption/runtime.ts`; "loading" until they are read, never 0) and,
// while it is open, receives live: it shows the task (`core/store/focus.ts`), so the live channel also stores the
// task's test runs and jobs, and a resync or "Reload" pulls them anew. From the
// same pull come the test runs and the work VM jobs (ADR-477 section 6, `core/consumption/machines.ts`): in the summary
// their number by result, the waiting and the run time, and the capacity their VMs reserved - beside the measured use,
// never as use -, in the breakdown one row per test run and per job (all rows in one order, newest first). The pull
// reads at most `MACHINE_PAGES` pages; when older events remain, a line says the figures miss them. A figure that was
// never measured says "not measured", never 0. Every session row also names the Claude subscriptions that served it
// (ADR-103 section 5, `servedText`): an own one as "My subscriptions" names it, another person's by its owner.
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { formatRuntime, formatUsd } from '../../../core/billing/billing';
import {
  type Cpu,
  type Equivalent,
  loadTaskConsumption,
  type Memory,
  type ServedBy,
  type SessionRow,
  type SessionSubscriptions,
  type TaskConsumption,
  type WorkvmRow,
} from '../../../core/consumption/consumption';
import { loadSubscriptions, type SubscriptionRow } from '../../../core/subscriptions/subscriptions';
import { selectDirectory } from '../../../core/tasks/directory';
import '../../../core/i18n/lazy/subusage';
import { personName } from '../../names/names';
import { useTexts } from '../../subscriptions/texts';
import {
  type JobRow,
  type Machines,
  machines as machineFigures,
  stillRunning,
  type TestRunRow,
  vmTimes,
} from '../../../core/consumption/machines';
import {
  MACHINE_KINDS,
  MACHINE_PAGES,
  type MachineStates,
  macRuntime,
  machineRuntime,
  selectMachineStates,
} from '../../../core/consumption/runtime';
import { PAGE_MAX } from '../../../core/net/pages';
import { show } from '../../../core/store/focus';
import { boundaryOf, setPage } from '../../../core/store/slices/pages';
import { pullPages } from '../../../core/tasks/pull';
import { parseTime } from '../../../core/encoding/time';
import { formatEventTime, formatNumber, localTimeZone } from '../../../core/i18n';
import '../../../core/i18n/lazy/consumption';
import { formatBytes, formatCores, formatDuration } from '../../../core/monitoring/units';
import { sendErrorCode } from '../../../core/tasks/send';
import { useNow } from '../../countdown/useNow';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { type RowProps, WindowedList } from '../../lists/WindowedList';
import type { TaskTabProps } from '../../registries/task-tabs';
import { MAX_ROWS, PAGE, sameValue } from '../../screens/members/lists';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';

type Translate = ReturnType<typeof useI18n>['t'];
type Locale = ReturnType<typeof useI18n>['locale'];
/** The name of a subscription that served a session as the reader may read it (`useServedName`). */
export type ServedName = (served: ServedBy) => string;
export type Item =
  | { readonly kind: 'session'; readonly row: SessionRow; readonly name: ServedName; readonly now: number }
  | { readonly kind: 'workvm'; readonly row: WorkvmRow }
  | { readonly kind: 'test'; readonly row: TestRunRow; readonly now: number }
  | { readonly kind: 'job'; readonly row: JobRow; readonly now: number };

function itemKey(item: Item): string {
  switch (item.kind) {
    case 'session':
      return item.row.sessionId;
    case 'workvm':
      return item.row.workvmId;
    case 'test':
      return item.row.runId;
    case 'job':
      return item.row.jobId;
  }
}

/** The time of a row in the breakdown: a session's creation, a work VM's newest measurement, a test run's or job's
 * request. */
function itemTime(item: Item): number {
  switch (item.kind) {
    case 'session':
      return item.row.createdAt;
    case 'workvm':
      return item.row.lastAt;
    default:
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

/** The size a VM reserved: "standard (4 cores, 8.0 GiB)"; a job of a dedicated Mac has none. */
function sizeText(t: Translate, locale: Locale, row: TestRunRow | JobRow): string {
  if (row.size === null || row.cpus === null || row.memoryMib === null) return t('consumption.size.mac');
  return t('consumption.size.value', {
    size: row.size,
    cpus: formatNumber(row.cpus, locale),
    memory: formatBytes(row.memoryMib * 1024 * 1024, locale),
  });
}

function MachineRow({ item }: { readonly item: Extract<Item, { kind: 'test' | 'job' }> }) {
  const { t, locale } = useI18n();
  const row = item.row;
  const figures = {
    requested: formatEventTime(row.requestedAt, { locale, timeZone: localTimeZone(), now: item.now }),
    waiting: formatRuntime(row.waitingMs),
    run: formatRuntime(row.runMs),
    result: t(`consumption.result.${row.result}`),
    size: sizeText(t, locale, row),
  };
  if (item.kind === 'test')
    return (
      <span data-testid="consumption.test-run" data-run={item.row.runId} data-result={row.result}>
        {t('consumption.test-run.row', { testrun: item.row.runId, ...figures })}
      </span>
    );
  return (
    <span data-testid="consumption.job" data-job={item.row.jobId} data-result={row.result}>
      {t('consumption.job.row', { job: item.row.jobId, machine: item.row.workvmId, ...figures })}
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
 * left out of the total; it is a comparison value, never money spent. */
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
  // what the egress figure covers and what it does not (ADR-477 section 7): never a complete-looking 0
  parts.push(t('consumption.equivalent.egress-scope'));
  return parts.join(' · ');
}

export function memoryText(t: Translate, locale: Locale, memory: Memory | null): string {
  return memory === null
    ? t('consumption.not-measured')
    : t('consumption.memory.short', { peak: formatBytes(memory.peakBytes, locale) });
}

/** Which Claude subscriptions served a session (ADR-103 section 5): each named, with its tokens, its share of the
 * session's tokens and its first and last use, the one in use now marked; `none` with the access of a session that
 * runs on no subscription; the tokens no subscription holds. An older hub sends nothing: "not reported". */
export function servedText(
  t: Translate,
  locale: Locale,
  found: SessionSubscriptions | null,
  name: ServedName,
  now: number,
): string {
  if (found === null) return t('consumption.subscriptions.unknown');
  const when = (at: number) => formatEventTime(at, { locale, timeZone: localTimeZone(), now });
  const parts = found.served.map((served) =>
    t('consumption.subscriptions.entry', {
      name: name(served),
      now: served.subscriptionId === found.current ? t('consumption.subscriptions.now') : '',
      tokens: formatNumber(served.tokens, locale),
      share: new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 1 }).format(served.tokenShare),
      first: when(served.firstAt),
      last: when(served.lastAt),
    }),
  );
  // the names of the access kinds the notifications use; an access no catalog names yet shows as the hub sends it
  const access =
    found.access === null
      ? t('consumption.access.none')
      : ACCESS_KINDS.includes(found.access)
        ? t(`notifications.access.${found.access}`)
        : found.access;
  const lines = [
    parts.length > 0
      ? t('consumption.subscriptions', { list: parts.join('; ') })
      : t('consumption.subscriptions.empty'),
  ];
  if (found.access !== 'subscription') lines.push(t('consumption.subscriptions.none', { access }));
  if (found.unattributedTokens > 0)
    lines.push(t('consumption.subscriptions.unattributed', { tokens: formatNumber(found.unattributedTokens, locale) }));
  return lines.join(' · ');
}

/** The names of the subscriptions that served the task's sessions as the reader may read them: an own record as "My
 * subscriptions" names it (its records are opened once, only when an own record served a session), another person's
 * as "subscription of <person>". */
export function useServedName(orgId: string, sessions: readonly SessionRow[]): ServedName {
  const { app } = useAppEnv();
  const { t, rowName, locale } = useTexts();
  const me = useStore((state) => state.me.userId, app.store);
  const directory = useStore(selectDirectory(orgId), app.store);
  const own = sessions.some((row) => row.subscriptions?.served.some((served) => served.ownerId === me) === true);
  const [rows, setRows] = useState<ReadonlyMap<string, SubscriptionRow> | null>(null);
  useEffect(() => {
    if (!own || rows !== null) return undefined;
    let live = true;
    loadSubscriptions(app.tasks).then(
      (found) => live && setRows(new Map(found.map((row) => [row.key, row]))),
      () => live && setRows(new Map()),
    );
    return () => {
      live = false;
    };
  }, [app, own, rows]);
  // one namer while what it names by stays the same, so the breakdown is not rebuilt on every render
  return useCallback<ServedName>(
    (served) => {
      if (served.ownerId !== me) return t('subusage.foreign', { name: personName(t, directory, served.ownerId) });
      const row = rows?.get(served.subscriptionId);
      return row === undefined ? t('subscriptions.unnamed') : rowName(row);
    },
    // `t` and `rowName` are new functions on every render and change only with the locale
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [me, directory, rows, locale],
  );
}

function BreakdownRow({ item }: RowProps<Item>) {
  const { t, locale } = useI18n();
  if (item.kind === 'test' || item.kind === 'job') return <MachineRow item={item} />;
  if (item.kind === 'workvm') {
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
  const row = item.row;
  return (
    <span data-testid="consumption.session" data-session={row.sessionId} data-role={row.role}>
      {t('consumption.session.row', {
        role: row.role === 'main' ? t('consumption.role.main') : t('consumption.role.subagent', { depth: row.depth }),
        session: row.sessionId.slice(0, 8),
        model: row.modelId ?? t('consumption.model.none'),
        state: t(`task.state.${row.state}`),
        runtime: formatRuntime(row.runtimeMs),
        equivalent: formatUsd(row.equivalent.totalMicroUsd, locale),
        tokens: formatNumber(row.tokens, locale),
        value: formatUsd(row.valueMicroUsd, locale),
        charged: formatUsd(row.chargedMicroUsd, locale),
        cpu: cpuText(t, locale, row.cpu),
        memory: memoryText(t, locale, row.memory),
      })}{' '}
      <span data-testid="consumption.session.subscriptions" data-current={row.subscriptions?.current ?? ''}>
        {servedText(t, locale, row.subscriptions, item.name, item.now)}
      </span>
    </span>
  );
}

function Figure({
  label,
  testId,
  children,
}: {
  readonly label: string;
  readonly testId: string;
  readonly children: string;
}) {
  return (
    <div className="flex min-w-0 flex-col">
      <dt className="text-xs text-gray-600">{label}</dt>
      <dd className="break-words" data-testid={testId}>
        {children}
      </dd>
    </div>
  );
}

/** The events of the task's machines and what follows from them at `now` (module comment). */
interface MachineView {
  readonly states: MachineStates;
  /** Null until the events are read, false when they could not be read: then nothing of them is known (never 0). */
  readonly known: boolean | null;
  /** The page limit left older events out: the figures of the machines miss them (a note says so). */
  readonly cut: boolean;
  /** The bounded event store dropped events of the machines while the tab was open: the figures miss them (a note). */
  readonly evicted: boolean;
  readonly now: number;
  readonly figures: Machines;
  /** Work VMs that were up but have no measured row: the use inside them was not measured. */
  readonly unmeasured: number;
}

const NO_SESSIONS: readonly SessionRow[] = [];
/** The access kinds the notifications name (`notifications.access.*`). */
const ACCESS_KINDS: readonly string[] = ['subscription', 'api_key', 'platform'];
const NO_MACHINES: MachineStates = { workvms: [], macs: [], timedWorkvms: [], testRuns: [], jobs: [] };

function useMachines(
  org: string,
  wg: string | undefined,
  task: string,
  found: TaskConsumption | null,
  retry: number,
): MachineView {
  const { app } = useAppEnv();
  const select = useMemo(() => (wg === undefined ? () => NO_MACHINES : selectMachineStates(wg, task)), [wg, task]);
  const states = useStore(select, app.store);
  // the events of the task's work VMs, Macs, test runs and jobs, whichever page of the chat is loaded
  // `cut`: the page limit left older events out (ADR-086 section 1: never every page), so the figures miss them
  const [pulled, setPulled] = useState<{ readonly task: string; readonly ok: boolean; readonly cut: boolean } | null>(
    null,
  );
  // while the tab is mounted it shows the task and its machine events as a paged list (core/store/focus.ts,
  // slices/pages.ts): the live channel stores the task's test runs and jobs (bulk kinds it skips for a task no view
  // shows), the bounded event store keeps the list's events before everything else and raises its boundary when it
  // still drops one (then a note says so), and a resync of the channel reads the events again
  const [resynced, setResynced] = useState(0);
  const key = `consumption ${wg ?? ''} ${task}`;
  const page = useStore((state) => state.pages[key], app.store);
  useEffect(() => {
    if (wg === undefined) return undefined;
    const release = show(app.store, { scope: wg, task, key, refresh: () => setResynced((n) => n + 1) });
    return () => {
      release();
      app.store.update('pages', (pages) => {
        const rest = { ...pages };
        delete rest[key];
        return rest;
      });
    };
  }, [app, wg, task, key]);
  const attempt = retry + resynced;
  useEffect(() => {
    if (wg === undefined) return undefined;
    let live = true;
    const done = (ok: boolean, cut: boolean) => {
      if (live) setPulled({ task, ok, cut });
    };
    // the list of the machine events, from the bottom (boundary 0) again for each read
    setPage(app.store, key, {
      status: 'ready',
      before: null,
      list: { scope: wg, query: { kinds: MACHINE_KINDS, task } },
    });
    // every opening of the tab, "Reload" and a resync read anew: while the tab was closed the live channel skipped the
    // task's test runs and jobs (`attempt` only counts the rounds)
    pullPages(app.tasks, org, wg, { kinds: MACHINE_KINDS, task, pages: MACHINE_PAGES }).then(
      (read) => done(true, read.cut),
      () => done(false, false),
    );
    return () => {
      live = false;
    };
  }, [app, org, wg, task, key, attempt]);
  const known = pulled?.task === task ? pulled.ok : null;
  const cut = pulled?.task === task && pulled.cut;
  const evicted = boundaryOf(page) > 0;
  // by the newest state of each machine: the clock stops once everything has ended (a Mac's running flag does not
  // depend on the time)
  const running = stillRunning(states.testRuns, states.jobs, states.timedWorkvms) || macRuntime(states.macs, 0).running;
  const now = useNow(running, 1000);
  const figures = useMemo(() => machineFigures(states.testRuns, states.jobs, states.timedWorkvms, now), [states, now]);
  const unmeasured = useMemo(() => {
    const measured = new Set(found?.workvms.map((vm) => vm.workvmId) ?? []);
    return [...vmTimes(states.timedWorkvms, now)].filter(([id, vm]) => vm.upMs > 0 && !measured.has(id)).length;
  }, [found, states, now]);
  return useMemo(
    () => ({ states, known, cut, evicted, now, figures, unmeasured }),
    [states, known, cut, evicted, now, figures, unmeasured],
  );
}

/** The test runs or jobs of the summary: their number by result, waiting and run time (ADR-477 section 6). */
function machineText(
  t: Translate,
  locale: Locale,
  view: MachineView,
  count: number,
  results: Readonly<Record<string, number>>,
  waitingMs: number,
  runMs: number,
): string {
  if (view.known !== true)
    return t(view.known === null ? 'consumption.machines.loading' : 'consumption.machines.unknown');
  if (count === 0) return t('consumption.machines.none');
  return t('consumption.machines.value', {
    count: formatNumber(count, locale),
    results: resultsText(t, locale, results),
    waiting: formatRuntime(waitingMs),
    run: formatRuntime(runMs),
  });
}

/** The summary and the split per model (module comment). */
function Summary({ found, machines }: { readonly found: TaskConsumption; readonly machines: MachineView }) {
  const { t, locale } = useI18n();
  const id = useId();
  const machinesKnown = machines.known;
  const now = machines.now;
  const runtime = machineRuntime(machines.states, now);
  const summary = machines.figures.summary;
  const total = found.total;
  const bases = total.valueBases.map((basis) => t(`consumption.basis.${basis}`)).join(', ');
  return (
    <section className="flex min-w-0 flex-col gap-3 rounded border border-gray-200 p-3" aria-labelledby={id}>
      <h2 id={id} className="font-semibold">
        {t('consumption.heading')}
      </h2>
      <p className="text-sm text-gray-700">{t('consumption.intro')}</p>
      <dl className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2" data-testid="consumption.summary">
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
        <Figure label={t('consumption.charged')} testId="consumption.charged">
          {formatUsd(total.chargedMicroUsd, locale)}
        </Figure>
        <Figure label={t('consumption.runtime')} testId="consumption.runtime">
          {machinesKnown === true
            ? t('consumption.runtime.value', {
                sessions: formatRuntime(total.runtimeMs),
                workvms: formatRuntime(runtime.workvms.ms),
                macs: formatRuntime(runtime.macs.ms),
              })
            : t(
                machinesKnown === null
                  ? 'consumption.runtime.machines-loading'
                  : 'consumption.runtime.machines-unknown',
                {
                  sessions: formatRuntime(total.runtimeMs),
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
          {machineText(
            t,
            locale,
            machines,
            summary.testRuns,
            summary.testResults,
            summary.testWaitingMs,
            summary.testRunMs,
          )}
        </Figure>
        <Figure label={t('consumption.jobs')} testId="consumption.jobs">
          {machineText(t, locale, machines, summary.jobs, summary.jobResults, summary.jobWaitingMs, summary.jobRunMs)}
        </Figure>
        <Figure label={t('consumption.reserved')} testId="consumption.reserved">
          {machinesKnown !== true
            ? t(machinesKnown === null ? 'consumption.machines.loading' : 'consumption.machines.unknown')
            : t('consumption.reserved.value', {
                core: formatCores(summary.reservedCoreHours, locale),
                gib: formatCores(summary.reservedGibHours, locale),
                unmeasured:
                  summary.testRuns === 0 && machines.unmeasured === 0
                    ? t('consumption.reserved.measured')
                    : t('consumption.reserved.unmeasured', {
                        tests: formatNumber(summary.testRuns, locale),
                        workvms: formatNumber(machines.unmeasured, locale),
                      }),
              })}
        </Figure>
        <Figure label={t('consumption.measured-at')} testId="consumption.measured-at">
          {found.measuredAt === null
            ? t('consumption.measured-at.none')
            : formatEventTime(parseTime(found.measuredAt), { locale, timeZone: localTimeZone(), now })}
        </Figure>
      </dl>
      {machinesKnown === true && machines.cut && (
        <p className="text-sm text-gray-700" data-testid="consumption.machines-cut">
          {t('consumption.machines.cut', { events: formatNumber(MACHINE_PAGES * PAGE_MAX, locale) })}
        </p>
      )}
      {machinesKnown === true && machines.evicted && (
        <p className="text-sm text-gray-700" data-testid="consumption.machines-evicted">
          {t('consumption.machines.evicted')}
        </p>
      )}
      {found.models.length > 0 && (
        <>
          <h3 className="font-semibold">{t('consumption.models')}</h3>
          <dl className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2" data-testid="consumption.models">
            {found.models.map((model) => (
              <Figure
                key={model.modelId ?? ''}
                label={model.modelId ?? t('consumption.model.unknown')}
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
    </section>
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
 * The consumption of the task, read again when its state changes, every `REFRESH_MS` while it works (`working`),
 * after a reconnect and on request (module comment).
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
    // a failed re-read keeps the figures already shown; the alert is only for figures that are not known
    const done = (value: Read) => {
      if (live)
        setRead((last) =>
          value.status === 'error' && last?.task === taskId && last.value.status === 'ready'
            ? last
            : { task: taskId, value },
        );
    };
    loadTaskConsumption(app.tasks, taskId).then(
      (found) => done({ status: 'ready', found }),
      (failure: unknown) => done({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, taskId, stateAt, reload, round]);
  return [read?.task === taskId ? read.value : { status: 'loading' }, () => setReload((n) => n + 1)];
}

export function ConsumptionTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const breakdownId = useId();
  const row = useStore((state) => state.tasks.tasks[taskId], app.store);
  const [read, again] = useConsumption(taskId, row?.state_at, row?.state === 'working');
  const [retry, setRetry] = useState(0);
  const machines = useMachines(orgId, row?.wg_id, taskId, read.status === 'ready' ? read.found : null, retry);
  const name = useServedName(orgId, read.status === 'ready' ? read.found.sessions : NO_SESSIONS);
  const reload = () => {
    again();
    setRetry((n) => n + 1);
  };
  const items = useMemo<readonly Item[]>(
    () =>
      read.status === 'ready'
        ? [
            ...read.found.sessions.map((session): Item => ({ kind: 'session', row: session, name, now: machines.now })),
            ...read.found.workvms.map((vm): Item => ({ kind: 'workvm', row: vm })),
            ...machines.figures.testRuns.map((run): Item => ({ kind: 'test', row: run, now: machines.now })),
            ...machines.figures.jobs.map((job): Item => ({ kind: 'job', row: job, now: machines.now })),
          ].sort(newestFirst)
        : [],
    [read, machines, name],
  );
  return (
    <div className="flex min-w-0 flex-col gap-3 p-2" data-testid="consumption.tab" data-state={read.status}>
      {read.status === 'loading' && <p>{t('consumption.loading')}</p>}
      {read.status === 'error' && (
        <p role="alert" data-testid="consumption.load-failed" data-code={read.code}>
          {t('consumption.load-failed', { reason: reason(read.code) })}
        </p>
      )}
      {read.status === 'ready' && row !== undefined && <Summary found={read.found} machines={machines} />}
      {items.length > 0 && (
        <section className="flex min-w-0 flex-col gap-2" aria-labelledby={breakdownId}>
          <h2 id={breakdownId} className="font-semibold">
            {t('consumption.breakdown')}
          </h2>
          {read.status === 'ready' && read.found.truncated && (
            <p className="text-sm text-gray-700" data-testid="consumption.truncated">
              {t('consumption.breakdown.truncated')}
            </p>
          )}
          <WindowedList
            listId="task.consumption"
            items={items}
            getKey={itemKey}
            Row={BreakdownRow}
            same={sameValue}
            newest="start"
            page={PAGE}
            maxRows={MAX_ROWS}
            testId="consumption.breakdown"
            className="flex flex-col gap-1 text-sm"
            rowHeight="sm"
          />
        </section>
      )}
      <button
        type="button"
        className="min-h-11 self-start rounded border border-gray-400 px-4"
        onClick={reload}
        data-testid="consumption.reload"
      >
        {t('consumption.reload')}
      </button>
    </div>
  );
}
