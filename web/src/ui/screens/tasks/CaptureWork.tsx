// Type and parent in the capture form (ADR-906 sections 2 and 10, "Create from everywhere"; work package WM-18), shown
// only while the hub has work management on (`CaptureForm.tsx`).
//
// - **Type.** The types the chosen topic offers (`core/work/offer.ts`: its list, or the five built-in types and the live
//   own types where it has none or no topic is chosen), each by its name - an own type by its sealed name; a Task is the
//   default, as the hub's. A person who cannot open the organization's sealed events is offered the five built-in types
//   only (invariant 16; the route of a topic's list is org:member). Choosing is no write: the form writes on "Capture
//   task", so a native select fits here (WM-08's rule against a select is for a field that writes on every step).
// - **Parent.** A task of the chosen workgroup one level above the chosen type (`ParentPicker` of the task page, which
//   asks the hub for exactly those, never a task the reader cannot read); none for an epic; required for a sub-task,
//   which takes its parent's topic - the topic field then shows the parent's topic and cannot change (`lockTopic`).
//   Another type of another level, or another workgroup, clears the parent.
// The hub judges both again when they follow the capture (`PUT /v1/tasks/{task}/fields`, `core/work/capture.ts`).
import { useEffect, useId, useRef, useState } from 'react';
import type { OrgTypes } from '../../../core/store/slices/work';
import type { StoreState } from '../../../core/store/store';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../core/tasks/send';
import { offeredKey, offeredLevel, TASK_TYPE } from '../../../core/work/capture';
import { PARENT_LEVEL, ownOf } from '../../../core/work/parents';
import { defaultOffer, loadOffer, type Offered } from '../../../core/work/offer';
import { orgSealed } from '../../../core/work/names';
import { typeLabel, type WorkRow } from '../../../core/work/naming';
import { loadTypes } from '../../../core/work/types';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useWorkNames } from '../../work/hooks';
import { TaskKey } from '../../work/TaskName';
import { ParentPicker } from '../task/work/ParentField';
import { useTitle } from './hooks';
import { INPUT } from './TicketForm';
import '../../../core/i18n/lazy/work';
import '../../../core/i18n/lazy/worknav';

/** What the two fields hold. */
export interface WorkValues {
  readonly type: Offered;
  readonly parent: TaskRow | null;
}

export const EMPTY_WORK: WorkValues = { type: TASK_TYPE, parent: null };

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
}: {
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
    { readonly status: 'loading' } | { readonly status: 'error'; readonly code: string } | readonly Offered[]
  >({ status: 'loading' });
  // a reader who cannot open the organization's sealed events is offered the five built-in types, without a request
  const offer = member ? read : BUILT_INS;
  useEffect(() => {
    if (!known || !member) return;
    let live = true;
    loadOffer(app.tasks, org, topic === '' ? null : topic, types.types).then(
      (found) => live && setOffer(found),
      (failure: unknown) => live && setOffer({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, known, member, org, topic, types.types]);
  const own = types.types;
  const level = offeredLevel(values.type, own);
  const above = PARENT_LEVEL[level];
  const [picking, setPicking] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  // the type chosen stays offered while a new topic's list is read, so the field never jumps to another value
  const list = Array.isArray(offer) ? (offer as readonly Offered[]) : [];
  const choices = list.some((item) => offeredKey(item) === offeredKey(values.type)) ? list : [values.type, ...list];
  const nameOf = (item: Offered): string => {
    // only the type of the row is read
    const row = { issue_type: item.issue_type, type_id: item.type_id } as unknown as WorkRow;
    const label = typeLabel(row, ownOf(own, item.type_id), names);
    return label.name ?? t(`work.type.${label.builtIn}`);
  };
  const choose = (key: string) => {
    const type = choices.find((item) => offeredKey(item) === key)!;
    const next = PARENT_LEVEL[offeredLevel(type, own)];
    // a parent of another level does not fit the new type
    onChange({ type, parent: next === above ? values.parent : null });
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
    </div>
  );
}
