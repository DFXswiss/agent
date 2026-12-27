// The full lists of the AI value overview (ADR-1164 section 7, 06-web.md section 9.3a), sub-pages with their own
// address (C4): every task of the period (`/o/:org/costs/value/tasks`, `?tasks=all`, up to the hub's cap), every person
// (`/o/:org/costs/value/people`, `?people=all`) and every model (`/o/:org/costs/value/models`). Each shows the chosen
// view's value of its rows, in the hub's order (`tasks_sort`, `people_sort`, `models_sort`: the chosen view's value,
// the tokens in the API view, the task's number or the number of tasks; the client orders nothing), with the period
// and the view of the overview kept in the address, a search in the rows the page holds and the hub's line when it
// cut the list. The models page shows the per-model tokens and token value of the cost monitoring's
// `/o/:org/costs/models` too, kept for the comparison of both values (06-web.md section 9.3a); while the hub has the
// cost monitoring on, it links there.
import '../../../../core/i18n/lazy/value';
import { type ReactNode, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { SORT_KEY } from '../../../../core/calm/query';
import { sortOf } from '../../../../core/costs/costs';
import {
  type ValueAnswer,
  type ValueModel,
  type ValueScope,
  valueSorts,
  type ValueView,
} from '../../../../core/costs/value';
import { FullListPage, type SortDef } from '../../../calm/FullListPage';
import { useQueryParam } from '../../../calm/useQuery';
import { useI18n } from '../../../i18n';
import { costsPath, PeriodBar, ReadState, StaleFailure, Truncated, usePersonName } from '../parts';
import { type CostPeriodState, type CostRead, useCostPeriod } from '../useCosts';
import {
  CostsLink,
  ModelRow,
  modelAttributes,
  modelKey,
  type PersonItem,
  PersonRow,
  personAttributes,
  personKey,
  type TaskItem,
  TaskRow,
  taskAttributes,
  taskKey,
  useModelName,
  ValueInfo,
  type ViewItem,
  ViewSwitch,
} from './parts';
import { useValueRead, useValueView, valuePath, viewSearch } from './useValue';

/** A row keeps its place: the hub has ordered the list (the client orders nothing, E-58). */
const hubOrder = (): number => 0;

/** The order control of a full list over the hub's orders of `scope` in `view` (`?sort=` in the address); the chosen
 *  order goes to the hub. */
function useValueSort<T>(view: ValueView, scope: Exclude<ValueScope, 'top'>) {
  const { t } = useI18n();
  const [value] = useQueryParam(SORT_KEY);
  const sorts = useMemo<SortDef<T>[]>(
    () => valueSorts(view, scope).map((id) => ({ id, label: t(`value.sort.${id}`), compare: hubOrder })),
    [view, scope, t],
  );
  return { sort: sortOf(valueSorts(view, scope), value), sorts };
}

/** What the three pages share: the period and the view of the address, the order and the hub's answer. */
function useList<T>(scope: Exclude<ValueScope, 'top'>) {
  const { org } = useParams() as { org: string };
  const period = useCostPeriod();
  const { view, setView } = useValueView();
  const order = useValueSort<T>(view, scope);
  const read = useValueRead(org, period.query, view, scope, order.sort);
  return { org, period, view, setView, order, read, back: `${valuePath(org)}${viewSearch(period.search, view)}` };
}

/** What the parts of a page read of `useList`. */
interface ListState {
  readonly period: CostPeriodState;
  readonly view: ValueView;
  readonly setView: (view: ValueView) => void;
  readonly read: CostRead<ValueAnswer>;
}

/** Above the rows: the period, the view, a failed re-read beside the rows, the hub's line of a cut list, and `children`
 *  (the models page's way to the cost monitoring's list of the same models). */
function Intro({
  list,
  truncated,
  cap,
  testId,
  children,
}: {
  readonly list: ListState;
  readonly truncated: boolean;
  readonly cap: number;
  readonly testId: string;
  readonly children?: ReactNode;
}) {
  return (
    <>
      <PeriodBar state={list.period} bucket={list.read.answer?.bucket ?? null} refused={list.read.refused} />
      <ViewSwitch view={list.view} setView={list.setView} />
      {children}
      <StaleFailure read={list.read} area="value" />
      {truncated && <Truncated cap={cap} testId={testId} />}
    </>
  );
}

/** The line of a page without rows: the read's state until it is there, then that the period has none. */
function Empty({ list, none, testId }: { readonly list: ListState; readonly none: string; readonly testId: string }) {
  if (list.read.answer === null) return <ReadState read={list.read} asked={list.period.query !== null} area="value" />;
  return (
    <p className="text-gray-700" data-testid={testId}>
      {none}
    </p>
  );
}

export function ValueTasksScreen() {
  const { t } = useI18n();
  const list = useList<TaskItem>('tasks');
  const name = usePersonName(list.org);
  const answer = list.read.answer;
  const items: TaskItem[] = (answer?.tasks ?? []).map((row) => ({
    row,
    view: list.view,
    org: list.org,
    responsible: name(row.responsibleId),
  }));
  return (
    <FullListPage<TaskItem>
      title={t(`value.tasks.page.${list.view}`)}
      info={<ValueInfo topic={t(`value.tasks.page.${list.view}`)} />}
      back={{ to: list.back, label: t('value.title') }}
      listId="value.tasks"
      items={items}
      getKey={taskKey}
      Row={TaskRow}
      rowAttributes={taskAttributes}
      text={(item) => `${t('costs.task.number', { number: item.row.number })} ${item.responsible}`}
      searchLabel={t('value.tasks.search')}
      sorts={list.order.sorts}
      ready={answer !== null}
      page={50}
      intro={
        <Intro
          list={list}
          truncated={answer?.tasksTruncated === true}
          cap={answer?.limits.tasks ?? 0}
          testId="value.tasks.truncated"
        />
      }
      empty={<Empty list={list} none={t('value.tasks.none')} testId="value.tasks.empty" />}
      testId="value.tasks.page"
    />
  );
}

export function ValuePeopleScreen() {
  const { t } = useI18n();
  const list = useList<PersonItem>('people');
  const name = usePersonName(list.org);
  const answer = list.read.answer;
  const items: PersonItem[] = (answer?.people ?? []).map((row) => ({ row, view: list.view, name: name(row.userId) }));
  return (
    <FullListPage<PersonItem>
      title={t(`value.people.page.${list.view}`)}
      info={<ValueInfo topic={t(`value.people.page.${list.view}`)} />}
      back={{ to: list.back, label: t('value.title') }}
      listId="value.people"
      items={items}
      getKey={personKey}
      Row={PersonRow}
      rowAttributes={personAttributes}
      text={(item) => item.name}
      searchLabel={t('value.people.search')}
      sorts={list.order.sorts}
      ready={answer !== null}
      page={50}
      intro={
        <Intro
          list={list}
          truncated={answer?.peopleTruncated === true}
          cap={answer?.limits.people ?? 0}
          testId="value.people.truncated"
        />
      }
      empty={<Empty list={list} none={t('value.people.none')} testId="value.people.empty" />}
      testId="value.people.page"
    />
  );
}

export function ValueModelsScreen() {
  const { t } = useI18n();
  const list = useList<ViewItem<ValueModel>>('models');
  const modelName = useModelName();
  const answer = list.read.answer;
  const items = (answer?.models ?? []).map((row) => ({ row, view: list.view }));
  return (
    <FullListPage<ViewItem<ValueModel>>
      title={t(`value.models.page.${list.view}`)}
      info={<ValueInfo topic={t(`value.models.page.${list.view}`)} />}
      back={{ to: list.back, label: t('value.title') }}
      listId="value.models"
      items={items}
      getKey={modelKey}
      Row={ModelRow}
      rowAttributes={modelAttributes}
      text={(item) => modelName(item.row)}
      searchLabel={t('value.models.search')}
      sorts={list.order.sorts}
      ready={answer !== null}
      page={50}
      intro={
        <Intro
          list={list}
          truncated={answer?.modelsTruncated === true}
          cap={answer?.limits.models ?? 0}
          testId="value.models.truncated"
        >
          <CostsLink
            to={`${costsPath(list.org)}/models${list.period.search}`}
            text={t('value.costs.models')}
            testId="value.costs.models"
          />
        </Intro>
      }
      empty={<Empty list={list} none={t('value.models.none')} testId="value.models.empty" />}
      testId="value.models.page"
    />
  );
}
