// How the task is handled, on the tab "Details" (ADR-1012, 06-web.md section 8.6): one line with the hub's handling of
// the task (`task_row.handling`; "Not named" for a row of an older hub), shown only while the hub has the feature
// `task_handling` on. A writer of an open task "Change"s it with the three options of the form "New task"
// (`HandlingChoice`), saved with `PUT /v1/tasks/{task}/handling`; the row in the store follows the hub's answer. The hub
// alone decides whether the change is allowed now: a refusal is said in words – only while no session runs
// (`running`), a closed task (`closed`), the hosted orchestrator's task or an analysis (`orchestrator`, `analysis`),
// "To-do only" for a task whose agent has started (`started`), an orchestrator session for a task on another agent
// program (`409 combination_unavailable` with `profile`, ADR-1012 section 7; for such a task, pinned while the hub has
// `multi_agent` on, the option is shown but cannot be chosen, with the same sentence) –, any other in the words of the
// error catalog.
import { useId, useState } from 'react';
import {
  FIRST_CHOICE,
  type Handling,
  handlingRefusal,
  setTaskHandling,
  taskHandling,
  taskHandlingOn,
} from '../../../core/tasks/handling';
import { CLAUDE_CODE, taskCombination } from '../../../core/tasks/combination';
import { requestErrorCode } from '../../../core/requests/client';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { HandlingChoice } from '../../composer/HandlingChoice';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/handling';

const BUTTON = 'min-h-11 rounded border border-gray-300 px-4 text-sm';

type Failure = { readonly refusal: string } | { readonly code: string };

export function TaskHandling({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const heading = useId();
  const on = useStore(taskHandlingOn, app.store);
  const current = taskHandling(row);
  // an orchestrator session runs only the first agent program (ADR-1012 section 7): a task pinned to another one keeps
  // the option shown but not choosable, with the hub's reason
  const pinned = taskCombination(row);
  const otherProgram = pinned !== null && pinned.agent_program !== CLAUDE_CODE;
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState<Handling>(FIRST_CHOICE);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<Failure | null>(null);
  if (!on) return null;
  const save = async () => {
    setBusy(true);
    setFailed(null);
    try {
      await setTaskHandling(app.tasks, row.task_id, value);
      setEditing(false);
    } catch (error) {
      const refusal = handlingRefusal(error);
      setFailed(refusal === null ? { code: requestErrorCode(error) } : { refusal });
    } finally {
      setBusy(false);
    }
  };
  return (
    <section
      className="flex min-w-0 flex-col gap-4 rounded-lg border border-gray-200 p-4"
      aria-labelledby={heading}
      data-testid="task.handling"
    >
      <h2 id={heading} className="font-semibold">
        {t('handling.task.heading')}
      </h2>
      <dl className="grid grid-cols-1 gap-2 text-sm">
        <div className="flex min-w-0 flex-col">
          <dt className="text-xs text-gray-600">{t('handling.task.current')}</dt>
          <dd className="break-words" data-testid="task.handling.current" data-handling={current ?? ''}>
            {current === null ? t('handling.task.unknown') : t(`handling.value.${current}`)}
          </dd>
        </div>
      </dl>
      {writer && !editing && (
        <button
          type="button"
          className={`${BUTTON} self-start`}
          onClick={() => {
            setValue(current ?? FIRST_CHOICE);
            setFailed(null);
            setEditing(true);
          }}
          data-testid="task.handling.change"
        >
          {t('handling.task.change')}
        </button>
      )}
      {editing && (
        <div className="flex flex-col gap-2">
          <HandlingChoice
            value={value}
            onChange={setValue}
            disabled={busy}
            {...(otherProgram && { unavailable: { option: 'orchestrator', why: t('handling.task.refused.profile') } })}
            testId="task.handling.choice"
          />
          <p className="text-xs text-gray-600" data-testid="task.handling.next">
            {t('handling.task.next')}
          </p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="min-h-11 rounded bg-blue-700 px-4 text-white"
              disabled={busy}
              onClick={() => void save()}
              data-testid="task.handling.save"
            >
              {t('handling.task.save')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => setEditing(false)}
              data-testid="task.handling.cancel"
            >
              {t('handling.task.cancel')}
            </button>
          </div>
        </div>
      )}
      {failed !== null && (
        <p
          className="text-sm text-red-800"
          role="alert"
          data-testid="task.handling.failed"
          data-code={'code' in failed ? failed.code : failed.refusal}
        >
          {'code' in failed
            ? t('handling.task.failed', { reason: reason(failed.code) })
            : t(`handling.task.refused.${failed.refusal}`)}
        </p>
      )}
    </section>
  );
}
