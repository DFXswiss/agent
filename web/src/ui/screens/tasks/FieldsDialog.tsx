// "Fields of this topic" (ADR-455 section 2): the custom fields of a topic, edited as a working copy and written as
// one full set (a newer sealed `topic.fields`; any member of the organization). Add a field (name and type), rename it,
// set the range of an integer, mark a text unique, add, rename and archive options, archive or restore a field. Nothing
// is removed: an archived field or option keeps the values tasks hold. The fields and the options of a field are
// searchable pickers as the labels of an organization are (`LabelsDialog.tsx`): ten at a time, those added last first
// while there are more; the search looks for the name an entry had when the dialog showed it first, so nothing leaves
// while it is renamed.
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import {
  FIELD_TYPES,
  type FieldDef,
  type FieldOption,
  type FieldType,
  integerBound,
  newField,
  newOption,
  stripped,
  TOPIC_FIELDS_KIND,
  writeFieldDefs,
} from '../../../core/tasks/fields';
import { sendErrorCode } from '../../../core/tasks/send';
import { Info, InfoField } from '../../calm/Info';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useI18n } from '../../i18n';
import { noneChosen, Picker } from '../../lists/Picker';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { Dialog } from '../members/Dialog';
import { readError, useFieldDefs, useNewest, valueError } from './fieldkit';
import '../../../core/i18n/lazy/ticketing';

const INPUT = 'min-h-11 min-w-0 rounded border border-gray-300 px-2';
const BUTTON = 'min-h-11 rounded border border-gray-300 px-4 text-sm disabled:opacity-50';
const PRIMARY = 'min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50';

/** The text a search finds an entry by: the name it had when it was shown first (module comment). */
function useFirstNames(): (id: string, name: string) => string {
  const names = useRef(new Map<string, string>());
  return useCallback((id, name) => {
    if (!names.current.has(id)) names.current.set(id, name);
    return names.current.get(id)!;
  }, []);
}

/** The entries in the order of the dialog: up to ten as they are, of more those not yet stored first. */
const inOrder = <T,>(items: readonly T[], stored: (item: T) => boolean): readonly T[] =>
  items.length <= OVERVIEW_LIMIT
    ? items
    : [...items.filter((item) => !stored(item)).reverse(), ...items.filter((item) => stored(item))];

interface OptionItem {
  readonly option: FieldOption;
  readonly onChange: (option: FieldOption) => void;
  readonly disabled: boolean;
}

function OptionRow({ item: { option, onChange, disabled } }: RowProps<OptionItem>) {
  const { t } = useI18n();
  const id = useId();
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="fields.option" data-option={option.id}>
      <label htmlFor={id} className="sr-only">
        {t('ticketing.fields.option.label')}
      </label>
      <input
        id={id}
        className={`${INPUT} min-w-40 flex-1`}
        value={option.label}
        disabled={disabled}
        onChange={(event) => onChange({ ...option, label: event.target.value })}
        data-testid="fields.option.label"
      />
      <button
        type="button"
        className={BUTTON}
        disabled={disabled}
        onClick={() =>
          onChange({ id: option.id, label: option.label, ...(option.archived !== true && { archived: true }) })
        }
        data-testid="fields.option.archive"
      >
        {t(option.archived === true ? 'ticketing.fields.restore' : 'ticketing.fields.archive')}
      </button>
    </div>
  );
}

interface FieldItem {
  readonly field: FieldDef;
  /** The field as the stored definitions hold it, null for a new one. The type of a stored field is fixed (a change
   *  would drop its options, range or unique). */
  readonly stored: FieldDef | null;
  readonly onChange: (field: FieldDef) => void;
  readonly disabled: boolean;
}

