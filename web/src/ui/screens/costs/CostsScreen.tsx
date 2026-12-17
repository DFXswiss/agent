// The overview of the cost monitoring (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs`, right org:member), a
// calm landing page (ADR-796, 06-web.md section 12.3c): the period switch; the two headline figures, real (charged)
// and computed (equivalent at market prices) side by side and never added; the people with the highest costs and the
// most expensive tasks, the first `OVERVIEW_ROWS` of the hub's lists each, with "Show all {n}" to their full lists;
// then, closed until asked for (C6), "By cost type" with the hub's shares as bars, by model (the first five, the rest
// on `/o/:org/costs/models`) and the quantities, and the course per bucket stacked by type. Every figure is the hub's answer for the period of the address (`useCosts.ts`). The subscription quotas
// are shares of a flat fee, not costs: one quiet link leads to "Who used how much" for them.
import '../../../core/i18n/lazy/costs';
import { Link, useParams } from 'react-router-dom';
import { Disclosure } from '../../calm/Disclosure';
import { Overview, OverviewList } from '../../calm/Overview';
import { useI18n } from '../../i18n';
import {
  personAttributes,
  personKey,
  PersonRow,
  taskAttributes,
  taskItems,
  taskKey,
  TaskRow,
  usePeople,
} from './lists';
import { ByType, costsPath, Course, Headline, MAIN, PeriodBar, ReadState } from './parts';
import { useCostOverview, useCostPeriod } from './useCosts';

/** The rows of each list on the overview (at most 10, ADR-796; five keep the page within its height, C2). */
export const OVERVIEW_ROWS = 5;

export function CostsScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const read = useCostOverview(org, state.query, 'top');
  const answer = read.answer;
  const people = usePeople(org, answer?.people ?? [], state.search);
  const tasks = answer === null ? [] : taskItems(org, answer.topTasks, people.name, state.search);
  const base = costsPath(org);
  const empty = answer !== null && answer.totals.realMicroUsd === 0 && answer.totals.computedMicroUsd === 0;
  return (
    <main className={`${MAIN} lg:max-w-7xl`} data-testid="costs.page">
      {/* the heading and the period switch side by side where there is room */}
      <div className="flex min-w-0 flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
        <header className="flex min-w-0 flex-col gap-1">
          <h1 className="text-[26px] leading-8 font-bold tracking-tight" data-testid="costs.title">
            {t('costs.title')}
          </h1>
          <p className="text-sm text-gray-700">
            {t('costs.intro')}{' '}
            <Link className="text-blue-800 underline" to="/subscriptions/usage" data-testid="costs.quotas">
              {t('costs.quotas')}
            </Link>
          </p>
        </header>
        <PeriodBar state={state} bucket={answer?.bucket ?? null} refused={read.refused} />
      </div>
      <ReadState read={read} asked={state.query !== null} />
      {answer !== null && (
        <>
          {empty && (
            <p className="text-gray-700" data-testid="costs.empty">
              {t('costs.empty')}
            </p>
          )}
          <Headline view={answer} />
          <div className="grid min-w-0 grid-cols-1 gap-4 lg:grid-cols-2">
            <section className="flex min-w-0 flex-col gap-2" data-testid="costs.people">
              <h2 className="font-semibold">{t('costs.people.title')}</h2>
              {people.items.length === 0 ? (
                <p className="text-sm text-gray-600" data-testid="costs.people.none">
                  {t('costs.people.none')}
                </p>
              ) : (
                <Overview
                  // the overview's totals always count the people and the tasks
                  total={answer.totals.people!}
                  limit={OVERVIEW_ROWS}
                  allTo={`${base}/people${state.search}`}
                  testId="costs.people.overview"
                >
                  <OverviewList
                    items={people.items}
                    getKey={personKey}
                    Row={PersonRow}
                    label={t('costs.people.list')}
                    limit={OVERVIEW_ROWS}
                    rowAttributes={personAttributes}
                    testId="costs.people.list"
                  />
                </Overview>
              )}
            </section>
            <section className="flex min-w-0 flex-col gap-2" data-testid="costs.tasks">
              <h2 className="font-semibold">{t('costs.tasks.title')}</h2>
              {tasks.length === 0 ? (
                <p className="text-sm text-gray-600" data-testid="costs.tasks.none">
                  {t('costs.tasks.none')}
                </p>
              ) : (
                <Overview
                  total={answer.totals.tasks}
                  limit={OVERVIEW_ROWS}
                  allTo={`${base}/tasks${state.search}`}
                  testId="costs.tasks.overview"
                >
                  <OverviewList
                    items={tasks}
                    getKey={taskKey}
                    Row={TaskRow}
                    label={t('costs.tasks.list')}
                    limit={OVERVIEW_ROWS}
                    rowAttributes={taskAttributes}
                    testId="costs.tasks.list"
                  />
                </Overview>
              )}
            </section>
          </div>
          {/* the details, closed until asked for (C6 of section 12.3c); the address keeps them open for a link */}
          <Disclosure summary={t('costs.types.title')} urlKey="types" testId="costs.types-detail">
            <ByType view={answer} modelsTo={`${base}/models${state.search}`} />
          </Disclosure>
          <Disclosure summary={t('costs.course.title')} urlKey="course" testId="costs.course-detail">
            <Course view={answer} />
          </Disclosure>
        </>
      )}
    </main>
  );
}
