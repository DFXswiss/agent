// The custom fields and labels of a task on the task page (ADR-455 sections 2 and 3), inside the fields panel
// (`TaskFields.tsx`):
// - the fields of the task's topic, each with its value and "Edit" for writers (a new `task.fields` with the full set);
//   an archived field shows only where the task holds a value; a value whose field or option is archived, or that no
//   longer fits the definition, is shown with a hint and kept until someone changes it;
// - a unique text field: before a value is written every task of the topic in the readable workgroups is scanned
//   (`checkUnique`); a value another task holds is refused, as is any value when the scan could not finish, and a value
//   two tasks hold already (a race) shows "not unique";
// - an archived field takes no new value; "Clear" removes the value it holds;
// - the values of fields the topic does not define (the task moved to another topic) under "Fields of another topic";
// - "Fields of this topic" opens the definitions (`FieldsDialog.tsx`), any member;
// - the labels as chips, "Edit labels" for writers and "Manage labels" (`LabelsDialog.tsx`).
// The values and labels are the task's own newest `task.fields`, read from the hub (`useTaskFieldSet`): until it is
// read the section says "Loading", a failed read says why, and nothing can be changed while the set is unknown.
import { useEffect, useId, useMemo, useState } from 'react';
import { readableWorkgroups } from '../../../core/tasks/overview';
import {
  type FieldDef,
  type FieldValue,
  checkUnique,
  editTaskFields,
  EMPTY_SET,
  findHolders,
  inputValue,
  withLabels,
  withValue,
} from '../../../core/tasks/fields';
import { sendErrorCode } from '../../../core/tasks/send';
import { taskTopic } from '../../../core/tasks/tickets';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useOrgView } from '../tasks/hooks';
import {
  FieldInput,
  LabelChips,
  type RawValue,
  rawOf,
  useDefsByTopic,
  useLabels,
  useTaskFieldSet,
  valueError,
  valueHints,
  valueText,
} from '../tasks/fieldkit';
import { FieldsDialog } from '../tasks/FieldsDialog';
import { LabelPicker, LabelsDialog } from '../tasks/LabelsDialog';
import { topicLabel, useTopics } from '../tasks/tickets';
import '../../../core/i18n/lazy/ticketing';

const BUTTON = 'min-h-11 rounded border border-gray-300 px-3 text-sm disabled:opacity-50';
const PRIMARY = 'min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50';

/** The workgroups of the task's organization the user reads (the scope of the uniqueness check). */
function useReadable(org: string): readonly string[] {
  const { state, userId } = useOrgView(org);
  return useMemo(() => (state === null || userId === null ? [] : readableWorkgroups(state, userId)), [state, userId]);
}

