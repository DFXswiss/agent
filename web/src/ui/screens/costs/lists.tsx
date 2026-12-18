// The lists of the cost monitoring (ADR-1010, 06-web.md section 9.3): the people by cost and the tasks by cost – the
// first rows on the overview (`OverviewList`), every one on the sub-pages (`FullListPage`) – and the tasks of one
// person. Each row is the hub's row as it is: the person by name with the link to the person's page, the task by its
// number and title with the link to its tab "Consumption" where the caller reads it, the real and the computed amount
// apart and labeled, the hub's share as a bar and the hub's number of tasks. The order is the hub's.
import '../../../core/i18n/lazy/costs';
import { useCallback, useMemo } from 'react';
import { SORT_KEY } from '../../../core/calm/query';
import { formatCompact, formatNumber } from '../../../core/i18n';
import { type ModelRow, type PersonCosts, type PersonTask, sortOf, type TopTask } from '../../../core/costs/costs';
import { TASK_STATES } from '../../../core/tasks/countdown';
import type { SortDef } from '../../calm/FullListPage';
import { Meter } from '../../calm/Meter';
import type { Column } from '../../calm/ResponsiveTable';
import { StateLabel } from '../../calm/StateLabel';
import { useQueryParam } from '../../calm/useQuery';
import { UsageBar } from '../../calm/UsageBar';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { costsPath, PersonLink, TaskName, useMoney, usePersonName } from './parts';
// the task states in the task list's words (`tasks.state.*`)
import '../../../core/i18n/lazy/tasks';

/** A person of a list with what the page shows of it besides the hub's figures. */
export interface PersonItem {
  readonly person: PersonCosts;
  readonly name: string;
  /** The person's page, with the period of the list. */
  readonly to: string;
}

/** A task of a list with the organization its links lead into and its responsible person. */
export interface TaskItem {
  readonly task: TopTask | PersonTask;
  readonly org: string;
  /** The responsible person (the overview's tasks; null on a person's page, whose tasks are all that person's). */
  readonly responsible: { readonly id: string; readonly name: string; readonly to: string } | null;
}

/** One model of a full list of models: its name, the amounts apart and labeled, the hub's share of the computed token
 *  costs, the tokens. */
export function ModelLine({ item }: RowProps<ModelRow>) {
  const { t, locale } = useI18n();
  const money = useMoney();
  const name = item.modelId ?? t('costs.models.unknown');
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4" data-testid="costs.model.row">
      <span className="min-w-0 break-words" data-testid="costs.model.name">
        {name}
      </span>
      <span className="ml-auto flex min-w-0 flex-wrap items-center gap-x-4 text-sm">
        <span data-testid="costs.row.computed">
          {t('costs.row.computed', { amount: money(item.computedMicroUsd) })}
        </span>
        <span data-testid="costs.row.real">{t('costs.row.real', { amount: money(item.realMicroUsd) })}</span>
        <span className="text-gray-600" data-testid="costs.model.tokens">
          {t('costs.quantities', { tokens: formatCompact(item.tokens, locale) })}
        </span>
        <span className="flex w-28 shrink-0">
          <UsageBar share={item.share} label={t('costs.share.model', { model: name })} testId="costs.model.share" />
        </span>
      </span>
    </div>
  );
}

export const modelAttributes = (row: ModelRow) => ({ 'data-model': row.modelId ?? '' });

/** A row keeps its place: the hub has ordered the list (the client orders nothing, E-58). */
const hubOrder = (): number => 0;

/** The order control of a full list (`FullListPage` `sorts`, `?sort=` in the address) over the hub's `orders`: the
 *  chosen order goes to the hub, which answers the rows in it; each choice keeps the rows as the hub sent them. */
export function useHubSort<T, S extends string>(
  orders: readonly S[],
): { readonly sort: S; readonly sorts: readonly SortDef<T>[] } {
  const { t } = useI18n();
  const [value] = useQueryParam(SORT_KEY);
  const sorts = useMemo(
    () => orders.map((id) => ({ id, label: t(`costs.sort.${id}`), compare: hubOrder })),
    [orders, t],
  );
  return { sort: sortOf(orders, value), sorts };
}

/** The text a search of a list of tasks matches: the task's number and its responsible person (the hub reads no
 *  title, and the client searches the rows it holds). */
