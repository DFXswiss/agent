// Every task of one person by cost (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs/people/:user/tasks`): the full
// list of the tasks on the person's page, in the hub's order (`sort`: computed or real costs, the task's number), read
// on page by page with the hub's cursor while it is scrolled (`?part=tasks`), each linking to the task's tab
// "Consumption" where the caller reads it; the period kept in the address and a search by number in the rows the page
// holds (the hub reads no title).
import '../../../core/i18n/lazy/costs';
import { useParams } from 'react-router-dom';
import { partTarget, type PersonTask, readPersonTasks, TASK_SORTS, type TaskSort } from '../../../core/costs/costs';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import {
  personPath,
  taskAttributes,
  TaskHead,
  type TaskItem,
  taskItems,
  taskKey,
  TaskRow,
  useHubSort,
  useTaskText,
} from './lists';
import { PeriodBar, ReadState, StaleFailure, usePersonName } from './parts';
import { useCostList, useCostPeriod } from './useCosts';

const idOf = (row: PersonTask): string => row.taskId;

export function CostsPersonTasksScreen() {
  const { org, user } = useParams() as { org: string; user: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const order = useHubSort<TaskItem, TaskSort>(TASK_SORTS);
  const text = useTaskText();
  const read = useCostList(
    state.query,
    (query, before) => partTarget(org, user, query, 'tasks', order.sort, before),
    readPersonTasks,
    idOf,
  );
  const name = usePersonName(org)(user);
  const items = taskItems(org, read.rows, null, state.search);
  return (
    <FullListPage<TaskItem>
      title={t('costs.person.tasks.page', { name })}
      back={{ to: personPath(org, user, state.search), label: t('costs.person.title', { name }) }}
      listId="costs.person.tasks"
      items={items}
      getKey={taskKey}
      Row={TaskRow}
      rowAttributes={taskAttributes}
      text={text}
      searchLabel={t('costs.person.search')}
      ready={read.answer !== null}
      tableHead={<TaskHead state />}
      page={50}
      hasMore={read.hasMore}
      loading={read.loadingMore}
      failed={read.error !== null}
      onLoadMore={read.loadMore}
      intro={
        <>
          <PeriodBar state={state} bucket={null} refused={read.refused} />
          <StaleFailure read={read} />
        </>
      }
      empty={
        read.answer === null ? (
          <ReadState read={read} asked={state.query !== null} />
        ) : (
          <p className="text-gray-700" data-testid="costs.person.none">
            {t('costs.person.none')}
          </p>
        )
      }
      testId="costs.person.tasks.page"
    />
  );
}
