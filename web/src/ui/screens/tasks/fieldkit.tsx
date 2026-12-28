// Shared parts of the custom fields and labels (ADR-455 sections 2 and 3) for the task page, "Capture task" and the
// table view: the hooks that pull and select definitions, values and labels, the input of one field by its type, the
// shown text of a value with its hints (archived, does not fit the definition) and the label chips.
import { type ReactNode, useEffect, useMemo, useState } from 'react';
import {
  EMPTY_SET,
  type FieldDef,
  type FieldValue,
  LABELS_PER_TASK,
  loadFieldDefs,
  readTaskFields,
  scanScopes,
  selectDefsByTopic,
  selectNotUnique,
  selectScanKey,
  type TopicScope,
  topicScopes,
  selectFieldDefs,
  selectFieldsLocked,
  selectTaskFields,
  type TaskFieldSet,
  TEXT_MAX,
  TOPIC_OPTIONS_MAX,
  VALUES_MAX,
  valueFits,
} from '../../../core/tasks/fields';
import { type Label, loadLabels, selectLabels } from '../../../core/tasks/labels';
import { readRefs } from '../../../core/tasks/org-events';
import { sendErrorCode } from '../../../core/tasks/send';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { useStore } from '../../hooks/useStore';
import { DEFAULT_LOCALE, formatNumber, type Locale } from '../../../core/i18n';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import { Picker } from '../../lists/Picker';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tickets';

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

/**
 * A selector of the definitions of every topic of the organizations in `key` (IDs joined by commas), by organization:
 * the same map while every organization's map is the same. Create it once per key.
 */
export function selectDefsOf(
  key: string,
): (state: StoreState) => ReadonlyMap<string, ReadonlyMap<string, readonly FieldDef[]>> {
  let last: ReadonlyMap<string, ReadonlyMap<string, readonly FieldDef[]>> | null = null;
  return (state) => {
    const next = new Map(key.split(',').map((org) => [org, selectDefsByTopic(org)(state)]));
    if (last === null || [...next].some(([org, found]) => last!.get(org) !== found)) last = next;
    return last;
  };
}

/**
 * Field ID → its name, from the definitions of every topic of the organizations `orgs` (the dashboard: a view's field
 * filter may name a field of another topic than the topic filter's, or have no topic filter); pulls them once.
 */
export function useFieldNamesOf(orgs: readonly string[]): ReadonlyMap<string, string> {
  const { app } = useAppEnv();
  const key = orgs.join(',');
  useEffect(() => {
    for (const org of key.split(',')) loadFieldDefs(app.tasks, org).catch(() => 0);
  }, [app, key]);
  const select = useMemo(() => selectDefsOf(key), [key]);
  const byOrg = useStore(select, app.store);
  return useMemo(
    () =>
      new Map(
        [...byOrg.values()].flatMap((topics) =>
          [...topics.values()].flat().map((def): [string, string] => [def.id, def.name]),
        ),
      ),
    [byOrg],
  );
}

/**
 * The tasks "not unique" among the topics of `rows`, as the agent tool counts them (`selectNotUnique`: per topic,
 * every task of it in the organization's readable workgroups, independent of shown columns), field ID → tasks. Only
 * while `active` ("Only not unique" is on, or a unique field is being edited): it pulls the field definitions of the
 * rows' organizations and scans each topic with a unique text field once per input; otherwise it scans nothing and
 * finds nothing (the screen compares the loaded rows only, `duplicateTasks`). A scan stops when the screen is gone or
 * its input changes. `complete` is false once a scan of the current input ended without reading every task and set
 * (a failed page or `task.fields` read, or a locked set – `unchecked`: "not unique" is then unknown for some tasks),
 * null while it runs.
 */
