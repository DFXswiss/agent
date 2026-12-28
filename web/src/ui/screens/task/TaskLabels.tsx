// The card "Labels" of the tab "Details" (ADR-455 section 3; the prototype's `pages/task.js`): the first ten of the
// task's labels with their count, with more the link to their list page (`LabelsScreen.tsx`), and for writers "Add label", which opens the dialog of the design: the task's labels, each with
// "Remove", and below them the organization's labels the task does not carry yet, each with "Add" (a search narrows
// them, `Picker`, ADR-086), then "Save" and "Cancel". Creating, renaming and archiving labels is the organization's own
// list ("Manage labels", `LabelsDialog.tsx`), reachable from the dialog's foot and from the task list, never the form
// of this dialog. The same function as the labels of the fields panel (`TaskCustomFields.tsx`): the task's own newest
// `task.fields` read from the hub (`useTaskFieldSet`), nothing changed while it is unknown, and a save that applies
// only the additions and removals of the user to the task's fresh set (`withLabelChanges`), so a label set meanwhile
// stays.
import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import type { Label } from '../../../core/tasks/labels';
import { editTaskFields, EMPTY_SET, withLabelChanges } from '../../../core/tasks/fields';
import { formatNumber, type I18n } from '../../../core/i18n';
import { sendErrorCode } from '../../../core/tasks/send';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useI18n } from '../../i18n';
import { noneChosen, Picker } from '../../lists/Picker';
import type { RowProps } from '../../lists/WindowedList';
import { DialogActions, Sheet } from '../../responsive/Sheet';
import { useAppEnv } from '../../shell/context';
import { LabelChips, labelText, useLabels, useTaskFieldSet, valueError } from '../tasks/fieldkit';
import { LabelsDialog } from '../tasks/LabelsDialog';
import { Card } from '../../calm/Card';
import { Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { BUTTON, CARD_BODY, PART_TITLE, PRIMARY, QUIET } from './look';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tasks';

/** One label of the dialog: its name and its one action ("Remove" for the task's, "Add" for the others). */
interface LabelItem {
  /** The label, or its ID alone where the organization's list does not name it (an unknown or removed label). */
  readonly id: string;
  readonly label: Label | undefined;
  readonly action: 'remove' | 'add';
  readonly disabled: boolean;
  readonly onAction: () => void;
}

/** What a row calls its label; the search looks through the same words. */
const labelName = (t: I18n['t'], { label }: LabelItem): string => labelText(t, label);

/** One row of the dialog: the label's name and its action (a stable component for `Picker`). */
function LabelRow({ item }: RowProps<LabelItem>) {
  const { t } = useI18n();
  const name = labelName(t, item);
  return (
    <div
      className="flex min-h-11 min-w-0 items-center justify-between gap-2 text-sm text-gray-900"
      data-testid={`task.labels.${item.action === 'remove' ? 'current' : 'offered'}`}
      data-label={item.id}
    >
      <span className="min-w-0 [overflow-wrap:anywhere]">{name}</span>
      <button
        type="button"
        className={QUIET}
        disabled={item.disabled}
        onClick={item.onAction}
        aria-label={t(item.action === 'remove' ? 'task.labels.remove.label' : 'task.labels.add.label', { name })}
        data-testid={`task.labels.${item.action}`}
      >
        {t(item.action === 'remove' ? 'task.labels.remove' : 'task.labels.add.one')}
      </button>
    </div>
  );
}

/** The dialog "Labels" (module comment): `picking` is the choice the user makes, saved with "Save". */
function LabelsChoice({
  labels,
  picking,
  onChange,
  busy,
}: {
  readonly labels: readonly Label[];
  readonly picking: readonly string[];
  readonly onChange: (next: readonly string[]) => void;
  readonly busy: boolean;
}) {
  const { t } = useI18n();
  const current = picking.map((id): LabelItem => ({
    id,
    label: labels.find((label) => label.id === id),
    action: 'remove',
    disabled: busy,
    onAction: () => onChange(picking.filter((item) => item !== id)),
  }));
  const offered = labels
    .filter((label) => !label.archived && !picking.includes(label.id))
    .map((label): LabelItem => ({
      id: label.id,
      label,
      action: 'add',
      disabled: busy,
      onAction: () => onChange([...picking, label.id]),
    }));
  const name = (item: LabelItem) => labelName(t, item);
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="task.labels.picker">
      <div className="flex min-w-0 flex-col" role="group" aria-label={t('task.labels.current')}>
        {current.length === 0 ? (
          <p className="text-sm text-gray-500" data-testid="task.labels.picker.empty">
            {t('task.labels.none')}
          </p>
        ) : (
          <Picker
            items={current}
            getKey={(item) => item.id}
            text={name}
            Row={LabelRow}
            testId="task.labels.picker.current"
            label={t('ticketing.labels.search')}
            chosen={noneChosen}
          />
        )}
      </div>
      <div className="flex min-w-0 flex-col gap-2 border-t border-gray-200 pt-4">
        <h3 className={PART_TITLE}>{t('task.labels.offered')}</h3>
        {offered.length === 0 ? (
          <p className="text-sm text-gray-500" data-testid="task.labels.picker.none">
            {t(labels.length === 0 ? 'ticketing.labels.none' : 'task.labels.offered.none')}
          </p>
        ) : (
          <div className="flex min-w-0 flex-col" role="group" aria-label={t('task.labels.offered')}>
            <Picker
              items={offered}
              getKey={(item) => item.id}
              text={name}
              Row={LabelRow}
              testId="task.labels.picker.offered"
              label={t('ticketing.labels.search')}
              chosen={noneChosen}
            />
          </div>
        )}
      </div>
    </div>
  );
}

