// The labels of the organization (ADR-455 section 3): "Labels" lists them with name, color and archived state; any
// member creates, renames, recolors or archives one (a newer sealed `label.profile` of the label), and the picker of a
// task chooses several of them (`LabelPicker`).
import { useId, useState } from 'react';
import {
  type Label,
  LABEL_COLORS,
  LABEL_KIND,
  type LabelColor,
  type LabelInput,
  writeLabel,
} from '../../../core/tasks/labels';
import { sendErrorCode } from '../../../core/tasks/send';
import { useI18n } from '../../i18n';
import { noneChosen, Picker } from '../../lists/Picker';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { Dialog } from '../members/Dialog';
import { labelClass, readError, useLabels, useNewest, valueError } from './fieldkit';
import '../../../core/i18n/lazy/ticketing';

const INPUT = 'min-h-11 min-w-0 rounded border border-gray-300 px-2';
const BUTTON = 'min-h-11 rounded border border-gray-300 px-4 text-sm disabled:opacity-50';

/** One label as a form: name, color, archived; `onSave` writes it. */
function LabelForm({
  initial,
  onSave,
  testId,
  submit,
  blocked = false,
}: {
  readonly initial: LabelInput;
  readonly onSave: (input: LabelInput) => Promise<void>;
  readonly testId: string;
  readonly submit: string;
  /** No change is offered (the label's newest version is not read). */
  readonly blocked?: boolean;
}) {
  const { t, error } = useI18n();
  const id = useId();
  const [input, setInput] = useState(initial);
  const [working, setBusy] = useState(false);
  const busy = working || blocked;
  const [code, setCode] = useState<string | null>(null);
  const save = async () => {
    setBusy(true);
    setCode(null);
    try {
      await onSave(input);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setBusy(false);
    }
  };
  const changed = JSON.stringify(input) !== JSON.stringify(initial);
  return (
    <div className="flex flex-wrap items-end gap-2" data-testid={testId}>
      <div className="flex min-w-40 flex-1 flex-col gap-1">
        <label htmlFor={`${id}-name`} className="text-xs text-gray-700">
          {t('ticketing.labels.name')}
        </label>
        <input
          id={`${id}-name`}
          className={INPUT}
          value={input.name}
          disabled={busy}
          onChange={(event) => setInput({ ...input, name: event.target.value })}
          data-testid={`${testId}.name`}
        />
      </div>
      <div className="flex flex-col gap-1">
        <label htmlFor={`${id}-color`} className="text-xs text-gray-700">
          {t('ticketing.labels.color')}
        </label>
        <select
          id={`${id}-color`}
          className={INPUT}
          value={input.color ?? ''}
          disabled={busy}
          onChange={(event) =>
            setInput({ ...input, color: event.target.value === '' ? null : (event.target.value as LabelColor) })
          }
          data-testid={`${testId}.color`}
        >
          <option value="">{t('ticketing.labels.color.none')}</option>
          {LABEL_COLORS.map((color) => (
            <option key={color} value={color}>
              {t(`ticketing.color.${color}`)}
            </option>
          ))}
        </select>
      </div>
      <label className="flex min-h-11 items-center gap-2 text-sm">
        <input
          type="checkbox"
          className="h-5 w-5"
          checked={input.archived}
          disabled={busy}
          onChange={(event) => setInput({ ...input, archived: event.target.checked })}
          data-testid={`${testId}.archived`}
        />
        {t('ticketing.labels.archived')}
      </label>
      <button
        type="button"
        className={BUTTON}
        disabled={busy || !changed || input.name.trim() === ''}
        onClick={() => void save()}
        data-testid={`${testId}.save`}
      >
        {submit}
      </button>
      {code !== null && (
        <p className="w-full text-sm text-red-800" role="alert" data-testid={`${testId}.error`} data-code={code}>
          {code === 'duplicate'
            ? t('ticketing.labels.duplicate')
            : valueError(t, (item) => error(item).title, code, {
                invalid: 'ticketing.labels.invalid',
                failed: 'ticketing.labels.failed',
              })}
        </p>
      )}
    </div>
  );
}

const inputOf = (label: Label): LabelInput => ({ name: label.name, color: label.color, archived: label.archived });
const EMPTY: LabelInput = { name: '', color: null, archived: false };

/** One label of the dialog with the context of its form. */
interface LabelItemProps {
  readonly org: string;
  readonly label: Label;
  /** The labels' newest versions are not read yet (or the read failed): no change. */
  readonly blocked: boolean;
}

/** One label of the dialog as its form (a row of the `Picker`). */
function LabelItem({ item }: RowProps<LabelItemProps>) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { org, label, blocked } = item;
  return (
    // the form starts again from a newer version of the label
    <div key={JSON.stringify(inputOf(label))} className="flex flex-col" data-testid="labels.item" data-label={label.id}>
      <LabelForm
        initial={inputOf(label)}
        testId="labels.item"
        submit={t('ticketing.labels.save')}
        blocked={blocked}
        onSave={async (input) => {
          // only what the user changed from the label as shown is written over its newest version
          await writeLabel(app.tasks, org, input, { id: label.id, base: inputOf(label) });
        }}
      />
    </div>
  );
}

