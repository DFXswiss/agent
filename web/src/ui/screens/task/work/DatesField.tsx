// The start and the due date of a task in the detail column of the task page (ADR-906 sections 5 and 10, "The task
// page ... dates"; work package WM-22), the section `dates` of `DETAIL_SECTIONS`.
//
// - **What it shows.** The two dates the hub holds, each in words or "none", and the hub's overdue state for the
//   reader's day (`task_reader.overdue`, WM-09) - the client computes no day of its own.
// - **A change** (a writer): "Change dates" opens a small form of two date fields; "Save" sends what changed in one
//   write of the task's fields (`start_date`, `due_date`; an emptied field clears its date, null), which the hub judges
//   - the start never after the due date - and answers with the row. The form says an order the hub would refuse
//   before it sends anything; the write waits with the pending mark, the refusal is said in words with "Dismiss", and
//   the focus goes back to "Change dates" (`useFieldWrite`). "Cancel" and Escape close the form without a write.
import { type KeyboardEvent, useId, useRef, useState } from 'react';
import { DAY_MAX, DAY_MIN, datesProblem, formatDay } from '../../../../core/work/days';
import { ownDates } from '../../../../core/work/timeline';
import { LiveRegion } from '../../../a11y/LiveRegion';
import { useI18n } from '../../../i18n';
import { PendingMark, RefusalBox } from '../../../work/DragDrop';
import { useReader } from '../../../work/hooks';
import type { DetailSectionProps } from './DetailColumn';
import { DetailItem, refusedText, useTaskWords } from './parts';
import { BUTTON, FIELD } from './TimeField';
import { useFieldWrite } from './useFieldWrite';
import '../../../../core/i18n/lazy/timeline';
import '../../../../core/i18n/lazy/work';

export function DatesSection({ row, writer }: DetailSectionProps) {
  const { t, locale } = useI18n();
  const id = useId();
  const task = useTaskWords(row);
  const reader = useReader(row.task_id);
  const overdue = reader.status === 'ready' && reader.reader.overdue === true;
  const own = ownDates(row);
  const { pending, refused, said, write, dismiss } = useFieldWrite(row);
  const button = useRef<HTMLButtonElement>(null);
  const [editing, setEditing] = useState<{ readonly start: string; readonly due: string } | null>(null);
  const problem = editing === null ? null : datesProblem(editing.start, editing.due);
  const close = () => {
    setEditing(null);
    // the form went: the button it came from takes the focus
    requestAnimationFrame(() => button.current?.focus());
  };
  const save = () => {
    if (editing === null || problem !== null || pending) return;
    // no problem: each field holds a day or nothing
    const start = editing.start === '' ? null : editing.start;
    const due = editing.due === '' ? null : editing.due;
    const fields = {
      ...(start !== own.start && { start_date: start }),
      ...(due !== own.due && { due_date: due }),
    };
    // the form goes: "Change dates" takes the focus at once, and keeps it while the write waits
    close();
    if (Object.keys(fields).length === 0) return;
    const words = t('timeline.dates.words', {
      start: start === null ? t('timeline.dates.none') : formatDay(start, locale),
      due: due === null ? t('timeline.dates.none') : formatDay(due, locale),
    });
    void write(
      fields,
      {
        pending: t('timeline.dates.pending', { task, dates: words }),
        accepted: t('timeline.dates.accepted', { task, dates: words }),
        refused: (found) => refusedText(t, found, task, words, 'field', { invalid: 'timeline.dates.refused.order' }),
      },
      () => button.current,
    );
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      close();
    }
  };
  const day = (value: string | null) => (value === null ? t('timeline.dates.none') : formatDay(value, locale));
  return (
    <DetailItem label={t('timeline.dates.label')} testId="task.dates">
      {/* the dates, then their change below them, as the time of the same column (`TimeField.tsx`) */}
      <div className="flex min-w-0 flex-col gap-2">
        <span className="flex min-w-0 flex-col gap-1">
          <span data-testid="task.dates.start">{t('timeline.dates.start-value', { day: day(own.start) })}</span>
          <span data-testid="task.dates.due">{t('timeline.dates.due-value', { day: day(own.due) })}</span>
          {overdue && (
            <span className="font-medium text-theme-danger-text" data-testid="task.dates.overdue">
              {t('timeline.row.overdue')}
            </span>
          )}
        </span>
        {writer && editing === null && (
          <span>
            <button
              ref={button}
              type="button"
              className={`${BUTTON} aria-disabled:opacity-50`}
              aria-expanded={false}
              // while the write waits the button stays focusable and ignores activation
              aria-disabled={pending || undefined}
              onClick={() => {
                if (!pending) setEditing({ start: own.start ?? '', due: own.due ?? '' });
              }}
              data-testid="task.dates.change"
            >
              {t('timeline.dates.change')}
            </button>
          </span>
        )}
        {editing !== null && (
          <div
            role="group"
            aria-labelledby={`${id}-legend`}
            className="flex w-full min-w-0 flex-col gap-2 rounded border border-theme-border p-2"
            onKeyDown={onKeyDown}
            data-testid="task.dates.form"
          >
            <span id={`${id}-legend`} className="sr-only">
              {t('timeline.dates.form', { task })}
            </span>
            <div className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2">
              <label className="flex min-w-0 flex-col gap-1 text-xs text-theme-text-subtle">
                {t('timeline.dates.start')}
                <input
                  type="date"
                  className={FIELD}
                  min={DAY_MIN}
                  max={DAY_MAX}
                  value={editing.start}
                  // the first field takes the focus where the form opens
                  autoFocus
                  onChange={(event) => setEditing({ ...editing, start: event.target.value })}
                  aria-describedby={problem === null ? undefined : `${id}-problem`}
                  data-testid="task.dates.start.input"
                />
              </label>
              <label className="flex min-w-0 flex-col gap-1 text-xs text-theme-text-subtle">
                {t('timeline.dates.due')}
                <input
                  type="date"
                  className={FIELD}
                  min={DAY_MIN}
                  max={DAY_MAX}
                  value={editing.due}
                  onChange={(event) => setEditing({ ...editing, due: event.target.value })}
                  aria-describedby={problem === null ? undefined : `${id}-problem`}
                  data-testid="task.dates.due.input"
                />
              </label>
            </div>
            {problem !== null && (
              <p id={`${id}-problem`} className="text-sm text-theme-danger-text" data-testid="task.dates.problem">
                {t(`timeline.dates.problem.${problem}`)}
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={`${BUTTON} aria-disabled:opacity-50`}
                aria-disabled={problem !== null || undefined}
                onClick={save}
                data-testid="task.dates.save"
              >
                {t('timeline.dates.save')}
              </button>
              <button type="button" className={BUTTON} onClick={close} data-testid="task.dates.cancel">
                {t('timeline.dates.cancel')}
              </button>
            </div>
          </div>
        )}
        {pending && <PendingMark testId="task.dates.pending" />}
        {refused !== null && (
          <RefusalBox
            text={refused.text}
            reason={refused.refused.reason}
            onDismiss={() => {
              dismiss();
              button.current?.focus();
            }}
            testId="task.dates.refused"
          />
        )}
      </div>
      <LiveRegion text={said.text} round={said.round} testId="task.dates.live" />
    </DetailItem>
  );
}
