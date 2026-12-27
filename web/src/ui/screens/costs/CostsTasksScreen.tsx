// Every task of the period by cost (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs/tasks`): the full list of
// the overview's most expensive tasks (`?part=tasks`, read on page by page while it is scrolled), in the hub's
// order (`tasks_sort`: computed or real costs, the task's number), with the period of the overview kept in the
// address and a search by number and person in the rows the page holds (the hub reads no title). Each task names its
// responsible person and leads to its tab "Consumption" where the caller reads it.
import '../../../core/i18n/lazy/costs';
import { useParams } from 'react-router-dom';
import { partTarget, readTasks, TASK_SORTS, type TaskSort, type TopTask } from '../../../core/costs/costs';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import {
  taskAttributes,
  type TaskItem,
  taskItems,
  taskKey,
  TaskRow,
  TaskHead,
  useHubSort,
  usePeople,
  useTaskText,
} from './lists';
import { CostBar, costsPath, ReadState, StaleFailure } from './parts';
import { useCostList, useCostPeriod } from './useCosts';

const idOf = (row: TopTask): string => row.taskId;

export function CostsTasksScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const order = useHubSort<TaskItem, TaskSort>(TASK_SORTS);
  const text = useTaskText();
  const read = useCostList(
    state.query,
    (query, before) => partTarget(org, null, query, 'tasks', order.sort, before),
    readTasks,
    idOf,
  );
  const { name } = usePeople(org, [], state.search);
  const items = taskItems(org, read.rows, name, state.search);
  return (
    <FullListPage<TaskItem>
      title={t('costs.tasks.page')}
      back={{ to: `${costsPath(org)}${state.search}`, label: t('costs.title') }}
      listId="costs.tasks"
      items={items}
      getKey={taskKey}
      Row={TaskRow}
      rowAttributes={taskAttributes}
      text={text}
      searchLabel={t('costs.tasks.search')}
      ready={read.answer !== null}
      tableHead={<TaskHead />}
      page={50}
      hasMore={read.hasMore}
      loading={read.loadingMore}
      failed={read.error !== null}
      onLoadMore={read.loadMore}
      intro={
        <>
          <CostBar
            org={org}
            current="tasks"
            state={state}
            bucket={null}
            refused={read.refused}
            reload={read.reload}
          />
          <StaleFailure read={read} />
        </>
      }
      empty={
        read.answer === null ? (
          <ReadState read={read} asked={state.query !== null} />
        ) : (
          <p className="text-gray-700" data-testid="costs.empty">
            {t('costs.empty')}
          </p>
        )
      }
      testId="costs.tasks.page"
    />
  );
}
