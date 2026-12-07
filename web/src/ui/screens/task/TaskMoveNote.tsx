// The move note of a task (ADR-631 section 9): when the hub moved the task off a device that was short of room, the
// task page shows afterwards, without any step before, "Moved to <device> because <device> had no room" – both devices
// named as the page names devices (`useDeviceNames`, as the header's placement) – and, when a turn that waited for a
// work VM was cut and is repeated there (`cut`, section 6), that it is repeated. Read from the audit row `task.moved`
// (`core/sessions/moves.ts`) when the task opens, when the task or its main session changes state and after a
// reconnect, as the model switch line reads its row. The row names the released session: the note shows right after
// its end, also when the end created no next session (the session is still the task's current main session, the
// target the stored one), and stays while the next main session runs on the row's target (`movedHere`; a follow-up the
// scheduler placed elsewhere, even back on the source device, shows none). A main session that repeats a cut turn
// (`failover_of` with `cut` on its row, `core/sessions/failover.ts`) whose audit row cannot be read gets the same note
// without the device names - unless the session named by `failover_of` ran on the same device as the current one: a cut
// turn may be repeated on the short device again (ADR-631 section 6 step 4), and the hub writes no `task.moved` for the
// source device, so the note then says that the cut turn is repeated on this device, without a move (as the runner's
// restore note, 05-runner.md section 6.6). `DeviceFailureNotice` shows no device failure for it. Nothing is shown
// without a move or a cut.
import { useEffect, useState } from 'react';
import { deviceFailure } from '../../../core/sessions/failover';
import { loadTaskMove, movedHere, previousMain, type TaskMove } from '../../../core/sessions/moves';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useDeviceNames } from '../devices/labels';
import '../../../core/i18n/lazy/resume';

export function TaskMoveNote({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const name = useDeviceNames([row.org_id]);
  const main = row.main_session_id;
  const entry = useStore((state) => (main === null ? null : (state.tasks.sessions[main] ?? null)), app.store);
  const sessionState = entry?.row.state ?? null;
  const previous = useStore((state) => previousMain(state.tasks.sessions, row.task_id, main), app.store);
  const [found, setFound] = useState<TaskMove | null>(null);
  const [round, setRound] = useState(0);
  useLiveReload(app.store, () => setRound((value) => value + 1));
  useEffect(() => {
    let live = true;
    loadTaskMove(app.tasks, row.org_id, row.task_id).then(
      (latest) => live && setFound(latest),
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [app, row.org_id, row.task_id, row.state_at, sessionState, round]);
  const failure = deviceFailure(entry);
  const failoverOf = failure?.failoverOf ?? null;
  const sourceDevice = useStore(
    (state) => (failoverOf === null ? null : (state.tasks.sessions[failoverOf]?.row.device_id ?? null)),
    app.store,
  );
  const device = entry?.row.device_id ?? null;
  const move = found !== null && movedHere(found, main, previous, failure?.failoverOf ?? null, device) ? found : null;
  if (move !== null)
    return (
      <p
        className="text-xs text-gray-600"
        role="status"
        data-testid="task.move"
        data-from={move.fromDevice}
        data-to={move.toDevice}
        data-reason={move.reason}
        data-cut={String(move.cut)}
      >
        {t(move.cut ? 'resume.moved.cut' : 'resume.moved', {
          from: name(move.fromDevice),
          to: name(move.toDevice),
        })}
      </p>
    );
  if (failure === null || !failure.cut) return null;
  if (device !== null && sourceDevice === device)
    return (
      <p
        className="text-xs text-gray-600"
        role="status"
        data-testid="task.cut-here"
        data-of={failoverOf!}
        data-reason="device_short"
      >
        {t('resume.cut.here')}
      </p>
    );
  return (
    <p
      className="text-xs text-gray-600"
      role="status"
      data-testid="task.move"
      data-of={failure.failoverOf!}
      data-reason="device_short"
      data-cut="true"
    >
      {t('resume.moved.unnamed')}
    </p>
  );
}
