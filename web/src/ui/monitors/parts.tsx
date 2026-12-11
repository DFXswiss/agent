// The parts the monitor block of the task page and the page "Monitors" share (ADR-940 P4): the state in words with
// its tone and the hub's reason, and a time of the hub or "never". Every value is the hub's (`core/monitors`).
import '../../core/i18n/lazy/monitors';
import type { Monitor, MonitorState } from '../../core/monitors/monitors';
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