export function useTaskText(): (item: TaskItem) => string {
  const { t } = useI18n();
  return useCallback(
    (item: TaskItem) => [t('costs.task.number', { number: item.task.number }), item.responsible?.name ?? ''].join(' '),
    [t],
  );
}

/** The address of a person's page of `org` with the period `search`. */
export const personPath = (org: string, user: string, search: string): string =>
  `${costsPath(org)}/people/${encodeURIComponent(user)}${search}`;

/** Names people by the organization's member list: the items of `list` and the name of any person. */
export function usePeople(
  org: string,
  list: readonly PersonCosts[],
  search: string,
): { readonly items: readonly PersonItem[]; readonly name: (id: string) => string } {
  const name = usePersonName(org);
  return {
    items: list.map((person) => ({ person, name: name(person.userId), to: personPath(org, person.userId, search) })),
    name,
  };
}

/** The tasks of `list` as items; `name` names the responsible person of a task of the overview. */
export function taskItems(
  org: string,
  list: readonly (TopTask | PersonTask)[],
  name: ((id: string) => string) | null,
  search: string,
): TaskItem[] {
  return list.map((task) => ({
    task,
    org,
    responsible:
      name === null || !('responsibleId' in task)
        ? null
        : { id: task.responsibleId, name: name(task.responsibleId), to: personPath(org, task.responsibleId, search) },
  }));
}

export const personKey = (item: PersonItem): string => item.person.userId;
export const personAttributes = (item: PersonItem) => ({ 'data-user': item.person.userId });
export const personText = (item: PersonItem): string => item.name;
export const taskKey = (item: TaskItem): string => item.task.taskId;
export const taskAttributes = (item: TaskItem) => ({
  'data-task': item.task.taskId,
  'data-readable': item.task.readable ? 'yes' : 'no',
});

/** The real and the computed amount of a row, apart and labeled. */
function Amounts({ real, computed }: { readonly real: number; readonly computed: number }) {
  const { t } = useI18n();
  const money = useMoney();
  return (
    <span className="flex min-w-0 flex-wrap gap-x-4 text-sm">
      <span data-testid="costs.row.real">{t('costs.row.real', { amount: money(real) })}</span>
      <span data-testid="costs.row.computed">{t('costs.row.computed', { amount: money(computed) })}</span>
    </span>
  );
}

/** One person: name with the link to the person's page and the number of tasks, the amounts, the hub's share of the
 *  computed costs as a bar. */
export function PersonRow({ item }: RowProps<PersonItem>) {
  const { t, locale } = useI18n();
  return (
    // one line where there is room, else the name and the figures on a line each
    <div className="flex min-w-0 flex-wrap items-center gap-x-4" data-testid="costs.person.row">
      <span className="flex min-w-0 flex-wrap items-center gap-x-2">
        <PersonLink name={item.name} id={item.person.userId} to={item.to} />
        <span className="text-sm text-gray-600" data-testid="costs.person.tasks">
          {item.person.tasks === 1
            ? t('costs.tasks.one')
            : t('costs.tasks.many', { count: formatNumber(item.person.tasks, locale) })}
        </span>
      </span>
      <span className="ml-auto flex min-w-0 items-center gap-x-4">
        <Amounts real={item.person.realMicroUsd} computed={item.person.computedMicroUsd} />
        <span className="flex w-28 shrink-0">
          <UsageBar
            share={item.person.computedShare}
            label={t('costs.share.person', { name: item.name, kind: t('costs.kind.computed') })}
            testId="costs.person.computed-share"
          />
        </span>
      </span>
    </div>
  );
}

/** The columns of the people of the overview's card table (the DFX Work design): the person with the link to the
 *  person's page, the hub's number of tasks, the real and the computed amount apart and labeled, and the hub's share of
 *  the computed costs as the design's meter. Every column orders the rows the page holds; without a choice they
 *  stand in the hub's order. */