/** The labels of `org` (module comment); `onClose` ends the dialog. */
export function LabelsDialog({ org, onClose }: { readonly org: string; readonly onClose: () => void }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const labels = useLabels(org);
  // the newest version of every listed label is read from the hub before one can be changed (a change reads its
  // label again, `writeLabel`)
  const newest = useNewest(
    org,
    LABEL_KIND,
    labels.map((label) => label.id),
  );
  const blocked = newest.status !== 'ready';
  const items = labels.map((label): LabelItemProps => ({ org, label, blocked }));
  // a new label's form starts empty again after each creation
  const [round, setRound] = useState(0);
  return (
    // the modal dialog of the screens (06-web.md): focus trapped inside, Escape closes it
    <Dialog title={t('ticketing.labels.heading')} testId="labels.dialog" onClose={onClose}>
      {newest.status === 'loading' && (
        <p className="text-sm text-gray-600" data-testid="labels.loading">
          {t('ticketing.newest.loading')}
        </p>
      )}
      {newest.status === 'error' && (
        <p className="text-sm text-red-800" role="alert" data-testid="labels.load-error" data-code={newest.code}>
          {readError(t, (item) => error(item).title, newest.code)}
        </p>
      )}
      <div className="flex flex-col gap-2" data-testid="labels.list">
        {/* the labels of the organization: at most PICKER_LIMIT at a time, a search narrows them (ADR-086) */}
        {items.length > 0 && (
          <Picker
            items={items}
            getKey={(item) => item.label.id}
            text={(item) => item.label.name}
            Row={LabelItem}
            testId="labels.picker"
            label={t('ticketing.labels.search')}
            chosen={noneChosen}
          />
        )}
      </div>
      <LabelForm
        key={round}
        initial={EMPTY}
        testId="labels.new"
        submit={t('ticketing.labels.create')}
        onSave={async (input) => {
          await writeLabel(app.tasks, org, input);
          setRound(round + 1);
        }}
      />
      <button type="button" className={`${BUTTON} self-start`} onClick={onClose} data-testid="labels.close">
        {t('ticketing.labels.close')}
      </button>
    </Dialog>
  );
}

/** The labels of a task as checkboxes: the labels not archived, and the archived ones the task holds. */
export function LabelPicker({
  labels,
  chosen,
  onChange,
  disabled,
  testId,
}: {
  readonly labels: readonly Label[];
  readonly chosen: readonly string[];
  readonly onChange: (labels: readonly string[]) => void;
  readonly disabled: boolean;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const shown = labels.filter((label) => !label.archived || chosen.includes(label.id));
  if (shown.length === 0) {
    // no label yet, or every label of the organization archived (none to offer, but the organization has labels)
    return (
      <p className="text-sm text-gray-700" data-testid={`${testId}.none`}>
        {t(labels.length === 0 ? 'ticketing.labels.none' : 'ticketing.labels.all-archived')}
      </p>
    );
  }
  const items = shown.map((label): PickItem => ({
    label,
    checked: chosen.includes(label.id),
    disabled,
    testId,
    onToggle: (checked) => onChange(checked ? [...chosen, label.id] : chosen.filter((item) => item !== label.id)),
  }));
  return (
    <div
      className="flex flex-wrap gap-x-4"
      role="group"
      aria-label={t('ticketing.labels.heading')}
      data-testid={testId}
    >
      {/* the labels of the organization: at most PICKER_LIMIT at a time, a search narrows them (ADR-086) */}
      <Picker
        items={items}
        getKey={(item) => item.label.id}
        text={(item) => item.label.name}
        Row={PickRow}
        testId={`${testId}.picker`}
        label={t('ticketing.labels.search')}
        chosen={pickChosen}
      />
    </div>
  );
}

/** One label of the task's picker. */
interface PickItem {
  readonly label: Label;
  readonly checked: boolean;
  readonly disabled: boolean;
  readonly testId: string;
  readonly onToggle: (checked: boolean) => void;
}

const pickChosen = (item: PickItem): string | null => (item.checked ? item.label.name : null);

function PickRow({ item }: RowProps<PickItem>) {
  const { t } = useI18n();
  const { label } = item;
  return (
    <label className="flex min-h-11 items-center gap-2 text-sm">
      <input
        type="checkbox"
        className="h-5 w-5"
        checked={item.checked}
        disabled={item.disabled}
        onChange={(event) => item.onToggle(event.target.checked)}
        data-testid={`${item.testId}.option`}
        data-label={label.id}
      />
      <span className={labelClass(label)}>
        {label.archived ? t('ticketing.label.archived', { name: label.name }) : label.name}
      </span>
    </label>
  );
}
