// How a new task is handled (ADR-1012, 06-web.md section 8.6): one group of three options – "To-do only", "One
// session", "Orchestrator session" – with what each does behind the (i) of the group, for the form "New task" (the composer) and the capture
// form of the task overview, and for the change on the task page. Only while the hub has the feature `task_handling`
// on (`useHandling`: off, the forms show nothing of it and send no `handling`). Preselected with the organization's
// `default_handling` (`GET /v1/orgs/{org}/task-handling`, read with every form, never kept). Before it is read, and
// when it cannot be read, no option is chosen and the form sends no `handling`: the hub applies the organization's
// preselection to a task with its prompt that names none, and the capture form captures a plain to-do. A read that
// failed is said with "Try again", which reads it again, in the words of the form (`capture`). A choice
// of the person wins over the preselection and is always sent. The same read names the working modes the organization
// preselects (`defaultModes`, ADR-1417 addendum "The default is a setting"), which the composer ticks.
import { type ReactNode, useCallback, useEffect, useId, useState } from 'react';
import { requestErrorCode } from '../../core/requests/client';
import {
  type Handling,
  HANDLINGS,
  type HandlingSettings,
  loadOrgHandling,
  taskHandlingOn,
} from '../../core/tasks/handling';
import { Info, InfoRow } from '../calm/Info';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/handling';

export interface HandlingState {
  /** Whether the hub has the feature on (else nothing of it is shown or sent). */
  readonly on: boolean;
  /** The person's choice, else the organization's preselection once read; null before (nothing is sent then). */
  readonly value: Handling | null;
  /** Whether the person chose (their choice is sent; the preselection is the hub's to apply). */
  readonly picked: boolean;
  /** The working modes the organization preselects for a new task (`default_modes`); none before it is read, when it
   *  cannot be read and while the feature is off. */
  readonly defaultModes: readonly string[];
  /** The code of the failed read of the preselection, null while it is read or once it is read. */
  readonly failed: string | null;
  /** Reads the preselection again. */
  readonly retry: () => void;
  /** The person's choice; null takes it back (the preselection again, or none). */
  readonly choose: (value: Handling | null) => void;
}

type Outcome =
  | { readonly kind: 'read'; readonly settings: HandlingSettings }
  | { readonly kind: 'failed'; readonly code: string };

const NO_MODES: readonly string[] = [];

/** The choice of a form of `org` (module comment). */
export function useHandling(org: string): HandlingState {
  const { app } = useAppEnv();
  const on = useStore(taskHandlingOn, app.store);
  const [round, setRound] = useState(0);
  const [read, setRead] = useState<{ readonly org: string; readonly round: number; readonly outcome: Outcome } | null>(
    null,
  );
  const [chosen, setChosen] = useState<Handling | null>(null);
  useEffect(() => {
    if (!on) return;
    let live = true;
    loadOrgHandling(app.tasks, org).then(
      (answer) => live && setRead({ org, round, outcome: { kind: 'read', settings: answer.settings } }),
      (error: unknown) => live && setRead({ org, round, outcome: { kind: 'failed', code: requestErrorCode(error) } }),
    );
    return () => {
      live = false;
    };
  }, [app, org, on, round]);
  const retry = useCallback(() => setRound((n) => n + 1), []);
  // only the answer of this organization's current read counts (a retry shows nothing chosen until it is answered)
  const outcome = read?.org === org && read.round === round ? read.outcome : null;
  const settings = outcome?.kind === 'read' ? outcome.settings : null;
  return {
    on,
    value: chosen ?? settings?.defaultHandling ?? null,
    picked: chosen !== null,
    defaultModes: settings?.defaultModes ?? NO_MODES,
    failed: outcome?.kind === 'failed' ? outcome.code : null,
    retry,
    choose: setChosen,
  };
}

