// Shared parts of the custom fields and labels (ADR-455 sections 2 and 3) for the task page, "Capture task" and the
// table view: the hooks that pull and select definitions, values and labels, the input of one field by its type, the
// shown text of a value with its hints (archived, does not fit the definition) and the label chips.
import { useEffect, useMemo } from 'react';
import {
  EMPTY_SET,
  type FieldDef,
  type FieldValue,
  loadFieldDefs,
  loadTaskFields,
  selectDefsByTopic,
  selectFieldDefs,
  selectTaskFields,
  type TaskFieldSet,
  valueFits,
} from '../../../core/tasks/fields';
import { type Label, loadLabels, selectLabels } from '../../../core/tasks/labels';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/ticketing';

/** The field definitions of `topic` in `org` (empty without a topic); pulls the org's definitions once. */
export function useFieldDefs(org: string, topic: string | null): readonly FieldDef[] {
  const { app } = useAppEnv();
  useEffect(() => {
    loadFieldDefs(app.tasks, org).catch(() => 0);
  }, [app, org]);
  const select = useMemo(() => selectFieldDefs(org, topic ?? ''), [org, topic]);
  return useStore(select, app.store);
}

/** Topic ID → its field definitions in `org`; pulls them once. */
export function useDefsByTopic(org: string): ReadonlyMap<string, readonly FieldDef[]> {
  const { app } = useAppEnv();
  useEffect(() => {
    loadFieldDefs(app.tasks, org).catch(() => 0);
  }, [app, org]);
  const select = useMemo(() => selectDefsByTopic(org), [org]);
  return useStore(select, app.store);
}

/** The labels of `org` (archived ones included); pulls them once. */
export function useLabels(org: string): readonly Label[] {
  const { app } = useAppEnv();
  useEffect(() => {
    loadLabels(app.tasks, org).catch(() => 0);
  }, [app, org]);
  const select = useMemo(() => selectLabels(org), [org]);
  return useStore(select, app.store);
}

/**
 * A selector of the labels of the organizations in `key` (IDs joined by commas, at least one), by organization: the
 * same map while every organization's list is the same array. Create it once per key.
 */
export function selectLabelsOf(key: string): (state: StoreState) => ReadonlyMap<string, readonly Label[]> {
  let last: ReadonlyMap<string, readonly Label[]> | null = null;
  return (state) => {
    const next = new Map(key.split(',').map((org) => [org, selectLabels(org)(state)]));
    if (last === null || [...next].some(([org, found]) => last!.get(org) !== found)) last = next;
    return last;
  };
}

/** The labels of several organizations (the dashboard), by organization; pulls them once. */
export function useLabelsOf(orgs: readonly string[]): ReadonlyMap<string, readonly Label[]> {
  const { app } = useAppEnv();
  const key = orgs.join(',');
  useEffect(() => {
    for (const org of key.split(',')) loadLabels(app.tasks, org).catch(() => 0);
  }, [app, key]);
  const select = useMemo(() => selectLabelsOf(key), [key]);
  return useStore(select, app.store);
}

/** The values and labels of a task (empty until read); reads its `task.fields` once. */
export function useTaskFieldSet(row: TaskRow): TaskFieldSet {
  const { app } = useAppEnv();
  useEffect(() => {
    void loadTaskFields(app.tasks, [row]);
  }, [app, row]);
  const select = useMemo(() => selectTaskFields(row.wg_id, row.task_id), [row.wg_id, row.task_id]);
  return useStore(select, app.store) ?? EMPTY_SET;
}

/** The raw input of a value: a text, or the option IDs of a multiple choice ("" / [] for none). */
export type RawValue = string | readonly string[];

/** The input form of `value` for `def`. */
export function rawOf(def: FieldDef, value: FieldValue | undefined): RawValue {
  if (def.type === 'multi') return Array.isArray(value) ? value : [];
  if (value === undefined || Array.isArray(value)) return '';
  return String(value);
}

type T = (key: string, params?: Readonly<Record<string, string | number>>) => string;

/**
 * The text of a refused value: another task of the topic holds it, the uniqueness could not be checked (not every task
 * of the topic was read), it does not fit (`invalid`), or the failure's catalog title in `failed`.
 */
export function valueError(
  t: T,
  title: (code: string) => string,
  code: string,
  keys: { readonly invalid: string; readonly failed: string } = {
    invalid: 'ticketing.value.invalid',
    failed: 'ticketing.value.failed',
  },
): string {
  switch (code) {
    case 'duplicate':
      return t('ticketing.value.duplicate');
    case 'unique_unchecked':
      return t('ticketing.value.unchecked');
    case 'fields_locked':
    case 'meta_locked':
      return t('ticketing.value.locked');
    case 'request_invalid':
      return t(keys.invalid);
    default:
      return t(keys.failed, { reason: title(code) });
  }
}

