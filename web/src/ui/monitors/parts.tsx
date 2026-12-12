// The parts the monitor block of the task page, the page "Monitors" and the task list share (ADR-940 P4): the state in
// words with its tone and the hub's reason, the chip of a monitor's task, and a time of the hub or "never". Every value
// is the hub's (`core/monitors`).
import '../../core/i18n/lazy/monitors';
import { type Monitor, type MonitorState, rowMonitorState } from '../../core/monitors/monitors';
import type { TaskRow } from '../../core/store/slices/tasks';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import type { Tone } from '../calm/tone';
import { useI18n } from '../i18n';

/** The tone of each state: running is good, a broken or silent monitor bad or waiting, a stopped one neutral. */
export const MONITOR_TONE: Readonly<Record<MonitorState, Tone>> = {
  running: 'good',
  degraded: 'bad',
  stale: 'warn',
  paused: 'neutral',
  off: 'neutral',
};

/** The state in words with its tone, and the hub's reason after it where it names one. */
export function MonitorStateLabel({ monitor, testId }: { readonly monitor: Monitor; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <span className="inline-flex flex-wrap items-center gap-x-2">
      <StateLabel
        label={t(`monitors.state.${monitor.state}`)}
        tone={MONITOR_TONE[monitor.state]}
        code={monitor.state}
        testId={testId}
      />
      {monitor.reason !== null && (
        <span className="text-sm text-gray-700" data-testid={`${testId}.reason`} data-reason={monitor.reason}>
          {t(`monitors.reason.${monitor.reason}`)}
        </span>
      )}
    </span>
  );
}

/** The chip of a monitor's task in the task list: the state word of the hub's `monitor_state` with its tone (the
 *  state label of `ui/calm`); nothing for a task without a monitor. */
export function MonitorChip({ row, testId }: { readonly row: TaskRow; readonly testId: string }) {
  const { t } = useI18n();
  const state = rowMonitorState(row);
  if (state === null) return null;
  return (
    <span className="self-start text-xs" data-testid={testId}>
      <StateLabel
        label={t('monitors.chip', { state: t(`monitors.state.${state}`) })}
        tone={MONITOR_TONE[state]}
        code={state}
        testId={`${testId}.state`}
      />
    </span>
  );
}

/** A time the hub names, relative with the exact time on request; "never" where it names none. */
export function MonitorTime({
  at,
  testId,
  plain = false,
}: {
  readonly at: string | null;
  readonly testId: string;
  readonly plain?: boolean;
}) {
  const { t } = useI18n();
  if (at === null) return <span data-testid={testId}>{t('monitors.never')}</span>;
  return <TimeLabel at={Date.parse(at)} plain={plain} testId={testId} />;
}
