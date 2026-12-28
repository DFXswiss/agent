// The custom fields of a task on the task page (ADR-455 sections 2 and 3), inside the fields panel
// (`TaskFields.tsx`):
// - the fields of the task's topic, each with its value and "Edit" for writers (a new `task.fields` with the full set);
//   an archived field shows only where the task holds a value; a value whose field or option is archived, or that no
//   longer fits the definition, is shown with a hint and kept until someone changes it;
// - a unique text field: before a value is written every task of the topic in the readable workgroups is scanned
//   (`checkUnique`); a value another task holds is refused, as is any value when the scan could not finish. A value two
//   tasks hold already (a race) shows "not unique" from the tasks of the topic the browser holds (no scan when the page
//   opens); "Check uniqueness" scans the whole topic on request and says what it found;
// - an archived field takes no new value; "Clear" removes the value it holds;
// - the values of fields the topic does not define (the task moved to another topic) under "Fields of another topic";
// - ten lines in all; with more "Show all" leads to the list page `/o/:org/t/:task/fields` (`CustomFieldsScreen.tsx`);
// - "Fields of this topic" opens the definitions (`FieldsDialog.tsx`), any member;
// The task's labels are the card "Labels" of the tab "Details" (`TaskLabels.tsx`). The values are the task's own newest `task.fields`, read from the hub (`useTaskFieldSet`): until it is
// read the section says "Loading", a failed read says why, and nothing can be changed while the set is unknown.
import { useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { readableWorkgroups } from '../../../core/tasks/overview';
import {
  type FieldDef,
  type FieldValue,
  checkUnique,
  editTaskFields,
  EMPTY_SET,
  findHolders,
  inputValue,
  selectNotUnique,
  type TopicScope,
  withValue,
} from '../../../core/tasks/fields';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useStore } from '../../hooks/useStore';
import { sendErrorCode } from '../../../core/tasks/send';
import { taskTopic } from '../../../core/tasks/tickets';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useOrgView } from '../tasks/hooks';
import {
  FieldInput,
  FieldLabel,
  type RawValue,
  rawOf,
  useDefsByTopic,
  useTaskFieldSet,
  valueError,
  valueHints,
  valueText,
} from '../tasks/fieldkit';
import { FieldsDialog } from '../tasks/FieldsDialog';
import { topicLabel, useTopics } from '../tasks/tickets';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tickets';

import { BUTTON, FACT_LABEL, FACT_VALUE, FACTS, LINK, PRIMARY, QUIET } from './look';

/** The workgroups of the task's organization the user reads (the scope of the uniqueness check). */
function useReadable(org: string): readonly string[] {
  const { state, userId } = useOrgView(org);
  return useMemo(() => (state === null || userId === null ? [] : readableWorkgroups(state, userId)), [state, userId]);
}

/** What the explicit "Check uniqueness" found: another task holds the value, none does, or not every task was read. */
type Checked = 'duplicate' | 'unique' | 'unchecked';

/**
 * "Not unique" of the task's unique value without a scan: from the tasks of the topic already in the store
 * (`selectNotUnique`, the loaded rows). The topic-wide scan runs only when the user asks – "Check uniqueness"
 * (`check`, `findHolders` over every task of the topic in the readable workgroups) – or writes a value (`checkUnique`).
 */
function useDuplicate(row: TaskRow, topic: string, def: FieldDef, value: FieldValue | undefined) {
  const { app } = useAppEnv();
  const wgs = useReadable(row.org_id);
  const text = def.unique === true && typeof value === 'string' ? value : null;
  const scopes = useMemo((): TopicScope[] => [{ org: row.org_id, topic }], [row.org_id, topic]);
  const loaded = useStore(
    useMemo(() => selectNotUnique(scopes), [scopes]),
    app.store,
  );
  // the result of a check belongs to the value it checked
  const key = JSON.stringify([topic, def.id, text]);
  const [checked, setChecked] = useState<{ readonly key: string; readonly found: Checked } | null>(null);
  const [checking, setChecking] = useState(false);
  const found = checked?.key === key ? checked.found : null;
  const check = async () => {
    setChecking(true);
    // `findHolders` never rejects: a list or a page that cannot be read leaves the check incomplete ("unchecked")
    try {
      const holders = await findHolders(app.tasks, {
        wgs,
        topic,
        field: def.id,
        value: text!,
        task: row.task_id,
      });
      setChecked({
        key,
        found: holders.tasks.length > 0 ? 'duplicate' : holders.complete ? 'unique' : 'unchecked',
      });
    } finally {
      setChecking(false);
    }
  };
  return {
    duplicate: text !== null && (found === 'duplicate' || loaded.found.get(def.id)?.has(row.task_id) === true),
    /** The check can run: a unique value and readable workgroups. */
    checkable: text !== null && wgs.length > 0,
    checking,
    found,
    check,
  };
}

