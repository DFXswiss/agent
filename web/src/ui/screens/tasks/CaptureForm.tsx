// "Capture task" (E-41, ADR-107 section 7) beside the composer of a workgroup's task list and on the task overview of
// the organization: a button that opens the ticket form (`TicketForm.tsx`) – on the overview with the workgroup to
// capture in (the writable ones, the default first) – and sends it with `POST /v1/tasks` without a prompt: no agent
// starts. The sealed request is kept while the input is unchanged, so "Capture task" after a lost answer repeats the
// same request (same task ID). After the capture the form closes and links the new task. Once a topic is chosen the
// form shows the topic's custom fields, and the organization's labels (ADR-455): set ones follow the capture as the
// task's first `task.fields` (a unique text another task of the topic holds is refused before the capture).
// While the hub has the feature `task_handling` on (ADR-1012, `HandlingChoice`), the form offers how the task is
// handled, preselected with the organization's choice: "To-do only" captures it as before, with `handling: "todo"`; "One
// session" and "Orchestrator session" send it with its first prompt (title and description) and `handling`, so its
// agent starts at once (`handling.ts` `prepareStarted`, `sendTask`; the same request again after a lost answer). While
// no option is chosen (the preselection is not read, or its read failed) it is captured as a plain to-do, without a
// prompt and without `handling` (the hub stores `todo`): no agent starts that nobody chose.
import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  EMPTY_SET,
  checkUnique,
  inputValue,
  sameSet,
  type TaskFieldSet,
  withLabels,
  withValue,
  writeTaskFields,
} from '../../../core/tasks/fields';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { type Handling, prepareStarted } from '../../../core/tasks/handling';
import { type PreparedTask, SendError, sendErrorCode, sendTask } from '../../../core/tasks/send';
import { type PreparedCapture, prepareCapture, sendCapture } from '../../../core/tasks/tickets';
import { HandlingChoice, useHandling } from '../../composer/HandlingChoice';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { FieldInput, FieldLabel, type RawValue, rawOf, useFieldDefs, useLabels, valueError } from './fieldkit';
import { useOrgView } from './hooks';
import { LabelPicker } from './LabelsDialog';
import { EMPTY_VALUES, INPUT, TicketForm, type TicketValues } from './TicketForm';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tickets';

interface Kept {
  readonly input: string;
  /** The `handling` the request names (null: none). */
  readonly handling: Handling | null;
  readonly prepared: PreparedCapture | PreparedTask;
}

