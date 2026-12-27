// The full list of the waiting instructions of a task (06-web.md section 5.2, ADR-083 section 3; calm pages C4): route
// `/o/:org/t/:task/queue`, the sub-page of the task page, whose tabs "Chat" and "Claude Code" show the first ten and
// "Show all {n}" to here (`task-tabs/chat/PromptQueue.tsx`). Every prompt not yet delivered to a live main session in
// delivery order, read in pages of 100 as the list is scrolled, each as the row of the chat with its sender, its state
// and, for a writer on an own prompt, "Withdraw". The range loaded so far is read again after a withdrawal and,
// debounced, whenever the task or its sessions change, as the chat reads its ten. A failed read of a further page is
// said above the list with "Read again", a failed first read instead of the list.
import { useCallback, useEffect, useState } from 'react';
import { QUEUE_DEBOUNCE_MS, QUEUE_READ, queueInputs, readQueue, sameInputs } from '../../../core/chat/queue';
import type { ListPage } from '../../../core/org/pages';
import type { QueuedPrompt } from '../../../core/store/slices/queue';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { subscribe } from '../../../core/store/store';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import {
  promptAttributes,
  promptKey,
  QueueContext,
  QueueRow,
  useQueueActions,
  useSender,
} from '../../task-tabs/chat/PromptQueue';
import { usePagedList } from '../members/usePagedList';
import { useOrgView } from '../tasks/hooks';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/queue';
import '../../../core/i18n/lazy/watching';

const NO_PROMPTS: readonly QueuedPrompt[] = [];

function QueuePage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const { state, userId } = useOrgView(row.org_id);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  useEffect(() => {
    let pending: ReturnType<typeof setTimeout> | null = null;
    const later = () => {
      if (pending !== null) clearTimeout(pending);
      pending = setTimeout(again, QUEUE_DEBOUNCE_MS);
    };
    const stop = subscribe(app.store, (all) => queueInputs(all, row.task_id), later, sameInputs);
    return () => {
      stop();
      if (pending !== null) clearTimeout(pending);
    };
  }, [app, row.task_id, again]);
  const read = useCallback(
    async (after: string | null): Promise<ListPage<QueuedPrompt>> => {
      const page = await readQueue(app.tasks, row.task_id, QUEUE_READ, after);
      return { rows: [...page.prompts], nextBefore: page.next === null ? null : String(page.next), truncated: false };
    },
    [app, row.task_id],
  );
  const list = usePagedList(read, promptKey, round);
  const actions = useQueueActions(row, writer, undefined, again);
  const said = useSender(row.org_id);
  const rows = list.rows ?? NO_PROMPTS;
  const sorts = useListSorts(
    rows,
    promptKey,
    { given: { label: t('queue.page.sort.next') }, back: { label: t('queue.page.sort.last') } },
    list.paging,
  );
  const failedFirst = list.rows === null && list.code !== null;
  return (
    <QueueContext.Provider value={actions}>
      <FullListPage<QueuedPrompt>
        title={t('queue.page.title', { task })}
        back={{
          to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=chat`,
          label: t('watching.page.back'),
        }}
        searchLabel={t('queue.page.search')}
        searchPlaceholder={t('queue.page.search')}
        listId="task.queue"
        sorts={sorts}
        items={rows}
        getKey={promptKey}
        Row={QueueRow}
        rowAttributes={promptAttributes}
        // the search covers what the row says: the sender and the state
        text={(prompt) => `${said(prompt)} ${t(`queue.state.${prompt.state}`)}`}
        ready={list.rows !== null}
        hasMore={list.more}
        loading={list.paging.loading}
        failed={list.paging.failed}
        onLoadMore={list.paging.loadMore}
        testId="task.queue.page"
        {...(!failedFirst &&
          list.code !== null && {
            intro: (
              <FailedRead
                textKey="queue.page.failed"
                code={list.code}
                retry={list.paging.failed ? list.paging.loadMore : again}
                testId="task.queue.page.more-failed"
              />
            ),
          })}
        empty={
          failedFirst ? (
            <FailedRead textKey="queue.page.failed" code={list.code!} retry={again} testId="task.queue.page.failed" />
          ) : (
            <p className="text-sm text-gray-600" data-testid="task.queue.page.empty">
              {t(list.rows === null ? 'queue.page.loading' : 'queue.page.empty')}
            </p>
          )
        }
      />
    </QueueContext.Provider>
  );
}

export function QueueScreen() {
  return <TaskOfPage testId="task.queue.page">{(row) => <QueuePage key={row.task_id} row={row} />}</TaskOfPage>;
}
