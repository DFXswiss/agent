// The full list an operation of a task answered with (06-web.md section 5.4; calm pages C3): route
// `/o/:org/t/:task/operations/:operation/result`, behind "Show all" of the operation's card in the chat and in the tab
// "Operations", which show its first ten issues, pull requests or comments. The list is the sealed result of the
// operation, read whole with it: nothing is asked of GitHub, and the hub cannot count it. An operation that answered
// with no list says so; a failed read says so with "Read again", never as an empty list. With `?labels=<number>` it is
// the list of the labels of that entry, behind "All labels" of an entry with more than ten. A person of DFX support has
// the same page below `/support` (`screens/support/SupportListScreens.tsx`), read with their own keys.
import { useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { loadOperation, pullOperationEvents } from '../../../core/operations/load';
import { goneParts } from '../../../core/operations/parts';
import { HubError } from '../../../core/net/signedFetch';
import {
  type IssueComment,
  type ListEntry,
  operationView,
  selectOperation,
  selectOperationTask,
} from '../../../core/operations/view';
import type { OperationRow } from '../../../core/store/slices/operations';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { TasksContext } from '../../../core/tasks/pull';
import { sendErrorCode } from '../../../core/tasks/send';
import { FullListPage } from '../../calm/FullListPage';
import { useQueryParam } from '../../calm/useQuery';
import {
  CommentNotes,
  CommentRow,
  commentKey,
  EntryRow,
  entryKey,
  labelKey,
  LabelRow,
  ListingNotes,
  resultLink,
  useTypeLabel,
} from '../../chat-items/operation/Card';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { taskPages } from '../../task-pages';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/operations';
import '../../../core/i18n/lazy/watching';

const entryText = (entry: ListEntry): string =>
  [`#${entry.number}`, entry.title, entry.author ?? '', ...entry.labels].join(' ');
const commentText = (comment: IssueComment): string => `${comment.author ?? ''} ${comment.body}`;
const NONE: readonly never[] = [];

export function ResultPage({
  row,
  operation,
  pages,
  back,
  pull,
}: {
  readonly row: TaskRow;
  readonly operation: string;
  /** The address of the task as its reader reads it (`task-pages.ts`). */
  readonly pages: string;
  /** Where the card of the operation stands for that reader. */
  readonly back: string;
  /** Reads the events of the operation into the store (a function of the module, stable). */
  readonly pull: (context: TasksContext, operation: OperationRow) => Promise<unknown>;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const typeLabel = useTypeLabel();
  const found = useStore(
    useMemo(() => selectOperation(row.wg_id, operation), [row.wg_id, operation]),
    app.store,
  );
  const nothing = useMemo(() => operationView([], operation, null), [operation]);
  const taskOf = useStore(
    useMemo(() => selectOperationTask(row.wg_id, operation), [row.wg_id, operation]),
    app.store,
  );
  // the address names a task and an operation: the answer to one of another task is not shown below this one
  const view = taskOf === row.task_id ? found : nothing;
  const [round, setRound] = useState(0);
  const [read, setRead] = useState<{ readonly done: boolean; readonly code: string | null }>({
    done: false,
    code: null,
  });
  useEffect(() => {
    let live = true;
    loadOperation(app.tasks, operation)
      .then((asked) => {
        if (asked.task_id !== row.task_id) throw new HubError('not_found', 404);
        return pull(app.tasks, asked);
      })
      .then(
        () => live && setRead({ done: true, code: null }),
        (failure: unknown) => live && setRead({ done: false, code: sendErrorCode(failure) }),
      );
    return () => {
      live = false;
    };
  }, [app, row.task_id, operation, pull, round]);
  // an answer that does not verify, or events signed for another task than the hub says, are a failure and no empty list
  const refused = found.result.status === 'unverifiable' ? found.result.code : null;
  const checked = taskOf === row.task_id ? refused : 'header_invalid';
  const failure = read.done ? checked : read.code;
  const { listing, issue } = view;
  const gone = goneParts(view);
  const entries = listing?.entries ?? NONE;
  const comments = issue?.comments ?? NONE;
  // the entry whose labels the address asks for: a listed one, or the issue that was read
  const [number] = useQueryParam('labels');
  const labelled = (issue === null ? entries : [issue]).find((entry) => entryKey(entry) === number) ?? null;
  const labels = labelled?.labels ?? NONE;
  const given = { label: t('operations.result.sort.given') };
  const reverse = { label: t('operations.result.sort.reverse') };
  const entrySorts = useListSorts<ListEntry>(entries, entryKey, { given, back: reverse, name: (entry) => entry.title });
  const commentSorts = useListSorts<IssueComment>(comments, commentKey, { given, back: reverse });
  const labelSorts = useListSorts<string>(labels, labelKey, { given, back: reverse, name: labelKey });
  const known = listing !== null || issue !== null;
  const shell = {
    title: t('operations.result.page', { type: typeLabel(view.type), task }),
    back: { to: back, label: t('watching.page.back') },
    searchLabel: t('operations.result.search'),
    searchPlaceholder: t('operations.result.search'),
    listId: 'operation.result',
    ready: known,
    testId: 'task.result.page',
    empty:
      failure !== null && !known ? (
        <FailedRead
          textKey="operations.detail.failed"
          code={failure}
          retry={() => {
            setRead({ done: false, code: null });
            setRound((value) => value + 1);
          }}
          testId="task.result.page.failed"
        />
      ) : (
        <p className="text-sm text-gray-600" data-testid="task.result.page.empty">
          {!read.done
            ? t('operations.detail.loading')
            : gone === null
              ? t('operations.result.empty')
              : t(`operations.expired.${gone.which}`, { days: gone.days })}
        </p>
      ),
  } as const;
  if (labelled !== null)
    return (
      <FullListPage<string>
        key="labels"
        {...shell}
        title={t('operations.labels.page', { number: labelled.number, task })}
        back={{ to: resultLink(pages, operation), label: t('operations.labels.back') }}
        items={labels}
        sorts={labelSorts}
        getKey={labelKey}
        Row={LabelRow}
        text={labelKey}
      />
    );
  if (issue !== null)
    return (
      <FullListPage<IssueComment>
        {...shell}
        items={comments}
        sorts={commentSorts}
        getKey={commentKey}
        Row={CommentRow}
        text={commentText}
        intro={<CommentNotes issue={issue} />}
      />
    );
  return (
    <FullListPage<ListEntry>
      {...shell}
      items={entries}
      sorts={entrySorts}
      getKey={entryKey}
      Row={EntryRow}
      text={entryText}
      {...(listing !== null && { intro: <ListingNotes listing={listing} /> })}
    />
  );
}

export function ResultScreen() {
  const { operation = '' } = useParams();
  return (
    <TaskOfPage testId="task.result.page">
      {(row) => {
        const pages = taskPages(row.org_id, row.task_id);
        return (
          <ResultPage
            key={`${row.task_id} ${operation}`}
            row={row}
            operation={operation}
            pages={pages}
            back={`${pages}?tab=operations`}
            pull={pullOperationEvents}
          />
        );
      }}
    </TaskOfPage>
  );
}
