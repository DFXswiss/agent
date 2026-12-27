// The two full lists of the costs of a task (12-billing.md section 9; calm pages C4), sub-pages of the task page, whose
// tab "Costs" shows the first ten of each and "Show all" to here (`task-tabs/charges/ChargesTab.tsx`). The charges per
// session, `/o/:org/t/:task/charges`: every session of the task, newest first, read in pages of 100 as the list is
// scrolled. The charges per person, `/o/:org/t/:task/charges/people`: every person of the hub's answer, which comes
// whole with the newest page of the sessions. A failed read of a further page is said above the list with "Read again",
// a failed first read instead of the list.
import { useCallback, useState } from 'react';
import { CHARGES_FIRST, loadTaskChargesPage } from '../../../core/billing/billing';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { sessionKey, SessionRow } from '../../task-tabs/charges/ChargesTab';
import { personAttributes, personKey, type PersonUsage, PersonUsageRow, usePersonLabel } from '../../task-tabs/people';
import { sameValue } from '../members/lists';
import { PagedNotes } from '../members/PagedNotes';
import { type PagedList, usePagedList } from '../members/usePagedList';
import { useTaskWords } from './work/parts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/watching';

/** The way back to the tab of the task that shows the first ten. */
function useBack(row: TaskRow) {
  const { t } = useI18n();
  return {
    to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=charges`,
    label: t('watching.page.back'),
  };
}

/** What stands instead of the list: its failed first read with "Read again", else that it loads or is empty. */
function Nothing<T>(props: {
  readonly list: PagedList<T>;
  readonly again: () => void;
  readonly testId: string;
}) {
  const { list, testId } = props;
  const { t } = useI18n();
  if (list.rows === null && list.code !== null)
    return (
      <FailedRead textKey="billing.load-failed" code={list.code} retry={props.again} testId={`${testId}.failed`} />
    );
  return (
    <p className="text-sm text-gray-600" data-testid={`${testId}.empty`}>
      {t(list.rows === null ? 'billing.loading' : 'billing.task.empty')}
    </p>
  );
}

function SessionsPage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const back = useBack(row);
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  const read = useCallback(
    (before: string | null) => loadTaskChargesPage(app.tasks, row.task_id, before),
    [app, row.task_id],
  );
  const list = usePagedList(read, sessionKey, round);
  return (
    <FullListPage
      title={t('billing.task.sessions.page', { task })}
      back={back}
      listId="task.charges"
      items={list.rows ?? []}
      getKey={sessionKey}
      Row={SessionRow}
      same={sameValue}
      ready={list.rows !== null}
      hasMore={list.more}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="task.charges.page"
      {...((list.truncated || (list.rows !== null && list.code !== null)) && {
        intro: (
          <>
            <PagedNotes list={list} note="billing.task.truncated" testId="task.charges.page" />
            {list.code !== null && (
              <FailedRead
                textKey="billing.load-failed"
                code={list.code}
                retry={list.paging.failed ? list.paging.loadMore : again}
                testId="task.charges.page.more-failed"
              />
            )}
          </>
        ),
      })}
      empty={<Nothing list={list} again={again} testId="task.charges.page" />}
    />
  );
}

function PeoplePage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const back = useBack(row);
  const label = usePersonLabel(row.org_id);
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  const read = useCallback(async () => {
    const page = await loadTaskChargesPage(app.tasks, row.task_id, null, CHARGES_FIRST);
    const rows = (page.people ?? []).map((person): PersonUsage => ({ org: row.org_id, row: person }));
    return { rows, nextBefore: null, truncated: false };
  }, [app, row.org_id, row.task_id]);
  const list = usePagedList(read, personKey, round);
  return (
    <FullListPage<PersonUsage>
      title={t('billing.task.people.page', { task })}
      back={back}
      searchLabel={t('billing.task.people.search')}
      searchPlaceholder={t('billing.task.people.search')}
      listId="task.charges.people"
      items={list.rows ?? []}
      getKey={personKey}
      Row={PersonUsageRow}
      same={sameValue}
      rowAttributes={personAttributes}
      text={(item) => label(item.row.userId)}
      ready={list.rows !== null}
      testId="task.charges.people.page"
      empty={<Nothing list={list} again={again} testId="task.charges.people.page" />}
    />
  );
}

export function ChargesScreen() {
  return <TaskOfPage testId="task.charges.page">{(row) => <SessionsPage key={row.task_id} row={row} />}</TaskOfPage>;
}

export function ChargesPeopleScreen() {
  return (
    <TaskOfPage testId="task.charges.people.page">{(row) => <PeoplePage key={row.task_id} row={row} />}</TaskOfPage>
  );
}
