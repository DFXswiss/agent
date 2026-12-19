// The overview of the cost monitoring (ADR-1010, 06-web.md section 9.3, route `/o/:org/costs`, right org:member), a
// calm landing page (ADR-796, 06-web.md section 12.3c) in the look of the prototype's page "Costs" (the DFX Work
// design): the head with the one quiet link to "Who used how much" (the subscription quotas are shares of a flat fee,
// not costs), the period switch; the two headline figures, real (charged) and computed (equivalent at market prices)
// side by side and never added; the people with the highest costs and the most expensive tasks as card tables with
// sortable heads, the first `OVERVIEW_ROWS` of the hub's lists each, with "Show all {n}" to their full lists; then,
// closed until asked for (C6), "By cost type" with the hub's shares as meters, by model (the first five, the rest on
// `/o/:org/costs/models`) and the quantities; the course per bucket is one line chart per type (`CourseCard`, Hour or
// Day in its tools, the period's "Custom" the last option of the bar). Every figure is the hub's
// answer for the period of the address (`useCosts.ts`); a head orders only the rows the page holds.
import '../../../core/i18n/lazy/costs';
import '../../../core/i18n/lazy/calm';
import { Link, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { Card } from '../../calm/Card';
import { Disclosure } from '../../calm/Disclosure';
import { Info } from '../../calm/Info';
import { PageHead } from '../../calm/Page';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import type { RowAttributes } from '../../lists/WindowedList';
import { useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import {
  personAttributes,
  personKey,
  type PersonItem,
  taskAttributes,
  taskItems,
  taskKey,
  type TaskItem,
  usePeople,
  usePersonColumns,
  useTaskColumns,
} from './lists';
import { ByType, CostBar, costsPath, CourseCard, Headline, MAIN, ModelsCard, ReadState } from './parts';
import { useCostOverview, useCostPeriod } from './useCosts';

/** The rows of each list on the overview (at most 10, ADR-796; five keep the page within its height, C2). */
export const OVERVIEW_ROWS = 5;

/** One list of the overview as a card: its title and the hub's count, the card table of its first rows with sortable
 *  heads, and "Show all {n}" to its full list. */
function CostList<T>(props: {
  readonly title: string;
  readonly label: string;
  readonly columns: readonly Column<T>[];
  readonly items: readonly T[];
  readonly getKey: (item: T) => string;
  readonly rowAttributes: (item: T) => RowAttributes;
  readonly total: number;
  readonly allTo: string;
  readonly none: string;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const shown = props.items.slice(0, OVERVIEW_ROWS);
  const sorted = useTableSort(props.columns, shown, { locale });
  return (
    <section className="min-w-0" data-testid={props.testId}>
      <Card title={props.title} count={props.items.length === 0 ? null : props.total}>
        {props.items.length === 0 ? (
          <p className="px-4 pb-4 text-sm text-gray-600" data-testid={`${props.testId}.none`}>
            {props.none}
          </p>
        ) : (
          <>
            <ResponsiveTable
              label={props.label}
              columns={props.columns}
              rows={sorted.rows}
              getKey={props.getKey}
              limit={OVERVIEW_ROWS}
              sort={sorted.sort}
              onSort={sorted.onSort}
              rowAttributes={props.rowAttributes}
              testId={`${props.testId}.list`}
            />
            {/* the way to the full list (ADR-796 C3), in the card's inset below its rows */}
            {props.total > OVERVIEW_ROWS && (
              <div className="border-t border-gray-200 px-4 py-2">
                <Link
                  className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8"
                  to={props.allTo}
                  data-testid={`${props.testId}.overview.show-all`}
                  data-total={props.total}
                >
                  {t('calm.overview.show-all', { count: formatNumber(props.total, locale) })}
                </Link>
              </div>
            )}
          </>
        )}
      </Card>
    </section>
  );
}

const personRow = (item: PersonItem): RowAttributes => ({
  ...personAttributes(item),
  'data-testid': 'costs.person.row',
});
const taskRow = (item: TaskItem): RowAttributes => ({ ...taskAttributes(item), 'data-testid': 'costs.task.row' });

export function CostsScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const state = useCostPeriod();
  const read = useCostOverview(org, state.query, 'top');
  const answer = read.answer;
  const people = usePeople(org, answer?.people ?? [], state.search);
  const tasks = answer === null ? [] : taskItems(org, answer.topTasks, people.name, state.search);
  const personColumns = usePersonColumns();
  const taskColumns = useTaskColumns();
  const base = costsPath(org);
  const empty = answer !== null && answer.totals.realMicroUsd === 0 && answer.totals.computedMicroUsd === 0;
  return (
    <main className={MAIN} data-testid="costs.page">
      <PageHead
        info={
          <Info topic={t('costs.title')} testId="costs.info">
            {t('costs.intro')}
          </Info>
        }
        title={<span data-testid="costs.title">{t('costs.title')}</span>}
        tools={
          <Link
            className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline"
            to="/subscriptions/usage"
            data-testid="costs.quotas"
          >
            {t('costs.quotas')}
          </Link>
        }
        testId="costs.head"
      />
      <CostBar
        org={org}
        current="overview"
        state={state}
        bucket={answer?.bucket ?? null}
        refused={read.refused}
        reload={read.reload}
      />
      <ReadState read={read} asked={state.query !== null} />
      {answer !== null && (
        <>
          {empty && (
            <p className="text-sm text-gray-700" data-testid="costs.empty">
              {t('costs.empty')}
            </p>
          )}
          <Headline view={answer} />
          {/* the course per bucket in a card of its own, open as the prototype's chart, Hour or Day in its tools */}
          <CourseCard view={answer} state={state} />
          <ModelsCard view={answer} allTo={`${base}/models${state.search}`} />
          <div className="flex min-w-0 flex-col gap-4 md:gap-6">
            <CostList
              title={t('costs.people.title')}
              label={t('costs.people.list')}
              columns={personColumns}
              items={people.items}
              getKey={personKey}
              rowAttributes={personRow}
              // the overview's totals always count the people and the tasks
              total={answer.totals.people!}
              allTo={`${base}/people${state.search}`}
              none={t('costs.people.none')}
              testId="costs.people"
            />
            <CostList
              title={t('costs.tasks.title')}
              label={t('costs.tasks.list')}
              columns={taskColumns}
              items={tasks}
              getKey={taskKey}
              rowAttributes={taskRow}
              total={answer.totals.tasks}
              allTo={`${base}/tasks${state.search}`}
              none={t('costs.tasks.none')}
              testId="costs.tasks"
            />
          </div>
          {/* the details, closed until asked for (C6 of section 12.3c); the address keeps them open for a link */}
          <Disclosure summary={t('costs.types.title')} urlKey="types" testId="costs.types-detail">
            <ByType view={answer} modelsTo={`${base}/models${state.search}`} models={false} />
          </Disclosure>
        </>
      )}
    </main>
  );
}
