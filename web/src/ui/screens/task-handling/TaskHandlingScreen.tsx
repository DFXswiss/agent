// The page "Task handling" of an organization (ADR-1012 section 4, 06-web.md section 8.6), route
// `/o/:org/settings/task-handling`: the four values of the organization's setting – the orchestrator model, the
// executor model, the single-session model and the preselected handling of a new task – each with the sentence where it
// applies and its default, a model by the label the hub's model list gives it (`label` of `GET /v1/orgs/{org}/models`;
// its ID only while that list cannot name it), as the hub answers them (`GET /v1/orgs/{org}/task-handling`, read
// with every visit and after every save, never kept). The model selects list the organization's models of the hub
// (`GET /v1/orgs/{org}/models`, their labels; a stored model the list does not name stays shown as it is). An admin of
// the organization edits the values and saves all four (`PUT`); "Back to the defaults" fills the defaults the hub
// answered (saved with "Save"). A member reads them. A refused save names the fields the hub points at. A calm page
// (06-web.md section 12.3c): four fields, no list.
import { type ReactNode, useCallback, useEffect, useId, useState } from 'react';
import { useParams } from 'react-router-dom';
import { requestErrorCode } from '../../../core/requests/client';
import {
  fieldsOf,
  type HandlingSettings,
  loadOrgHandling,
  type OrgHandling,
  saveOrgHandling,
  type SettingField,
} from '../../../core/tasks/handling';
import { modelLabel, type OrgModels } from '../../../core/tasks/models';
import { TimeLabel } from '../../calm/TimeLabel';
import { HandlingChoice } from '../../composer/HandlingChoice';
import { useOrgModels } from '../../composer/ModelChoice';
import { useI18n } from '../../i18n';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { useOrgView } from '../tasks/hooks';
import '../../../core/i18n/lazy/handling';

const BUTTON = 'min-h-11 rounded border border-gray-300 px-4 text-sm disabled:opacity-50';
const MODEL_FIELDS = ['orchestratorModel', 'executorModel', 'sessionModel'] as const;
type ModelField = (typeof MODEL_FIELDS)[number];

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly value: OrgHandling }
  | { readonly status: 'error'; readonly code: string };

/** The organization's setting (read when the page opens, again with `reload`). */
function useOrgHandling(
  org: string,
): Read & { readonly reload: () => void; readonly put: (value: OrgHandling) => void } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<{ readonly org: string; readonly value: Read } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    loadOrgHandling(app.tasks, org).then(
      (value) => live && setRead({ org, value: { status: 'ready', value } }),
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
  // the answer of a save is the setting as the hub stored it
  const put = useCallback((value: OrgHandling) => setRead({ org, value: { status: 'ready', value } }), [org]);
  return { ...(read?.org === org ? read.value : { status: 'loading' as const }), reload, put };
}

/** One field: its label, the control, where it applies and its default. */
function Field({
  id,
  label,
  where,
  fallback,
  invalid,
  testId,
  children,
}: {
  readonly id: string;
  readonly label: string;
  readonly where: string;
  readonly fallback: string;
  readonly invalid: boolean;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid={testId}>
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      {children}
      <p className="text-xs text-gray-600" data-testid={`${testId}.where`}>
        {where}
      </p>
      <p className="text-xs text-gray-600" data-testid={`${testId}.default`}>
        {t('handling.settings.default', { value: fallback })}
      </p>
      {invalid && (
        <p className="text-xs text-red-800" role="alert" data-testid={`${testId}.invalid`}>
          {t('handling.settings.invalid')}
        </p>
      )}
    </div>
  );
}

