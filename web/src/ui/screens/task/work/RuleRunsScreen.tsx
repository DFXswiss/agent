// The full list of the runs of the rules on a task (ADR-906 sections 8 and 10; calm pages C4; work package WM-15b):
// route `/o/:org/t/:task/rule-runs`, the sub-page of the task page, whose detail column shows the newest runs and "Show
// all runs on this task" to here (`AutomationField.tsx`). Every run the hub answers on the task, newest first (the
// hub's one order) or by the name of its rule, which only the client knows and applies to the whole list alone, read in
// pages of 200 as it is scrolled, each with its rule by name, its outcome, its step in a chain and its time, in
// the shared sub-page shell; the hub names no total of a task's runs, so the page names none and counts none
// (invariant 7). Only the people of the task's workgroup read them: the hub answers `404` to anybody else, which the page
// says as the failed read it is (invariant 16). The route belongs to work management (`WORK_ROUTE`): while the hub has it
// off, the address shows the not-found page.
import { useEffect, useMemo, useState } from 'react';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../../core/tasks/send';
import type { Run } from '../../../../core/work/automation';
import { readTaskRuns, TASK_RUNS_PAGE } from '../../../../core/work/task-automation';
import { FullListPage } from '../../../calm/FullListPage';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { outcomeWord } from '../../automation/words';
import { useOrgView } from '../../tasks/hooks';
import { RunLine, useRuleNames } from './AutomationField';
import { useTaskWords } from './parts';
import { useListSorts } from './sorts';
import { FailedRead, TaskOfPage } from './TaskOfPage';
import '../../../../core/i18n/lazy/automation';

/** One run with the words of its rule (the page's names). */
type Item = Run & { readonly org: string; readonly name: string };

const itemKey = (item: Item): string => item.id;
const itemName = (item: Item): string => item.name;

function Row({ item }: RowProps<Item>) {
  return (
    <div className="flex min-w-0 flex-col gap-1 py-1" data-testid="task.rule-runs.row" data-outcome={item.outcome}>
      <RunLine org={item.org} run={item} name={item.name} />
    </div>
  );
}

type Read = {
  readonly status: 'loading' | 'ready' | 'error';
  readonly code?: string;
  readonly items: readonly Run[];
  readonly next: string | null;
};

function RuleRunsPage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const task = useTaskWords(row);
  const { state, userId } = useOrgView(row.org_id);
  const member = state !== null && userId !== null && state.member(userId) !== null;
  const [read, setRead] = useState<Read>({ status: 'loading', items: [], next: null });
  const [asked, setAsked] = useState<{ readonly cursor: string | null; readonly attempt: number }>({
    cursor: null,
    attempt: 0,
  });
  useEffect(() => {
    let live = true;
    readTaskRuns(app.tasks, row.task_id, TASK_RUNS_PAGE, asked.cursor ?? undefined).then(
      (page) => live && setRead((was) => ({ status: 'ready', items: [...was.items, ...page.items], next: page.next })),
      (failure: unknown) =>
        live && setRead((was) => ({ ...was, status: 'error', code: sendErrorCode(failure), next: asked.cursor })),
    );
    return () => {
      live = false;
    };
  }, [app, row.task_id, asked]);
  const readOn = () => {
    setRead((was) => ({ ...was, status: 'loading' }));
    setAsked((was) => ({ cursor: read.next, attempt: was.attempt + 1 }));
  };
  const rules = useMemo(() => [...new Set(read.items.map((run) => run.rule))], [read.items]);
  const names = useRuleNames(row.org_id, rules, member);
  // the labels change with the names read, so they are taken at every render
  const items = read.items.map((run): Item => ({ ...run, org: row.org_id, name: names.label(run.rule) }));
  const sorts = useListSorts(
    items,
    itemKey,
    { given: 'newest', name: itemName },
    {
      hasMore: read.next !== null,
      loading: read.status === 'loading',
      failed: read.status === 'error',
      loadMore: readOn,
    },
  );
  const failedFirst = read.status === 'error' && read.items.length === 0;
  return (
    <FullListPage<Item>
      title={t('automation.task.runs.page-title', { task })}
      back={{
        to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`,
        label: t('automation.task.runs.back'),
      }}
      searchLabel={t('automation.task.runs.search')}
      searchPlaceholder={t('automation.task.runs.search')}
      listId="task.rule-runs"
      items={items}
      getKey={itemKey}
      sorts={sorts}
      Row={Row}
      text={(item) => `${item.name} ${outcomeWord(t, item.outcome)}`}
      ready={read.items.length > 0 || read.status === 'ready'}
      hasMore={read.next !== null}
      loading={read.status === 'loading'}
      failed={read.status === 'error'}
      onLoadMore={readOn}
      testId="task.rule-runs.page"
      rowAttributes={(item) => ({ 'data-testid': 'task.rule-runs.item', 'data-run': item.id })}
      // a further page that failed, or names that could not be read: said above the list
      {...((read.status === 'error' && !failedFirst) || names.failed !== null
        ? {
            intro: (
              <>
                {read.status === 'error' && !failedFirst && (
                  <FailedRead
                    textKey="automation.task.runs.failed"
                    code={read.code!}
                    retry={readOn}
                    retryKey="automation.retry"
                    testId="task.rule-runs.page.more-failed"
                  />
                )}
                {names.failed !== null && (
                  <p className="text-sm text-theme-text-muted" data-testid="task.rule-runs.page.names-failed">
                    {t('automation.task.names.failed', { reason: error(names.failed).title })}
                  </p>
                )}
              </>
            ),
          }
        : {})}
      empty={
        failedFirst ? (
          <FailedRead
            textKey="automation.task.runs.failed"
            code={read.code!}
            retry={readOn}
            retryKey="automation.retry"
            testId="task.rule-runs.page.failed"
          />
        ) : (
          <p className="text-sm text-theme-text-muted" data-testid="task.rule-runs.page.empty" data-state={read.status}>
            {read.status === 'loading' ? t('automation.task.runs.loading') : t('automation.task.runs.empty')}
          </p>
        )
      }
    />
  );
}

export function RuleRunsScreen() {
  return <TaskOfPage testId="task.rule-runs.page">{(row) => <RuleRunsPage key={row.task_id} row={row} />}</TaskOfPage>;
}
