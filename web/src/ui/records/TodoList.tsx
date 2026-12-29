// The to-do list of one task (docs/platform/pull-request-records.md, "The to-do list of a task"), shown on the tab
// "Details" of the task (`TaskTodos`) and on the page of a pull request for each task that links it (`PullRecords`),
// only while the hub has the switch `task_todos` on.
//
// - The to-dos in the hub's order (by position, `GET /v1/tasks/{task}/todos`), each with its text as the browser opens
//   it (a text that does not open says so in words), its origin, its state in words and when it changed. On the page of
//   a pull request the to-dos that pull request left are marked ("Left by this pull request"). A review's to-do has no
//   text: it names its finding - the review run the hub names (`review_runs`), the finding's position and its class -
//   with the link to the page of its pull request, the row's one link there: its origin names the pull request without
//   a link (#2413). Only a review's to-do names a pull request (`task_todo_item_review`), and it has no text.
// - The list here is the compact overview (calm pages C3): the first ten read from the hub, then "Show all {n}" with
//   the hub's number of all of them (`total`) to the task's full list, the sub-page
//   `/o/:org/t/:task/todos` (`TodosScreen`, calm pages C4: the shared `FullListPage` with search, orders, the windowed
//   list and the hub's cursor). The task's list is the canonical view; on the page of a pull request
//   the same list is presented with the to-dos that pull request left marked, and it stands folded there below its
//   count of open to-dos, opened on request (calm pages C2: that page holds the lists of up to ten tasks). Nothing
//   loads by itself.
// - The pages and writes are held by `useTodoPages`, which keeps a read that ends after a write from overwriting it.
// - The cells of a row, the dialogs and the add form are shared with the sub-page (`TodoCells`, `TodoDialogs`,
//   `AddForm`), so both say a to-do the same way.
// - The actions follow the table of the concept for a person: a person with write access to the task's workgroup adds a
//   to-do, marks an open one done with a pull request and its head (on the page of a pull request: that pull request at
//   the head the hub keeps; on the task: the pull request the person names, whose head is read from the hub), drops
//   an open one (a person only; behind the confirmation of destructive changes, C13), and opens a done or dropped one
//   again ("Reopen", a person only, after a confirmation). A reader sees the list without controls. The hub decides
//   every right again and answers the to-do as it stored it; a refusal is said in words.
// - A session of the task marks its to-dos done through the operation of the platform, never here.
import '../../core/i18n/lazy/records';
import '../../core/i18n/lazy/merge';
import { type FormEvent, useCallback, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import { HubError } from '../../core/net/signedFetch';
import { COUNTED_MAX } from '../../core/org/pages';
import { parsePullAddress, pullLabel, type PullRef } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import {
  type Added,
  addTodo,
  dropTodo,
  finishTodo,
  readPull,
  reopenTodo,
  REVIEW_RUNNING,
  TODO_REASONS,
  todoErrorReason,
  type TodoRow,
  type Written,
} from '../../core/records/api';
import { leftBy, type TodoState } from '../../core/records/model';
import { TODO_MAX, todoValid } from '../../core/records/sealed';
import { requestErrorCode } from '../../core/requests/client';
import { CARD_FORM, FORM_FIELD, FORM_LABEL } from '../calm/Card';
import { Disclosure } from '../calm/Disclosure';
import { Info, InfoField } from '../calm/Info';
import { Overview, OVERVIEW_LIMIT } from '../calm/Overview';
import { type Column, ResponsiveTable } from '../calm/ResponsiveTable';
import type { RingKind } from '../calm/ring';
import { RowMenu } from '../calm/RowMenu';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useI18n } from '../i18n';
import { BUTTON as KIT_BUTTON, PRIMARY as KIT_PRIMARY, ActionDialog } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';
import { useTodoPages } from './useTodoPages';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
const PRIMARY = `${KIT_PRIMARY} self-start`;
const LINK = 'inline-flex min-h-11 min-w-0 items-center text-blue-800 underline [overflow-wrap:anywhere]';