export function usePersonColumns(): Column<PersonItem>[] {
  const { t, locale } = useI18n();
  const money = useMoney();
  return useMemo(
    () => [
      {
        id: 'person',
        header: t('costs.col.person'),
        kind: 'title',
        sortable: true,
        cell: (item) => <PersonLink name={item.name} id={item.person.userId} to={item.to} />,
        sortValue: (item) => item.name,
      },
      {
        id: 'tasks',
        header: t('costs.col.tasks'),
        kind: 'num',
        sortable: true,
        cell: (item) => (
          <span data-testid="costs.person.tasks">
            {item.person.tasks === 1
              ? t('costs.tasks.one')
              : t('costs.tasks.many', { count: formatNumber(item.person.tasks, locale) })}
          </span>
        ),
        sortValue: (item) => item.person.tasks,
      },
      {
        id: 'real',
        header: t('costs.col.real'),
        kind: 'num',
        sortable: true,
        cell: (item) => (
          <span data-testid="costs.row.real">{t('costs.row.real', { amount: money(item.person.realMicroUsd) })}</span>
        ),
        sortValue: (item) => item.person.realMicroUsd,
      },
      {
        id: 'computed',
        header: t('costs.col.computed'),
        kind: 'num',
        sortable: true,
        cell: (item) => (
          <span data-testid="costs.row.computed">
            {t('costs.row.computed', { amount: money(item.person.computedMicroUsd) })}
          </span>
        ),
        sortValue: (item) => item.person.computedMicroUsd,
      },
      {
        id: 'share',
        header: t('costs.col.share'),
        kind: 'extra',
        numeric: true,
        sortable: true,
        cell: (item) => (
          <Meter
            value={Math.round(item.person.computedShare * 100)}
            max={100}
            label={t('costs.share.person', { name: item.name, kind: t('costs.kind.computed') })}
            testId="costs.person.computed-share"
          />
        ),
        sortValue: (item) => item.person.computedShare,
      },
    ],
    [t, locale, money],
  );
}

/** The columns of the tasks of the overview's card table: the task, its responsible person, the real and the computed
 *  amount apart and labeled. */
export function useTaskColumns(): Column<TaskItem>[] {
  const { t } = useI18n();
  const money = useMoney();
  return useMemo(
    () => [
      {
        id: 'task',
        header: t('costs.col.task'),
        kind: 'title',
        sortable: true,
        cell: (item) => <TaskName task={item.task} org={item.org} />,
        sortValue: (item) => item.task.number,
      },
      {
        id: 'person',
        header: t('costs.col.person'),
        kind: 'extra',
        sortable: true,
        cell: (item) =>
          item.responsible === null ? null : (
            <PersonLink name={item.responsible.name} id={item.responsible.id} to={item.responsible.to} />
          ),
        sortValue: (item) => item.responsible?.name ?? null,
      },
      {
        id: 'real',
        header: t('costs.col.real'),
        kind: 'num',
        sortable: true,
        cell: (item) => (
          <span data-testid="costs.row.real">{t('costs.row.real', { amount: money(item.task.realMicroUsd) })}</span>
        ),
        sortValue: (item) => item.task.realMicroUsd,
      },
      {
        id: 'computed',
        header: t('costs.col.computed'),
        kind: 'num',
        sortable: true,
        cell: (item) => (
          <span data-testid="costs.row.computed">
            {t('costs.row.computed', { amount: money(item.task.computedMicroUsd) })}
          </span>
        ),
        sortValue: (item) => item.task.computedMicroUsd,
      },
    ],
    [t, money],
  );
}

/** Whether `value` is a task state the task list has a word for (`TASK_STATES`). */
const isTaskState = (value: string | null): value is (typeof TASK_STATES)[number] =>
  (TASK_STATES as readonly (string | null)[]).includes(value);

/** One task: its name (and on a person's page its state where the caller reads it), its responsible person on the
 *  lists of every task, and its amounts. */
export function TaskRow({ item }: RowProps<TaskItem>) {
  const { t } = useI18n();
  const { task } = item;
  // a state this client has no word for is left out
  const state = 'state' in task && isTaskState(task.state) ? task.state : null;
  return (
    // one line where there is room, else the task with its person and the figures on a line each
    <div className="flex min-w-0 flex-wrap items-center gap-x-4" data-testid="costs.task.row">
      <span className="flex min-w-0 flex-wrap items-center gap-x-4">
        <TaskName task={task} org={item.org} />
        {state !== null && <StateLabel label={t(`tasks.state.${state}`)} code={state} testId="costs.task.state" />}
        {item.responsible !== null && (
          <span className="min-w-0 text-sm">
            <PersonLink name={item.responsible.name} id={item.responsible.id} to={item.responsible.to} />
          </span>
        )}
      </span>
      <span className="ml-auto">
        <Amounts real={task.realMicroUsd} computed={task.computedMicroUsd} />
      </span>
    </div>
  );
}
