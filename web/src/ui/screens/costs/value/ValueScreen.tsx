// The AI value overview of an organization (ADR-1164 section 7, 06-web.md section 9.3a, route `/o/:org/costs/value`,
// right org:member, feature `ai_value`), a calm landing page (ADR-796): the period switch and the view switch
// "Subscription value" / "API value" in the address; the line that both are comparison values and nothing is charged;
// the headline figures of the chosen view with the comparison of both prices per million tokens and the factor; the
// people and the tasks with the highest value in the chosen view, the first `OVERVIEW_ROWS` of the hub's lists each,
// with "Show all {n}" to their full lists; then, closed until asked for (C6), the models (the first five, the rest on
// `/o/:org/costs/value/models`) and the course per bucket; last one line with the way to the subscription assumptions
// (their one place is `/o/:org/costs/value/assumptions`). While the hub has the cost monitoring on, a link below the
// headline leads to its overview, where the API value's token costs are its computed token costs. Every figure and
// order is the hub's answer for the period and view of the address (`useValue.ts`); the view only chooses which of the
// hub's figures and orders the page shows.
import '../../../../core/i18n/lazy/value';
import { Link, useParams } from 'react-router-dom';
import { Disclosure } from '../../../calm/Disclosure';
import { Info, InfoRow } from '../../../calm/Info';
import { Overview, OverviewList } from '../../../calm/Overview';
import { useI18n } from '../../../i18n';
import { costsPath, LINK, MODELS_SHOWN, PeriodBar, ReadState, usePersonName } from '../parts';
import { useCostPeriod } from '../useCosts';
import {
  CostsLink,
  ModelRow,
  modelAttributes,
  modelKey,
  NotCharged,
  PersonRow,
  personAttributes,
  personKey,
  QUIET,
  TaskRow,
  taskAttributes,
  taskKey,
  ValueCourse,
  ValueHeadline,
  ViewSwitch,
} from './parts';
import { useValueRead, useValueView, valuePath, viewSearch } from './useValue';

/** The rows of each list on the overview (as the costs overview: five keep the page within its height, C2). */
export const OVERVIEW_ROWS = 5;

/** The page container (`PAGE` of `calm/Page.tsx`: the whole content column, the same inset) with the gap of the phone
 *  at 12 px instead of 16 px (written out: two gap classes on one element would leave the order of the stylesheet to
 *  decide). */
export const PHONE_MAIN = 'flex w-full min-w-0 flex-col gap-3 p-4 md:gap-6 md:p-6 md:pb-8 lg:px-8';

