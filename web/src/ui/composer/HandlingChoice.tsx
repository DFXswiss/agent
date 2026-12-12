// How a new task is handled (ADR-1012, 06-web.md section 8.6): one group of three options – "To-do only", "One
// session", "Orchestrator session" – each with its one sentence, for the form "New task" (the composer) and the capture
// form of the task overview, and for the change on the task page. Only while the hub has the feature `task_handling`
// on (`useHandling`: off, the forms show nothing of it and send no `handling`). Preselected with the organization's
// `default_handling` (`GET /v1/orgs/{org}/task-handling`, read with every form, never kept); before it is read, or when
// it cannot be read, "One session". A choice of the person wins over the preselection.
import { useEffect, useId, useState } from 'react';
import { FIRST_CHOICE, type Handling, HANDLINGS, loadOrgHandling, taskHandlingOn } from '../../core/tasks/handling';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/handling';

export interface HandlingState {
  /** Whether the hub has the feature on (else nothing of it is shown or sent). */
  readonly on: boolean;
  /** The person's choice, else the organization's preselection, else "One session". */
  readonly value: Handling;
  readonly choose: (value: Handling) => void;
}

/** The choice of a form of `org` (module comment). */
export function useHandling(org: string): HandlingState {
  const { app } = useAppEnv();
  const on = useStore(taskHandlingOn, app.store);
  const [preselected, setPreselected] = useState<{ readonly org: string; readonly value: Handling } | null>(null);
  const [chosen, setChosen] = useState<Handling | null>(null);
  useEffect(() => {
    if (!on) return;
    let live = true;
    loadOrgHandling(app.tasks, org).then(
      (read) => live && setPreselected({ org, value: read.settings.defaultHandling }),
      // not readable: the dialog keeps "One session" (the hub applies its own preselection to a task without one)
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [app, org, on]);
  const value = chosen ?? (preselected?.org === org ? preselected.value : FIRST_CHOICE);
  return { on, value, choose: setChosen };
}

export function HandlingChoice({
  value,
  onChange,
  disabled = false,
  label,
  testId,
}: {
  readonly value: Handling;
  readonly onChange: (value: Handling) => void;
  readonly disabled?: boolean;
  /** The name of the group (default: "How is the task handled?"). */
  readonly label?: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const name = useId();
  return (
    <fieldset className="flex min-w-0 flex-col gap-2" data-testid={testId} data-value={value}>
      <legend className="mb-1 text-sm font-medium">{label ?? t('handling.choice.label')}</legend>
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
              disabled={disabled}
              onChange={() => onChange(option)}
              aria-describedby={`${name}-${option}`}
              data-testid={`${testId}.${option}`}
            />
            <span className="flex min-w-0 flex-col">
              <span className="text-sm font-medium">{t(`handling.value.${option}`)}</span>
              <span id={`${name}-${option}`} className="text-xs text-gray-600">
                {t(`handling.hint.${option}`)}
              </span>
            </span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}
