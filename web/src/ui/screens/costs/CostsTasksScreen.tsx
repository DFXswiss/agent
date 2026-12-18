// Every task of the period by cost (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs/tasks`): the full list of
// the overview's most expensive tasks (`?tasks=all`, up to 1000, the hub says when it cut the list), in the hub's
// order (`tasks_sort`: computed or real costs, the task's number), with the period of the overview kept in the
// address and a search by number and person in the rows the page holds (the hub reads no title). Each task names its
// responsible person and leads to its tab "Consumption" where the caller reads it.
import '../../../core/i18n/lazy/costs';
import { useParams } from 'react-router-dom';
import { TASK_SORTS, type TaskSort } from '../../../core/costs/costs';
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
import { CostBar, costsPath, ReadState, StaleFailure, Truncated } from './parts';
import { useCostOverview, useCostPeriod } from './useCosts';

export function CostsTasksScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const order = useHubSort<TaskItem, TaskSort>(TASK_SORTS);
  const text = useTaskText();
  const read = useCostOverview(org, state.query, 'tasks', order.sort);
  const answer = read.answer;
  const { name } = usePeople(org, [], state.search);
  const items = answer === null ? [] : taskItems(org, answer.topTasks, name, state.search);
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
      ready={answer !== null}
      tableHead={<TaskHead />}
      page={50}
      intro={
        <>
          <CostBar
            org={org}
            current="tasks"
            state={state}
            bucket={answer?.bucket ?? null}
            refused={read.refused}
            reload={read.reload}
          />
          <StaleFailure read={read} />
          {answer?.tasksTruncated === true && <Truncated cap={answer.limits.tasks} testId="costs.tasks.truncated" />}
        </>
      }
      empty={
        answer === null ? (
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