export function ValueScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const period = useCostPeriod();
  const { view, setView } = useValueView();
  const read = useValueRead(org, period.query, view);
  const answer = read.answer;
  const name = usePersonName(org);
  const search = viewSearch(period.search, view);
  const base = valuePath(org);
  return (
    // below `md` the blocks stand one below the other with a gap of 12 px instead of 16 px: with the figures, the two lists
    // of five and the details the page was 2 533 px high on a phone, one pixel over the 2 532 px of a landing page
    // (06-web.md section 12.3c C2); nothing it shows changes
    <main className={PHONE_MAIN} data-testid="value.page">
      <div className="flex min-w-0 flex-col gap-3 md:gap-4 lg:flex-row lg:items-end lg:justify-between">
        <header className="flex min-w-0 flex-col gap-1">
          <InfoRow
            info={
              <Info topic={t('value.title')} testId="value.info">
                {t('value.intro')}
              </Info>
            }
          >
            <h1 className="text-[26px] leading-8 font-bold tracking-tight" data-testid="value.title">
              {t('value.title')}
            </h1>
          </InfoRow>
          <NotCharged />
        </header>
        {/* the course of this page is closed until asked for: Hour or Day stands beside the period */}
        <PeriodBar state={period} bucket={answer?.bucket ?? null} refused={read.refused} withBucket />
      </div>
      <ViewSwitch view={view} setView={setView} />
      <ReadState read={read} asked={period.query !== null} area="value" />
      {answer !== null && (
        <>
          {answer.assumptions.includes('no_tokens') && (
            <p className="text-gray-700" data-testid="value.empty">
              {t('value.empty')}
            </p>
          )}
          <ValueHeadline answer={answer} view={view} />
          <CostsLink to={`${costsPath(org)}${period.search}`} text={t('value.costs.link')} testId="value.costs.link" />
          <div className="grid min-w-0 grid-cols-1 gap-3 md:gap-4 lg:grid-cols-2">
            <section className="flex min-w-0 flex-col gap-2" data-testid="value.people">
              <h2 className="font-semibold">{t(`value.people.title.${view}`)}</h2>
              {answer.people.length === 0 ? (
                <p className={QUIET} data-testid="value.people.none">
                  {t('value.people.none')}
                </p>
              ) : (
                <Overview
                  total={answer.totals.people}
                  limit={OVERVIEW_ROWS}
                  allTo={`${base}/people${search}`}
                  testId="value.people.overview"
                >
                  <OverviewList
                    items={answer.people.map((row) => ({ row, view, name: name(row.userId) }))}
                    getKey={personKey}
                    Row={PersonRow}
                    label={t(`value.people.title.${view}`)}
                    limit={OVERVIEW_ROWS}
                    rowAttributes={personAttributes}
                    testId="value.people.list"
                  />
                </Overview>
              )}
            </section>
            <section className="flex min-w-0 flex-col gap-2" data-testid="value.tasks">
              <h2 className="font-semibold">{t(`value.tasks.title.${view}`)}</h2>
              {answer.tasks.length === 0 ? (
                <p className={QUIET} data-testid="value.tasks.none">
                  {t('value.tasks.none')}
                </p>
              ) : (
                <Overview
                  total={answer.totals.tasks}
                  limit={OVERVIEW_ROWS}
                  allTo={`${base}/tasks${search}`}
                  testId="value.tasks.overview"
                >
                  <OverviewList
                    items={answer.tasks.map((row) => ({ row, view, org, responsible: name(row.responsibleId) }))}
                    getKey={taskKey}
                    Row={TaskRow}
                    label={t(`value.tasks.title.${view}`)}
                    limit={OVERVIEW_ROWS}
                    rowAttributes={taskAttributes}
                    testId="value.tasks.list"
                  />
                </Overview>
              )}
            </section>
          </div>
          {/* the details, closed until asked for (C6); the address keeps them open for a link */}
          <Disclosure summary={t('value.models.title')} urlKey="models" testId="value.models">
            {answer.models.length === 0 ? (
              <p className={QUIET} data-testid="value.models.none">
                {t('value.models.none')}
              </p>
            ) : (
              <Overview
                total={answer.modelsCount}
                limit={MODELS_SHOWN}
                allTo={`${base}/models${search}`}
                testId="value.models.overview"
              >
                <OverviewList
                  items={answer.models.map((row) => ({ row, view }))}
                  getKey={modelKey}
                  Row={ModelRow}
                  label={t('value.models.title')}
                  limit={MODELS_SHOWN}
                  rowAttributes={modelAttributes}
                  testId="value.models.list"
                />
              </Overview>
            )}
          </Disclosure>
          <Disclosure summary={t('value.course.title')} urlKey="course" testId="value.course-detail">
            <ValueCourse answer={answer} view={view} />
          </Disclosure>
          {/* the subscription assumptions have their one place on the assumptions page: here only the way there */}
          <p
            className="flex min-w-0 flex-wrap items-center gap-x-2 text-sm text-gray-700"
            data-testid="value.assumptions.way"
          >
            <span>{t('value.assumptions.line')}</span>
            <Link className={LINK} to={`${base}/assumptions${search}`} data-testid="value.assumptions.link">
              {t('value.assumptions.link')}
            </Link>
          </p>
        </>
      )}
    </main>
  );
}
