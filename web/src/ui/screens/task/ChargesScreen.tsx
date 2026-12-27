// The two full lists of the costs of a task (12-billing.md section 9; calm pages C4), sub-pages of the task page, whose
// tab "Costs" shows the first ten of each and "Show all" to here (`task-tabs/charges/ChargesTab.tsx`). The charges per
// session, `/o/:org/t/:task/charges`: every session of the task, newest first, read in pages of 100 as the list is
// scrolled. The charges per person, `/o/:org/t/:task/charges/people`: every person, the highest amount first, read in
// pages of 100 as well; the names are sealed for the hub, so the search by name reads the further pages by itself. A
// failed read of a further page is said above the list with "Read again", a failed first read instead of the list.
import { useCallback, useState } from 'react';
import { loadTaskChargesPage, loadTaskChargesPeople, type SessionCharges } from '../../../core/billing/billing';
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
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/watching';

const NO_SESSIONS: readonly SessionCharges[] = [];
const NO_PEOPLE: readonly PersonUsage[] = [];

/** The way back to the tab of the task that shows the first ten. */
function useBack(row: TaskRow) {
  const { t } = useI18n();
  return {
    to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=charges`,
    label: t('watching.page.back'),
  };
}

/** What stands instead of the list: its failed first read with "Read again", else that it loads or is empty. */
function Nothing<T>(props: { readonly list: PagedList<T>; readonly again: () => void; readonly testId: string }) {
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

/** What stands above the list: that the hub cut its unpaged answer, and a failed read of a further page. */
function intro<T>(list: PagedList<T>, again: () => void, testId: string) {
  const failed = list.rows !== null && list.code !== null;
  if (!list.truncated && !failed) return {};
  return {
    intro: (
      <>
        <PagedNotes list={list} note="billing.task.truncated" testId={testId} />
        {failed && (
          <FailedRead
            textKey="billing.load-failed"
            code={list.code}
            retry={list.paging.failed ? list.paging.loadMore : again}
            testId={`${testId}.more-failed`}
          />
        )}
      </>
    ),
  };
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
  const rows = list.rows ?? NO_SESSIONS;
  const sorts = useListSorts(rows, sessionKey, { given: 'newest', back: true }, list.paging);
  return (
    <FullListPage
      title={t('billing.task.sessions.page', { task })}
      back={back}
      searchLabel={t('billing.task.sessions.search')}
      searchPlaceholder={t('billing.task.sessions.search')}
      text={sessionKey}
      sorts={sorts}
      listId="task.charges"
      items={rows}
      getKey={sessionKey}
      Row={SessionRow}
      same={sameValue}
      ready={list.rows !== null}
      hasMore={list.more}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="task.charges.page"
      {...intro(list, again, 'task.charges.page')}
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
  const read = useCallback(
    async (before: string | null) => {
      const page = await loadTaskChargesPeople(app.tasks, row.task_id, before);
      return { ...page, rows: page.rows.map((person): PersonUsage => ({ org: row.org_id, row: person })) };
    },
    [app, row.org_id, row.task_id],
  );
  const list = usePagedList(read, personKey, round);
  const rows = list.rows ?? NO_PEOPLE;
  const name = (item: PersonUsage): string => label(item.row.userId);
  const sorts = useListSorts(
    rows,
    personKey,
    { given: { label: t('billing.task.people.sort.amount') }, name },
    list.paging,
  );
  return (
    <FullListPage<PersonUsage>
      title={t('billing.task.people.page', { task })}
      back={back}
      searchLabel={t('billing.task.people.search')}
      searchPlaceholder={t('billing.task.people.search')}
      sorts={sorts}
      listId="task.charges.people"
      items={rows}
      getKey={personKey}
      Row={PersonUsageRow}
      same={sameValue}
      rowAttributes={personAttributes}
      text={name}
      ready={list.rows !== null}
      hasMore={list.more}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="task.charges.people.page"
      {...intro(list, again, 'task.charges.people.page')}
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
