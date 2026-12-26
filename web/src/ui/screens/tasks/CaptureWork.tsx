// Type and parent in the capture form (ADR-906 sections 2 and 10, "Create from everywhere"; work package WM-18), shown
// only while the hub has work management on (`CaptureForm.tsx`).
//
// - **Type.** The types the chosen topic offers (`core/work/offer.ts`: its list, or the five built-in types and the live
//   own types where it has none or no topic is chosen), each by its name - an own type by its sealed name; a Task is the
//   default, as the hub's. A person who cannot open the organization's sealed events is offered the five built-in types
//   only (invariant 16; the route of a topic's list is org:member). Choosing is no write: the form writes on "Capture
//   task", so a native select fits here (WM-08's rule against a select is for a field that writes on every step).
//   Once the chosen topic's list is read, a chosen type it does not offer is dropped - for the Task where it offers
//   one, else its first type - and the field says so; the form captures only a type of the read list (`onChecked`),
//   never while the list is read or after a failed read (which says so, with "Try again").
// - **Parent.** A task of the chosen workgroup one level above the chosen type (`ParentPicker` of the task page, which
//   asks the hub for exactly those, never a task the reader cannot read); none for an epic; required for a sub-task,
//   which takes its parent's topic - the topic field then shows the parent's topic and cannot change (`lockTopic`).
//   Another type of another level - also one the topic's list put in place of a dropped type, said with it -, or
//   another workgroup, clears the parent.
// - **Dates** (WM-22). The start and the due date, two native date fields (choosing writes nothing); the form says a
//   field of no day and a start after the due date, and captures neither (`captureDatesProblem`).
// - **Sprint and story points** (WM-21). For a task of the standard level the open sprints of the chosen topic's Scrum
//   boards (none for an epic; a sub-task takes its parent's), and for every task its points; the form says points it
//   would refuse and captures none (`capturePoints`).
// The hub judges them again when they follow the capture (`PUT /v1/tasks/{task}/fields`, `core/work/capture.ts`).
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { OrgTypes } from '../../../core/store/slices/work';
import type { StoreState } from '../../../core/store/store';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../core/tasks/send';
import { offeredKey, offeredLevel, TASK_TYPE } from '../../../core/work/capture';
import type { Level } from '../../../core/work/codes';
import { DAY_MAX, DAY_MIN, datesProblem } from '../../../core/work/days';
import { typedPoints } from '../../../core/work/sprints';
import { PARENT_LEVEL, ownOf } from '../../../core/work/parents';
import { defaultOffer, loadOffer, type Offered } from '../../../core/work/offer';
import { orgSealed } from '../../../core/work/names';
import { typeLabel, type WorkRow } from '../../../core/work/naming';
import { loadTypes } from '../../../core/work/types';
import { useStore } from '../../hooks/useStore';
import { Info, InfoField } from '../../calm/Info';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useWorkNames } from '../../work/hooks';
import { TaskKey } from '../../work/TaskName';
import { useSprintNames } from '../backlog/parts';
import { ParentPicker } from '../task/work/ParentField';
import { useSprintChoices } from '../task/work/SprintField';
import { useTitle } from './hooks';
import { INPUT } from './TicketForm';
import '../../../core/i18n/lazy/backlog';
import '../../../core/i18n/lazy/work';
import '../../../core/i18n/lazy/worknav';
import '../../../core/i18n/lazy/timeline';

/** What the two fields hold. */
export interface WorkValues {
  readonly type: Offered;
  readonly parent: TaskRow | null;
  /** The start and the due date as the date fields hold them (`YYYY-MM-DD`, '' for none; WM-22). */
  readonly start?: string;
  readonly due?: string;
  /** The sprint ('' for the backlog) and the story points as the fields hold them ('' for none; WM-21). */
  readonly sprint?: string;
  readonly points?: string;
  /** The type the chosen topic's list dropped (and whether a parent went with it), said until the next choice. */
  readonly dropped?: { readonly type: Offered; readonly parent: boolean };
}

export const EMPTY_WORK: WorkValues = { type: TASK_TYPE, parent: null };
const NO_OFFER: readonly Offered[] = [];

const NO_TYPES: OrgTypes = { status: 'loading', types: {} };
const BUILT_INS: readonly Offered[] = defaultOffer({});
const noTypes = (): OrgTypes => NO_TYPES;