/** The ring of each state of a to-do. */
const STATE_RING: Readonly<Record<TodoState, RingKind>> = { open: 'wait', done: 'done', dropped: 'cancel' };

/** The pull request of the page a to-do list stands on, with the head the hub keeps for it (null: not known). */
export interface PagePull {
  readonly ref: PullRef;
  readonly headSha: string | null;
}

/** The address of the full to-do list of a task (the sub-page, `TodosScreen`). */
export const todosPath = (org: string, task: string): string =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}/todos`;

/** The actions of a writer on a row: done and drop on an open to-do, reopen on a done or dropped one. */
export type TodoAction = 'done' | 'drop' | 'reopen';

/** An action a writer chose on a row: the dialog it opens. */
export type Acting = { readonly kind: TodoAction; readonly row: TodoRow } | null;

/** What a row needs besides its to-do. */
export interface TodoItem {
  readonly row: TodoRow;
  readonly left: boolean;
  readonly writer: boolean;
  readonly act: (kind: TodoAction, row: TodoRow) => void;
}

type Item = TodoItem;

export const todoKey = (item: Item): string => item.row.todo.id;
export const todoAttributes = (item: Item) => ({
  'data-testid': 'todos.row',
  'data-todo': item.row.todo.id,
  'data-state': item.row.todo.state,
  'data-left': String(item.left),
});

/** The words of a refused write: a reason of the hub with words of its own, else the error catalog's title. */
function useWriteError(): (code: string) => string {
  const { t, error } = useI18n();
  return (code) => {
    if (code === REVIEW_RUNNING) return t('task.review_running');
    return (TODO_REASONS as readonly string[]).includes(code) ? t(`records.reason.${code}`) : error(code).title;
  };
}

type Translate = ReturnType<typeof useI18n>['t'];

/** The words of a review's to-do, which has no text of its own (#2413): its review run (when the hub named it), the
 *  position of its finding and its class - only a task to-do opens a to-do. */
function findingWords(t: Translate, row: TodoRow): string {
  const facts = { position: row.todo.finding_position ?? '', class: t('records.class.task_todo') };
  return row.run === undefined
    ? t('records.todo.finding.no_run', facts)
    : t('records.todo.finding', { ...facts, run: row.run });
}

/** How a row names its to-do in a menu or dialog: its text, a review's finding, else that it does not open. */
export function todoName(t: Translate, row: TodoRow): string {
  if (row.text !== null) return row.text;
  return row.todo.origin === 'review' ? findingWords(t, row) : t('records.todo.sealed');
}

/** Runs a write and turns a refusal with a reason into the hub's refusal named by that reason (`useWriteError`): a
 *  `HubError`, which the add form (`requestErrorCode`) and the dialogs (`ActionDialog`, `actionErrorCode`) both read
 *  by its code. */
async function withReason<T>(write: () => Promise<T>): Promise<T> {
  try {
    return await write();
  } catch (caught) {
    const reason = todoErrorReason(caught);
    if (reason === null || !(caught instanceof HubError)) throw caught;
    throw new HubError(reason, caught.status, caught.detail, caught.retryAfter);
  }
}

/** Whether a row shows a review's finding in place of a text (#2413). */
const showsFinding = (row: TodoRow): boolean => row.text === null && row.todo.origin === 'review';

/** A review's to-do in place of a text (#2413): its finding in words and, when the hub names the repository, the link
 *  to the page of its pull request, where the record shows the finding - the row's one link there (the origin cell
 *  names the pull request without a link). */
function FindingText({ row }: { readonly row: TodoRow }) {
  const { t } = useI18n();
  const pull = row.todo.pull;
  return (
    <span className="flex min-w-0 flex-col" data-testid="todos.finding" data-run={row.run ?? ''}>
      <span className="[overflow-wrap:anywhere]">{findingWords(t, row)}</span>
      {pull !== null && pull.repo !== null && (
        <Link
          className={LINK}
          to={deepLinkPath({ repo: pull.repo, number: pull.number })}
          data-testid="todos.finding.pull"
        >
          {t('records.todo.finding.open')}
        </Link>
      )}
    </span>
  );
}

function useColumns(): readonly Column<Item>[] {
  const { t } = useI18n();
  return [
    {
      id: 'text',
      header: t('records.todo.col.text'),
      kind: 'title',
      cell: ({ row, left }) => (
        <span className="flex min-w-0 flex-col gap-1">
          {showsFinding(row) ? (
            <FindingText row={row} />
          ) : row.text === null ? (
            <span className="text-gray-600" data-testid="todos.sealed">
              {t('records.todo.sealed')}
            </span>
          ) : (
            <span className="[overflow-wrap:anywhere]" data-testid="todos.text">
              {row.text}
            </span>
          )}
          {left && <StateLabel label={t('records.todo.left')} tone="warn" wrap testId="todos.left" />}
        </span>
      ),
    },
    {
      id: 'origin',
      header: t('records.todo.col.origin'),
      kind: 'extra',
      cell: ({ row }) => {
        const pull = row.todo.pull;
        return (
          <span className="flex min-w-0 flex-col" data-testid="todos.origin" data-origin={row.todo.origin}>
            <span>{t(`records.origin.${row.todo.origin}`)}</span>
            {/* only a review's to-do names a pull request (`task_todo_item_review`); its finding holds the link */}
            {pull !== null && pull.repo !== null && (
              <span className="[overflow-wrap:anywhere]" data-testid="todos.origin.name">
                {pullLabel({ repo: pull.repo, number: pull.number })}
              </span>
            )}
            {pull !== null && pull.repo === null && (
              <span data-testid="todos.origin.number">{t('records.todo.pull_number', { number: pull.number })}</span>
            )}
          </span>
        );
      },
    },
    {
      id: 'state',
      header: t('records.todo.col.state'),
      kind: 'status',
      cell: ({ row }) => {
        const done = row.todo.done;
        return (
          <span className="flex min-w-0 flex-col gap-1">
            <StateLabel
              label={t(`records.todo.state.${row.todo.state}`)}
              ring={STATE_RING[row.todo.state]}
              wrap
              testId="todos.state"
            />
            {done !== null && (
              <span className="text-xs text-gray-600 [overflow-wrap:anywhere]" data-testid="todos.done_by">
                {t('records.todo.done_by', {
                  pull:
                    done.repo === null
                      ? t('records.todo.pull_number', { number: done.number })
                      : pullLabel({ repo: done.repo, number: done.number }),
                })}
              </span>
            )}
          </span>
        );
      },
    },
    {
      id: 'at',
      header: t('records.todo.col.at'),
      kind: 'time',
      cell: ({ row }) => <TimeLabel at={Date.parse(row.todo.state_at)} testId="todos.at" />,
    },
    {
      id: 'menu',
      header: t('records.todo.col.actions'),
      kind: 'menu',
      cell: ({ row, writer, act }) => {
        if (!writer) return null;
        const name = todoName(t, row);
        if (row.todo.state !== 'open')
          return (
            <RowMenu
              name={name}
              items={[
                {
                  id: 'reopen',
                  label: t('records.todo.reopen'),
                  onSelect: () => act('reopen', row),
                  testId: 'todos.reopen',
                },
              ]}
              testId="todos.actions"
            />
          );
        return (
          <RowMenu
            name={name}
            items={[
              { id: 'done', label: t('records.todo.done'), onSelect: () => act('done', row), testId: 'todos.done' },
              {
                id: 'drop',
                label: t('records.todo.drop'),
                onSelect: () => act('drop', row),
                testId: 'todos.drop',
                danger: true,
              },
            ]}
            testId="todos.actions"
          />
        );
      },
    },
  ];
}

/** One to-do as a row of the full list (the sub-page's windowed list): the same cells as the compact table, each
 *  under its column's name, wrapping on a narrow screen. */
export function TodoCells({ item }: { readonly item: Item }) {
  const columns = useColumns();
  return (
    <div className="flex min-w-0 flex-wrap items-start gap-x-6 gap-y-2 text-sm">
      {columns.map((column) => (
        <div
          key={column.id}
          className={
            column.kind === 'title' ? 'flex min-w-0 basis-full flex-col md:basis-1/3' : 'flex min-w-0 flex-col'
          }
        >
          {column.kind !== 'menu' && <span className="text-xs text-gray-600">{column.header}</span>}
          {column.cell(item)}
        </div>
      ))}
    </div>
  );
}

/** The dialog of the action a writer chose on a row, or nothing. */
export function TodoDialogs({
  org,
  task,
  pull,
  acting,
  onWritten,
  onClose,
}: {
  readonly org: string;
  readonly task: string;
  readonly pull: PagePull | null;
  readonly acting: Acting;
  readonly onWritten: (written: Written) => void;
  readonly onClose: () => void;
}) {
  if (acting?.kind === 'done')
    return <DoneDialog org={org} task={task} row={acting.row} pull={pull} onDone={onWritten} onClose={onClose} />;
  if (acting?.kind === 'drop') return <DropDialog task={task} row={acting.row} onDone={onWritten} onClose={onClose} />;
  if (acting?.kind === 'reopen')
    return <ReopenDialog task={task} row={acting.row} onDone={onWritten} onClose={onClose} />;
  return null;
}

/** The dialog that marks an open to-do done with a pull request and its head (module comment). */
function DoneDialog({
  org,
  task,
  row,
  pull,
  onDone,
  onClose,
}: {
  readonly org: string;
  readonly task: string;
  readonly row: TodoRow;
  readonly pull: PagePull | null;
  readonly onDone: (written: Written) => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const errorText = useWriteError();
  const field = useId();
  const origin = row.todo.pull;
  const suggested =
    pull?.ref ?? (origin !== null && origin.repo !== null ? { repo: origin.repo, number: origin.number } : null);
  const [address, setAddress] = useState(suggested === null ? '' : pullLabel(suggested));
  const run = async () => {
    // the dialog confirms only an address that names a pull request (`ready`)
    const ref = parsePullAddress(address)!;
    // the head the hub keeps for the pull request: the page's when it is that pull request, else read from the hub
    const same =
      pull !== null && pull.headSha !== null && pullLabel(pull.ref).toLowerCase() === pullLabel(ref).toLowerCase();
    const headSha = same ? pull.headSha! : (await readPull(app.tasks, org, ref, undefined, OVERVIEW_LIMIT)).headSha;
    onDone(
      await withReason(() => finishTodo(app.tasks, task, row.todo.id, { repo: ref.repo, number: ref.number, headSha })),
    );
  };
  return (
    <ActionDialog
      title={t('records.todo.done.title')}
      testId="todos.done.dialog"
      confirmLabel={t('records.todo.done')}
      ready={parsePullAddress(address) !== null}
      run={run}
      onDone={onClose}
      onClose={onClose}
      errorText={errorText}
    >
      <p className="text-sm" data-testid="todos.done.text">
        {todoName(t, row)}
      </p>
      <InfoField
        info={
          <Info topic={t('records.todo.done.pull')} testId="todos.done.info">
            {t('records.todo.done.note')}
          </Info>
        }
      >
        <label className={FORM_LABEL} htmlFor={field}>
          {t('records.todo.done.pull')}
          <input
            id={field}
            className={FORM_FIELD}
            value={address}
            onChange={(event) => setAddress(event.target.value)}
            placeholder={t('records.todo.done.pull_hint')}
            data-testid="todos.done.pull"
          />
        </label>
      </InfoField>
    </ActionDialog>
  );
}

/** The confirmation of dropping an open to-do (a person only, C13). */
function DropDialog({
  task,
  row,
  onDone,
  onClose,
}: {
  readonly task: string;
  readonly row: TodoRow;
  readonly onDone: (written: Written) => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const errorText = useWriteError();
  return (
    <ActionDialog
      title={t('records.todo.drop')}
      testId="todos.drop.dialog"
      confirmLabel={t('merge.confirm.yes')}
      danger
      run={async () => onDone(await withReason(() => dropTodo(app.tasks, task, row.todo.id)))}
      onDone={onClose}
      onClose={onClose}
      errorText={errorText}
    >
      <p className="text-sm" data-testid="todos.drop.question">
        {t('records.todo.drop.question', { text: todoName(t, row) })}
      </p>
    </ActionDialog>
  );
}

/** The confirmation of opening a done or dropped to-do again (a person only); it counts as open again and keeps the
 *  task from being finished. */
function ReopenDialog({
  task,
  row,
  onDone,
  onClose,
}: {
  readonly task: string;
  readonly row: TodoRow;
  readonly onDone: (written: Written) => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const errorText = useWriteError();
  return (
    <ActionDialog
      title={t('records.todo.reopen')}
      testId="todos.reopen.dialog"
      confirmLabel={t('records.todo.reopen')}
      run={async () => onDone(await withReason(() => reopenTodo(app.tasks, task, row.todo.id)))}
      onDone={onClose}
      onClose={onClose}
      errorText={errorText}
    >
      <p className="text-sm" data-testid="todos.reopen.question">
        {t('records.todo.reopen.question', { text: todoName(t, row) })}
      </p>
    </ActionDialog>
  );
}

/** What the form of a new to-do holds: the text not yet sent, whether it is being sent and why it was refused. */
interface Adding {
  readonly text: string;
  readonly setText: (text: string) => void;
  readonly busy: boolean;
  readonly failed: string | null;
  readonly submit: (event: FormEvent) => Promise<void>;
}

/** The state of the form of a new to-do, apart from the form: a folded list renders no form, and the text not yet
 *  sent, a send on its way and its refusal have to outlast that. */
function useAdding(org: string, wg: string, task: string, onAdded: (added: Added) => void): Adding {
  const { app } = useAppEnv();
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || !todoValid(text)) return;
    setBusy(true);
    setFailed(null);
    try {
      onAdded(await withReason(() => addTodo(app.tasks, org, wg, task, text.trim())));
      // only the text that was sent: another one written meanwhile is the next to-do
      setText((current) => (current === text ? '' : current));
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  return { text, setText, busy, failed, submit };
}

/** The form of a writer that adds a to-do at the end of the list. */
export function AddForm(props: {
  readonly org: string;
  readonly wg: string;
  readonly task: string;
  readonly onAdded: (added: Added) => void;
}) {
  return <AddFields adding={useAdding(props.org, props.wg, props.task, props.onAdded)} />;
}

/** The field and the button of the form of a new to-do, for the state its caller holds. */
function AddFields({ adding }: { readonly adding: Adding }) {
  const { t } = useI18n();
  const errorText = useWriteError();
  const field = useId();
  const { text, setText, busy, failed, submit } = adding;
  return (
    <form className={CARD_FORM} aria-label={t('records.todo.add')} data-testid="todos.add" onSubmit={submit}>
      <label className={FORM_LABEL} htmlFor={field}>
        {t('records.todo.add.label')}
        <input
          id={field}
          className={FORM_FIELD}
          value={text}
          maxLength={TODO_MAX}
          onChange={(event) => setText(event.target.value)}
          data-testid="todos.add.text"
        />
      </label>
      <button type="submit" className={PRIMARY} disabled={busy || !todoValid(text)} data-testid="todos.add.submit">
        {busy ? t('records.todo.adding') : t('records.todo.add')}
      </button>
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="todos.add.error" data-code={failed}>
          {errorText(failed)}
        </p>
      )}
    </form>
  );
}

/** The to-do list of one task (module comment). */
export function TodoList({
  org,
  wg,
  task,
  writer,
  pull = null,
}: {
  readonly org: string;
  /** The task's workgroup: its key opens and seals the texts. */
  readonly wg: string;
  readonly task: string;
  /** The person may write in the task's workgroup. */
  readonly writer: boolean;
  /** The pull request of the page the list stands on: its to-dos are marked and "Done" names it by default. */
  readonly pull?: PagePull | null;
}) {
  const { t } = useI18n();
  const columns = useColumns();
  const { load, retry, replace, added } = useTodoPages(org, wg, task, OVERVIEW_LIMIT);
  const adding = useAdding(org, wg, task, added);
  const [acting, setActing] = useState<Acting>(null);
  const act = useCallback((kind: TodoAction, row: TodoRow) => setActing({ kind, row }), []);

  const items: Item[] =
    load.kind === 'ready'
      ? load.rows.map((row) => ({
          row,
          left: pull !== null && leftBy(row.todo, pull.ref.repo, pull.ref.number),
          writer,
          act,
        }))
      : [];
  const first = items.slice(0, OVERVIEW_LIMIT);
  const list = load.kind === 'ready' && (
    <>
      {/* the compact overview: ten rows at most, the whole list on the sub-page (calm pages C3, C4) */}
      <Overview
        total={load.total}
        bound={COUNTED_MAX}
        more={load.next !== null || items.length > OVERVIEW_LIMIT}
        allTo={todosPath(org, task)}
        testId="todos.overview"
      >
        {first.length > 0 && (
          <div className="-mx-4 border-y border-gray-200">
            <ResponsiveTable<Item>
              label={t('records.todos.title')}
              columns={columns}
              rows={first}
              getKey={todoKey}
              rowAttributes={todoAttributes}
              testId="todos.list"
            />
          </div>
        )}
      </Overview>
      {writer ? (
        <AddFields adding={adding} />
      ) : (
        <p className="m-0 text-xs text-gray-500" data-testid="todos.no_write">
          {t('records.todos.no_write')}
        </p>
      )}
    </>
  );

  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="todos" data-task={task} data-status={load.kind}>
      {load.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-600" data-testid="todos.loading">
          {t('records.todos.loading')}
        </p>
      )}
      {load.kind === 'failed' && (
        <div role="alert" className="flex flex-col gap-2" data-testid="todos.failed" data-code={load.code}>
          <p className="text-sm text-red-800">{t('records.todos.failed')}</p>
          <button type="button" className={BUTTON} onClick={retry} data-testid="todos.retry">
            {t('records.retry')}
          </button>
        </div>
      )}
      {load.kind === 'ready' &&
        (pull === null ? (
          <>
            <TodoSummary loaded={items.length} open={load.open} />
            {list}
          </>
        ) : (
          <Disclosure
            summary={t('records.todos.title')}
            hint={<TodoSummary loaded={items.length} open={load.open} inline />}
            testId="todos.folded"
          >
            <div className="flex min-w-0 flex-col gap-3">{list}</div>
          </Disclosure>
        ))}
      <TodoDialogs
        org={org}
        task={task}
        pull={pull}
        acting={acting}
        onWritten={replace}
        onClose={() => setActing(null)}
      />
    </div>
  );
}

/** The task's count of open to-dos as the hub keeps it, of every page - never a count of the loaded rows; "no to-dos"
 *  only when nothing is loaded and nothing is open. */
export function TodoSummary({
  loaded,
  open,
  inline = false,
}: {
  readonly loaded: number;
  readonly open: number;
  /** Part of a line (the button of the folded list) instead of a paragraph of its own. */
  readonly inline?: boolean;
}) {
  const { t, locale } = useI18n();
  const Tag = inline ? 'span' : 'p';
  return (
    <Tag className="m-0 text-sm text-gray-700" data-testid="todos.summary" data-open={open}>
      {loaded === 0 && open === 0
        ? t('records.todos.none')
        : t(open === 1 ? 'records.todos.open.one' : 'records.todos.open', { count: formatNumber(open, locale) })}
    </Tag>
  );
}
