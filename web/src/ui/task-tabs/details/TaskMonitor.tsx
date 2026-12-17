// The monitor block of the task page (ADR-940 P4, section 8: "the web shows the monitor's state, last run, last hit and
// open hits on the task page"): for a task whose monitor exists (`GET /v1/tasks/{task}/monitor`; the hub answers
// `404 not_found` for a task that never had the mode, and the block is left out) its state in words with the hub's
// reason, the interval, the check's version, the last run with its outcome, the last success, the last hit, the number
// of open hits, the wakes of the last hour against their bound and the cost of the UTC day against its cap - each value
// as the hub answers it, nothing computed here (CONTRIBUTING.md "The frontend shows what the database holds"). Writers
// pause or resume it (`PUT … {paused}`); the block then shows the hub's answer. It is read when the tab opens, again
// when the task changes its state or the hub names another `monitor_state` in the task row (a monitor's state change
// sends the task frame), after a reconnect and with "Try again" after a failure; a failed re-read shows its
// failure, never the older answer. The link "All monitors" leads to the page "Monitors" (`/monitors`).
import '../../../core/i18n/lazy/monitors';
import { type ReactNode, useCallback, useEffect, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatUsd } from '../../../core/billing/billing';
import { formatNumber } from '../../../core/i18n';
import { loadTaskMonitor, type Monitor, setMonitorPaused } from '../../../core/monitors/monitors';
import { formatDuration } from '../../../core/monitoring/units';
import { HubError } from '../../../core/net/signedFetch';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../core/tasks/send';
import { ActionGroup } from '../../calm/ActionGroup';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useI18n } from '../../i18n';
import { MonitorStateLabel, MonitorTime } from '../../monitors/parts';
import { useAppEnv } from '../../shell/context';

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'none' }
  | { readonly status: 'ready'; readonly monitor: Monitor }
  | { readonly status: 'error'; readonly code: string };

const LOADING: Read = { status: 'loading' };
const ID = 'task.monitor';