export function useNotUnique(
  rows: readonly TaskRow[],
  active: boolean,
): { readonly found: ReadonlyMap<string, ReadonlySet<string>>; readonly complete: boolean | null } {
  const { app } = useAppEnv();
  const scopesKey = (active ? topicScopes(rows) : []).map((scope) => `${scope.org}|${scope.topic}`).join(';');
  const scopes = useMemo(
    () =>
      scopesKey === ''
        ? []
        : scopesKey.split(';').map((part): TopicScope => {
            const [org, topic] = part.split('|');
            return { org: org!, topic: topic! };
          }),
    [scopesKey],
  );
  useEffect(() => {
    for (const org of new Set(scopes.map((scope) => scope.org))) loadFieldDefs(app.tasks, org).catch(() => 0);
  }, [app, scopes]);
  const scanKey = useStore(
    useMemo(() => selectScanKey(scopes), [scopes]),
    app.store,
  );
  const [scanned, setScanned] = useState<{ readonly key: string; readonly complete: boolean } | null>(null);
  useEffect(() => {
    const stop = new AbortController();
    void scanScopes(app.tasks, scanKey, stop.signal).then((complete) => {
      if (!stop.signal.aborted) setScanned({ key: scanKey, complete });
    });
    return () => stop.abort();
  }, [app, scanKey]);
  const { found, unchecked } = useStore(
    useMemo(() => selectNotUnique(scopes), [scopes]),
    app.store,
  );
  // a locked set is unknown, never "no value": the scan is incomplete while one is left (`unchecked`)
  return { found, complete: scanned?.key === scanKey ? scanned.complete && unchecked === 0 : null };
}

/** What the task page knows of a task's values and labels. */
export interface TaskFieldState {
  /** The set, null until the task's own newest `task.fields` was read (and while it is locked or failed). */
  readonly set: TaskFieldSet | null;
  /** The code of a failed read (`fields_locked` for a locked newest set), null while loading or read. */
  readonly code: string | null;
}

/**
 * The values and labels of a task, read from the hub: its own `task.fields` newest first (`readTaskFields`, never the
 * bounded workgroup pull), so the page never shows or builds on an older set; later sets arrive over the live channel.
 */
