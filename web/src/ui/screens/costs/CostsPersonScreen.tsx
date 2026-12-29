// One person of the cost monitoring (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs/people/:user`): the
// drill-down person -> tasks -> task consumption. The person's two headline figures (real and computed, never added),
// the course open in its card (as the prototype's page of a person), the split by type (its tokens by model: the first
// five, then the person's full list `.../models`) closed until asked for (C6; `?types=1`), then the person's first
// tasks in the hub's order, as many as the overview shows (`OVERVIEW_ROWS`: with ten the page was 1 604 px high on the
// desktop, over C2), with "Show all {n}" to the full list `.../tasks` with its search (also when they are all), each linking to the task's tab
// "Consumption" where the caller reads it. A person without costs in the period answers zeros. The period is the
// overview's, kept in the address.
import '../../../core/i18n/lazy/costs';
import { Link, Navigate, useLocation, useParams } from 'react-router-dom';
import { SORT_KEY } from '../../../core/calm/query';
import { Disclosure } from '../../calm/Disclosure';
import { PageHead } from '../../calm/Page';
import { useI18n } from '../../i18n';
import type { RowAttributes } from '../../lists/WindowedList';
import { CostList } from './CostList';
import { OVERVIEW_ROWS } from './CostsScreen';
import { personPath, taskAttributes, type TaskItem, taskItems, taskKey, useTaskColumns } from './lists';
import { ByType, costsPath, CourseCard, Headline, MAIN, PeriodBar, ReadState, usePersonName } from './parts';
import { useCostPerson, useCostPeriod } from './useCosts';

const taskRow = (item: TaskItem): RowAttributes => ({ ...taskAttributes(item), 'data-testid': 'costs.task.row' });

/** The page; an address of before with an order or a search of the tasks (`?sort=`, `#q=`) leads to their list. */
export function CostsPersonScreen() {
  const { org, user } = useParams() as { org: string; user: string };
  const { search, hash } = useLocation();
  if (new URLSearchParams(search).has(SORT_KEY) || new URLSearchParams(hash.slice(1)).has('q'))
    return <Navigate replace to={`${personPath(org, user, '/tasks')}${search}${hash}`} />;
  return <PersonPage org={org} user={user} />;
}

function PersonPage({ org, user }: { readonly org: string; readonly user: string }) {
  const { t } = useI18n();
  const state = useCostPeriod();
  const read = useCostPerson(org, user, state.query, OVERVIEW_ROWS);
  const columns = useTaskColumns(true);
  const name = usePersonName(org)(user);
  const answer = read.answer;
  return (
    <main className={MAIN} data-testid="costs.person.page">
      <PageHead
        title={<span data-testid="costs.person.page.title">{t('costs.person.title', { name })}</span>}
        tools={
          <Link
            className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline"
            to={`${costsPath(org)}${state.search}`}
            data-testid="costs.person.page.back"
          >
            {t('costs.title')}
          </Link>
        }
        testId="costs.person.head"
      />
      <PeriodBar state={state} bucket={answer?.bucket ?? null} refused={read.refused} />
      {/* a failed re-read stands above the figures still shown */}
      <ReadState read={read} asked={state.query !== null} />
      {answer !== null && (
        <>
          <Headline view={answer} />
          {/* the course open in its card, as the prototype's page of a person, Hour or Day in its tools */}
          <CourseCard view={answer} state={state} />
          {/* the details closed until asked for, as on the overview (C6); the address keeps them open for a link */}
          <Disclosure summary={t('costs.types.title')} urlKey="types" testId="costs.types-detail">
            <ByType view={answer} modelsTo={personPath(org, user, `/models${state.search}`)} />
          </Disclosure>
          <CostList
            title={t('costs.person.tasks')}
            label={t('costs.person.tasks')}
            columns={columns}
            items={taskItems(org, answer.tasks, null, state.search)}
            getKey={taskKey}
            rowAttributes={taskRow}
            limit={OVERVIEW_ROWS}
            total={answer.totals.tasks}
            allTo={personPath(org, user, `/tasks${state.search}`)}
            none={t('costs.person.none')}
            linked
            testId="costs.person.tasks"
          />
        </>
      )}
    </main>
  );
}
