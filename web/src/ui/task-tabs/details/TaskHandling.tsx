// How the task is handled, on the tab "Details" (ADR-1012, 06-web.md section 8.6): one line with the hub's handling of
// the task (`task_row.handling`; "Not named" for a row of an older hub), shown only while the hub has the feature
// `task_handling` on. A writer of an open task chooses it in the design's select "Task handling" with the three options
// of the form "New task" (`HandlingChoice` as a select), saved at once with `PUT /v1/tasks/{task}/handling`; a reader
// sees its label and value; the row in the store follows the hub's answer. The hub
// alone decides whether the change is allowed now: a refusal is said in words – only while no session runs
// (`running`), a closed task (`closed`), the hosted orchestrator's task or an analysis (`orchestrator`, `analysis`),
// "To-do only" for a task whose agent has started (`started`), an orchestrator session for a task on another agent
// program (`409 combination_unavailable` with `profile`, ADR-1012 section 7; for such a task, pinned while the hub has
// `multi_agent` on, the option is shown but cannot be chosen, with the same sentence) –, any other in the words of the
// error catalog.
import { useState } from 'react';
import {
  type Handling,
  handlingRefusal,
  setTaskHandling,
  taskHandling,
  taskHandlingOn,
} from '../../../core/tasks/handling';
import { CLAUDE_CODE, taskCombination } from '../../../core/tasks/combination';
import { requestErrorCode } from '../../../core/requests/client';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { Info, InfoField } from '../../calm/Info';
import { HandlingChoice } from '../../composer/HandlingChoice';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/handling';

import { FACT_LABEL, FACT_VALUE } from '../../screens/task/look';

type Failure = { readonly refusal: string } | { readonly code: string };

export function TaskHandling({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const on = useStore(taskHandlingOn, app.store);
  const current = taskHandling(row);
  // an orchestrator session runs only the first agent program (ADR-1012 section 7): a task pinned to another one keeps
  // the option shown but not choosable, with the hub's reason
  const pinned = taskCombination(row);
  const otherProgram = pinned !== null && pinned.agent_program !== CLAUDE_CODE;
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<Failure | null>(null);
  if (!on) return null;
  // a writer chooses in place: the choice is saved at once, the hub decides whether it is allowed now
  const save = async (value: Handling) => {
    setBusy(true);
    setFailed(null);
    try {
      await setTaskHandling(app.tasks, row.task_id, value);
    } catch (error) {
      const refusal = handlingRefusal(error);
      setFailed(refusal === null ? { code: requestErrorCode(error) } : { refusal });
    } finally {
      setBusy(false);
    }
  };
  return (
    <section
      className="flex min-w-0 flex-col gap-2"
      aria-label={t('handling.task.heading')}
      data-testid="task.handling"
    >
      {writer ? (
        // the design's select "Task handling" (the prototype's `task-handling`)
        // and beside it the (i) that says when a change applies
        <InfoField
          info={
            <Info topic={t('handling.task.heading')} testId="task.handling.info">
              {t('handling.task.next')}
            </Info>
          }
        >
          <HandlingChoice
            select
            label={t('handling.task.heading')}
            value={current}
            onChange={(value) => void save(value)}
            disabled={busy}
            {...(otherProgram && {
              unavailable: { option: 'orchestrator', why: t('handling.task.refused.profile') },
            })}
            testId="task.handling.choice"
          />
        </InfoField>
      ) : (
        // a reader: the label and the hub's handling
        <dl className="grid min-w-0 grid-cols-1">
          <div className="flex min-w-0 flex-col gap-2">
            <dt className={FACT_LABEL}>{t('handling.task.heading')}</dt>
            <dd className={FACT_VALUE} data-testid="task.handling.current" data-handling={current ?? ''}>
              {current === null ? t('handling.task.unknown') : t(`handling.value.${current}`)}
            </dd>
          </div>
        </dl>
      )}
      {/* the option the select cannot offer for a task on another program: why, in one quiet line */}
      {writer && otherProgram && (
        <p className="text-xs text-gray-600" data-testid="task.handling.choice.orchestrator.unavailable">
          {t('handling.task.refused.profile')}
        </p>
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
