// The to-do list of one task (docs/platform/pull-request-records.md, "The to-do list of a task"), shown on the tab
// "Details" of the task (`TaskTodos`) and on the page of a pull request for each task that links it (`PullRecords`),
// only while the hub has the switch `task_todos` on.
//
// - The to-dos in the hub's order (by position, `GET /v1/tasks/{task}/todos`), each with its text as the browser opens
//   it (a text that does not open says so in words), its origin, its state in words and when it changed. On the page of
//   a pull request the to-dos that pull request left are marked ("Left by this pull request").
// - At most ten rows stand on the page (calm pages C3); the rest of the hub's page (50 rows) is in place on request
//   (`todos.all`), and "Load more" reads the next page with the hub's cursor. Nothing loads by itself.
// - The actions follow the table of the concept for a person: a person with write access to the task's workgroup adds a
//   to-do, marks an open one done with a pull request and its head (on the page of a pull request: that pull request at
//   the head the hub keeps; on the task: the pull request the person names, whose head is read from the hub), and drops
//   an open one (a person only; behind the confirmation of destructive changes, C13). A reader sees the list without
//   controls. The hub decides every right again and answers the to-do as it stored it; a refusal is said in words.
// - A session of the task marks its to-dos done through the operation of the platform, never here.
import '../../core/i18n/lazy/records';
import '../../core/i18n/lazy/merge';
import { type FormEvent, useCallback, useEffect, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import { parsePullAddress, pullLabel, type PullRef } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import {
  type Added,
  addTodo,
  dropTodo,
  finishTodo,
  readPull,
  readTaskTodos,
  TODO_REASONS,
  todoErrorReason,
  type TodoRow,
  type Written,
} from '../../core/records/api';
import { leftBy, type TodoState } from '../../core/records/model';
import { TODO_MAX, todoValid } from '../../core/records/sealed';
import { requestErrorCode } from '../../core/requests/client';
import { SendError } from '../../core/tasks/send';
import { CARD_FORM, FORM_FIELD, FORM_LABEL } from '../calm/Card';
import { Disclosure } from '../calm/Disclosure';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { type Column, ResponsiveTable } from '../calm/ResponsiveTable';
import type { RingKind } from '../calm/ring';
import { RowMenu } from '../calm/RowMenu';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useI18n } from '../i18n';
import { BUTTON as KIT_BUTTON, PRIMARY as KIT_PRIMARY, ActionDialog } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';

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

type Load =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | {
      readonly kind: 'ready';
      readonly rows: readonly TodoRow[];
      readonly next: number | null;
      /** The task's count of open to-dos as the hub's newest answer named it. */
      readonly open: number;
    };

/** What a row needs besides its to-do. */
interface Item {
  readonly row: TodoRow;
  readonly left: boolean;
  readonly writer: boolean;
  readonly act: (kind: 'done' | 'drop', row: TodoRow) => void;
}

const itemKey = (item: Item): string => item.row.todo.id;
const itemAttributes = (item: Item) => ({
  'data-testid': 'todos.row',
  'data-todo': item.row.todo.id,
  'data-state': item.row.todo.state,
  'data-left': String(item.left),
});

/** The words of a refused write: a reason of the hub with words of its own, else the error catalog's title. */
function useWriteError(): (code: string) => string {
  const { t, error } = useI18n();
  return (code) =>
    (TODO_REASONS as readonly string[]).includes(code) || code === 'pull_address_invalid'
      ? t(`records.reason.${code}`)
      : error(code).title;
}

