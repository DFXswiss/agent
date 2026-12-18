// The card "Labels" of the tab "Details" (ADR-455 section 3; the prototype's `pages/task.js`): the task's labels with
// their count, and for writers "Add label", which opens the dialog where labels are added to the task or removed from
// it (the organization's labels as a choice, `LabelPicker`), with "Manage labels" for the organization's own list
// (`LabelsDialog.tsx`). The same function as the labels of the fields panel (`TaskCustomFields.tsx`), which the panel
// keeps on the other tabs: the task's own newest `task.fields` read from the hub (`useTaskFieldSet`), nothing changed
// while it is unknown, and a save that applies only the additions and removals of the user to the task's fresh set
// (`withLabelChanges`), so a label set meanwhile stays.
import { useState } from 'react';
import { editTaskFields, EMPTY_SET, withLabelChanges } from '../../../core/tasks/fields';
import { formatNumber } from '../../../core/i18n';
import { sendErrorCode } from '../../../core/tasks/send';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useI18n } from '../../i18n';
import { DialogActions, Sheet } from '../../responsive/Sheet';
import { useAppEnv } from '../../shell/context';
import { LabelChips, useLabels, useTaskFieldSet, valueError } from '../tasks/fieldkit';
import { LabelPicker, LabelsDialog } from '../tasks/LabelsDialog';
import { BUTTON, CARD, CARD_BODY, CARD_HEAD, CARD_TITLE, COUNT, PRIMARY, QUIET, TOOLS } from './look';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tasks';

export function TaskLabels({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const labels = useLabels(row.org_id);
  const read = useTaskFieldSet(row);
  const set = read.set ?? EMPTY_SET;
  const known = read.set !== null;
  // the dialog "Add label": the choice it started from and the one the user makes
  const [picking, setPicking] = useState<readonly string[] | null>(null);
  const [from, setFrom] = useState<readonly string[]>([]);
  const [manage, setManage] = useState(false);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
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
  return (
    <section className={CARD} aria-labelledby={`${row.task_id}-labels`} data-testid="task.labels">
      <div className={CARD_HEAD}>
        <h2 id={`${row.task_id}-labels`} className={CARD_TITLE}>
          {t('ticketing.labels.heading')}
        </h2>
        {known && (
          <span className={COUNT} data-testid="task.labels.count">
            {formatNumber(set.labels.length, locale)}
          </span>
        )}
        {/* the dialog starts from the labels read from the hub, never from an unknown set */}
        {writer && known && (
          <div className={TOOLS}>
            <button
              type="button"
              className={QUIET}
              onClick={() => {
                setPicking(set.labels);
                setFrom(set.labels);
                setCode(null);
              }}
              data-testid="task.labels.edit"
            >
              {t('task.labels.add')}
            </button>
          </div>
        )}
      </div>
      <div className={CARD_BODY}>
        {known && set.labels.length === 0 && (
          <p className="text-sm text-gray-500" data-testid="task.labels.empty">
            {t('ticketing.labels.task-none')}
          </p>
        )}
        <LabelChips ids={set.labels} labels={labels} testId="task.labels.chips" />
        {/* the organization's own list of labels, for every reader as before */}
        {!manage && (
          <button
            type="button"
            className={`${QUIET} -ml-2 self-start`}
            onClick={() => setManage(true)}
            data-testid="task.labels.manage"
          >
            {t('ticketing.labels.manage')}
          </button>
        )}
        {code !== null && picking === null && (
          <p className="text-sm text-red-800" role="alert" data-testid="task.labels.error" data-code={code}>
            {valueError(t, (failed) => error(failed).title, code, {
              invalid: 'ticketing.labels.refused',
              failed: 'tickets.panel.failed',
            })}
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
            <LabelPicker
              labels={labels}
              chosen={picking}
              onChange={setPicking}
              disabled={busy}
              testId="task.labels.picker"
            />
            {code !== null && (
              <p className="text-sm text-red-800" role="alert" data-testid="task.labels.error" data-code={code}>
                {/* each cause by name: too many labels, a stored text that does not fit, or a refused set */}
                {valueError(t, (failed) => error(failed).title, code, {
                  invalid: 'ticketing.labels.refused',
                  failed: 'tickets.panel.failed',
                })}
              </p>
            )}
            <DialogActions>
              <button
                type="button"
                className={PRIMARY}
                disabled={busy}
                onClick={() => void save(picking)}
                data-testid="task.labels.save"
              >
                {t('ticketing.value.save')}
              </button>
              <button
                type="button"
                className={BUTTON}
                disabled={busy}
                onClick={() => setPicking(null)}
                data-testid="task.labels.cancel"
              >
                {t('ticketing.value.cancel')}
              </button>
            </DialogActions>
          </div>
        </Sheet>
      )}
      {manage && <LabelsDialog org={row.org_id} onClose={() => setManage(false)} />}
    </section>
  );
}
