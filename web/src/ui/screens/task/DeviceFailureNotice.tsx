// The device failure notice of a task (ADR-087 sections 2, 3 and 6, KOR-58): while the current main session is
// interrupted (its device failed while it was active and the session has not ended), a visible notice names since when
// the device is unreachable and that the task continues by itself – once the device is back or another suitable
// device can take it over; the box offers no action, since no task is tied to a chosen device any more (rule E-78:
// the hub moves it by itself). A main session that continues a session lost to a device failure gets one unobtrusive line, like a
// restored context (`ContextNotice`). A main session the platform started again by itself after a failure of its own
// (ADR-371, HOT-51) gets one line as well: why, which automatic attempt it is and, while the attempt waits for its
// time, when it continues by itself (`recovery_not_before`). Old hubs report none of it, then
// nothing is shown. A main session that repeats a turn cut on a device short of room (`failover_of` with `cut`,
// ADR-631 section 6) gets no device failure line: the move note shows it (`TaskMoveNote`). A main session that
// continues a start the hub ended on a device without the task's chosen model (`model_outdated`, ADR-641 section 2 as
// amended) gets its own line instead of the device failure line, and so does one that continues a resting session the
// hub moved off a device whose runner stayed below the minimum version (`runner_not_updated`, after a release).
import { logTime } from '../../../core/calm/time';
import { localTimeZone, formatClock } from '../../../core/i18n';
import { deviceFailure } from '../../../core/sessions/failover';
import { recovery } from '../../../core/sessions/recovery';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/resume';

const WAIT_TICK_MS = 1000;

export function DeviceFailureNotice({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t, locale, error } = useI18n();
  const sessionId = row.main_session_id;
  const entry = useStore((state) => (sessionId === null ? null : (state.tasks.sessions[sessionId] ?? null)), app.store);
  const failure = deviceFailure(entry);
  const restarted = recovery(entry);
  // a waiting attempt's note changes when its time passes: the clock runs (once a second) only while one is shown
  const now = useNow(restarted?.notBefore != null, WAIT_TICK_MS);
  if (failure?.interruptedAt != null)
    return (
      <div
        className="flex flex-col gap-2 rounded border border-amber-300 bg-amber-50 px-4 py-2 text-sm break-words text-amber-900"
        role="status"
        data-testid="task.device-failure.interrupted"
      >
        <p>
          {t('resume.interrupted', {
            time: logTime(failure.interruptedAt, { locale, timeZone: localTimeZone(), now }),
          })}
        </p>
      </div>
    );
  if (restarted !== null) {
    const vars = { cause: error(restarted.cause).title, attempt: String(restarted.attempt) };
    // while the attempt waits for its time unplaced: when it continues by itself (the hub's `not_before`); once that
    // time has passed and no device took it yet, that it continues as soon as a device has room (never a past time)
    let text = t('resume.recovered', vars);
    if (restarted.notBefore !== null)
      text =
        restarted.notBefore > now
          ? t('resume.recovered.at', {
              ...vars,
              time: formatClock(restarted.notBefore, { locale, timeZone: localTimeZone(), now }),
            })
          : t('resume.recovered.soon', vars);
    return (
      <p className="text-xs text-gray-600" data-testid="task.recovery" data-from={restarted.of}>
        {text}
      </p>
    );
  }
  // a session that repeats a turn cut for a move did not follow a device failure: `TaskMoveNote` shows the move
  if (failure === null || failure.cut) return null;
  // a session ended on a device that does not run the task's chosen model did not fail with its device (ADR-641)
  if (failure.modelOutdated)
    return (
      <p className="text-xs text-gray-600" data-testid="task.model-outdated" data-from={failure.failoverOf!}>
        {t('resume.model-outdated')}
      </p>
    );
  // a resting session moved off a device that stayed below the minimum runner version did not fail with its device
  if (failure.runnerNotUpdated)
    return (
      <p className="text-xs text-gray-600" data-testid="task.runner-not-updated" data-from={failure.failoverOf!}>
        {t('resume.runner-not-updated')}
      </p>
    );
  return (
    <p className="text-xs text-gray-600" data-testid="task.device-failure.failover" data-from={failure.failoverOf!}>
      {t('resume.failover')}
    </p>
  );
}