function FieldEditor({ item: { field, stored, onChange, disabled } }: RowProps<FieldItem>) {
  const saved = stored !== null;
  const { t } = useI18n();
  const id = useId();
  const { app } = useAppEnv();
  const [label, setLabel] = useState('');
  const firstName = useFirstNames();
  const choice = field.type === 'single' || field.type === 'multi';
  const setType = (type: FieldType) => {
    const { min: _min, max: _max, unique: _unique, options, ...rest } = field;
    const choiceType = type === 'single' || type === 'multi';
    onChange({ ...rest, type, ...(choiceType && { options: options ?? [] }) });
  };
  return (
    <div
      className="flex flex-col gap-2 rounded border border-gray-200 p-2"
      data-testid="fields.field"
      data-field={field.id}
      data-archived={field.archived === true}
    >
      <div className="flex flex-wrap items-end gap-2">
        <div className="flex min-w-40 flex-1 flex-col gap-1">
          <label htmlFor={`${id}-name`} className="text-xs text-gray-700">
            {t('ticketing.fields.name')}
          </label>
          <input
            id={`${id}-name`}
            className={INPUT}
            value={field.name}
            disabled={disabled}
            onChange={(event) => onChange({ ...field, name: event.target.value })}
            data-testid="fields.field.name"
          />
        </div>
        <div className="flex flex-col gap-1">
          {/* a stored field's type is text, not a control: its caption is no <label> (labels name controls only) */}
          {saved ? (
            <span className="text-xs text-gray-700">{t('ticketing.fields.type')}</span>
          ) : (
            <label htmlFor={`${id}-type`} className="text-xs text-gray-700">
              {t('ticketing.fields.type')}
            </label>
          )}
          {saved ? (
            <span className="flex min-h-11 items-center" data-testid="fields.field.type-fixed">
              {t(`ticketing.type.${field.type}`)}
            </span>
          ) : (
            <select
              id={`${id}-type`}
              className={INPUT}
              value={field.type}
              disabled={disabled}
              onChange={(event) => setType(event.target.value as FieldType)}
              data-testid="fields.field.type"
            >
              {FIELD_TYPES.map((type) => (
                <option key={type} value={type}>
                  {t(`ticketing.type.${type}`)}
                </option>
              ))}
            </select>
          )}
        </div>
        <button
          type="button"
          className={BUTTON}
          disabled={disabled}
          onClick={() => {
            const { archived: _archived, ...rest } = field;
            onChange(field.archived === true ? rest : { ...rest, archived: true });
          }}
          data-testid="fields.field.archive"
        >
          {t(field.archived === true ? 'ticketing.fields.restore' : 'ticketing.fields.archive')}
        </button>
      </div>
      {field.type === 'integer' && (
        <div className="flex flex-wrap gap-2">
          {(['min', 'max'] as const).map((side) => (
            <div key={side} className="flex flex-col gap-1">
              <label htmlFor={`${id}-${side}`} className="text-xs text-gray-700">
                {t(`ticketing.fields.${side}`)}
              </label>
              <input
                id={`${id}-${side}`}
                className={`${INPUT} w-28`}
                type="number"
                step={1}
                value={field[side] ?? ''}
                disabled={disabled}
                onChange={(event) => {
                  const value = integerBound(event.target.value);
                  // a text that is no integer (`1e3`, `0x10`, ` 12 `) is refused: the bound stays as it was
                  if (value === null) return;
                  const { [side]: _old, ...rest } = field;
                  onChange(value === undefined ? rest : { ...rest, [side]: value });
                }}
                data-testid={`fields.field.${side}`}
              />
            </div>
          ))}
        </div>
      )}
      {field.type === 'text' && (
        <label className="flex min-h-11 items-center gap-2 text-sm">
          <input
            type="checkbox"
            className="h-5 w-5"
            checked={field.unique === true}
            disabled={disabled}
            onChange={(event) => {
              const { unique: _unique, ...rest } = field;
              onChange(event.target.checked ? { ...rest, unique: true } : rest);
            }}
            data-testid="fields.field.unique"
          />
          {t('ticketing.fields.unique')}
        </label>
      )}
      {choice && (
        <div className="flex flex-col gap-2">
          {field.options!.length > 0 && (
            <Picker<OptionItem>
              items={inOrder(
                field.options!,
                (option) => stored?.options?.some((item) => item.id === option.id) === true,
              ).map((option) => ({
                option,
                disabled,
                onChange: (next) =>
                  onChange({ ...field, options: field.options!.map((item) => (item.id === next.id ? next : item)) }),
              }))}
              getKey={(item) => item.option.id}
              text={(item) => firstName(item.option.id, item.option.label)}
              Row={OptionRow}
              testId="fields.option.picker"
              label={t('ticketing.fields.option.search', { name: field.name })}
              chosen={noneChosen}
            />
          )}
          <div className="flex flex-wrap items-end gap-2">
            <label htmlFor={`${id}-option`} className="sr-only">
              {t('ticketing.fields.option.new')}
            </label>
            <input
              id={`${id}-option`}
              className={`${INPUT} min-w-40 flex-1`}
              value={label}
              placeholder={t('ticketing.fields.option.new')}
              disabled={disabled}
              onChange={(event) => setLabel(event.target.value)}
              data-testid="fields.option.new"
            />
            <button
              type="button"
              className={BUTTON}
              disabled={disabled || stripped(label) === ''}
              onClick={() => {
                onChange({ ...field, options: [...field.options!, newOption(app.tasks.now(), stripped(label))] });
                setLabel('');
              }}
              data-testid="fields.option.add"
            >
              {t('ticketing.fields.option.add')}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

/** The dialog (module comment) for `topic` of `org`; `onClose` ends it. */
export function FieldsDialog({
  org,
  topic,
  topicName,
  onClose,
}: {
  readonly org: string;
  readonly topic: string;
  readonly topicName: string;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const id = useId();
  const stored = useFieldDefs(org, topic);
  const firstName = useFirstNames();
  // the topic's newest definitions are read from the hub first: nothing is edited over the bounded pull
  const newest = useNewest(org, TOPIC_FIELDS_KIND, [topic]);
  // the working copy and the definitions it started from: only the user's change is written over the newest ones
  const [draft, setDraft] = useState<{
    readonly base: readonly FieldDef[];
    readonly fields: readonly FieldDef[];
  } | null>(null);
  const [name, setName] = useState('');
  const [type, setType] = useState<FieldType>('text');
  const [working, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  // "Close" or Escape over unsaved changes asks first: the working copy is never discarded without a choice
  const [leaving, setLeaving] = useState(false);
  const requestClose = () => (draft === null ? onClose() : setLeaving(true));
  // the dialog opens while the definitions are read and every field is off: "Close" takes the focus, not the (i) that
  // stands before it (this effect runs after the dialog's own)
  const close = useRef<HTMLButtonElement>(null);
  useEffect(() => close.current!.focus(), []);
  const busy = working || newest.status !== 'ready';
  const fields = draft?.fields ?? stored;
  const change = (next: readonly FieldDef[]) => {
    setDraft({ base: draft?.base ?? stored, fields: next });
    setCode(null);
  };
  const save = async () => {
    setBusy(true);
    setCode(null);
    // a save answers the question to close: the dialog stays until it ends, and a refusal is shown in it
    setLeaving(false);
    try {
      await writeFieldDefs(app.tasks, org, topic, draft!.base, draft!.fields);
      onClose();
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setBusy(false);
    }
  };
  return (
    // the modal dialog of the screens (06-web.md): focus trapped inside, Escape closes it unless it is saving
    <Dialog
      title={t('ticketing.fields.heading', { topic: topicName })}
      testId="fields.dialog"
      busy={working}
      onClose={requestClose}
    >
      {fields.length === 0 && (
        <p className="text-sm text-gray-700" data-testid="fields.empty">
          {t('ticketing.fields.empty')}
        </p>
      )}
      {fields.length > 0 && (
        <div className="flex flex-col gap-2" data-testid="fields.list">
          <Picker<FieldItem>
            items={inOrder(fields, (field) => stored.some((item) => item.id === field.id)).map((field) => ({
              field,
              stored: stored.find((item) => item.id === field.id) ?? null,
              disabled: busy,
              onChange: (next) => change(fields.map((item) => (item.id === next.id ? next : item))),
            }))}
            getKey={(item) => item.field.id}
            text={(item) => firstName(item.field.id, item.field.name)}
            Row={FieldEditor}
            testId="fields.picker"
            label={t('ticketing.fields.search')}
            chosen={noneChosen}
          />
        </div>
      )}
      <div className="flex flex-wrap items-end gap-2" data-testid="fields.new">
        {/* the (i) reaches 12 px beyond its place (`Explain`): the padding keeps it off the type beside it */}
        <div className="min-w-52 flex-1 pr-3">
          <InfoField
            info={
              <Info topic={t('ticketing.fields.heading', { topic: topicName })} testId="fields.info">
                {t('ticketing.fields.new.info')}
              </Info>
            }
          >
            <div className="flex min-w-0 flex-col gap-1">
              <label htmlFor={`${id}-name`} className="text-xs text-gray-700">
                {t('ticketing.fields.new.name')}
              </label>
              <input
                id={`${id}-name`}
                className={INPUT}
                value={name}
                disabled={busy}
                onChange={(event) => setName(event.target.value)}
                data-testid="fields.new.name"
              />
            </div>
          </InfoField>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor={`${id}-type`} className="text-xs text-gray-700">
            {t('ticketing.fields.type')}
          </label>
          <select
            id={`${id}-type`}
            className={INPUT}
            value={type}
            disabled={busy}
            onChange={(event) => setType(event.target.value as FieldType)}
            data-testid="fields.new.type"
          >
            {FIELD_TYPES.map((item) => (
              <option key={item} value={item}>
                {t(`ticketing.type.${item}`)}
              </option>
            ))}
          </select>
        </div>
        <button
          type="button"
          className={BUTTON}
          disabled={busy || stripped(name) === ''}
          onClick={() => {
            change([...fields, newField(app.tasks.now(), stripped(name), type)]);
            setName('');
          }}
          data-testid="fields.new.add"
        >
          {t('ticketing.fields.add')}
        </button>
      </div>
      {newest.status === 'loading' && (
        <p className="text-sm text-gray-600" data-testid="fields.loading">
          {t('ticketing.newest.loading')}
        </p>
      )}
      {newest.status === 'error' && (
        <p className="text-sm text-red-800" role="alert" data-testid="fields.load-error" data-code={newest.code}>
          {readError(t, (item) => error(item).title, newest.code)}
        </p>
      )}
      {code !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="fields.error" data-code={code}>
          {valueError(
            t,
            (item) => error(item).title,
            code,
            { invalid: 'ticketing.fields.invalid', failed: 'ticketing.fields.failed' },
            locale,
          )}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className={PRIMARY}
          disabled={busy || draft === null}
          onClick={() => void save()}
          data-testid="fields.save"
        >
          {t('ticketing.fields.save')}
        </button>
        <button
          ref={close}
          type="button"
          className={BUTTON}
          disabled={working}
          onClick={requestClose}
          data-testid="fields.close"
        >
          {t('ticketing.fields.close')}
        </button>
      </div>
      {leaving && (
        <div
          className="flex flex-col gap-2 rounded border border-amber-300 bg-amber-50 p-2"
          data-testid="fields.discard"
        >
          <p className="text-sm" role="alert">
            {t('ticketing.fields.discard.question')}
          </p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={BUTTON}
              disabled={working}
              onClick={onClose}
              data-testid="fields.discard.confirm"
            >
              {t('ticketing.fields.discard.confirm')}
            </button>
            <button
              type="button"
              className={BUTTON}
              onClick={() => setLeaving(false)}
              data-testid="fields.discard.keep"
            >
              {t('ticketing.fields.discard.keep')}
            </button>
          </div>
        </div>
      )}
    </Dialog>
  );
}
