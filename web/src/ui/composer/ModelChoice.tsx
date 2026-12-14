// The model of a task (ADR-641 section 7, 06-web.md sections 4.1 and 5.2b): one select for the form "New task" (the
// composer) and the tab "Details" of a task, both from the one list of the hub (`GET /v1/orgs/{org}/models`,
// `core/tasks/models.ts`; no list of models in the client). The first entry is the default (no `model_id`): while the
// hub has `task_handling` off "Default (settings)", the person's default of the settings; while it is on "Default",
// with a line below the select naming what applies without a chosen model (`useDefaultModel`): the model of the
// workgroup's default agent (only while `multi_agent` is on, ADR-1027), else the organization's model of the task's
// handling (ADR-1012 sections 4 and 7), else the settings. Then every model of the list in the hub's order with its label, its
// retirement day and – when no access offers it now – its reason: "quota used up until <time>" (still selectable: the
// task waits for the release, and a line below the select says so), "not with your settings for DFX access", "not
// with your setting “Model access”", "no access" or "not offered" (not selectable: no access the person's settings
// let a task use can serve it; the hub's `state`, KONZEPT E-58). Below them, as a group that cannot be chosen, the models the provider withholds
// with their reason ("only for organizations the provider verified", "retired").
// `useOrgModels` reads the list for an organization; the answer belongs to its organization.
import { useCallback, useEffect, useId, useState } from 'react';
import { formatClock, localTimeZone } from '../../core/i18n';
import { requestErrorCode } from '../../core/requests/client';
import {
  loadOrgModels,
  type ModelState,
  modelState,
  type OfferedModel,
  type OrgModels,
  selectable,
} from '../../core/tasks/models';
import { multiAgentOn } from '../../core/tasks/combination';
import { taskHandlingOn } from '../../core/work/features';
import { useNow } from '../countdown/useNow';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/model';

/** The value of the default entry: no `model_id`. */
export const DEFAULT_MODEL = '';

/** The words of the default entry (module comment): its label, and the line that names what applies without a chosen
 *  model while the hub has `task_handling` on (null while it is off, when the label says it). */
export function useDefaultModel(): { readonly label: string; readonly order: string | null } {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const handling = useStore(taskHandlingOn, app.store);
  const multiAgent = useStore(multiAgentOn, app.store);
  if (!handling) return { label: t('model.task.default'), order: null };
  return {
    label: t('model.task.default.handling'),
    order: t(multiAgent ? 'model.task.default.order' : 'model.task.default.order.role'),
  };
}

export type ModelsRead =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly list: OrgModels }
  | { readonly status: 'error'; readonly code: string };

/** The list of `org` (read when the organization changes and with `reload`). */
export function useOrgModels(org: string): ModelsRead & { readonly reload: () => void } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<{ readonly org: string; readonly value: ModelsRead } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    loadOrgModels(app.tasks, org).then(
      (list) => live && setRead({ org, value: { status: 'ready', list } }),
      (error: unknown) => live && setRead({ org, value: { status: 'error', code: requestErrorCode(error) } }),
    );
    return () => {
      live = false;
    };
  }, [app, org, round]);
  const reload = useCallback(() => {
    setRead(null);
    setRound((n) => n + 1);
  }, []);
  return { ...(read?.org === org ? read.value : { status: 'loading' as const }), reload };
}

/** The words of a model's state (null while an access offers it) and of its entry in the picker. */
export function useModelText(): {
  readonly reason: (state: ModelState) => string | null;
  readonly option: (model: OfferedModel) => string;
} {
  const { t, locale } = useI18n();
  const now = useNow(false);
  const reason = (state: ModelState): string | null => {
    if (state.kind === 'available') return null;
    if (state.kind !== 'quota_used_up') return t(`model.task.reason.${state.kind}`);
    return state.until === null
      ? t('model.task.reason.quota_used_up.open')
      : t('model.task.reason.quota_used_up', {
          time: formatClock(state.until, { locale, timeZone: localTimeZone(), now }),
        });
  };
  const option = (model: OfferedModel): string =>
    [
      model.label,
      model.retires === null ? null : t('model.task.retires', { day: model.retires }),
      reason(modelState(model)),
    ]
      .filter((part) => part !== null)
      .join(' – ');
  return { reason, option };
}

export function ModelChoice({
  list,
  value,
  onChange,
  disabled = false,
  defaultOrder,
  testId,
}: {
  readonly list: OrgModels;
  /** A model ID or `DEFAULT_MODEL`. */
  readonly value: string;
  readonly onChange: (value: string) => void;
  readonly disabled?: boolean;
  /** The line below the default entry: that of a new task (`Composer`, which names what the hub applies to the chosen
   *  agent) or of a task that exists (`TaskModel`); null: none. */
  readonly defaultOrder: string | null;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const id = useId();
  const now = useNow(false);
  const text = useModelText();
  const fallback = useDefaultModel();
  const chosen = list.models.find((item) => item.modelId === value);
  const state = chosen === undefined ? null : modelState(chosen);
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-sm">
        {t('model.task.label')}
      </label>
      <select
        id={id}
        className="min-h-11 rounded border border-gray-400 px-3"
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        data-testid={testId}
      >
        <option value={DEFAULT_MODEL}>{fallback.label}</option>
        {list.models.map((item) => (
          <option
            key={item.modelId}
            value={item.modelId}
            disabled={!selectable(item)}
            data-state={modelState(item).kind}
            data-testid={`${testId}.option`}
          >
            {text.option(item)}
          </option>
        ))}
        {list.withheld.length > 0 && (
          <optgroup label={t('model.task.withheld')} data-testid={`${testId}.withheld`}>
            {list.withheld.map((item) => (
              <option
                key={item.modelId}
                value={item.modelId}
                disabled
                data-state={item.reason}
                data-testid={`${testId}.withheld.option`}
              >
                {`${item.label} – ${t(`model.task.withheld.${item.reason}`)}`}
              </option>
            ))}
          </optgroup>
        )}
      </select>
      {value === DEFAULT_MODEL && defaultOrder !== null && (
        <p className="text-xs text-gray-600" data-testid={`${testId}.default-order`}>
          {defaultOrder}
        </p>
      )}
      {state?.kind === 'quota_used_up' && (
        <p className="text-xs text-gray-600" data-testid={`${testId}.wait`}>
          {state.until === null
            ? t('model.task.wait.open')
            : t('model.task.wait', { time: formatClock(state.until, { locale, timeZone: localTimeZone(), now }) })}
        </p>
      )}
    </div>
  );
}
