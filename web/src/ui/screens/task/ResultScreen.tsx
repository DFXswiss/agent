// The full list an operation of a task answered with (06-web.md section 5.4; calm pages C3): route
// `/o/:org/t/:task/operations/:operation/result`, behind "Show all" of the operation's card in the chat and in the tab
// "Operations", which show its first ten issues, pull requests or comments. The list is the sealed result of the
// operation, read whole with it: nothing is asked of GitHub, and the hub cannot count it. An operation that answered
// with no list says so; a failed read says so with "Read again", never as an empty list.
import { useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { loadOperation, pullOperationEvents } from '../../../core/operations/load';
import { type IssueComment, type ListEntry, selectOperation } from '../../../core/operations/view';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../core/tasks/send';
import { FullListPage } from '../../calm/FullListPage';
import {
  CommentNotes,
  CommentRow,
  commentKey,
  EntryRow,
  entryKey,
  ListingNotes,
  useTypeLabel,
} from '../../chat-items/operation/Card';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/operations';
import '../../../core/i18n/lazy/watching';

const entryText = (entry: ListEntry): string =>
  [`#${entry.number}`, entry.title, entry.author ?? '', ...entry.labels].join(' ');
const commentText = (comment: IssueComment): string => `${comment.author ?? ''} ${comment.body}`;
const NONE: readonly never[] = [];

function ResultPage({ row, operation }: { readonly row: TaskRow; readonly operation: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const typeLabel = useTypeLabel();
  const view = useStore(
    useMemo(() => selectOperation(row.wg_id, operation), [row.wg_id, operation]),
    app.store,
  );
  const [round, setRound] = useState(0);
  const [read, setRead] = useState<{ readonly done: boolean; readonly code: string | null }>({
    done: false,
    code: null,
  });
  useEffect(() => {
    let live = true;
    loadOperation(app.tasks, operation)
      .then((found) => pullOperationEvents(app.tasks, found))
      .then(
        () => live && setRead({ done: true, code: null }),
        (failure: unknown) => live && setRead({ done: false, code: sendErrorCode(failure) }),
      );
    return () => {
      live = false;
    };
  }, [app, operation, round]);
  const { listing, issue } = view;
  const entries = listing?.entries ?? NONE;
  const comments = issue?.comments ?? NONE;
  const given = { label: t('operations.result.sort.given') };
  const back = { label: t('operations.result.sort.reverse') };
  const entrySorts = useListSorts<ListEntry>(entries, entryKey, { given, back, name: (entry) => entry.title });
  const commentSorts = useListSorts<IssueComment>(comments, commentKey, { given, back });
  const known = listing !== null || issue !== null;
  const shell = {
    title: t('operations.result.page', { type: typeLabel(view.type), task }),
    back: {
      to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=operations`,
      label: t('watching.page.back'),
    },
    searchLabel: t('operations.result.search'),
    searchPlaceholder: t('operations.result.search'),
    listId: 'operation.result',
    ready: known,
    testId: 'task.result.page',
    empty:
      read.code !== null && !known ? (
        <FailedRead
          textKey="operations.detail.failed"
          code={read.code}
          retry={() => {
            setRead({ done: false, code: null });
            setRound((value) => value + 1);
          }}
          testId="task.result.page.failed"
        />
      ) : (
        <p className="text-sm text-gray-600" data-testid="task.result.page.empty">
          {t(read.done ? 'operations.result.empty' : 'operations.detail.loading')}
        </p>
      ),
  } as const;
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
      {(row) => <ResultPage key={`${row.task_id} ${operation}`} row={row} operation={operation} />}
    </TaskOfPage>
  );
}
