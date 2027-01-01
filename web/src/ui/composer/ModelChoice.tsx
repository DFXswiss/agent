// The model of a task (ADR-641 section 7, 06-web.md sections 4.1 and 5.2b): one select for the form "New task" (the
// composer) and the tab "Details" of a task, both from the one list of the hub (`GET /v1/orgs/{org}/models`,
// `core/tasks/models.ts`; no list of models in the client). The first entry is the default (no `model_id`): while the
// hub has `task_handling` off "Default (settings)", the person's default of the settings; while it is on "Default",
// and the (i) beside the select names what applies without a chosen model (`useDefaultModel`): the model of the
// workgroup's default agent (only while `multi_agent` is on, ADR-1027), else the organization's model of the task's
// handling (ADR-1012 sections 4 and 7), else the settings. Then every model of the list in the hub's order with its label, its
// retirement day and – when no access offers it now – its reason: "quota used up until <time>" (still selectable: the
// task waits for the release, and a line below the select says so), "not with your settings for DFX access", "not
// with your setting “Model access”", "no access" or "not offered" (not selectable: no access the person's settings
// let a task use can serve it; the hub's `state`, KONZEPT E-58). Below them, as a group that cannot be chosen, the models the provider withholds
// with their reason ("only for organizations the provider verified", "retired"). The hub stores the list before it is
// asked for (ADR-5092): while it has none for the person yet (`computedAt` null) a line below the select says that
// the list is being prepared, and the view reads it again every few seconds, a bounded number of times.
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
import { taskHandlingOn } from '../../core/work/features';
import { useNow } from '../countdown/useNow';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { PickerSelect } from '../lists/PickerSelect';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/model';

/** The value of the default entry: no `model_id`. */
export const DEFAULT_MODEL = '';

/** The default entry (module comment): its label, and whether the hub has `task_handling` on - then the (i) of the
 *  model names what applies without a chosen model; off, the label says it. */
export function useDefaultModel(): { readonly label: string; readonly handling: boolean } {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const handling = useStore(taskHandlingOn, app.store);
  return { label: t(handling ? 'model.task.default.handling' : 'model.task.default'), handling };
}

export type ModelsRead =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly list: OrgModels }
  | { readonly status: 'error'; readonly code: string };

/** How long a view waits before it reads the list again while the hub has stored none for the person yet. */
export const PREPARING_RETRY_MS = 3000;
/** How often it reads again at most: the hub stores a missing list within seconds (its job runs every 10 s). */
export const PREPARING_RETRIES = 10;

/** The list of `org` (read when the organization changes and with `reload`, and again every `retryMs` while the hub
 *  has stored none yet, at most `PREPARING_RETRIES` times). */
export function useOrgModels(
  org: string,
  retryMs: number = PREPARING_RETRY_MS,
): ModelsRead & { readonly reload: () => void } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<{ readonly org: string; readonly value: ModelsRead } | null>(null);
  const [round, setRound] = useState(0);
  const [again, setAgain] = useState<{ readonly org: string; readonly count: number }>({ org, count: 0 });
  const tries = again.org === org ? again.count : 0;
  const preparing = read?.org === org && read.value.status === 'ready' && read.value.list.computedAt === null;
  useEffect(() => {
    if (!preparing || tries >= PREPARING_RETRIES) return undefined;
    const timer = setTimeout(() => {
      setAgain({ org, count: tries + 1 });
      setRound((n) => n + 1);
    }, retryMs);
    return () => clearTimeout(timer);
  }, [org, preparing, retryMs, tries]);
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
    setAgain({ org, count: 0 });
    setRound((n) => n + 1);
  }, [org]);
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
  testId,
}: {
  readonly list: OrgModels;
  /** A model ID or `DEFAULT_MODEL`. */
  readonly value: string;
  readonly onChange: (value: string) => void;
  readonly disabled?: boolean;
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
      <PickerSelect
        id={id}
        className="min-h-11 rounded border border-gray-400 px-4"
        options={[
          { value: DEFAULT_MODEL, label: fallback.label },
          ...list.models.map((item) => ({
            value: item.modelId,
            label: text.option(item),
            disabled: !selectable(item),
            attributes: { 'data-state': modelState(item).kind, 'data-testid': `${testId}.option` },
          })),
          ...list.withheld.map((item) => ({
            value: item.modelId,
            label: `${item.label} – ${t(`model.task.withheld.${item.reason}`)}`,
            disabled: true,
            group: t('model.task.withheld'),
            attributes: { 'data-state': item.reason, 'data-testid': `${testId}.withheld.option` },
          })),
        ]}
        value={value}
        disabled={disabled}
        onChange={onChange}
        testId={testId}
      />
      {list.computedAt === null && (
        <p className="text-xs text-gray-600" data-testid={`${testId}.preparing`}>
          {t('model.task.preparing')}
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