export function useTaskFieldSet(row: TaskRow): TaskFieldState {
  const { app } = useAppEnv();
  const [read, setRead] = useState<{ readonly key: string; readonly code: string | null } | null>(null);
  const { org_id: org, wg_id: wg, task_id: task } = row;
  const key = `${wg}/${task}`;
  useEffect(() => {
    let live = true;
    // read once per task (a newer row of the same task does not read again); the read needs only these IDs
    readTaskFields(app.tasks, { org_id: org, wg_id: wg, task_id: task } as TaskRow).then(
      () => live && setRead({ key, code: null }),
      (failure: unknown) => live && setRead({ key, code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, wg, task, key]);
  const found = useStore(
    useMemo(() => selectTaskFields(wg, task), [wg, task]),
    app.store,
  );
  const locked = useStore(
    useMemo(() => selectFieldsLocked(wg, task), [wg, task]),
    app.store,
  );
  const done = read !== null && read.key === key ? read : null;
  if (done === null) return { set: null, code: null };
  // a newer locked set (also one that arrived later) leaves the values unknown
  if (locked) return { set: null, code: 'fields_locked' };
  if (done.code !== null) return { set: null, code: done.code };
  // read: no `task.fields` at all is the empty set
  return { set: found ?? EMPTY_SET, code: null };
}

/** What a dialog knows of the newest events it changes (`useNewest`). */
export type NewestState =
  { readonly status: 'loading' } | { readonly status: 'ready' } | { readonly status: 'error'; readonly code: string };

const NEWEST_LOADING: NewestState = { status: 'loading' };
const NEWEST_READY: NewestState = { status: 'ready' };
export const NO_REFS: readonly string[] = [];

/**
 * Reads the newest event of `kind` of each of `refs` in `org` from the hub (`readRefs`) when a dialog opens and when a
 * new ref joins: `loading` until it is done, then `ready`, or `error` with the code of the failed read – the dialog
 * offers no change meanwhile (every write reads its `ref` again before it builds on it). The refs asked for only grow:
 * a ref that leaves the list for a moment (its event is read into the store again and checked anew) is not read once
 * more when it comes back – else reading it would make it leave and come back again, without end.
 */
export function useNewest(org: string, kind: string, refs: readonly string[]): NewestState {
  const { app } = useAppEnv();
  const scope = `${org}|${kind}`;
  const [asked, setAsked] = useState<{ readonly scope: string; readonly refs: readonly string[] }>({
    scope,
    refs: [],
  });
  const known = asked.scope === scope ? asked.refs : NO_REFS;
  const joined = refs.filter((ref) => !known.includes(ref));
  if (asked.scope !== scope || joined.length > 0) setAsked({ scope, refs: [...known, ...new Set(joined)].sort() });
  const key = `${scope}|${known.join(',')}`;
  const [read, setRead] = useState<{ readonly key: string; readonly code: string | null } | null>(null);
  useEffect(() => {
    let live = true;
    const [scope, wanted, list] = key.split('|');
    readRefs(app.tasks, scope!, wanted!, list === '' ? [] : list!.split(',')).then(
      () => live && setRead({ key, code: null }),
      (failure: unknown) => live && setRead({ key, code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, key]);
  if (read === null || read.key !== key) return NEWEST_LOADING;
  return read.code === null ? NEWEST_READY : { status: 'error', code: read.code };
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
 * The text of a refused change: another task of the topic holds the value, the uniqueness could not be checked (not
 * every task of the topic was read), a new label or view name could not be checked (not every name of the org was
 * read), the newest event it builds on is locked (the task's values, a topic's fields, a
 * label, a view), the hub does not support the kind yet, it does not fit (`invalid`), or the failure's catalog title
 * in `failed`.
 */
export function valueError(
  t: T,
  title: (code: string) => string,
  code: string,
  keys: { readonly invalid: string; readonly failed: string } = {
    invalid: 'ticketing.value.invalid',
    failed: 'tickets.panel.failed',
  },
  /** The locale of the numbers a limit text names (`options_too_many`, `labels_too_many`, `values_too_many`, …). */
  locale: Locale = DEFAULT_LOCALE,
): string {
  switch (code) {
    case 'duplicate':
      return t('ticketing.value.duplicate');
    case 'unique_unchecked':
      return t('ticketing.value.unchecked');
    case 'fields_locked':
    case 'meta_locked':
      return t('ticketing.value.locked');
    case 'definitions_locked':
    case 'label_locked':
    case 'view_locked':
    case 'locked':
      return t('ticketing.ref.locked');
    case 'view_name_taken':
      return t('ticketing.views.name-taken');
    case 'names_unchecked':
      return t('ticketing.names.unchecked');
    case 'ticketing_unsupported':
      return t('ticketing.unsupported');
    case 'labels_too_many':
      return t('ticketing.labels.too-many', { max: formatNumber(LABELS_PER_TASK, locale) });
    case 'values_too_many':
      return t('ticketing.value.too-many', { max: formatNumber(VALUES_MAX, locale) });
    case 'options_too_many':
      return t('ticketing.fields.options-too-many', { max: formatNumber(TOPIC_OPTIONS_MAX, locale) });
    case 'text_invalid':
      return t('ticketing.value.text-invalid', { max: formatNumber(TEXT_MAX, locale) });
    case 'request_invalid':
      return t(keys.invalid);
    case 'range_invalid':
      return t('ticketing.filters.range-invalid');
    default:
      return t(keys.failed, { reason: title(code) });
  }
}

/** The text of a failed read of the newest version a dialog would change (`useNewest`): a read, never a save. */
export const readError = (t: T, title: (code: string) => string, code: string): string =>
  t('ticketing.newest.failed', { reason: title(code) });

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

/**
 * The caption of a `FieldInput` with `id`: a `<label>` of the control, or – for a multiple choice, a group of
 * checkboxes that no `<label>` can name – a text that names the group (`aria-labelledby`).
 */
export function FieldLabel({
  multi,
  id,
  className,
  children,
}: {
  readonly multi: boolean;
  readonly id: string;
  readonly className: string;
  readonly children: ReactNode;
}) {
  return multi ? (
    <span id={`${id}-label`} className={className}>
      {children}
    </span>
  ) : (
    <label htmlFor={id} className={className}>
      {children}
    </label>
  );
}

/** One option of a multiple choice (a row of its `Picker`). */
interface OptionChoice {
  readonly id: string;
  readonly label: string;
  readonly checked: boolean;
  readonly disabled: boolean;
  readonly testId: string;
  readonly onToggle: (checked: boolean) => void;
}

const optionChosen = (item: OptionChoice): string | null => (item.checked ? item.label : null);

function OptionChoiceRow({ item }: RowProps<OptionChoice>) {
  return (
    <label className="flex min-h-11 items-center gap-2 text-sm">
      <input
        type="checkbox"
        className="h-5 w-5"
        checked={item.checked}
        disabled={item.disabled}
        onChange={(event) => item.onToggle(event.target.checked)}
        data-testid={`${item.testId}.option`}
        data-option={item.id}
      />
      {item.label}
    </label>
  );
}

/** The input of one field by its type (integer, single, multi, text, date, yes/no); its caption is a `FieldLabel`. */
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
  // an option the definition does not name (removed by a writer of another client, or of another topic) that the
  // input holds is shown as "Unknown option": it can be removed, and is never saved unseen
  const named = new Set((def.options ?? []).map((option) => option.id));
  const raw: readonly string[] =
    def.type === 'multi'
      ? (value as readonly string[])
      : def.type === 'single' && value !== ''
        ? [value as string]
        : [];
  const options = [
    ...(def.options ?? []).filter((option) => option.archived !== true || holds(option.id)),
    ...[...new Set(raw)].filter((id) => !named.has(id)).map((id) => ({ id, label: t('ticketing.option.unknown') })),
  ];
  if (def.type === 'multi') {
    const chosen = value as readonly string[];
    // up to 100 options: the shared searchable picker (at most ten at a time, ADR-086 section 1)
    const choices = options.map((option): OptionChoice => ({
      id: option.id,
      label: option.label,
      checked: chosen.includes(option.id),
      disabled,
      testId,
      onToggle: (checked) => onChange(checked ? [...chosen, option.id] : chosen.filter((item) => item !== option.id)),
    }));
    return (
      <div className="flex flex-col gap-1" id={id} role="group" aria-labelledby={`${id}-label`} data-testid={testId}>
        <Picker
          items={choices}
          getKey={(item) => item.id}
          text={(item) => item.label}
          Row={OptionChoiceRow}
          testId={`${testId}.picker`}
          label={t('ticketing.option.search')}
          chosen={optionChosen}
        />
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
      <PickerSelect
        id={id}
        className={INPUT}
        options={[
          { value: '', label: t('ticketing.value.empty') },
          ...choices.map((choice) => ({ value: choice.id, label: choice.label })),
        ]}
        value={text}
        disabled={disabled}
        onChange={onChange}
        testId={testId}
      />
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
      value={text}
      disabled={disabled}
      // no `maxLength` (it counts UTF-16 units): a text over TEXT_MAX code points is refused by `valueFits`, named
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

/** What a label is called where a task carries it: its name, "archived" said, or "Label" when no profile names it. */
export function labelText(t: T, label: Label | undefined): string {
  if (label === undefined) return t('ticketing.label.unknown');
  return label.archived ? t('ticketing.label.archived', { name: label.name }) : label.name;
}

/** The labels of label IDs in words, one after the other (an unknown label as "Label", an archived one marked): the
 *  DFX Work design shows no chips (06-web.md section 12.3a); a label's colour is shown where it is chosen. */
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
    <span className="flex min-w-0 flex-wrap gap-x-2 text-sm text-gray-700" data-testid={testId}>
      {ids.map((id) => {
        const label = labels.find((item) => item.id === id);
        return (
          // the words stand one after the other, a comma after each but the last (drawn, not part of the word)
          <span
            key={id}
            className="min-w-0 [overflow-wrap:anywhere] after:content-[','] last:after:content-none"
            data-testid={`${testId}.chip`}
            data-label={id}
          >
            {labelText(t, label)}
          </span>
        );
      })}
    </span>
  );
}