export function HandlingChoice({
  value,
  onChange,
  disabled = false,
  label,
  testId,
  failed = null,
  onRetry,
  capture = false,
  unavailable,
  select = false,
  info,
}: {
  /** An option that cannot be chosen, with the sentence why (the task page: `orchestrator` for a task on another agent
   *  program, ADR-1012 section 7). */
  readonly unavailable?: { readonly option: Handling; readonly why: string };
  /** The chosen option; null: none is shown as chosen. */
  readonly value: Handling | null;
  readonly onChange: (value: Handling) => void;
  readonly disabled?: boolean;
  /** The name of the group (default: "How is the task handled?"). */
  readonly label?: string;
  readonly testId: string;
  /** The code of a failed read of the preselection: said below the options, with "Try again" (`onRetry`). */
  readonly failed?: string | null;
  readonly onRetry?: () => void;
  /** The capture form: without a choice it captures a plain to-do, which the failed read says (not the hub's
   *  preselection, which applies only to a task sent with its prompt). */
  readonly capture?: boolean;
  /** The design's select of one value (the settings page "Task handling" of the DFX Work design): the label above a
   *  select of the three options in their words, the field `testId` with its `data-value`. */
  readonly select?: boolean;
  /** With `select`: the (i) of the label (`calm/Info.tsx`). */
  readonly info?: ReactNode;
}) {
  const { t, error } = useI18n();
  const name = useId();
  if (select) {
    return (
      <div className="flex min-w-0 flex-col gap-1">
        <InfoRow info={info}>
          <label htmlFor={name} className="text-xs text-gray-500">
            {label ?? t('handling.choice.label')}
          </label>
        </InfoRow>
        <select
          id={name}
          className="min-h-11 w-full min-w-0 max-w-[560px] rounded-[10px] border border-gray-300 bg-white px-4 text-sm text-gray-900 disabled:opacity-60"
          value={value ?? ''}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value as Handling)}
          data-testid={testId}
          data-value={value ?? undefined}
        >
          {HANDLINGS.map((option) => (
            <option key={option} value={option} disabled={unavailable?.option === option}>
              {t(`handling.value.${option}`)}
            </option>
          ))}
        </select>
      </div>
    );
  }
  return (
    <fieldset
      className="flex min-w-0 flex-col gap-2"
      aria-labelledby={`${name}-label`}
      data-testid={testId}
      data-value={value ?? undefined}
    >
      <legend className="mb-1 flex items-center gap-x-1 text-sm font-medium">
        <span id={`${name}-label`}>{label ?? t('handling.choice.label')}</span>
        <Info topic={label ?? t('handling.choice.label')} testId={`${testId}.info`}>
          {HANDLINGS.map((option) => `${t(`handling.value.${option}`)}: ${t(`handling.hint.${option}`)}`)}
        </Info>
      </legend>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        {HANDLINGS.map((option) => (
          <label
            key={option}
            className={`flex min-h-11 min-w-0 cursor-pointer gap-2 rounded border p-2 ${
              option === value ? 'border-blue-700 bg-blue-50' : 'border-gray-300'
            }`}
            data-testid={`${testId}.option`}
            data-option={option}
          >
            <input
              type="radio"
              className="mt-1 h-5 w-5 shrink-0"
              name={name}
              value={option}
              checked={option === value}
              disabled={disabled || unavailable?.option === option}
              onChange={() => onChange(option)}
              aria-describedby={unavailable?.option === option ? `${name}-${option}` : undefined}
              data-testid={`${testId}.${option}`}
            />
            <span className="flex min-w-0 flex-col">
              <span className="text-sm font-medium">{t(`handling.value.${option}`)}</span>
              {unavailable?.option === option && (
                <span
                  id={`${name}-${option}`}
                  className="text-xs text-gray-700"
                  data-testid={`${testId}.${option}.unavailable`}
                >
                  {unavailable.why}
                </span>
              )}
            </span>
          </label>
        ))}
      </div>
      {failed !== null && (
        <div className="flex flex-wrap items-center gap-2" data-testid={`${testId}.failed`} data-code={failed}>
          <p className="text-sm text-red-800" role="alert">
            {t(capture ? 'handling.choice.load-failed-capture' : 'handling.choice.load-failed', {
              reason: error(failed).title,
            })}
          </p>
          <button
            type="button"
            className="min-h-11 rounded border border-gray-300 px-4 text-sm"
            onClick={onRetry}
            data-testid={`${testId}.retry`}
          >
            {t('handling.choice.retry')}
          </button>
        </div>
      )}
    </fieldset>
  );
}
