// The full list of the people of a task (06-web.md section 5.2; calm pages C3): route `/o/:org/t/:task/people`, the
// sub-page of the task page, whose tab "People" shows the first ten and "Show all {n}" to here. Every person as the row
// of the tab, read in pages of 100 as the list is scrolled.
import type { TaskRow } from '../../../core/store/slices/tasks';
import { PEOPLE_READ, type TaskPerson } from '../../../core/tasks/task-people';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import {
  NoPeople,
  PeopleHead,
  type PersonItem,
  personItemAttributes,
  personItemKey,
  PersonRow,
  useTaskPeople,
} from '../../task-tabs/participants/PeopleTab';
import { sameValue } from '../members/lists';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/watching';

const NOBODY: readonly TaskPerson[] = [];

function PeoplePage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const { list, item, again } = useTaskPeople(row.org_id, row.task_id, PEOPLE_READ);
  const rows = list.rows ?? NOBODY;
  const items = rows.map(item);
  const sorts = useListSorts(
    items,
    personItemKey,
    { given: { label: t('watching.page.sort.task') }, name: (person) => person.name },
    list.paging,
  );
  return (
    <FullListPage<PersonItem>
      title={t('task.people.page', { task })}
      back={{
        to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=people`,
        label: t('watching.page.back'),
      }}
      searchLabel={t('task.people.search')}
      searchPlaceholder={t('task.people.search')}
      sorts={sorts}
      listId="task.people"
      items={items}
      getKey={personItemKey}
      Row={PersonRow}
      same={sameValue}
      rowAttributes={personItemAttributes}
      tableHead={<PeopleHead />}
      text={(person) => person.name}
      ready={list.rows !== null}
      hasMore={list.more}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="task.people.page"
      {...(list.rows !== null &&
        list.code !== null && {
          intro: (
            <FailedRead
              textKey="task.people.failed"
              code={list.code}
              retry={list.paging.failed ? list.paging.loadMore : again}
              testId="task.people.page.more-failed"
            />
          ),
        })}
      empty={<NoPeople list={list} again={again} />}
    />
  );
}

export function PeopleScreen() {
  return <TaskOfPage testId="task.people.page">{(row) => <PeoplePage key={row.task_id} row={row} />}</TaskOfPage>;
}