/** Whether another task of the topic holds the task's unique value already (null while unknown or not unique). */
function useDuplicate(row: TaskRow, def: FieldDef, value: FieldValue | undefined): boolean {
  const { app } = useAppEnv();
  const wgs = useReadable(row.org_id);
  const topic = taskTopic(row);
  const [found, setFound] = useState<string | null>(null);
  const text = typeof value === 'string' ? value : null;
  const key = JSON.stringify([wgs, topic, def.id, text]);
  useEffect(() => {
    if (def.unique !== true || text === null || topic === null || wgs.length === 0) return;
    let live = true;
    findHolders(app.tasks, { wgs, topic, field: def.id, value: text, task: row.task_id })
      .then((holders) => {
        if (live && holders.tasks.length > 0) setFound(key);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [app, wgs, topic, def.id, def.unique, text, row.task_id, key]);
  return found === key;
}

function FieldLine({
  row,
  def,
  value,
  writer,
  onSave,
}: {
  readonly row: TaskRow;
  readonly def: FieldDef;
  readonly value: FieldValue | undefined;
  readonly writer: boolean;
  readonly onSave: (value: FieldValue | null) => Promise<void>;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const wgs = useReadable(row.org_id);
  const [raw, setRaw] = useState<RawValue | null>(null);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const duplicate = useDuplicate(row, def, value);
  const hints = [...(value === undefined ? [] : valueHints(def, value)), ...(duplicate ? ['duplicate'] : [])];
  const save = async (input: RawValue) => {
    setBusy(true);
    setCode(null);
    try {
      const next = inputValue(def, input, value);
      const topic = taskTopic(row);
      if (def.unique === true && typeof next === 'string' && topic !== null) {
        await checkUnique(app.tasks, { wgs, topic, field: def.id, value: next, task: row.task_id });
      }
      await onSave(next);
      setRaw(null);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex flex-col gap-1" data-testid="task.custom.field" data-field={def.id}>
      <dt className="text-xs text-gray-600">
        {def.archived === true ? t('ticketing.field.archived', { name: def.name }) : def.name}
      </dt>
      {raw === null ? (
        <dd className="flex flex-wrap items-center gap-2">
          <span className="break-words" data-testid="task.custom.value">
            {value === undefined ? t('ticketing.value.none') : valueText(t, def, value)}
          </span>
          {hints.map((hint) => (
            <span
              key={hint}
              className="rounded bg-amber-100 px-2 text-xs text-amber-900"
              data-testid="task.custom.hint"
              data-hint={hint}
            >
              {t(`ticketing.hint.${hint}`)}
            </span>
          ))}
          {writer && def.archived !== true && (
            <button
              type="button"
              className={BUTTON}
              onClick={() => {
                setRaw(rawOf(def, value));
                setCode(null);
              }}
              aria-label={t('ticketing.value.edit-named', { name: def.name })}
              data-testid="task.custom.edit"
            >
              {t('ticketing.value.edit')}
            </button>
          )}
          {/* an archived field takes no new value, but the one it holds can be cleared */}
          {writer && def.archived === true && value !== undefined && (
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => void save('')}
              aria-label={t('ticketing.value.clear-named', { name: def.name })}
              data-testid="task.custom.clear"
            >
              {t('ticketing.value.clear')}
            </button>
          )}
        </dd>
      ) : (
        <dd>
          <form
            className="flex flex-col gap-2"
            // the field's own check says why a value does not fit (the browser's would block silently)
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              void save(raw);
            }}
          >
            <label htmlFor={id} className="sr-only">
              {def.name}
            </label>
            <FieldInput
              def={def}
              value={raw}
              held={value}
              onChange={setRaw}
              disabled={busy}
              id={id}
              testId="task.custom.input"
            />
            <div className="flex flex-wrap gap-2">
              <button type="submit" className={PRIMARY} disabled={busy} data-testid="task.custom.save">
                {t('ticketing.value.save')}
              </button>
              <button
                type="button"
                className={BUTTON}
                disabled={busy}
                onClick={() => setRaw(null)}
                data-testid="task.custom.cancel"
              >
                {t('ticketing.value.cancel')}
              </button>
            </div>
          </form>
        </dd>
      )}
      {code !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="task.custom.error" data-code={code}>
          {valueError(t, (failed) => error(failed).title, code)}
        </p>
      )}
    </div>
  );
}

export function TaskCustomFields({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const org = row.org_id;
  const topic = taskTopic(row);
  const topics = useTopics(org);
  const byTopic = useDefsByTopic(org);
  const labels = useLabels(org);
  // the task's own newest set, read from the hub; until it is known nothing is shown as its values or changed
  const read = useTaskFieldSet(row);
  const set = read.set ?? EMPTY_SET;
  const known = read.set !== null;
  // the newest values are sealed with a key this browser does not hold: shown as locked, not changed here
  const locked = read.code === 'fields_locked';
  const loading = !known && read.code === null;
  const failed = !known && read.code !== null && !locked;
  const [dialog, setDialog] = useState<'fields' | 'labels' | null>(null);
  const [picking, setPicking] = useState<readonly string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const defs = topic === null ? [] : (byTopic.get(topic) ?? []);
  const shown = defs.filter((def) => def.archived !== true || set.values[def.id] !== undefined);
  const own = new Set(defs.map((def) => def.id));
  // a value of a field the topic does not define: named by the topic that defines it, if any
  const elsewhere = Object.entries(set.values).flatMap(([field, value]) => {
    if (own.has(field)) return [];
    const def = [...byTopic.values()].flat().find((item) => item.id === field) ?? null;
    return [{ field, value, def }];
  });
  const saveLabels = async (next: readonly string[]) => {
    setBusy(true);
    setCode(null);
    try {
      await editTaskFields(app.tasks, row, (current) => withLabels(current, next));
      setPicking(null);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex flex-col gap-3 border-t border-gray-200 pt-3" data-testid="task.custom">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={`${id}-fields`} className="text-sm font-semibold">
          {t('ticketing.custom.heading')}
        </h3>
        {topic !== null && dialog === null && (
          <button type="button" className={BUTTON} onClick={() => setDialog('fields')} data-testid="task.custom.define">
            {t('ticketing.custom.define')}
          </button>
        )}
      </div>
      {dialog === 'fields' && topic !== null && (
        <FieldsDialog
          org={org}
          topic={topic}
          topicName={topicLabel(t, topics, topic)}
          onClose={() => setDialog(null)}
        />
      )}
      {locked && (
        <p className="text-sm text-amber-900" role="status" data-testid="task.custom.locked">
          {t('ticketing.custom.locked')}
        </p>
      )}
      {loading && (
        <p className="text-sm text-gray-700" role="status" data-testid="task.custom.loading">
          {t('ticketing.custom.loading')}
        </p>
      )}
      {failed && (
        <p className="text-sm text-red-800" role="alert" data-testid="task.custom.failed" data-code={read.code}>
          {t('ticketing.custom.failed', { reason: error(read.code!).title })}
        </p>
      )}
      {known && shown.length === 0 && elsewhere.length === 0 && (
        <p className="text-sm text-gray-700" data-testid="task.custom.empty">
          {topic === null ? t('ticketing.custom.no-topic') : t('ticketing.custom.none')}
        </p>
      )}
      {known && shown.length > 0 && (
        <dl className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2" aria-labelledby={`${id}-fields`}>
          {shown.map((def) => (
            <FieldLine
              key={def.id}
              row={row}
              def={def}
              value={set.values[def.id]}
              writer={writer}
              onSave={async (value) => {
                await editTaskFields(app.tasks, row, (current) => withValue(current, def.id, value));
              }}
            />
          ))}
        </dl>
      )}
      {elsewhere.length > 0 && (
        <div className="flex flex-col gap-1" data-testid="task.custom.elsewhere">
          <h4 className="text-xs font-semibold text-gray-700">{t('ticketing.custom.elsewhere')}</h4>
          <dl className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2">
            {elsewhere.map(({ field, value, def }) => (
              <div key={field} className="flex flex-col" data-testid="task.custom.other" data-field={field}>
                <dt className="text-xs text-gray-600">{def?.name ?? t('ticketing.field.unknown')}</dt>
                <dd className="break-words">{valueText(t, def, value)}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}
      <div className="flex flex-col gap-2" data-testid="task.labels">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold">{t('ticketing.labels.heading')}</h3>
          {known && set.labels.length === 0 && picking === null && (
            <span className="text-sm text-gray-700" data-testid="task.labels.empty">
              {t('ticketing.labels.task-none')}
            </span>
          )}
          {picking === null && <LabelChips ids={set.labels} labels={labels} testId="task.labels.chips" />}
          {/* the picker starts from the labels read from the hub, never from an unknown set */}
          {writer && known && picking === null && (
            <button
              type="button"
              className={BUTTON}
              onClick={() => {
                setPicking(set.labels);
                setCode(null);
              }}
              data-testid="task.labels.edit"
            >
              {t('ticketing.labels.edit')}
            </button>
          )}
          {dialog === null && (
            <button
              type="button"
              className={BUTTON}
              onClick={() => setDialog('labels')}
              data-testid="task.labels.manage"
            >
              {t('ticketing.labels.manage')}
            </button>
          )}
        </div>
        {picking !== null && (
          <div className="flex flex-col gap-2">
            <LabelPicker
              labels={labels}
              chosen={picking}
              onChange={setPicking}
              disabled={busy}
              testId="task.labels.picker"
            />
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={PRIMARY}
                disabled={busy}
                onClick={() => void saveLabels(picking)}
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
            </div>
          </div>
        )}
        {code !== null && (
          <p className="text-sm text-red-800" role="alert" data-testid="task.labels.error" data-code={code}>
            {code === 'request_invalid'
              ? t('ticketing.labels.too-many')
              : valueError(t, (failed) => error(failed).title, code)}
          </p>
        )}
        {dialog === 'labels' && <LabelsDialog org={org} onClose={() => setDialog(null)} />}
      </div>
    </div>
  );
}
