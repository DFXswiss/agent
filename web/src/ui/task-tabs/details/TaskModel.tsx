// The model of a task on the tab "Details" (ADR-641 sections 1, 3 and 7; 06-web.md section 5.2b): the model chosen for
// the task (when none is chosen the default entry of `ModelChoice`, `useDefaultModel`: "Default (settings)" while the hub
// has `task_handling` off, else "Default"; what that default runs on is said behind the (i) beside the select,
// never as a sentence under the card's value) with its reason when no access offers it now. The model the
// task's main session runs on is shown once, in the head of its conversation (`claude-items`, rule E-61 of ADR-642),
// not here. Labels come from the hub's list of the organization (`GET /v1/orgs/{org}/models`); a model the list does
// not name shows Claude Code's name of its ID. Only the task's owner (`task_row.owner_id`), while a writer of the workgroup and the task is open, chooses
// it in the design's select "Model" (the picker of the form "New task", `ModelChoice`), saved at once with
// `PUT /v1/tasks/{task}/model` (the default entry clears it): the list describes the caller's own accesses and default,
// and the task runs on its owner's accesses (the hub answers anyone else `403 forbidden`). For the same reason only the
// owner sees why the chosen model is not offered now; everyone else sees the model read-only, as its label and value.
// A change applies to the task's next session (a session keeps its model, ADR-791); the card says it behind the (i)
// beside the select, not as a sentence under it. A list that cannot be read is said with "Reload", also one the hub had
// not stored yet whose later read failed (below the select, `ModelChoice`); a refused change in the words of the error
// catalog. While the hub has `multi_agent` on, the picker offers only the models of the task's pinned provider family
// (ADR-1027: the model changes only inside the family; the hub refuses anything else), and for a task without a pinned
// combination - it runs the first program - only the models of the first program's families.
import { useState } from 'react';
import { modelName } from '../../../core/chat/claude';
import { modelLabel, modelState, setTaskModel } from '../../../core/tasks/models';
import {
  familyModels,
  LEGACY_FAMILIES,
  multiAgentOn,
  taskCombination,
  unpinnedModels,
} from '../../../core/tasks/combination';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { requestErrorCode } from '../../../core/requests/client';
import { Info, InfoField } from '../../calm/Info';
import {
  DEFAULT_MODEL,
  ModelChoice,
  modelsFailed,
  useDefaultModel,
  useModelText,
  useOrgModels,
} from '../../composer/ModelChoice';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/model';

import { BUTTON, FACT_LABEL, FACT_VALUE } from '../../screens/task/look';

export function TaskModel({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const models = useOrgModels(row.org_id);
  const list = models.status === 'ready' ? models.list : null;
  // with `multi_agent` on, the model changes only inside the task's pinned provider family (ADR-1027 section 4)
  const multiAgent = useStore(multiAgentOn, app.store);
  const pinned = multiAgent ? taskCombination(row) : null;
  // a task without a pinned combination runs the first program: never a model of a relayed family (the hub refuses it)
  // a pinned task takes only a model its access kind runs: a task on DFX access the models of DFX access, never one
  // of a Claude access, and the other way round (the hub answers anything else `combination_fixed`)
  // a task without a pin walks its owner's settings: a model of DFX access only is offered as those settings allow
  const offered =
    list === null
      ? null
      : pinned === null
        ? unpinnedModels(list)
        : familyModels(list, pinned.provider_family, pinned.access_kind);
  const text = useModelText();
  const fallback = useDefaultModel();
  // what a task of its own without a model runs on: a task that never had an agent (no main session, whatever its
  // handling is now - a to-do changed to an orchestrator or one session before its first start included) takes the
  // organization's model of its handling with its first agent; a task whose agent has started keeps the model of the
  // settings (ADR-1012 section 4, `on_first_start`); a task pinned to another program runs that program's default
  // model (ADR-1027)
  const order = !fallback.handling
    ? null
    : pinned !== null && !LEGACY_FAMILIES.includes(pinned.provider_family)
      ? t('model.task.default.program')
      : t(row.main_session_id === null ? 'model.task.default.order.role' : 'model.task.default.started');
  const chosen = typeof row.model_id === 'string' ? row.model_id : null;
  // the list describes the caller's own accesses and the task runs on its owner's: only the owner changes the model
  // and sees why a model is not offered now (module comment)
  const owner = useStore((state) => state.me.userId, app.store) === row.owner_id;
  const name = (id: string) => modelLabel(list, id) ?? modelName(id);
  // why the owner's chosen model is not offered now, where the owner reads it without the select (a closed task); the
  // select says it itself; from the list as it is judged for this task, so a model of DFX access the owner's settings
  // bar for a task without a pin names that reason
  const known = owner && !writer ? offered?.models.find((item) => item.modelId === chosen) : undefined;
  const why = known === undefined ? null : text.reason(modelState(known));
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  // the owner chooses in place: the choice is saved at once and applies to the task's next session
  const save = async (value: string) => {
    setBusy(true);
    setFailed(null);
    try {
      await setTaskModel(app.tasks, row.task_id, value === DEFAULT_MODEL ? null : value);
    } catch (error) {
      setFailed(requestErrorCode(error));
    } finally {
      setBusy(false);
    }
  };
  const choosing = writer && owner;
  return (
    <section className="flex min-w-0 flex-col gap-2" aria-label={t('model.task.heading')} data-testid="task.model">
      {choosing && offered !== null ? (
        // the design's select "Model" (the prototype's `task-model`), its label the select's own; beside it the (i)
        // that says when a change applies
        <InfoField
          info={
            <Info topic={t('model.task.heading')} testId="task.model.info">
              {t('model.task.next-turn')}
              {order}
            </Info>
          }
        >
          <ModelChoice
            list={offered}
            value={chosen ?? DEFAULT_MODEL}
            onChange={(value) => void save(value)}
            disabled={busy}
            failed={modelsFailed(models)}
            testId="task.model.select"
          />
        </InfoField>
      ) : (
        <dl className="grid min-w-0 grid-cols-1">
          <div className="flex min-w-0 flex-col gap-2">
            <dt className={FACT_LABEL}>{t('model.task.heading')}</dt>
            <dd className={FACT_VALUE} data-testid="task.model.chosen" data-model={chosen ?? ''}>
              {chosen === null ? fallback.label : name(chosen)}
              {why !== null && (
                <span className="text-gray-600" data-testid="task.model.chosen.reason">
                  {` – ${why}`}
                </span>
              )}
            </dd>
          </div>
        </dl>
      )}
      {choosing && models.status === 'loading' && (
        <p className="text-sm text-gray-600" data-testid="task.model.loading">
          {t('model.task.loading')}
        </p>
      )}
      {choosing && models.status === 'error' && (
        <div className="flex flex-col items-start gap-1">
          <p className="text-sm" role="alert" data-testid="task.model.load-failed" data-code={models.code}>
            {t('model.task.load-failed', { reason: reason(models.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={models.reload} data-testid="task.model.reload">
            {t('model.task.reload')}
          </button>
        </div>
      )}
      {failed !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="task.model.failed" data-code={failed}>
          {t('model.task.failed', { reason: reason(failed) })}
        </p>
      )}
    </section>
  );
}
