// The ticket fields of a task on the task page (E-41, ADR-107 section 7): status (a choice for writers: todo,
// inProgress, completed – completed closes the task, todo/inProgress reopen a closed one; `PUT /v1/tasks/{task}/fields`),
// urgency, person, topic, GitHub organisation and repository and the description (sealed in `task.meta`). "Edit" opens
// the ticket form (`TicketForm.tsx`): the hub fields that changed go to `PUT …/fields` (a new topic only after the
// task's unique texts were checked against it, `checkMove`, before anything is written), changed sealed fields as a new
// `task.meta` with the full set – over the task's own current sealed fields, read first (`editMeta`: a field left as
// the form showed it when it opened keeps its current value; nothing is written while they are unknown or locked). A
// task without a main session (a captured task) offers "Start agent": its first prompt, preset with the title, a blank
// line and the description, editable. Below the fields the custom fields (`TaskCustomFields.tsx`) and the links
// (`TaskLinks.tsx`) of ADR-455. The panel is the card "About this task" of the tab "Details" (the DFX Work design), its
// one place on the task page; the task's labels are the card "Labels" beside it (`TaskLabels.tsx`).
import { type ReactNode, useCallback, useEffect, useId, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import type { Store } from '../../../core/store/store';
import { checkMove } from '../../../core/tasks/fields';
import { PROMPT_MAX, sendErrorCode } from '../../../core/tasks/send';
import {
  changedFields,
  editMeta,
  EMPTY_META,
  keepUnchanged,
  metaBody,
  metaChanged,
  putFields,
  selectMeta,
  startAgent,
  startPrompt,
  STATUSES,
  type TaskStatus,
  type TicketMeta,
  taskAssignee,
  taskStatus,
  taskTopic,
  taskUrgency,
} from '../../../core/tasks/tickets';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { taskAction } from '../../../core/tasks/details';
import { useStore } from '../../hooks/useStore';
import { Info, InfoRow } from '../../calm/Info';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { Card } from '../../calm/Card';
import { useAppEnv } from '../../shell/context';
import type { Directory } from '../../../core/tasks/directory';
import { KeyedText, useKeyScope } from '../../work/KeyText';
import { useWorkOn } from '../../work/hooks';
import { StatusButton } from './work/StatusButton';
import { valueError } from '../tasks/fieldkit';
import { topicLabel, useTopics } from '../tasks/tickets';
import { FACT_GRID } from './work/DetailColumn';
import { TicketForm, type TicketValues } from '../tasks/TicketForm';
import { TaskCustomFields } from './TaskCustomFields';
import { TaskLinks } from './TaskLinks';
import '../../../core/i18n/lazy/tickets';
import { BUTTON, CARD_BODY, FACT_LABEL, FACT_VALUE, PRIMARY, QUIET } from './look';

/**
 * The open forms of the panel per task – the edit form's values, the "Start agent" prompt – kept while the panel is
 * remounted: it stands on the tab "Details" (06-web.md section 5.2b), so a switch to another tab and back must not
 * drop what a writer typed. Per store generation: after a sign-out nothing is found.
 */
const drafts = new Map<string, unknown>();

/** A state of `key` (null: no draft) that survives a remount of the panel (above). */
export function useDraft<T>(store: Store, key: string): [T | null, (next: T | null) => void] {
  const id = `${store.generation} ${key}`;
  const [value, setValue] = useState<T | null>(() => (drafts.get(id) as T | undefined) ?? null);
  const set = useCallback(
    (next: T | null) => {
      if (next === null) drafts.delete(id);
      else drafts.set(id, next);
      setValue(next);
    },
    [id],
  );
  return [value, set];
}

/** One field of the panel: its label and value. */
function Field({
  label,
  value,
  testId,
  mono = false,
}: {
  readonly label: string;
  readonly value: string;
  readonly testId: string;
  /** An ID or a count: the monospace of the design. */
  readonly mono?: boolean;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <dt className={FACT_LABEL}>{label}</dt>
      <dd className={mono ? `font-mono ${FACT_VALUE}` : FACT_VALUE} data-testid={testId}>
        {value}
      </dd>
    </div>
  );
}

export function TaskFields({
  row,
  writer,
  directory,
  content,
  facts,
}: {
  readonly row: TaskRow;
  readonly writer: boolean;
  readonly directory: Directory;
  /**
   * The panel as the content of the tab "Details" in two columns (work management, WM-08; `work/WorkDetails.tsx`):
   * the status, the person, the topic and GitHub stand in the detail column instead, and this node - the children of
   * the task - follows the description. Absent: the panel as before.
   */
  readonly content?: ReactNode;
  /** The facts grid of the tab in two columns (`work/DetailColumn.tsx`), in place of the base facts. */
  readonly facts?: ReactNode;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const statusId = useId();
  // work management on: the status is the status button with the hub's moves (ADR-906 section 1; WM-08)
  const work = useWorkOn();
  const columns = content !== undefined;
  const topics = useTopics(row.org_id);
  const { wg_id: wg, task_id: taskId } = row;
  const select = useMemo(() => selectMeta(wg, taskId), [wg, taskId]);
  const meta = useStore(select, app.store) ?? EMPTY_META;
  const [editing, setEditing] = useDraft<TicketValues>(app.store, `${taskId} edit`);
  // the sealed fields as the form showed them when it opened
  const [shown, setShown] = useDraft<TicketMeta>(app.store, `${taskId} shown`);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<{ readonly kind: 'status' | 'edit'; readonly code: string } | null>(null);
  const status = taskStatus(row);
  const assignee = taskAssignee(row);
  const topic = taskTopic(row);
  const none = t('tickets.panel.none');
  const keys = useKeyScope();
  const run = async (kind: 'status' | 'edit', action: () => Promise<unknown>) => {
    setBusy(true);
    setCode(null);
    try {
      await action();
      return true;
    } catch (failure) {
      setCode({ kind, code: sendErrorCode(failure) });
      return false;
    } finally {
      setBusy(false);
    }
  };
  const changeStatus = (next: TaskStatus) => void run('status', () => putFields(app.tasks, row, { status: next }));
  const save = async (values: TicketValues) => {
    const done = await run('edit', async () => {
      const sealed = metaBody(values);
      const fields = changedFields(row, {
        status,
        urgency: values.urgency,
        assignee_id: values.assignee === '' ? null : values.assignee,
        topic_id: values.topic === '' ? null : values.topic,
      });
      // the sealed fields: the task's own current ones are read first; a field left as the form showed it keeps its
      // current value (the form may have opened before the fields were read), a changed one is written
      // set together with `editing` (open)
      const before = shown!;
      // a task moved keeps its values: each unique text is checked against the target topic before anything is written
      if (fields.topic_id !== undefined) await checkMove(app.tasks, row, fields.topic_id);
      if (metaChanged(sealed, before)) {
        await editMeta(app.tasks, row, (current) => keepUnchanged(current, before, values));
      }
      await putFields(app.tasks, row, fields);
    });
    if (done) close();
  };
  const close = () => {
    setEditing(null);
    setShown(null);
  };
  const open = () => {
    setShown(meta);
    setEditing({
      title: meta.title,
      description: meta.description,
      assignee: assignee ?? '',
      topic: topic ?? '',
      githubOrg: meta.github_org,
      githubRepo: meta.github_repo,
      urgency: taskUrgency(row),
    });
  };
  // "Edit fields" of the task menu (`TaskScreen.tsx`): the tab's address asks to open the form once (`?open=fields`)
  const [params, setParams] = useSearchParams();
  const asked = writer && params.get('open') === 'fields';
  useEffect(() => {
    if (!asked) return;
    if (editing === null) open();
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        next.delete('open');
        return next;
      },
      { replace: true },
    );
    // only the request of the address opens the form
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asked]);
  return (
    <Card
      title={t('task.details.heading')}
      titleId={`${statusId}-heading`}
      headBelow={16}
      testId="task.fields"
      tools={
        writer && editing === null ? (
          <button type="button" className={QUIET} onClick={open} disabled={busy} data-testid="task.fields.edit">
            {t('tickets.panel.edit')}
          </button>
        ) : undefined
      }
    >
      <div className={CARD_BODY}>
        {editing === null ? (
          // the card "About this task" of the design: the description, then the facts grid (four facts side by side in
          // the wide left column) - Number, Workgroup, Person, the repository, Topic, Urgency and the ticket status
          <>
            {/* work management on: a key in the description is a link to its task (ADR-906 section 2; WM-06) */}
            <p
              className={`whitespace-pre-wrap text-sm [overflow-wrap:anywhere] ${
                meta.description === '' ? 'text-gray-500' : 'text-gray-900'
              }`}
              aria-label={t('tickets.field.description')}
              data-testid="task.fields.description"
            >
              {meta.description === '' ? (
                t('task.details.description.none')
              ) : keys === null ? (
                meta.description
              ) : (
                <KeyedText text={meta.description} scope={keys} />
              )}
            </p>
            {columns ? (
              facts
            ) : (
              <dl className={FACT_GRID} data-testid="task.fields.facts">
                {row.number !== undefined && (
                  <Field label={t('task.details.number')} value={`#${row.number}`} testId="task.fields.number" mono />
                )}
                <Field
                  label={t('task.details.workgroup')}
                  value={directory.workgroups.get(row.wg_id) ?? t('names.workgroup.unknown')}
                  testId="task.fields.workgroup"
                />
                <Field
                  label={t('tickets.field.person')}
                  value={assignee === null ? t('tickets.person.none') : personName(t, directory, assignee)}
                  testId="task.fields.person"
                />
                <Field
                  label={t('tickets.field.github-org')}
                  value={meta.github_org || none}
                  testId="task.fields.github-org"
                />
                <Field
                  label={t('tickets.field.github-repo')}
                  value={meta.github_repo || none}
                  testId="task.fields.github-repo"
                />
                <Field
                  label={t('tickets.field.topic')}
                  value={topic === null ? t('tickets.topic.none') : topicLabel(t, topics, topic)}
                  testId="task.fields.topic"
                />
                <Field
                  label={t('tickets.field.urgency')}
                  value={t(`tickets.urgency.${taskUrgency(row)}`)}
                  testId="task.fields.urgency"
                />
                <div className="flex min-w-0 flex-col gap-2">
                  <dt className={FACT_LABEL}>
                    {writer && !work ? (
                      <label htmlFor={statusId}>{t('tickets.field.status')}</label>
                    ) : (
                      t('tickets.field.status')
                    )}
                  </dt>
                  <dd className={FACT_VALUE}>
                    {work ? (
                      <StatusButton row={row} writer={writer} />
                    ) : writer ? (
                      // a writer changes the status in place; a reader reads its word
                      <select
                        id={statusId}
                        className="min-h-11 rounded-[10px] border border-gray-300 bg-white px-4 text-sm text-gray-900 md:min-h-8"
                        value={status}
                        disabled={busy}
                        onChange={(event) => changeStatus(event.target.value as TaskStatus)}
                        data-testid="task.fields.status"
                      >
                        {STATUSES.map((value) => (
                          <option key={value} value={value}>
                            {t(`tickets.status.${value}`)}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <span data-testid="task.fields.status.word" data-status={status}>
                        {t(`tickets.status.${status}`)}
                      </span>
                    )}
                  </dd>
                </div>
              </dl>
            )}
            {code?.kind === 'status' && (
              <p
                className="text-sm text-red-800"
                role="alert"
                data-testid="task.fields.status.error"
                data-code={code.code}
              >
                {t('tickets.panel.status.failed', { reason: error(code.code).title })}
              </p>
            )}
          </>
        ) : (
          <form
            className="flex flex-col gap-4"
            onSubmit={(event) => {
              event.preventDefault();
              void save(editing);
            }}
            data-testid="task.fields.form"
          >
            <TicketForm
              org={row.org_id}
              wgs={[row.wg_id]}
              values={editing}
              onChange={setEditing}
              disabled={busy}
              prefix="task.fields.form"
            />
            <div className="flex flex-wrap gap-2">
              <button
                type="submit"
                className={PRIMARY}
                disabled={busy || editing.title.trim() === ''}
                data-testid="task.fields.save"
              >
                {t('tickets.panel.save')}
              </button>
              <button
                type="button"
                className={BUTTON}
                disabled={busy}
                onClick={() => {
                  close();
                  setCode(null);
                }}
                data-testid="task.fields.cancel"
              >
                {t('tickets.panel.cancel')}
              </button>
            </div>
          </form>
        )}
        {code?.kind === 'edit' && (
          <p className="text-sm text-red-800" role="alert" data-testid="task.fields.error" data-code={code.code}>
            {valueError(t, (failed) => error(failed).title, code.code, {
              invalid: 'tickets.capture.invalid',
              failed: 'tickets.panel.failed',
            })}
          </p>
        )}
        {/* the tab in two columns: the children of the task follow its description (WM-08) */}
        {content}
        {/* kept per task and topic: a new topic (or task) starts with no draft, editor or dialog of the old one */}
        <TaskCustomFields key={`${row.task_id}|${row.topic_id ?? ''}`} row={row} writer={writer} />
        <TaskLinks key={row.task_id} row={row} writer={writer} />
        {/* the hub's `start_agent` (an open task without a main session; contracts/changes/TASK-SESSION-FACTS.md) */}
        {taskAction(row, 'start_agent') && (
          <StartAgent row={row} writer={writer} title={meta.title} description={meta.description} />
        )}
      </div>
    </Card>
  );
}

/** "Start agent" of a task without a main session (module comment). */
export function StartAgent({
  row,
  writer,
  title,
  description,
}: {
  readonly row: TaskRow;
  readonly writer: boolean;
  readonly title: string;
  readonly description: string;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const [text, setText] = useDraft<string>(app.store, `${row.task_id} start`);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const start = async (prompt: string) => {
    setBusy(true);
    setCode(null);
    try {
      await startAgent(app.tasks, row, prompt);
      setText(null);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex flex-col gap-2 border-t border-gray-200 pt-4" data-testid="task.start">
      <p className="text-sm text-gray-700">{t('tickets.start.none')}</p>
      {writer && text === null && (
        <button
          type="button"
          className={`${PRIMARY} self-start`}
          onClick={() => setText(startPrompt({ title, description }))}
          data-testid="task.start.open"
        >
          {t('tickets.start.open')}
        </button>
      )}
      {text !== null && (
        <form
          className="flex flex-col gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void start(text);
          }}
        >
          <InfoRow
            info={
              <Info topic={t('tickets.start.prompt')} testId="task.start.info">
                {t('tickets.start.prompt.info')}
              </Info>
            }
          >
            <label htmlFor={id} className="text-sm font-medium">
              {t('tickets.start.prompt')}
            </label>
          </InfoRow>
          <textarea
            id={id}
            className="min-h-28 w-full rounded-[10px] border border-gray-300 bg-white p-4 text-sm text-gray-900"
            value={text}
            maxLength={PROMPT_MAX}
            disabled={busy}
            onChange={(event) => setText(event.target.value)}
            data-testid="task.start.prompt"
          />
          <div className="flex flex-wrap gap-2">
            <button
              type="submit"
              className={PRIMARY}
              disabled={busy || text.trim() === ''}
              data-testid="task.start.submit"
            >
              {t('tickets.start.submit')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => setText(null)}
              data-testid="task.start.cancel"
            >
              {t('tickets.start.cancel')}
            </button>
          </div>
        </form>
      )}
      {code !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="task.start.error" data-code={code}>
          {t('tickets.start.failed', { reason: error(code).title })}
        </p>
      )}
    </div>
  );
}
