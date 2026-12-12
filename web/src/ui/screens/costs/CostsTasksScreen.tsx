// Every task of the period by cost (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs/tasks`): the full list of
// the overview's most expensive tasks (`?tasks=all`, up to 1000, the hub says when it cut the list), in the hub's
// order, with the period of the overview kept in the address. Each task names its responsible person and leads to its
// tab "Consumption" where the caller reads it.
import { useParams } from 'react-router-dom';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { taskAttributes, type TaskItem, taskItems, taskKey, TaskRow, usePeople } from './lists';
import { costsPath, PeriodBar, ReadState } from './parts';
import { useCostOverview, useCostPeriod } from './useCosts';

export function CostsTasksScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const read = useCostOverview(org, state.query, 'tasks');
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
      ready={answer !== null}
      page={50}
      intro={
        <>
          <PeriodBar state={state} bucket={answer?.bucket ?? null} refused={read.refused} />
          {answer?.tasksTruncated === true && (
            <p className="text-sm text-gray-600" data-testid="costs.tasks.truncated">
              {t('costs.tasks.truncated')}
            </p>
          )}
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
