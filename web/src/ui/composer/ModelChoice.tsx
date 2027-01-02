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
// the list is being prepared, and the hub's live frame `org_models` makes the view read it again once it is stored.
// When that read fails, the line gives way to the failure and "Reload", which reads again without a further frame.
// Until then the select keeps a model that is chosen, stored or preset, by its name from its ID: never the default
// entry in its place.
// `useOrgModels` reads the list for an organization; the answer belongs to its organization.
import { useCallback, useEffect, useId, useState } from 'react';
import { modelName } from '../../core/chat/claude';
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
import { useLiveReload } from '../hooks/useLiveReload';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { PickerSelect } from '../lists/PickerSelect';
import { useReason } from '../settings/sections/github/reason';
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
  | {
      readonly status: 'ready';
      readonly list: OrgModels;
      /** The error code of a later read that failed while the list shown is none the hub stored; else null. */
      readonly failed: string | null;
    }
  | { readonly status: 'error'; readonly code: string };

/** A later read that failed while no usable list is shown: its error code, and what reads the list again. */
export interface ModelsFailed {
  readonly code: string;
  readonly retry: () => void;
}

/** What `ModelChoice` says of a read (`ModelsFailed`); null while nothing failed or a usable list is shown. */
export function modelsFailed(read: ModelsRead & { readonly retry: () => void }): ModelsFailed | null {
  return read.status === 'ready' && read.failed !== null ? { code: read.failed, retry: read.retry } : null;
}

/** The list of `org`: read when the organization changes and with `reload`, and again on every live frame
 *  `org_models` of the organization (`core/store/slices/orgModels.ts`: the hub stored the list anew, also the first
 *  one it had none of) and after every reconnect of the live channel. No timer reads it (KONZEPT E-105). What is shown
 *  stays until the answer of such a later read comes, and stays when that read fails: the next frame reads again.
 *  A list the hub has not stored yet (`computedAt` null) promises that frame, and the hub sends none for a list that
 *  says the same as before: when the read after it fails, no further frame may come, so the answer names the failure
 *  (`failed`) and `retry` reads again without a frame, keeping what is shown meanwhile. */
export function useOrgModels(
  org: string,
): ModelsRead & { readonly reload: () => void; readonly retry: () => void } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<{ readonly org: string; readonly value: ModelsRead } | null>(null);
  const [round, setRound] = useState(0);
  const pulse = useStore((state) => state.orgModels[org] ?? 0, app.store);
  const again = useCallback(() => setRound((n) => n + 1), []);
  useLiveReload(app.store, again);
  useEffect(() => {
    let live = true;
    loadOrgModels(app.tasks, org).then(
      (list) => live && setRead({ org, value: { status: 'ready', list, failed: null } }),
      (error: unknown) => {
        if (!live) return;
        const code = requestErrorCode(error);
        setRead((before) => {
          if (before?.org !== org || before.value.status !== 'ready') return { org, value: { status: 'error', code } };
          // a list that is shown stays when a later read of it fails; one the hub has not stored yet is no usable
          // list, and the frame that promised it may have been the last: the failure is said beside it, with a retry
          const failed = before.value.list.computedAt === null ? code : null;
          return { org, value: { ...before.value, failed } };
        });
      },
    );
    return () => {
      live = false;
    };
  }, [app, org, round, pulse]);
  const reload = useCallback(() => {
    setRead(null);
    setRound((n) => n + 1);
  }, []);
  return { ...(read?.org === org ? read.value : { status: 'loading' as const }), reload, retry: again };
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
  failed = null,
  testId,
}: {
  readonly list: OrgModels;
  /** A model ID or `DEFAULT_MODEL`. */
  readonly value: string;
  readonly onChange: (value: string) => void;
  readonly disabled?: boolean;
  /** A read that failed while the hub has stored no list (`modelsFailed`): said in place of the line that the list
   *  is being prepared, with "Reload". */
  readonly failed?: ModelsFailed | null;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const reason = useReason();
  const id = useId();
  const now = useNow(false);
  const text = useModelText();
  const fallback = useDefaultModel();
  const chosen = list.models.find((item) => item.modelId === value);
  const state = chosen === undefined ? null : modelState(chosen);
  // while the hub has stored no list yet, the model that is chosen, stored or preset stays the shown value
  const kept = list.computedAt === null && value !== DEFAULT_MODEL && chosen === undefined;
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
          ...(kept ? [{ value, label: modelName(value), attributes: { 'data-testid': `${testId}.kept` } }] : []),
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
      {list.computedAt === null && failed === null && (
        <p className="text-xs text-gray-600" data-testid={`${testId}.preparing`}>
          {t('model.task.preparing')}
        </p>
      )}
      {list.computedAt === null && failed !== null && (
        <div className="flex flex-col items-start gap-1">
          <p className="text-sm" role="alert" data-testid={`${testId}.load-failed`} data-code={failed.code}>
            {t('model.task.load-failed', { reason: reason(failed.code) })}
          </p>
          <button
            type="button"
            className="min-h-11 rounded border border-gray-400 px-4 text-sm"
            onClick={failed.retry}
            data-testid={`${testId}.reload`}
          >
            {t('model.task.reload')}
          </button>
        </div>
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