export function CaptureForm({
  org,
  wgs,
  name,
  open: controlledOpen,
  onOpenChange,
  id,
}: {
  readonly org: string;
  /** The workgroups the user may capture in (`wg:write`), the preselected one first. */
  readonly wgs: readonly string[];
  /** The name of a workgroup (shown when there is a choice). */
  readonly name: (wg: string) => string;
  /** When set, the page head owns the collapsed state and trigger. */
  readonly open?: boolean;
  readonly onOpenChange?: (open: boolean) => void;
  readonly id?: string;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const titleOf = (failed: string) => error(failed).title;
  const wgId = useId();
  const [internalOpen, setInternalOpen] = useState(false);
  const open = controlledOpen ?? internalOpen;
  const setOpen = (next: boolean) => {
    setInternalOpen(next);
    onOpenChange?.(next);
  };
  const [values, setValues] = useState<TicketValues>(EMPTY_VALUES);
  const [chosen, setChosen] = useState('');
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const [kept, setKept] = useState<Kept | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [custom, setCustom] = useState<Readonly<Record<string, RawValue>>>({});
  const [labels, setLabels] = useState<readonly string[]>([]);
  const [later, setLater] = useState<string | null>(null);
  // the task captured while its custom values and labels are not written yet
  const [captured, setCaptured] = useState<TaskRow | null>(null);
  const defs = useFieldDefs(org, values.topic === '' ? null : values.topic);
  const known = useLabels(org);
  const { state, userId } = useOrgView(org);
  const handling = useHandling(org);
  // the `handling` the request names: the choice, else the preselection once read, else none (module comment)
  const sent = handling.on ? handling.value : null;
  if (wgs.length === 0) return null;
  // the captured task keeps the workgroup, title, topic and the other ticket fields it was captured with: once captured
  // (its values failed), only the custom values and labels can change before "Save" writes them again
  const wg = captured !== null ? captured.wg_id : wgs.includes(chosen) ? chosen : wgs[0]!;
  const fixed = busy || captured !== null;
  const fields = defs.filter((def) => def.archived !== true);
  /** The custom values of the form as a set (`request_invalid` for a value that does not fit). */
  const customSet = (): TaskFieldSet => {
    let set: TaskFieldSet = withLabels(EMPTY_SET, labels);
    for (const def of fields) {
      const raw = custom[def.id];
      if (raw !== undefined) set = withValue(set, def.id, inputValue(def, raw));
    }
    return set;
  };
  const submit = async () => {
    setBusy(true);
    setCode(null);
    setLater(null);
    const input = JSON.stringify([wg, values]);
    try {
      const set = customSet();
      // a unique text another task of the topic holds is refused before the task is captured
      for (const def of fields) {
        const value = set.values[def.id];
        if (def.unique !== true || typeof value !== 'string') continue;
        // the workgroups to check are unknown (no usable log of the org): refused, never captured unchecked
        if (state === null || userId === null) throw new SendError('unique_unchecked');
        const wgsOfOrg = readableWorkgroups(state, userId);
        // a task captured already (its values failed before) does not count as a holder of its own value
        await checkUnique(app.tasks, {
          wgs: wgsOfOrg,
          topic: values.topic,
          field: def.id,
          value,
          task: captured?.task_id ?? null,
        });
      }
      // a task captured already (its values failed before) is not captured a second time
      let row = captured;
      if (row === null) {
        const ticket = {
          org,
          wg,
          meta: values,
          urgency: values.urgency,
          assigneeId: values.assignee === '' ? null : values.assignee,
          topicId: values.topic === '' ? null : values.topic,
        };
        // a to-do captured without `handling` stays the same request once the preselection is read (no second task
        // after a lost answer); only a choice of the person makes a new one
        const same = kept?.input === input && (kept.handling === sent || (kept.handling === null && !handling.picked));
        const prepared = same
          ? kept.prepared
          : sent === null || sent === 'todo'
            ? // a to-do: "To-do only" names its handling; nothing chosen (or the feature off) names none, nothing starts
              await prepareCapture(app.tasks, { ...ticket, ...(sent === 'todo' && { handling: sent }) })
            : // "One session" or "Orchestrator session": started with its first prompt
              await prepareStarted(app.tasks, { ...ticket, handling: sent });
        setKept({ input, handling: same ? kept.handling : sent, prepared });
        // a task with its first prompt is sent like the composer's (the device step first); a to-do is captured
        row =
          'prompt' in prepared ? (await sendTask(app.tasks, prepared)).task : await sendCapture(app.tasks, prepared);
        setKept(null);
        setCaptured(row);
      }
      // the custom values and labels follow as the task's first `task.fields`; the form keeps them until they are
      // written, so a failure loses nothing and "Save" writes them again
      if (!sameSet(set, EMPTY_SET)) {
        try {
          await writeTaskFields(app.tasks, row, set);
        } catch (failure) {
          setLater(sendErrorCode(failure));
          return;
        }
      }
      setCaptured(null);
      setValues(EMPTY_VALUES);
      setCustom({});
      setLabels([]);
      setOpen(false);
      setDone(row.task_id);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setBusy(false);
    }
  };
  const completed = done !== null && (
    <p className="flex flex-wrap items-center gap-2 text-sm" role="status" data-testid="tickets.capture.done">
      <span>{t('tickets.capture.done')}</span>
      <Link
        className="flex min-h-11 items-center text-blue-800 underline"
        to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(done)}`}
        data-testid="tickets.capture.show"
      >
        {t('tickets.capture.show')}
      </Link>
    </p>
  );
  if (!open) {
    if (controlledOpen !== undefined) return <>{completed}</>;
    return (
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="min-h-11 rounded border border-blue-700 px-4 text-blue-800"
          onClick={() => {
            setOpen(true);
            setDone(null);
          }}
          data-testid="tickets.capture.open"
        >
          {t('tickets.capture.open')}
        </button>
        {completed}
      </div>
    );
  }
  return (
    <>
      {completed}
      <form
        id={id}
        className="flex flex-col gap-3 rounded-lg border border-gray-200 bg-white p-4"
        aria-labelledby={`${wgId}-heading`}
        // the fields' own check says why a value does not fit (the browser's would block silently)
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
        data-testid="tickets.capture"
      >
        <h2 id={`${wgId}-heading`} className="font-semibold">
          {t('tickets.capture.heading')}
        </h2>
        <p className="text-sm text-gray-700">{t('tickets.capture.intro')}</p>
        {handling.on && (
          <HandlingChoice
            value={handling.value}
            onChange={handling.choose}
            disabled={fixed}
            failed={handling.failed}
            onRetry={handling.retry}
            capture
            testId="tickets.capture.handling"
          />
        )}
        {wgs.length > 1 && (
          <div className="flex flex-col gap-1">
            <label htmlFor={wgId} className="text-sm font-medium">
              {t('tickets.field.workgroup')}
            </label>
            <select
              id={wgId}
              className={INPUT}
              value={wg}
              disabled={fixed}
              onChange={(event) => setChosen(event.target.value)}
              data-testid="tickets.capture.wg"
            >
              {wgs.map((id) => (
                <option key={id} value={id}>
                  {name(id)}
                </option>
              ))}
            </select>
          </div>
        )}
        <TicketForm
          org={org}
          wgs={[wg]}
          values={values}
          onChange={setValues}
          disabled={fixed}
          prefix="tickets.capture"
        />
        {captured !== null && (
          <p className="text-sm text-gray-700" role="status" data-testid="tickets.capture.captured">
            {t('ticketing.capture.captured')}
          </p>
        )}
        {fields.length > 0 && (
          <fieldset className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="tickets.capture.custom">
            <legend className="text-sm font-medium">{t('ticketing.custom.heading')}</legend>
            {fields.map((def) => (
              <div key={def.id} className="flex flex-col gap-1" data-testid="tickets.capture.field" data-field={def.id}>
                <FieldLabel multi={def.type === 'multi'} id={`${wgId}-${def.id}`} className="text-sm">
                  {def.name}
                </FieldLabel>
                <FieldInput
                  def={def}
                  value={custom[def.id] ?? rawOf(def, undefined)}
                  onChange={(raw) => setCustom({ ...custom, [def.id]: raw })}
                  disabled={busy}
                  id={`${wgId}-${def.id}`}
                  testId="tickets.capture.field.input"
                />
              </div>
            ))}
          </fieldset>
        )}
        {known.some((label) => !label.archived) && (
          <div className="flex flex-col gap-1">
            <span className="text-sm font-medium">{t('ticketing.labels.heading')}</span>
            <LabelPicker
              labels={known}
              chosen={labels}
              onChange={setLabels}
              disabled={busy}
              testId="tickets.capture.labels"
            />
          </div>
        )}
        {later !== null && (
          <p className="text-sm text-red-800" role="alert" data-testid="tickets.capture.fields-error" data-code={later}>
            {/* the cause by name, as on the task page: too many labels, a text that does not fit, an older hub */}
            {t('ticketing.capture.fields-failed', {
              reason:
                later === 'labels_too_many' || later === 'text_invalid' || later === 'ticketing_unsupported'
                  ? valueError(t, titleOf, later)
                  : error(later).title,
            })}
          </p>
        )}
        {code !== null && (
          <p className="text-sm text-red-800" role="alert" data-testid="tickets.capture.error" data-code={code}>
            {valueError(t, titleOf, code, {
              invalid: 'tickets.capture.invalid',
              failed: 'tickets.capture.failed',
            })}
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <button
            type="submit"
            className="min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50"
            disabled={busy || values.title.trim() === ''}
            data-testid="tickets.capture.submit"
          >
            {t(captured !== null ? 'ticketing.capture.save' : 'tickets.capture.submit')}
          </button>
          <button
            type="button"
            className="min-h-11 rounded border border-gray-300 px-4"
            disabled={busy}
            onClick={() => {
              // a task captured already stays captured (without the values that failed): it is shown as done, and the
              // form starts empty next time (its input belongs to that task)
              if (captured !== null) {
                setDone(captured.task_id);
                setValues(EMPTY_VALUES);
                setCustom({});
                setLabels([]);
                setCode(null);
              }
              setCaptured(null);
              setLater(null);
              setOpen(false);
            }}
            data-testid="tickets.capture.cancel"
          >
            {t('tickets.capture.cancel')}
          </button>
        </div>
      </form>
    </>
  );
}
