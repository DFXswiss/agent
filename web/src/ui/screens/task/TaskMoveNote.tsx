// The move note of a task (ADR-631 section 9): when the hub moved the task off a device that was short of room, the
// task page shows afterwards, without any step before, "Moved to <device> because <device> had no room" – both devices
// named as the page names devices (`useDeviceNames`, as the header's placement) – and, when a turn that waited for a
// work VM was cut and is repeated there (`cut`, section 6), that it is repeated. Read from the audit row `task.moved`
// (`core/sessions/moves.ts`) when the task opens, when the task or its main session changes state and after a
// reconnect, as the model switch line reads its row; shown while the move's next session is the task's current main
// session. A main session that repeats a cut turn (`failover_of` with `cut` on its row, `core/sessions/failover.ts`)
// whose audit row cannot be read gets the same note without the device names; `DeviceFailureNotice` shows no device
// failure for it. Nothing is shown without a move.
import { useEffect, useState } from 'react';
import { deviceFailure } from '../../../core/sessions/failover';
import { loadTaskMove, type TaskMove } from '../../../core/sessions/moves';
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
  const move = found !== null && main !== null && found.sessionId === main ? found : null;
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
  const failure = deviceFailure(entry);
  if (failure === null || !failure.cut) return null;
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
