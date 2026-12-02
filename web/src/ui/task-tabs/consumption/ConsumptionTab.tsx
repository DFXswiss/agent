// Tab "Consumption" of a task (06-web.md section 5.2c, ADR-477): what the task has consumed, in one presentation of
// three levels - the summary of the whole task (AI tokens and requests, the comparison value with its bases - never
// money spent -, the real charges, the runtime of the sessions, work VMs and dedicated Macs, the CPU core time with
// mean and peak, the memory with mean, peak and GiB-hours, the time of the last measurement), the split per model and
// the breakdown, one row per session and per work VM (a `WindowedList`, newest first). Read from
// `GET /v1/tasks/{task}/consumption` when the tab opens, when the task changes its state, every minute while it works
// (the figures grow), after a reconnect and with "Reload"; the work VM and Mac runtime comes from their sealed state
// events, which the tab pulls itself (`core/consumption/runtime.ts`; "loading" until they are read, never 0). A figure
// that was never measured says "not measured", never 0.
import { useEffect, useId, useMemo, useState } from 'react';
import { formatRuntime, formatUsd } from '../../../core/billing/billing';
import {
  type Cpu,
  loadTaskConsumption,
  type Memory,
  type SessionRow,
  type TaskConsumption,
  type WorkvmRow,
} from '../../../core/consumption/consumption';
import { MACHINE_KINDS, MACHINE_PAGES, machineRuntime, selectMachineStates } from '../../../core/consumption/runtime';
import { pullOnce } from '../../../core/tasks/pull';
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
type Item =
  { readonly kind: 'session'; readonly row: SessionRow } | { readonly kind: 'workvm'; readonly row: WorkvmRow };

const itemKey = (item: Item) => (item.kind === 'session' ? item.row.sessionId : item.row.workvmId);

export function cpuText(t: Translate, locale: Locale, cpu: Cpu | null): string {
  if (cpu === null) return t('consumption.not-measured');
  return t('consumption.cpu.short', {
    core: formatDuration(cpu.coreSeconds),
    peak: formatCores(cpu.peakCores, locale),
  });
}

export function memoryText(t: Translate, locale: Locale, memory: Memory | null): string {
  return memory === null
    ? t('consumption.not-measured')
    : t('consumption.memory.short', { peak: formatBytes(memory.peakBytes, locale) });
}

function BreakdownRow({ item }: RowProps<Item>) {
  const { t, locale } = useI18n();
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
        tokens: formatNumber(row.tokens, locale),
        value: formatUsd(row.valueMicroUsd, locale),
        charged: formatUsd(row.chargedMicroUsd, locale),
        cpu: cpuText(t, locale, row.cpu),
        memory: memoryText(t, locale, row.memory),
      })}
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

/** The summary and the split per model (module comment). */
function Summary({
  found,
  org,
  wg,
  task,
}: {
  readonly found: TaskConsumption;
  readonly org: string;
  readonly wg: string;
  readonly task: string;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const id = useId();
  const select = useMemo(() => selectMachineStates(wg, task), [wg, task]);
  const machines = useStore(select, app.store);
  // the state events of the task's work VMs and Macs, whichever page of the chat is loaded: until they are read the
  // runtime of the machines is not known (never 0)
  const [pulled, setPulled] = useState<{ readonly task: string; readonly ok: boolean } | null>(null);
  useEffect(() => {
    let live = true;
    const done = (ok: boolean) => {
      if (live) setPulled({ task, ok });
    };
    pullOnce(app.tasks, org, wg, { kinds: MACHINE_KINDS, task, pages: MACHINE_PAGES }).then(
      () => done(true),
      () => done(false),
    );
    return () => {
      live = false;
    };
  }, [app, org, wg, task]);
  const machinesKnown = pulled?.task === task ? pulled.ok : null;
  const running =
    machines.workvms.some((vm) => vm.state === 'created') || machines.macs.some((mac) => mac.state === 'assigned');
  const now = useNow(running, 1000);
  const runtime = machineRuntime(machines, now);
  const total = found.total;
  const bases = total.valueBases.map((basis) => t(`consumption.basis.${basis}`)).join(', ');
  return (
    <section className="flex min-w-0 flex-col gap-3 rounded border border-gray-200 p-3" aria-labelledby={id}>
      <h2 id={id} className="font-semibold">
        {t('consumption.heading')}
      </h2>
      <p className="text-sm text-gray-700">{t('consumption.intro')}</p>
      <dl className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2" data-testid="consumption.summary">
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
        <Figure label={t('consumption.measured-at')} testId="consumption.measured-at">
          {found.measuredAt === null
            ? t('consumption.measured-at.none')
            : formatEventTime(parseTime(found.measuredAt), { locale, timeZone: localTimeZone(), now })}
        </Figure>
      </dl>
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
  const items = useMemo<readonly Item[]>(
    () =>
      read.status === 'ready'
        ? [
            ...read.found.sessions.map((session): Item => ({ kind: 'session', row: session })),
            ...read.found.workvms.map((vm): Item => ({ kind: 'workvm', row: vm })),
          ]
        : [],
    [read],
  );
  return (
    <div className="flex min-w-0 flex-col gap-3 p-2" data-testid="consumption.tab" data-state={read.status}>
      {read.status === 'loading' && <p>{t('consumption.loading')}</p>}
      {read.status === 'error' && (
        <p role="alert" data-testid="consumption.load-failed" data-code={read.code}>
          {t('consumption.load-failed', { reason: reason(read.code) })}
        </p>
      )}
      {read.status === 'ready' && row !== undefined && (
        <Summary found={read.found} org={orgId} wg={row.wg_id} task={taskId} />
      )}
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
        onClick={again}
        data-testid="consumption.reload"
      >
        {t('consumption.reload')}
      </button>
    </div>
  );
}