function FieldLine({
  row,
  topic,
  def,
  value,
  writer,
  onSave,
}: {
  readonly row: TaskRow;
  /** The task's topic (a field line exists only for the fields of a topic). */
  readonly topic: string;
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
  const unique = useDuplicate(row, topic, def, value);
  const hints = [...(value === undefined ? [] : valueHints(def, value)), ...(unique.duplicate ? ['duplicate'] : [])];
  const save = async (input: RawValue) => {
    setBusy(true);
    setCode(null);
    try {
      const next = inputValue(def, input, value);
      if (def.unique === true && typeof next === 'string') {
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
    <div className="flex min-w-0 flex-col gap-2" data-testid="task.custom.field" data-field={def.id}>
      <dt className={FACT_LABEL}>
        {def.archived === true ? t('ticketing.field.archived', { name: def.name }) : def.name}
      </dt>
      {raw === null ? (
        <dd className="flex min-w-0 flex-wrap items-center gap-2">
          <span className={FACT_VALUE} data-testid="task.custom.value">
            {value === undefined ? t('ticketing.value.none') : valueText(t, def, value)}
          </span>
          {hints.map((hint) => (
            <span key={hint} className="text-xs text-amber-800" data-testid="task.custom.hint" data-hint={hint}>
              {t(`ticketing.hint.${hint}`)}
            </span>
          ))}
          {writer && def.archived !== true && (
            <button
              type="button"
              className={QUIET}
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
          {/* the topic-wide check of a unique value, only on request */}
          {unique.checkable && (
            <button
              type="button"
              className={QUIET}
              disabled={unique.checking}
              onClick={() => void unique.check()}
              // the name holds the visible text (WCAG 2.5.3); while checking, the visible text alone
              aria-label={unique.checking ? undefined : t('ticketing.value.check-named', { name: def.name })}
              data-testid="task.custom.check"
            >
              {t(unique.checking ? 'ticketing.value.checking' : 'ticketing.value.check')}
            </button>
          )}
          {unique.found === 'unique' && (
            <span className="text-xs text-gray-700" role="status" data-testid="task.custom.checked">
              {t('ticketing.value.unique')}
            </span>
          )}
          {unique.found === 'unchecked' && (
            <span className="text-xs text-red-800" role="status" data-testid="task.custom.checked">
              {t('ticketing.value.check-failed')}
            </span>
          )}
          {/* an archived field takes no new value, but the one it holds can be cleared */}
          {writer && def.archived === true && value !== undefined && (
            <button
              type="button"
              className={QUIET}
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
            <FieldLabel multi={def.type === 'multi'} id={id} className="sr-only">
              {def.name}
            </FieldLabel>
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
      {/* a group of a <dl> holds only <dt> and <dd>: the refusal is a description of the field as well */}
      {code !== null && (
        <dd>
          <p className="text-sm text-red-800" role="alert" data-testid="task.custom.error" data-code={code}>
            {valueError(t, (failed) => error(failed).title, code)}
          </p>
        </dd>
      )}
    </div>
  );
}

/** One line of the custom fields: a field of the task's topic, or the value of a field the topic does not define
 *  (`def` names the topic's field that does, null when none is known). */
export type CustomLine =
  | { readonly own: true; readonly field: string; readonly def: FieldDef; readonly value: FieldValue | undefined }
  | { readonly own: false; readonly field: string; readonly def: FieldDef | null; readonly value: FieldValue };

/** The custom fields of `row` in their order - those of its topic, then the values of others - and how their read
 *  stands: the task's own newest set, read from the hub; until it is known nothing is shown as its values or changed. */
export function useCustomLines(row: TaskRow) {
  const topic = taskTopic(row);
  const byTopic = useDefsByTopic(row.org_id);
  const read = useTaskFieldSet(row);
  const set = read.set ?? EMPTY_SET;
  const known = read.set !== null;
  // the newest values are sealed with a key this browser does not hold: shown as locked, not changed here
  const locked = read.code === 'fields_locked';
  const defs = topic === null ? [] : (byTopic.get(topic) ?? []);
  const own = new Set(defs.map((def) => def.id));
  const shown = defs
    .filter((def) => def.archived !== true || set.values[def.id] !== undefined)
    .map((def): CustomLine => ({ own: true, field: def.id, def, value: set.values[def.id] }));
  // a value of a field the topic does not define: named by the topic that defines it, if any
  const elsewhere = Object.entries(set.values).flatMap(([field, value]): readonly CustomLine[] => {
    if (own.has(field)) return [];
    const def = [...byTopic.values()].flat().find((item) => item.id === field) ?? null;
    return [{ own: false, field, value, def }];
  });
  return {
    topic,
    /** Every line; the fields of the topic only once the values are known. */
    lines: known ? [...shown, ...elsewhere] : elsewhere,
    known,
    locked,
    /** Why the read failed, null while it runs, once it is known and while it is locked. */
    code: known || locked ? null : read.code,
  };
}

/** One line of the custom fields as a group of a `<dl>`. */
export function CustomFieldLine({
  row,
  line,
  writer,
}: {
  readonly row: TaskRow;
  readonly line: CustomLine;
  readonly writer: boolean;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  if (line.own)
    return (
      <FieldLine
        row={row}
        topic={taskTopic(row)!}
        def={line.def}
        value={line.value}
        writer={writer}
        onSave={async (value) => {
          await editTaskFields(app.tasks, row, (current) => withValue(current, line.def.id, value));
        }}
      />
    );
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="task.custom.other" data-field={line.field}>
      <dt className={FACT_LABEL}>{line.def?.name ?? t('ticketing.field.unknown')}</dt>
      <dd className={FACT_VALUE}>{valueText(t, line.def, line.value)}</dd>
    </div>
  );
}

export function TaskCustomFields({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { t, error } = useI18n();
  const id = useId();
  const org = row.org_id;
  const topics = useTopics(org);
  const { topic, lines, known, locked, code } = useCustomLines(row);
  const [dialog, setDialog] = useState<'fields' | null>(null);
  // ten lines in all, those of the topic first; every one is on the list page
  const first = lines.slice(0, OVERVIEW_LIMIT);
  const shown = first.filter((line) => line.own);
  const elsewhere = first.filter((line) => !line.own);
  return (
    <div className="flex min-w-0 flex-col gap-4 border-t border-gray-200 pt-4" data-testid="task.custom">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={`${id}-fields`} className="text-base font-semibold text-gray-900">
          {t('ticketing.custom.heading')}
        </h3>
        {topic !== null && dialog === null && (
          <button type="button" className={QUIET} onClick={() => setDialog('fields')} data-testid="task.custom.define">
            {t('ticketing.custom.define')}
          </button>
        )}
      </div>
      {dialog === 'fields' && topic !== null && (
        <FieldsDialog
          key={`${org}|${topic}`}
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
      {!known && !locked && code === null && (
        <p className="text-sm text-gray-700" role="status" data-testid="task.custom.loading">
          {t('ticketing.custom.loading')}
        </p>
      )}
      {code !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="task.custom.failed" data-code={code}>
          {t('ticketing.custom.failed', { reason: error(code).title })}
        </p>
      )}
      {known && lines.length === 0 && (
        <p className="text-sm text-gray-700" data-testid="task.custom.empty">
          {topic === null ? t('ticketing.custom.no-topic') : t('ticketing.custom.none')}
        </p>
      )}
      {shown.length > 0 && (
        <dl className={FACTS} aria-labelledby={`${id}-fields`}>
          {shown.map((line) => (
            <CustomFieldLine key={line.field} row={row} line={line} writer={writer} />
          ))}
        </dl>
      )}
      {elsewhere.length > 0 && (
        <div className="flex flex-col gap-1" data-testid="task.custom.elsewhere">
          <h4 className="text-sm font-semibold text-gray-900">{t('ticketing.custom.elsewhere')}</h4>
          <dl className={FACTS}>
            {elsewhere.map((line) => (
              <CustomFieldLine key={line.field} row={row} line={line} writer={writer} />
            ))}
          </dl>
        </div>
      )}
      {lines.length > OVERVIEW_LIMIT && (
        // the values are sealed: the hub cannot count them, so the link names no number
        <Link
          className={`${LINK} self-start text-sm`}
          to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(row.task_id)}/fields`}
          data-testid="task.custom.show-all"
        >
          {t('ticketing.custom.show-all')}
        </Link>
      )}
    </div>
  );
}
