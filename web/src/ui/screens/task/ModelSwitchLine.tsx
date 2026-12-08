// The model switch line of a task (ADR-081 section 5): when the platform moved one of the task's sessions to another
// model access (its access was used up, could not be used or was released again), the newest switch is shown below the
// header – "Model switched: Claude subscription → DFX access over OpenRouter · used up until 14:05"; a session the
// platform continued after its access was renewed (cause `renewed`, HOT-26) gets the quiet line "Access renewed –
// continuing (Claude subscription)"; a session that waits because no subscription covers its model (cause
// `model_unavailable`) shows "Waiting: no subscription with access to claude-… free". The hub names it with the task
// (`model_switch` of `GET /v1/tasks/{task}`, kept in the store by `loadTask`; `core/credentials/switches.ts`): the page
// reads the task when it opens and after a reconnect, and this line reads it again when the task or its main session
// changes state (a switch pauses and resumes the session); nothing is shown without a switch, and a failed read keeps
// what is shown.
import { useEffect, useMemo, useRef } from 'react';
import { modelSwitch } from '../../../core/credentials/switches';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { loadTask } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useClock } from '../../settings/sections/model-quotas/summary';
import '../../../core/i18n/lazy/model';

export function ModelSwitchLine({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const clock = useClock();
  const main = row.main_session_id;
  const sessionState = useStore(
    (state) => (main === null ? null : (state.tasks.sessions[main]?.row.state ?? null)),
    app.store,
  );
  const served = useStore((state) => state.tasks.modelSwitches[row.task_id] ?? null, app.store);
  const found = useMemo(() => modelSwitch(served), [served]);
  // the page read the task when it opened: only a change of state reads it again
  const states = `${row.task_id} ${row.state_at} ${sessionState ?? ''}`;
  const seen = useRef(states);
  useEffect(() => {
    if (seen.current === states) return;
    seen.current = states;
    loadTask(app.tasks, row.task_id).catch(() => null);
  }, [app, row.task_id, states]);
  if (found === null) return null;
  const access = (kind: string, model: string | null) =>
    t(model === null ? `model.switch.access.${kind}` : 'model.switch.with-model', {
      access: t(`model.switch.access.${kind}`),
      model: model ?? '',
    });
  const timed = found.cause === 'exhausted' && found.until !== null;
  const switched = () =>
    `${t('model.switch.line', {
      from: access(found.fromAccess, found.fromModel),
      to: access(found.toAccess, found.toModel),
    })} · ${t(timed ? 'model.switch.cause.exhausted.until' : `model.switch.cause.${found.cause}`, {
      time: clock(found.until ?? 0),
    })}`;
  const text =
    found.cause === 'renewed'
      ? t('model.switch.renewed', { access: access(found.toAccess, found.toModel) })
      : found.cause === 'model_unavailable'
        ? t('model.switch.model-unavailable', {
            model: found.toModel ?? t(`model.switch.access.${found.toAccess}`),
          })
        : switched();
  return (
    <p
      className="text-sm text-gray-700"
      role="status"
      data-testid="task.model-switch"
      data-from={found.fromAccess}
      data-to={found.toAccess}
      data-cause={found.cause}
    >
      {text}
    </p>
  );
}
