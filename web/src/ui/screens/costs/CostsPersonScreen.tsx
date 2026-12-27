// One person of the cost monitoring (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs/people/:user`): the
// drill-down person -> tasks -> task consumption. The person's two headline figures (real and computed, never added),
// the course open in its card (as the prototype's page of a person), the split by type (its tokens by model: the first
// five, then the person's full list `.../models`) closed until asked for (C6; `?types=1`), then the person's tasks in
// the hub's order, 50 per page as the list is scrolled (the
// hub's cursor), each linking to the task's tab "Consumption" where the caller reads it. A person without costs in the
// period answers zeros. The period is the overview's, kept in the address. The tasks in the hub's order (`sort`:
// computed or real costs, the task's number; the end of the list asks the next page in the same order) and a search by
// number in the rows the page holds (the hub reads no title).
import '../../../core/i18n/lazy/costs';
import { useParams } from 'react-router-dom';
import { TASK_SORTS, type TaskSort } from '../../../core/costs/costs';
import { Disclosure } from '../../calm/Disclosure';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { taskAttributes, type TaskItem, taskItems, taskKey, TaskRow, useHubSort, useTaskText, TaskHead } from './lists';
import { ByType, costsPath, CourseCard, Headline, PeriodBar, ReadState, StaleFailure, usePersonName } from './parts';
import { useCostPerson, useCostPeriod } from './useCosts';

export function CostsPersonScreen() {
  const { org, user } = useParams() as { org: string; user: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const order = useHubSort<TaskItem, TaskSort>(TASK_SORTS);
  const text = useTaskText();
  const read = useCostPerson(org, user, state.query, order.sort);
  const name = usePersonName(org)(user);
  const answer = read.answer;
  const items = taskItems(org, read.tasks, null, state.search);
  return (
    <FullListPage<TaskItem>
      title={t('costs.person.title', { name })}
      back={{ to: `${costsPath(org)}${state.search}`, label: t('costs.title') }}
      listId="costs.person.tasks"
      items={items}
      getKey={taskKey}
      Row={TaskRow}
      rowAttributes={taskAttributes}
      text={text}
      searchLabel={t('costs.person.search')}
      ready={answer !== null}
      tableHead={<TaskHead state />}
      page={50}
      hasMore={read.hasMore}
      loading={read.loadingMore}
      failed={read.error !== null}
      onLoadMore={read.loadMore}
      intro={
        <>
          <PeriodBar state={state} bucket={answer?.bucket ?? null} refused={read.refused} />
          <StaleFailure read={read} />
          {answer !== null && (
            <>
              <Headline view={answer} />
              {/* the course open in its card, as the prototype's page of a person, Hour or Day in its tools */}
              <CourseCard view={answer} state={state} />
              {/* the details closed until asked for, as on the overview (C6); the address keeps them open for a link */}
              <Disclosure summary={t('costs.types.title')} urlKey="types" testId="costs.types-detail">
                <ByType
                  view={answer}
                  modelsTo={`${costsPath(org)}/people/${encodeURIComponent(user)}/models${state.search}`}
                />
              </Disclosure>
              <h2 className="font-semibold" data-testid="costs.person.tasks-title">
                {t('costs.person.tasks')}
              </h2>
            </>
          )}
        </>
      }
      empty={
        answer === null ? (
          <ReadState read={read} asked={state.query !== null} />
        ) : (
          <p className="text-gray-700" data-testid="costs.person.none">
            {t('costs.person.none')}
          </p>
        )
      }
      testId="costs.person.page"
    />
  );
}