/** Runs a write and turns a refusal with a reason into that reason's code (`useWriteError`). */
async function withReason<T>(write: () => Promise<T>): Promise<T> {
  try {
    return await write();
  } catch (caught) {
    const reason = todoErrorReason(caught);
    throw reason === null ? caught : new SendError(reason);
  }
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
          {row.text === null ? (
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
            {pull !== null && pull.repo !== null && (
              <Link
                className={LINK}
                to={deepLinkPath({ repo: pull.repo, number: pull.number })}
                data-testid="todos.origin.pull"
              >
                {pullLabel({ repo: pull.repo, number: pull.number })}
              </Link>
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
      cell: ({ row, writer, act }) =>
        writer && row.todo.state === 'open' ? (
          <RowMenu
            name={row.text ?? t('records.todo.sealed')}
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
        ) : null,
    },
  ];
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
    const ref = parsePullAddress(address);
    if (ref === null) throw new SendError('pull_address_invalid');
    // the head the hub keeps for the pull request: the page's when it is that pull request, else read from the hub
    const same =
      pull !== null && pull.headSha !== null && pullLabel(pull.ref).toLowerCase() === pullLabel(ref).toLowerCase();
    const headSha = same ? pull.headSha! : (await readPull(app.tasks, org, ref)).headSha;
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
        {row.text ?? t('records.todo.sealed')}
      </p>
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
      <p className="text-xs text-gray-600" data-testid="todos.done.note">
        {t('records.todo.done.note')}
      </p>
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
        {t('records.todo.drop.question', { text: row.text ?? t('records.todo.sealed') })}
      </p>
    </ActionDialog>
  );
}

/** The form of a writer that adds a to-do at the end of the list. */
function AddForm({
  org,
  wg,
  task,
  onAdded,
}: {
  readonly org: string;
  readonly wg: string;
  readonly task: string;
  readonly onAdded: (added: Added) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const errorText = useWriteError();
  const field = useId();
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
      setText('');
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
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
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const columns = useColumns();
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [attempt, setAttempt] = useState(0);
  const [more, setMore] = useState<{ readonly busy: boolean; readonly code: string | null }>({
    busy: false,
    code: null,
  });
  const [acting, setActing] = useState<{ readonly kind: 'done' | 'drop'; readonly row: TodoRow } | null>(null);

  useEffect(() => {
    let live = true;
    readTaskTodos(app.tasks, org, wg, task, null).then(
      (page) => live && setLoad({ kind: 'ready', rows: page.rows, next: page.nextAfter, open: page.openTodos }),
      (caught: unknown) => live && setLoad({ kind: 'failed', code: requestErrorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, wg, task, attempt]);

  const loadMore = async () => {
    if (load.kind !== 'ready' || load.next === null || more.busy) return;
    setMore({ busy: true, code: null });
    try {
      const page = await readTaskTodos(app.tasks, org, wg, task, load.next);
      // on what stands now: a write that ended meanwhile keeps its answer
      setLoad((current) =>
        current.kind !== 'ready'
          ? current
          : { kind: 'ready', rows: [...current.rows, ...page.rows], next: page.nextAfter, open: page.openTodos },
      );
      setMore({ busy: false, code: null });
    } catch (caught) {
      setMore({ busy: false, code: requestErrorCode(caught) });
    }
  };

  /** A to-do as the hub answered a write: in its place, its text kept, with the hub's count of open to-dos. */
  const replace = useCallback(({ todo, openTodos }: Written) => {
    setLoad((current) =>
      current.kind !== 'ready'
        ? current
        : {
            ...current,
            rows: current.rows.map((row) => (row.todo.id === todo.id ? { ...row, todo } : row)),
            open: openTodos,
          },
    );
  }, []);
  /** A new to-do at the end of what is loaded (with a further page it comes with that page instead), with the hub's
   *  count of open to-dos. */
  const added = useCallback(({ todo, text, openTodos }: Added) => {
    setLoad((current) =>
      current.kind !== 'ready'
        ? current
        : {
            ...current,
            rows: current.next !== null ? current.rows : [...current.rows, { todo, text }],
            open: openTodos,
          },
    );
  }, []);
  const act = useCallback((kind: 'done' | 'drop', row: TodoRow) => setActing({ kind, row }), []);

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
  const rest = items.slice(first.length);
  // the count the hub keeps for the task, of every page, never a count of the loaded rows
  const open = load.kind === 'ready' ? load.open : 0;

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
          <button
            type="button"
            className={BUTTON}
            onClick={() => {
              setLoad({ kind: 'loading' });
              setAttempt((value) => value + 1);
            }}
            data-testid="todos.retry"
          >
            {t('records.retry')}
          </button>
        </div>
      )}
      {load.kind === 'ready' && (
        <>
          <p className="m-0 text-sm text-gray-700" data-testid="todos.summary" data-open={open}>
            {items.length === 0 && open === 0
              ? t('records.todos.none')
              : t(open === 1 ? 'records.todos.open.one' : 'records.todos.open', {
                  count: formatNumber(open, locale),
                })}
          </p>
          {first.length > 0 && (
            <div className="-mx-4 border-y border-gray-200">
              <ResponsiveTable<Item>
                label={t('records.todos.title')}
                columns={columns}
                rows={first}
                getKey={itemKey}
                rowAttributes={itemAttributes}
                testId="todos.list"
              />
            </div>
          )}
          {(rest.length > 0 || load.next !== null) && (
            <Disclosure
              summary={t('records.todos.all', { count: formatNumber(items.length, locale) })}
              hint={load.next !== null ? t('records.more_at_hub') : undefined}
              testId="todos.all"
            >
              {rest.length > 0 && (
                <div className="-mx-4 border-y border-gray-200">
                  <ResponsiveTable<Item>
                    label={t('records.todos.title')}
                    columns={columns}
                    rows={rest}
                    limit={rest.length}
                    getKey={itemKey}
                    rowAttributes={itemAttributes}
                    testId="todos.rest"
                  />
                </div>
              )}
              {load.next !== null && (
                <button
                  type="button"
                  className={`${BUTTON} mt-2`}
                  disabled={more.busy}
                  onClick={() => void loadMore()}
                  data-testid="todos.more"
                >
                  {t('records.load_more')}
                </button>
              )}
              {more.code !== null && (
                <p role="alert" className="text-sm text-red-800" data-testid="todos.more.failed" data-code={more.code}>
                  {t('records.todos.failed')}
                </p>
              )}
            </Disclosure>
          )}
          {writer ? (
            <AddForm org={org} wg={wg} task={task} onAdded={added} />
          ) : (
            <p className="m-0 text-xs text-gray-500" data-testid="todos.no_write">
              {t('records.todos.no_write')}
            </p>
          )}
        </>
      )}
      {acting?.kind === 'done' && (
        <DoneDialog
          org={org}
          task={task}
          row={acting.row}
          pull={pull}
          onDone={replace}
          onClose={() => setActing(null)}
        />
      )}
      {acting?.kind === 'drop' && (
        <DropDialog task={task} row={acting.row} onDone={replace} onClose={() => setActing(null)} />
      )}
    </div>
  );
}