/** The text of a value (option labels, yes/no); `def` null: a field no definition names. */
export function valueText(t: T, def: FieldDef | null, value: FieldValue): string {
  const option = (id: string) => def?.options?.find((item) => item.id === id)?.label ?? t('ticketing.option.unknown');
  if (typeof value === 'boolean') return t(value ? 'ticketing.bool.yes' : 'ticketing.bool.no');
  if (Array.isArray(value)) return value.map(option).join(', ');
  if (def !== null && def.type === 'single' && typeof value === 'string') return option(value);
  return String(value);
}

/** The hints of a held value: its field or option is archived, or it no longer fits the definition. */
export function valueHints(def: FieldDef, value: FieldValue): readonly string[] {
  const ids = Array.isArray(value) ? value : [value];
  const archivedOption = (def.options ?? []).some((option) => option.archived === true && ids.includes(option.id));
  return [
    ...(def.archived === true ? ['archived-field'] : []),
    ...(archivedOption ? ['archived-option'] : []),
    ...(valueFits(def, value) ? [] : ['misfit']),
  ];
}

const INPUT = 'min-h-11 w-full rounded border border-gray-300 px-2';

/** The input of one field by its type (integer, single, multi, text, date, yes/no). */
export function FieldInput({
  def,
  value,
  held,
  onChange,
  disabled,
  id,
  testId,
}: {
  readonly def: FieldDef;
  readonly value: RawValue;
  /** The task's current value: an archived option it holds stays a choice. */
  readonly held?: FieldValue | undefined;
  readonly onChange: (value: RawValue) => void;
  readonly disabled: boolean;
  readonly id: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const holds = (option: string) => held === option || (Array.isArray(held) && held.includes(option));
  const options = (def.options ?? []).filter((option) => option.archived !== true || holds(option.id));
  if (def.type === 'multi') {
    const chosen = value as readonly string[];
    return (
      <div className="flex flex-wrap gap-x-4" id={id} role="group" data-testid={testId}>
        {options.map((option) => (
          <label key={option.id} className="flex min-h-11 items-center gap-2 text-sm">
            <input
              type="checkbox"
              className="h-5 w-5"
              checked={chosen.includes(option.id)}
              disabled={disabled}
              onChange={(event) =>
                onChange(event.target.checked ? [...chosen, option.id] : chosen.filter((item) => item !== option.id))
              }
              data-testid={`${testId}.option`}
              data-option={option.id}
            />
            {option.label}
          </label>
        ))}
      </div>
    );
  }
  const text = value as string;
  if (def.type === 'single' || def.type === 'bool') {
    const choices =
      def.type === 'bool'
        ? [
            { id: 'true', label: t('ticketing.bool.yes') },
            { id: 'false', label: t('ticketing.bool.no') },
          ]
        : options;
    return (
      <select
        id={id}
        className={INPUT}
        value={text}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        data-testid={testId}
      >
        <option value="">{t('ticketing.value.empty')}</option>
        {choices.map((choice) => (
          <option key={choice.id} value={choice.id}>
            {choice.label}
          </option>
        ))}
      </select>
    );
  }
  return (
    <input
      id={id}
      className={INPUT}
      type={def.type === 'integer' ? 'number' : def.type === 'date' ? 'date' : 'text'}
      inputMode={def.type === 'integer' ? 'numeric' : undefined}
      min={def.min}
      max={def.max}
      step={def.type === 'integer' ? 1 : undefined}
      maxLength={def.type === 'text' ? 1000 : undefined}
      value={text}
      disabled={disabled}
      onChange={(event) => onChange(event.target.value)}
      data-testid={testId}
    />
  );
}

const LABEL_COLOR: Readonly<Record<string, string>> = {
  gray: 'bg-gray-100 text-gray-900 border-gray-300',
  red: 'bg-red-100 text-red-900 border-red-300',
  orange: 'bg-orange-100 text-orange-900 border-orange-300',
  yellow: 'bg-yellow-100 text-yellow-900 border-yellow-300',
  green: 'bg-green-100 text-green-900 border-green-300',
  blue: 'bg-blue-100 text-blue-900 border-blue-300',
  purple: 'bg-purple-100 text-purple-900 border-purple-300',
  pink: 'bg-pink-100 text-pink-900 border-pink-300',
};

/** The classes of a label's chip. */
export const labelClass = (label: Label | undefined): string =>
  `rounded border px-2 text-xs ${LABEL_COLOR[label?.color ?? 'gray']}`;

/** The chips of label IDs (an unknown label as "Label", an archived one marked). */
export function LabelChips({
  ids,
  labels,
  testId,
}: {
  readonly ids: readonly string[];
  readonly labels: readonly Label[];
  readonly testId: string;
}) {
  const { t } = useI18n();
  if (ids.length === 0) return null;
  return (
    <span className="flex flex-wrap gap-1" data-testid={testId}>
      {ids.map((id) => {
        const label = labels.find((item) => item.id === id);
        return (
          <span key={id} className={labelClass(label)} data-testid={`${testId}.chip`} data-label={id}>
            {label === undefined
              ? t('ticketing.label.unknown')
              : label.archived
                ? t('ticketing.label.archived', { name: label.name })
                : label.name}
          </span>
        );
      })}
    </span>
  );
}