/** The select of a model: the hub's models in its order, and a stored model the list does not name. */
function ModelSelect({
  id,
  list,
  value,
  onChange,
  disabled,
  invalid,
  testId,
}: {
  readonly id: string;
  readonly list: OrgModels | null;
  readonly value: string;
  readonly onChange: (value: string) => void;
  readonly disabled: boolean;
  readonly invalid: boolean;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const listed = list?.models.some((item) => item.modelId === value) === true;
  return (
    <select
      id={id}
      className="min-h-11 w-full min-w-0 rounded border border-gray-400 px-4"
      value={value}
      disabled={disabled}
      aria-invalid={invalid ? true : undefined}
      onChange={(event) => onChange(event.target.value)}
      data-testid={testId}
    >
      {!listed && <option value={value}>{t('handling.settings.not-listed', { model: value })}</option>}
      {list?.models.map((item) => (
        <option key={item.modelId} value={item.modelId}>
          {item.label}
        </option>
      ))}
    </select>
  );
}

export function TaskHandlingScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const id = useId();
  const { state, userId } = useOrgView(org);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const read = useOrgHandling(org);
  const models = useOrgModels(org);
  const list = models.status === 'ready' ? models.list : null;
  // the values the admin edits; null: the setting as read
  const [form, setForm] = useState<HandlingSettings | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [failed, setFailed] = useState<{ readonly code: string; readonly fields: readonly SettingField[] } | null>(
    null,
  );
  const heading = (
    <div className="flex flex-col gap-1">
      <h1 className="text-[26px] leading-8 font-bold tracking-tight" data-testid="task-handling.title">
        {t('handling.settings.title')}
      </h1>
      <p className="text-sm text-gray-700">{t('handling.settings.intro')}</p>
    </div>
  );
  const page = (children: ReactNode) => (
    <main
      className="mx-auto flex w-full max-w-2xl min-w-0 flex-col gap-6 p-4 md:p-6 lg:px-8"
      data-testid="task-handling"
    >
      {heading}
      {children}
    </main>
  );
  if (read.status === 'loading')
    return page(
      <p className="text-sm text-gray-600" data-testid="task-handling.loading">
        {t('handling.settings.loading')}
      </p>,
    );
  if (read.status === 'error')
    return page(
      <div className="flex flex-col items-start gap-2">
        <p className="text-sm text-red-800" role="alert" data-testid="task-handling.load-failed" data-code={read.code}>
          {t('handling.settings.load-failed', { reason: reason(read.code) })}
        </p>
        <button type="button" className={BUTTON} onClick={read.reload} data-testid="task-handling.reload">
          {t('handling.settings.reload')}
        </button>
      </div>,
    );
  const { settings, defaults, stored, setAt } = read.value;
  const values = form ?? settings;
  const set = (patch: Partial<HandlingSettings>) => {
    setForm({ ...values, ...patch });
    setSaved(false);
  };
  const invalid = (field: SettingField) => failed?.fields.includes(field) === true;
  const off = !admin || busy;
  const name = (model: string) => modelLabel(list, model) ?? model;
  const save = async () => {
    setBusy(true);
    setFailed(null);
    setSaved(false);
    try {
      read.put(await saveOrgHandling(app.tasks, org, values));
      setForm(null);
      setSaved(true);
    } catch (error) {
      setFailed({ code: requestErrorCode(error), fields: fieldsOf(error) });
    } finally {
      setBusy(false);
    }
  };
  return page(
    <form
      className="flex min-w-0 flex-col gap-6"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
      data-testid="task-handling.form"
      data-admin={admin}
    >
      <p className="text-sm text-gray-700" data-testid="task-handling.stored">
        {stored && setAt !== null ? (
          <>
            {t('handling.settings.stored')} <TimeLabel at={setAt} testId="task-handling.set-at" />
          </>
        ) : (
          t('handling.settings.not-stored')
        )}
      </p>
      {models.status === 'error' && (
        <p className="text-sm text-gray-700" role="status" data-testid="task-handling.models-failed">
          {t('handling.settings.models-failed', { reason: reason(models.code) })}
        </p>
      )}
      {MODEL_FIELDS.map((field: ModelField) => (
        <Field
          key={field}
          id={`${id}-${field}`}
          label={t(`handling.settings.field.${field}`)}
          where={t(`handling.settings.where.${field}`)}
          fallback={name(defaults[field])}
          invalid={invalid(field)}
          testId={`task-handling.${field}`}
        >
          <ModelSelect
            id={`${id}-${field}`}
            list={list}
            value={values[field]}
            onChange={(value) => set({ [field]: value } as Partial<HandlingSettings>)}
            disabled={off}
            invalid={invalid(field)}
            testId={`task-handling.${field}.select`}
          />
        </Field>
      ))}
      <div className="flex min-w-0 flex-col gap-1" data-testid="task-handling.defaultHandling">
        <HandlingChoice
          value={values.defaultHandling}
          onChange={(defaultHandling) => set({ defaultHandling })}
          disabled={off}
          label={t('handling.settings.field.defaultHandling')}
          testId="task-handling.defaultHandling.choice"
        />
        <p className="text-xs text-gray-600" data-testid="task-handling.defaultHandling.where">
          {t('handling.settings.where.defaultHandling')}
        </p>
        <p className="text-xs text-gray-600" data-testid="task-handling.defaultHandling.default">
          {t('handling.settings.default', { value: t(`handling.value.${defaults.defaultHandling}`) })}
        </p>
        {invalid('defaultHandling') && (
          <p className="text-xs text-red-800" role="alert" data-testid="task-handling.defaultHandling.invalid">
            {t('handling.settings.invalid')}
          </p>
        )}
      </div>
      {admin ? (
        <div className="flex flex-wrap gap-2">
          <button
            type="submit"
            className="min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50"
            disabled={busy}
            data-testid="task-handling.save"
          >
            {t('handling.settings.save')}
          </button>
          <button
            type="button"
            className={BUTTON}
            disabled={busy}
            onClick={() => set(defaults)}
            data-testid="task-handling.reset"
          >
            {t('handling.settings.reset')}
          </button>
        </div>
      ) : (
        <p className="text-sm text-gray-700" data-testid="task-handling.readonly">
          {t('handling.settings.readonly')}
        </p>
      )}
      {saved && (
        <p className="text-sm text-gray-700" role="status" data-testid="task-handling.saved">
          {t('handling.settings.saved')}
        </p>
      )}
      {failed !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="task-handling.failed" data-code={failed.code}>
          {t('handling.settings.failed', { reason: reason(failed.code) })}
        </p>
      )}
    </form>,
  );
}
