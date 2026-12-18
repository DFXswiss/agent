// The model of a task on the tab "Details" (ADR-641 sections 1, 3 and 7; 06-web.md section 5.2b): the model chosen for
// the task (when none is chosen the default entry of `ModelChoice`, `useDefaultModel`: "Default (settings)" while the hub
// has `task_handling` off, else "Default" with the line that names what applies) with its reason when no access offers
// it now. The model the
// task's main session runs on is shown once, in the head of its conversation (`claude-items`, rule E-61 of ADR-642),
// not here. Labels come from the hub's list of the organization (`GET /v1/orgs/{org}/models`); a model the list does
// not name shows Claude Code's name of its ID. Only the task's owner (`task_row.owner_id`), while a writer of the workgroup and the task is open, may
// "Change" it with the picker of the form "New task" (`ModelChoice`), saved with `PUT /v1/tasks/{task}/model`
// (the default entry clears it): the list describes the caller's own accesses and default, and the task runs on its
// owner's accesses (the hub answers anyone else `403 forbidden`). For the same reason only the owner sees why the
// chosen model is not offered now; everyone else sees the model read-only. The form says that a change applies to the
// task's next session (a session keeps its model, ADR-791). A list that cannot be read is said with "Reload"; a refused change in the words of the error
// catalog. While the hub has `multi_agent` on, the picker offers only the models of the task's pinned provider family
// (ADR-1027: the model changes only inside the family; the hub refuses anything else), and for a task without a pinned
// combination - it runs the first program - only the models of the first program's families.
import { useId, useState } from 'react';
import { modelName } from '../../../core/chat/claude';
import { modelLabel, modelState, setTaskModel } from '../../../core/tasks/models';
import {
  FIRST_FAMILY,
  familyModels,
  LEGACY_FAMILIES,
  multiAgentOn,
  taskCombination,
} from '../../../core/tasks/combination';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { requestErrorCode } from '../../../core/requests/client';
import { DEFAULT_MODEL, ModelChoice, useDefaultModel, useModelText, useOrgModels } from '../../composer/ModelChoice';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/model';

import {
  BUTTON,
  FACT_LABEL,
  FACT_VALUE,
  PART,
  PART_BODY,
  PART_HEAD,
  PART_TITLE,
  PRIMARY,
  QUIET,
  TOOLS,
} from '../../screens/task/look';

export function TaskModel({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const heading = useId();
  const models = useOrgModels(row.org_id);
  const list = models.status === 'ready' ? models.list : null;
  // with `multi_agent` on, the model changes only inside the task's pinned provider family (ADR-1027 section 4)
  const multiAgent = useStore(multiAgentOn, app.store);
  const pinned = multiAgent ? taskCombination(row) : null;
  // a task without a pinned combination runs the first program: never a model of a relayed family (the hub refuses it)
  const offered = list === null ? null : familyModels(list, pinned === null ? FIRST_FAMILY : pinned.provider_family);
  const text = useModelText();
  const fallback = useDefaultModel();
  // what a task of its own without a model runs on: a task that never had an agent (no main session, whatever its
  // handling is now - a to-do changed to an orchestrator or one session before its first start included) takes the
  // organization's model of its handling with its first agent; a task whose agent has started keeps the model of the
  // settings (ADR-1012 section 4, `on_first_start`); a task pinned to another program runs that program's default
  // model (ADR-1027)
  const order =
    fallback.order === null
      ? null
      : pinned !== null && !LEGACY_FAMILIES.includes(pinned.provider_family)
        ? t('model.task.default.program')
        : t(row.main_session_id === null ? 'model.task.default.order.role' : 'model.task.default.started');
  const chosen = typeof row.model_id === 'string' ? row.model_id : null;
  // the list describes the caller's own accesses and the task runs on its owner's: only the owner changes the model
  // and sees why a model is not offered now (module comment)
  const owner = useStore((state) => state.me.userId, app.store) === row.owner_id;
  const name = (id: string) => modelLabel(list, id) ?? modelName(id);
  const known = owner ? list?.models.find((item) => item.modelId === chosen) : undefined;
  const why = known === undefined ? null : text.reason(modelState(known));
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(DEFAULT_MODEL);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const save = async () => {
    setBusy(true);
    setFailed(null);
    try {
      await setTaskModel(app.tasks, row.task_id, value === DEFAULT_MODEL ? null : value);
      setEditing(false);
    } catch (error) {
      setFailed(requestErrorCode(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className={PART} aria-labelledby={heading} data-testid="task.model">
      <div className={PART_HEAD}>
        <h3 id={heading} className={PART_TITLE}>
          {t('model.task.heading')}
        </h3>
        {writer && owner && !editing && (
          <div className={TOOLS}>
            <button
              type="button"
              className={QUIET}
              onClick={() => {
                setValue(chosen ?? DEFAULT_MODEL);
                setFailed(null);
                setEditing(true);
              }}
              data-testid="task.model.change"
            >
              {t('model.task.change')}
            </button>
          </div>
        )}
      </div>
      <div className={PART_BODY}>
        <dl className="grid min-w-0 grid-cols-1 gap-y-4">
          <div className="flex min-w-0 flex-col gap-2">
            <dt className={FACT_LABEL}>{t('model.task.chosen')}</dt>
            <dd className={FACT_VALUE} data-testid="task.model.chosen" data-model={chosen ?? ''}>
              {chosen === null ? fallback.label : name(chosen)}
              {why !== null && (
                <span className="text-gray-600" data-testid="task.model.chosen.reason">
                  {` – ${why}`}
                </span>
              )}
            </dd>
            {chosen === null && order !== null && (
              <dd className="text-xs text-gray-500" data-testid="task.model.chosen.order">
                {order}
              </dd>
            )}
          </div>
        </dl>
        {editing && models.status === 'loading' && (
          <p className="text-sm text-gray-600" data-testid="task.model.loading">
            {t('model.task.loading')}
          </p>
        )}
        {editing && models.status === 'error' && (
          <div className="flex flex-col items-start gap-1">
            <p className="text-sm" role="alert" data-testid="task.model.load-failed" data-code={models.code}>
              {t('model.task.load-failed', { reason: reason(models.code) })}
            </p>
            <button type="button" className={BUTTON} onClick={models.reload} data-testid="task.model.reload">
              {t('model.task.reload')}
            </button>
          </div>
        )}
        {editing && offered !== null && (
          <div className="flex flex-col gap-2">
            <ModelChoice
              list={offered}
              value={value}
              onChange={setValue}
              disabled={busy}
              defaultOrder={order}
              testId="task.model.select"
            />
            <p className="text-xs text-gray-600" data-testid="task.model.next-turn">
              {t('model.task.next-turn')}
            </p>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={PRIMARY}
                disabled={busy}
                onClick={() => void save()}
                data-testid="task.model.save"
              >
                {t('model.task.save')}
              </button>
              <button
                type="button"
                className={BUTTON}
                disabled={busy}
                onClick={() => setEditing(false)}
                data-testid="task.model.cancel"
              >
                {t('model.task.cancel')}
              </button>
            </div>
          </div>
        )}
        {failed !== null && (
          <p className="text-sm text-red-800" role="alert" data-testid="task.model.failed" data-code={failed}>
            {t('model.task.failed', { reason: reason(failed) })}
          </p>
        )}
      </div>
    </section>
  );
}