/** The chosen parent: its key before its title. */
function ParentName({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const title = useTitle(row);
  return (
    <span
      className="min-w-0 [overflow-wrap:anywhere]"
      data-testid="tickets.capture.parent.name"
      data-task={row.task_id}
    >
      <TaskKey row={row} />
      {title.status === 'verified' ? title.text : t('tasks.title.loading')}
    </span>
  );
}

export function CaptureWork({
  org,
  wg,
  topic,
  values,
  onChange,
  disabled,
  onChecked,
}: {
  /** Told whether the chosen type is one the chosen topic's list holds, that list read (the form captures only then). */
  readonly onChecked?: (checked: boolean) => void;
  readonly org: string;
  /** The workgroup the task is captured in: the parent's. */
  readonly wg: string;
  /** The chosen topic ('' for none): its list of types. */
  readonly topic: string;
  readonly values: WorkValues;
  readonly onChange: (values: WorkValues) => void;
  readonly disabled: boolean;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const member = useStore(orgSealed(org), app.store);
  const names = useWorkNames(org);
  const types = useStore(member ? (state: StoreState) => state.work.types[org] ?? NO_TYPES : noTypes, app.store);
  useEffect(() => {
    if (member) void loadTypes(app.tasks, org);
  }, [app, member, org]);
  const known = !member || types.status !== 'loading';
  const [read, setOffer] = useState<
    | { readonly status: 'loading'; readonly topic: string }
    | { readonly status: 'error'; readonly code: string; readonly topic: string }
    | { readonly status: 'ready'; readonly list: readonly Offered[]; readonly topic: string }
  >({ status: 'loading', topic });
  const [round, setRound] = useState(0);
  // a reader who cannot open the organization's sealed events is offered the five built-in types, without a request;
  // a list read for another topic than the chosen one is no answer yet
  const offer = useMemo(
    () =>
      !member
        ? BUILT_INS
        : read.topic !== topic
          ? ({ status: 'loading' } as const)
          : read.status === 'ready'
            ? read.list
            : read,
    [member, read, topic],
  );
  useEffect(() => {
    if (!known || !member) return;
    let live = true;
    loadOffer(app.tasks, org, topic === '' ? null : topic, types.types).then(
      (found) => live && setOffer({ status: 'ready', list: found, topic }),
      (failure: unknown) => live && setOffer({ status: 'error', code: sendErrorCode(failure), topic }),
    );
    return () => {
      live = false;
    };
  }, [app, known, member, org, topic, types.types, round]);
  const own = types.types;
  const level = offeredLevel(values.type, own);
  const above = PARENT_LEVEL[level];
  const [picking, setPicking] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const list = useMemo(() => (Array.isArray(offer) ? (offer as readonly Offered[]) : NO_OFFER), [offer]);
  const offered = list.some((item) => offeredKey(item) === offeredKey(values.type));
  // the type chosen stays offered while a new topic's list is read, so the field never jumps to another value
  const choices = offered ? list : [values.type, ...list];
  // the form captures only a type the chosen topic's list holds (`onChecked`): never while that list is not read
  const checked = Array.isArray(offer) && offered;
  useEffect(() => onChecked?.(checked), [onChecked, checked]);
  // a type the chosen topic does not offer is dropped once its list is read - for the Task where the topic offers it,
  // else its first type - and a parent of another level with it; the form says so (`dropped`, until the next choice)
  useEffect(() => {
    if (!Array.isArray(offer) || offered || list.length === 0) return;
    const type = list.find((item) => offeredKey(item) === offeredKey(TASK_TYPE)) ?? list[0]!;
    const fits = PARENT_LEVEL[offeredLevel(type, own)] === above;
    // the dates stay as they are (WM-22): a type of another level changes nothing of them
    onChange({
      ...values,
      type,
      parent: fits ? values.parent : null,
      dropped: { type: values.type, parent: !fits && values.parent !== null },
    });
  }, [offer, offered, list, own, above, values, onChange]);
  const dropped = values.dropped ?? null;
  const nameOf = (item: Offered): string => {
    // only the type of the row is read
    const row = { issue_type: item.issue_type, type_id: item.type_id } as unknown as WorkRow;
    const label = typeLabel(row, ownOf(own, item.type_id), names);
    return label.name ?? t(`work.type.${label.builtIn}`);
  };
  const choose = (key: string) => {
    const type = choices.find((item) => offeredKey(item) === key)!;
    const next = PARENT_LEVEL[offeredLevel(type, own)];
    // a parent of another level does not fit the new type; the dates stay (WM-22), the dropped type's note goes
    const { dropped: _dropped, ...kept } = values;
    onChange({ ...kept, type, parent: next === above ? values.parent : null });
    setPicking(false);
  };
  const close = () => {
    setPicking(false);
    button.current?.focus();
  };
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2" data-testid="tickets.capture.work">
      <div className="flex flex-col gap-1">
        <label htmlFor={`${id}-type`} className="text-sm font-medium">
          {t('worknav.capture.type')}
        </label>
        <select
          id={`${id}-type`}
          className={INPUT}
          value={offeredKey(values.type)}
          disabled={disabled}
          onChange={(event) => choose(event.target.value)}
          aria-describedby={`${id}-type-note`}
          data-testid="tickets.capture.type"
        >
          {choices.map((item) => (
            <option key={offeredKey(item)} value={offeredKey(item)}>
              {nameOf(item)}
            </option>
          ))}
        </select>
        <span id={`${id}-type-note`} className="text-xs text-theme-text-muted" data-testid="tickets.capture.type.note">
          {Array.isArray(offer)
            ? ''
            : 'code' in offer
              ? t('worknav.capture.types-failed', { reason: error(offer.code).title })
              : t('worknav.capture.types-loading')}
        </span>
        {!Array.isArray(offer) && 'code' in offer && (
          <button
            type="button"
            className="min-h-11 self-start rounded border border-theme-border px-4 text-sm text-theme-text"
            onClick={() => setRound((value) => value + 1)}
            data-testid="tickets.capture.type.retry"
          >
            {t('worknav.retry')}
          </button>
        )}
        {dropped !== null && (
          <p className="text-xs text-theme-text-muted" role="status" data-testid="tickets.capture.type.dropped">
            {t(dropped.parent ? 'worknav.capture.type-dropped-parent' : 'worknav.capture.type-dropped', {
              type: nameOf(dropped.type),
              now: nameOf(values.type),
            })}
          </p>
        )}
      </div>
      <div className="flex flex-col gap-1" data-testid="tickets.capture.parent">
        <span className="text-sm font-medium" id={`${id}-parent`}>
          {t('worknav.capture.parent')}
        </span>
        {above === null ? (
          <span className="text-sm text-theme-text-muted" data-testid="tickets.capture.parent.epic">
            {t('worknav.capture.parent-epic')}
          </span>
        ) : (
          <div className="flex min-w-0 flex-wrap items-center gap-2" aria-labelledby={`${id}-parent`} role="group">
            {values.parent === null ? (
              <span className="text-sm text-theme-text-muted" data-testid="tickets.capture.parent.none">
                {level === 'subtask' ? t('worknav.capture.parent-required') : t('worknav.capture.parent-none')}
              </span>
            ) : (
              <ParentName row={values.parent} />
            )}
            <button
              ref={button}
              type="button"
              className="min-h-11 rounded border border-theme-border px-4 text-sm text-theme-text disabled:opacity-50"
              aria-expanded={picking}
              disabled={disabled}
              onClick={() => setPicking((was) => !was)}
              data-testid="tickets.capture.parent.change"
            >
              {t('worknav.capture.parent-choose')}
            </button>
            {picking && (
              <ParentPicker
                scope={{ org, wg, task: null, words: t('worknav.capture.new-task') }}
                level={above}
                types={own}
                onChoose={(parent) => {
                  onChange({ ...values, parent });
                  close();
                }}
                onRemove={
                  values.parent !== null && level !== 'subtask'
                    ? () => {
                        onChange({ ...values, parent: null });
                        close();
                      }
                    : null
                }
                onClose={close}
                prefix="tickets.capture.parent"
              />
            )}
          </div>
        )}
      </div>
      <CaptureDates values={values} onChange={onChange} disabled={disabled} />
      <CapturePlan org={org} topic={topic} level={level} values={values} onChange={onChange} disabled={disabled} />
    </div>
  );
}

/** The story points the form would send, or `undefined` for points it would refuse (`typedPoints`). */
export const capturePoints = (values: WorkValues): number | null | undefined => typedPoints(values.points ?? '');

/** The sprint the form sends: only for a task of the standard level (an epic takes none, a sub-task its parent's). */
export const captureSprint = (values: WorkValues, level: Level): string | null =>
  level === 'standard' && values.sprint !== undefined && values.sprint !== '' ? values.sprint : null;

/** The sprint and the story points of the task to capture (WM-21): the open sprints of the chosen topic's Scrum boards,
 *  read once a topic is chosen, and the points; choosing writes nothing until "Capture task". */
function CapturePlan({
  org,
  topic,
  level,
  values,
  onChange,
  disabled,
}: {
  readonly org: string;
  readonly topic: string;
  readonly level: Level;
  readonly values: WorkValues;
  readonly onChange: (values: WorkValues) => void;
  readonly disabled: boolean;
}) {
  const { t, error } = useI18n();
  const id = useId();
  const names = useSprintNames(org);
  const planned = level === 'standard';
  const choices = useSprintChoices(org, topic === '' ? null : topic, planned);
  const sprints = choices.status === 'ready' ? choices.sprints : [];
  // a sprint of another topic is no choice: the form sends none
  const chosen = sprints.some((item) => item.id === values.sprint) ? (values.sprint ?? '') : '';
  const invalid = capturePoints(values) === undefined;
  return (
    <>
      {planned && topic !== '' && (choices.status !== 'ready' || sprints.length > 0) && (
        <div className="flex flex-col gap-1">
          <label htmlFor={`${id}-sprint`} className="text-sm font-medium">
            {t('backlog.field.sprint')}
          </label>
          <select
            id={`${id}-sprint`}
            className={INPUT}
            value={chosen}
            disabled={disabled || choices.status !== 'ready'}
            onChange={(event) => onChange({ ...values, sprint: event.target.value })}
            data-testid="tickets.capture.sprint"
          >
            <option value="">{t('backlog.field.backlog')}</option>
            {sprints.map((item) => (
              <option key={item.id} value={item.id}>
                {`${names.name(item)} (${t(`backlog.state.${item.state}`)})`}
              </option>
            ))}
          </select>
          {choices.status === 'error' && (
            <span className="text-xs text-theme-text-muted" data-testid="tickets.capture.sprint.failed">
              {t('backlog.field.failed', { reason: error(choices.code).title })}
            </span>
          )}
        </div>
      )}
      <div className="flex flex-col gap-1">
        <InfoField
          info={
            <Info topic={t('backlog.field.points')} testId="tickets.capture.points.info">
              {t('backlog.field.points.hint')}
            </Info>
          }
        >
          <div className="flex flex-col gap-1">
            <label htmlFor={`${id}-points`} className="text-sm font-medium">
              {t('backlog.field.points')}
            </label>
            <input
              id={`${id}-points`}
              type="text"
              inputMode="numeric"
              className={INPUT}
              maxLength={3}
              value={values.points ?? ''}
              disabled={disabled}
              aria-invalid={invalid || undefined}
              aria-describedby={invalid ? `${id}-points-note` : undefined}
              onChange={(event) => onChange({ ...values, points: event.target.value })}
              data-testid="tickets.capture.points"
            />
          </div>
        </InfoField>
        {invalid && (
          <span
            id={`${id}-points-note`}
            className="text-xs text-theme-danger-text"
            role="status"
            data-testid="tickets.capture.points.note"
          >
            {t('backlog.field.points.invalid')}
          </span>
        )}
      </div>
    </>
  );
}

/** Why the form sends no dates (`datesProblem`): a field of no day or a start after the due date; null when they fit. */
export const captureDatesProblem = (values: WorkValues): 'invalid' | 'order' | null =>
  datesProblem(values.start ?? '', values.due ?? '');

/** The start and the due date of the task to capture (WM-22): native date fields - choosing writes nothing until
 *  "Capture task" -, the order the hub would refuse said before the form sends anything. */
function CaptureDates({
  values,
  onChange,
  disabled,
}: {
  readonly values: WorkValues;
  readonly onChange: (values: WorkValues) => void;
  readonly disabled: boolean;
}) {
  const { t } = useI18n();
  const id = useId();
  const problem = captureDatesProblem(values);
  return (
    <>
      <div className="flex flex-col gap-1">
        <label htmlFor={`${id}-start`} className="text-sm font-medium">
          {t('timeline.dates.start')}
        </label>
        <input
          id={`${id}-start`}
          type="date"
          className={INPUT}
          min={DAY_MIN}
          max={DAY_MAX}
          value={values.start ?? ''}
          disabled={disabled}
          onChange={(event) => onChange({ ...values, start: event.target.value })}
          aria-describedby={problem === null ? undefined : `${id}-problem`}
          data-testid="tickets.capture.start"
        />
      </div>
      <div className="flex flex-col gap-1">
        <label htmlFor={`${id}-due`} className="text-sm font-medium">
          {t('timeline.dates.due')}
        </label>
        <input
          id={`${id}-due`}
          type="date"
          className={INPUT}
          min={DAY_MIN}
          max={DAY_MAX}
          value={values.due ?? ''}
          disabled={disabled}
          onChange={(event) => onChange({ ...values, due: event.target.value })}
          aria-describedby={problem === null ? undefined : `${id}-problem`}
          data-testid="tickets.capture.due"
        />
      </div>
      {problem !== null && (
        <p
          id={`${id}-problem`}
          className="text-sm text-theme-danger-text sm:col-span-2"
          role="status"
          data-testid="tickets.capture.dates.problem"
        >
          {t(`timeline.dates.problem.${problem}`)}
        </p>
      )}
    </>
  );
}