export function TaskLabels({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const labels = useLabels(row.org_id);
  const read = useTaskFieldSet(row);
  const set = read.set ?? EMPTY_SET;
  const known = read.set !== null;
  // the dialog "Labels": the choice it started from and the one the user makes
  const [picking, setPicking] = useState<readonly string[] | null>(null);
  const [from, setFrom] = useState<readonly string[]>([]);
  const [manage, setManage] = useState(false);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const openDialog = () => {
    setPicking(set.labels);
    setFrom(set.labels);
    setCode(null);
  };
  // "Add label" of the task menu (`TaskScreen.tsx`): the tab's address asks to open the dialog once (`?open=labels`),
  // as soon as the labels are read
  const [params, setParams] = useSearchParams();
  const asked = writer && known && params.get('open') === 'labels';
  // the request is taken once while rendering (no effect sets the dialog's state), then the address forgets it
  const [taken, setTaken] = useState(false);
  if (asked !== taken) {
    setTaken(asked);
    if (asked) openDialog();
  }
  useEffect(() => {
    if (!asked) return;
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        next.delete('open');
        return next;
      },
      { replace: true },
    );
  }, [asked, setParams]);
  const save = async (next: readonly string[]) => {
    setBusy(true);
    setCode(null);
    try {
      await editTaskFields(app.tasks, row, (current) => withLabelChanges(current, from, next));
      setPicking(null);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setBusy(false);
    }
  };
  const failure =
    code === null
      ? null
      : valueError(t, (failed) => error(failed).title, code, {
          invalid: 'ticketing.labels.refused',
          failed: 'tickets.panel.failed',
        });
  return (
    <Card
      title={t('ticketing.labels.heading')}
      titleId={`${row.task_id}-labels`}
      count={known ? formatNumber(set.labels.length, locale) : null}
      headBelow={16}
      testId="task.labels"
      tools={
        // the dialog starts from the labels read from the hub, never from an unknown set
        writer && known ? (
          <button type="button" className={QUIET} onClick={openDialog} data-testid="task.labels.edit">
            {t('task.labels.add')}
          </button>
        ) : undefined
      }
    >
      <div className={CARD_BODY}>
        {known && set.labels.length === 0 && (
          <p className="text-sm text-gray-500" data-testid="task.labels.empty">
            {t('task.labels.none')}
          </p>
        )}
        {set.labels.length > 0 && (
          // the labels are part of the task's sealed set: the hub cannot count them, so the link names no number
          <Overview
            total={null}
            more={set.labels.length > OVERVIEW_LIMIT}
            allTo={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}/labels`}
            testId="task.labels.overview"
          >
            <LabelChips ids={set.labels.slice(0, OVERVIEW_LIMIT)} labels={labels} testId="task.labels.chips" />
          </Overview>
        )}
        {failure !== null && picking === null && (
          <p className="text-sm text-red-800" role="alert" data-testid="task.labels.error" data-code={code}>
            {failure}
          </p>
        )}
      </div>
      {picking !== null && (
        <Sheet
          title={t('ticketing.labels.heading')}
          testId="task.labels.dialog"
          busy={busy}
          onClose={() => setPicking(null)}
        >
          <div className="flex min-w-0 flex-col gap-4">
            <LabelsChoice labels={labels} picking={picking} onChange={setPicking} busy={busy} />
            {failure !== null && (
              // each cause by name: too many labels, a stored text that does not fit, or a refused set
              <p className="text-sm text-red-800" role="alert" data-testid="task.labels.error" data-code={code}>
                {failure}
              </p>
            )}
            {/* the organization's own list of labels (create, rename, color, archive): a way to it, not this form */}
            <button
              type="button"
              className={`${QUIET} -ml-2 self-start`}
              disabled={busy}
              onClick={() => {
                setPicking(null);
                setManage(true);
              }}
              data-testid="task.labels.manage"
            >
              {t('ticketing.labels.manage')}
            </button>
            <DialogActions>
              <button
                type="button"
                className={BUTTON}
                disabled={busy}
                onClick={() => setPicking(null)}
                data-testid="task.labels.cancel"
              >
                {t('ticketing.value.cancel')}
              </button>
              <button
                type="button"
                className={PRIMARY}
                disabled={busy}
                onClick={() => void save(picking)}
                data-testid="task.labels.save"
              >
                {t('ticketing.value.save')}
              </button>
            </DialogActions>
          </div>
        </Sheet>
      )}
      {manage && <LabelsDialog org={row.org_id} onClose={() => setManage(false)} />}
    </Card>
  );
}