/** One value of the block: its label and value. */
function Item({
  label,
  testId,
  children,
}: {
  readonly label: string;
  readonly testId: string;
  readonly children: ReactNode;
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

/** The values of a monitor the hub answered (module comment). */
function Values({ monitor }: { readonly monitor: Monitor }) {
  const { t, locale } = useI18n();
  const run = monitor.last_run;
  return (
    <dl className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2" data-testid={`${ID}.values`}>
      <Item label={t('monitors.interval')} testId={`${ID}.interval`}>
        {t('monitors.every', { duration: formatDuration(monitor.interval_s) })}
      </Item>
      <Item label={t('monitors.check')} testId={`${ID}.check`}>
        {monitor.check_version === null
          ? t('monitors.check.none')
          : t('monitors.check.version', { version: formatNumber(monitor.check_version, locale) })}
      </Item>
      <Item label={t('monitors.last-run')} testId={`${ID}.last-run`}>
        <span className="inline-flex flex-wrap items-center gap-x-2">
          <MonitorTime at={monitor.last_started_at} testId={`${ID}.last-run.time`} />
          {run !== null && (
            <span className="text-gray-700" data-testid={`${ID}.last-run.state`} data-state={run.state}>
              {t(`monitors.run.${run.state}`)}
            </span>
          )}
        </span>
      </Item>
      <Item label={t('monitors.last-success')} testId={`${ID}.last-success`}>
        <MonitorTime at={monitor.last_ok_at} testId={`${ID}.last-success.time`} />
      </Item>
      <Item label={t('monitors.last-hit')} testId={`${ID}.last-hit`}>
        <MonitorTime at={monitor.last_hit_at} testId={`${ID}.last-hit.time`} />
      </Item>
      <Item label={t('monitors.open-hits')} testId={`${ID}.open-hits`}>
        {formatNumber(monitor.open_hits.length, locale)}
      </Item>
      <Item label={t('monitors.wakes')} testId={`${ID}.wakes`}>
        {t('monitors.wakes.value', {
          count: formatNumber(monitor.wakes_last_hour, locale),
          cap: formatNumber(monitor.wakes_per_hour, locale),
        })}
      </Item>
      <Item label={t('monitors.cost')} testId={`${ID}.cost`}>
        {t('monitors.cost.value', {
          cost: formatUsd(monitor.cost_today_micro_usd, locale),
          cap: formatUsd(monitor.daily_cost_cap_micro_usd, locale),
        })}
      </Item>
    </dl>
  );
}

interface Failure {
  readonly code: string;
  readonly forbidden: boolean;
}

export function TaskMonitor({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  // the task frame of a monitor's state change names the new `monitor_state` (ADR-940 section 8): read it again then
  const { task_id: taskId, state_at: stateAt, monitor_state: monitorState } = row;
  const [reload, setReload] = useState(0);
  const again = useCallback(() => setReload((n) => n + 1), []);
  useLiveReload(app.store, again);
  // the answer of the task it was read for: another task's is loading again
  const [read, setRead] = useState<{ readonly task: string; readonly read: Read } | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<Failure | null>(null);
  const shown: Read = read?.task === taskId ? read.read : LOADING;
  useEffect(() => {
    let live = true;
    const done = (value: Read) => {
      if (live) setRead({ task: taskId, read: value });
    };
    loadTaskMonitor(app.tasks, taskId).then(
      (monitor) => done(monitor === null ? { status: 'none' } : { status: 'ready', monitor }),
      (failure: unknown) => done({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, taskId, stateAt, monitorState, reload]);
  if (shown.status === 'none') return null;
  const change = async (paused: boolean) => {
    setFailed(null);
    setBusy(true);
    try {
      const monitor = await setMonitorPaused(app.tasks, taskId, paused);
      setRead({ task: taskId, read: { status: 'ready', monitor } });
    } catch (caught) {
      setFailed({ code: sendErrorCode(caught), forbidden: caught instanceof HubError && caught.status === 403 });
    } finally {
      setBusy(false);
    }
  };
  const monitor = shown.status === 'ready' ? shown.monitor : null;
  // a monitor whose mode is off has nothing to pause or resume (the hub refuses with `monitor_off`)
  const actionable = writer && monitor !== null && monitor.state !== 'off';
  const paused = monitor?.state === 'paused';
  return (
    <section
      className="flex min-w-0 flex-col gap-4 rounded-lg border border-gray-200 p-4"
      aria-labelledby={id}
      data-testid={ID}
      data-status={shown.status}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id={id} className="font-semibold">
          {t('monitors.block.title')}
        </h2>
        {actionable && (
          <ActionGroup
            primary={{
              id: paused ? 'resume' : 'pause',
              label: t(paused ? 'monitors.resume' : 'monitors.pause'),
              disabled: busy,
              onSelect: () => void change(!paused),
            }}
            testId={`${ID}.actions`}
          />
        )}
      </div>
      {shown.status === 'loading' && (
        <p className="text-sm text-gray-600" data-testid={`${ID}.loading`}>
          {t('monitors.loading')}
        </p>
      )}
      {shown.status === 'error' && (
        <div className="flex flex-col items-start gap-1 text-sm">
          <span role="alert" data-testid={`${ID}.error`} data-code={shown.code}>
            {t('monitors.load-failed', { reason: error(shown.code).title })}
          </span>
          <button
            type="button"
            className="min-h-11 rounded border border-gray-400 px-4"
            onClick={again}
            data-testid={`${ID}.reload`}
          >
            {t('monitors.reload')}
          </button>
        </div>
      )}
      {monitor !== null && (
        <>
          <p className="flex flex-wrap items-center gap-x-2 text-sm">
            <MonitorStateLabel monitor={monitor} testId={`${ID}.state`} />
            <span className="inline-flex items-center gap-x-1 text-gray-600">
              {t('monitors.state.since')}
              <MonitorTime at={monitor.state_at} testId={`${ID}.state-at`} />
            </span>
          </p>
          <Values monitor={monitor} />
        </>
      )}
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid={`${ID}.change-error`} data-code={failed.code}>
          {failed.forbidden
            ? t('monitors.forbidden')
            : t('monitors.change-failed', { reason: error(failed.code).title })}
        </p>
      )}
      <Link
        className="inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline"
        to="/monitors"
        data-testid={`${ID}.all`}
      >
        {t('monitors.all')}
      </Link>
    </section>
  );
}
