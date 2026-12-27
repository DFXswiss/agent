// The lists of the cost monitoring (ADR-1010, 06-web.md section 9.3): the people by cost, the tasks by cost and the tasks
// of one person – the first rows on the overview and on the person's page (`CostList`), every one on the sub-pages
// (`FullListPage`). Each row is the hub's row as it is: the person by name with the link to the person's page, the task by its
// number and title with the link to its tab "Consumption" where the caller reads it, the real and the computed amount
// apart and labeled, the hub's share as a bar and the hub's number of tasks. The order is the hub's.
import '../../../core/i18n/lazy/costs';
import { type ReactNode, useCallback, useMemo } from 'react';
import { SORT_KEY } from '../../../core/calm/query';
import { formatCompact, formatNumber } from '../../../core/i18n';
import { type ModelRow, type PersonCosts, type PersonTask, sortOf, type TopTask } from '../../../core/costs/costs';
import { TASK_STATES } from '../../../core/tasks/countdown';
import type { SortDef } from '../../calm/FullListPage';
import { Meter } from '../../calm/Meter';
import { SortArrow } from '../../calm/ResponsiveTable';
import type { Column } from '../../calm/ResponsiveTable';
import { StateLabel } from '../../calm/StateLabel';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { RowMenu } from '../../calm/RowMenu';
import { costsPath, PersonLink, TaskName, useCopyAction, useMoney, usePersonName } from './parts';
// the task states in the task list's words (`tasks.state.*`)
import '../../../core/i18n/lazy/tasks';

/** The full lists in the look of the design's card table (06-web.md section 12.3a, "Tables"): from `md` every row is
 *  a grid of the columns of the list's head (`TableHead`), numbers at the end of their column in the quiet monospace;
 *  below `md` a row is two lines, the title above its figures, the column of the share left out. */
const ROW = 'flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 md:grid md:items-center md:gap-4';
const TITLE = 'min-w-0 basis-full [overflow-wrap:anywhere] font-semibold md:basis-auto';
/** The title of a row with a menu: on a phone the first line beside the menu (`MENU`), which stays at its top right. */
const TITLE_BESIDE_MENU =
  'order-1 min-w-0 basis-[calc(100%-3.5rem)] [overflow-wrap:anywhere] font-semibold md:order-none md:basis-auto';
const NUM = 'order-3 font-mono text-xs text-gray-500 md:order-none md:text-right';
const EXTRA = 'hidden md:block';
const PERSON_GRID = 'md:grid-cols-[minmax(0,1fr)_7rem_9rem_10rem_9rem_2rem]';
const TASK_GRID = 'md:grid-cols-[minmax(0,1fr)_minmax(0,12rem)_9rem_10rem_2rem]';
const MODEL_GRID = 'md:grid-cols-[minmax(0,1fr)_10rem_9rem_8rem_9rem]';
/** The row's menu in a full list: at the top right of the row's first line on a phone, the last column from `md`. */
const MENU = 'order-2 ml-auto shrink-0 self-start md:order-none md:ml-0 md:self-center';

/** An amount of a row: the figure alone where its column names it (the head of the card table from `md`), with the
 *  column's word in front on a phone, whose rows have no head (a number in a reflowed row carries a word). */
function Amount({ word, amount, testId }: { readonly word: string; readonly amount: string; readonly testId: string }) {
  return (
    <span data-testid={testId}>
      <span className="md:hidden">{`${word} `}</span>
      {amount}
    </span>
  );
}

/** The row menu of a person: "Copy ID". */
function PersonMenu({ item }: { readonly item: PersonItem }) {
  const copy = useCopyAction();
  return (
    <RowMenu name={item.name} items={[copy(item.person.userId, 'costs.person.copy-id')]} testId="costs.person.menu" />
  );
}

/** The row menu of a task: "Copy ID" of the task and, on the lists of every task, of its responsible person. */
function TaskMenu({ item }: { readonly item: TaskItem }) {
  const { t } = useI18n();
  const copy = useCopyAction();
  const items = [copy(item.task.taskId, 'costs.task.copy-id')];
  if (item.responsible !== null) items.push(copy(item.responsible.id, 'costs.person.copy-id', item.responsible.name));
  return <RowMenu name={t('costs.task.number', { number: item.task.number })} items={items} testId="costs.task.menu" />;
}

/** The head of a full list as the card table's: the column names on the card's surface with a line below, from `md`
 *  (the rows name their figures in words on a phone). The column names are `Col`s. */
function TableHead({ grid, children }: { readonly grid: string; readonly children: ReactNode }) {
  const { t } = useI18n();
  return (
    <div
      className={`hidden min-w-0 gap-4 border-b border-gray-200 px-4 py-2 text-xs font-medium text-gray-600 md:grid ${grid}`}
      role="group"
      aria-label={t('costs.sort.label')}
      data-testid="costs.list.head"
    >
      {children}
    </div>
  );
}

/** One column name of a `TableHead`; `num`: a column of numbers, named at its end. With `sort` (the hub's order key
 *  of the column: `computed`, `real`, `tasks`, `number`, `tokens`) the name is the button that orders the list by it,
 *  as the design's sortable head: its arrow shows the order, the first click orders descending (the largest first),
 *  a second click ascending. The order is the hub's (`?sort=`, read by `useHubSort`): the click only writes it. */
function Col({ name, num = false, sort }: { readonly name: string; readonly num?: boolean; readonly sort?: string }) {
  const { t } = useI18n();
  const [value, setValue] = useQueryParam(SORT_KEY);
  if (sort === undefined) return <span className={num ? 'text-right' : undefined}>{name}</span>;
  // the hub's default (computed costs, highest first) stands without a key in the address
  const current = value === '' || value === null ? 'computed_desc' : value;
  const direction = current === `${sort}_desc` ? 'desc' : current === `${sort}_asc` ? 'asc' : null;
  const next = direction === 'desc' ? `${sort}_asc` : `${sort}_desc`;
  return (
    <span className={num ? 'flex justify-end' : 'flex'}>
      <button
        type="button"
        className={`-my-2 inline-flex min-h-11 items-center gap-1 whitespace-nowrap rounded font-medium hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 ${
          direction === null ? '' : 'text-gray-900'
        }`}
        aria-pressed={direction !== null}
        aria-label={direction === null ? t('costs.sort.by', { column: name }) : t(`costs.sort.${current}`)}
        onClick={() => setValue(next === 'computed_desc' ? null : next)}
        data-testid="costs.list.sort"
        data-column={sort}
        data-sorted={direction ?? 'none'}
      >
        {name}
        <SortArrow direction={direction} />
      </button>
    </span>
  );
}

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
    <div className={`${ROW} ${MODEL_GRID}`} data-testid="costs.model.row">
      <span className={TITLE} data-testid="costs.model.name">
        {name}
      </span>
      <span className={NUM}>
        <Amount word={t('costs.col.computed')} amount={money(item.computedMicroUsd)} testId="costs.row.computed" />
      </span>
      <span className={NUM}>
        <Amount word={t('costs.col.real')} amount={money(item.realMicroUsd)} testId="costs.row.real" />
      </span>
      <span className={NUM} data-testid="costs.model.tokens">
        {t('costs.quantities', { tokens: formatCompact(item.tokens, locale) })}
      </span>
      <span className={EXTRA}>
        <Meter
          value={Math.round(item.share * 100)}
          max={100}
          label={t('costs.share.model', { model: name })}
          testId="costs.model.share"
        />
      </span>
    </div>
  );
}

/** The head of the full list of the models (the columns of `ModelLine`). */
export function ModelHead() {
  const { t } = useI18n();
  return (
    <TableHead grid={MODEL_GRID}>
      <Col name={t('costs.col.model')} />
      <Col name={t('costs.col.computed')} num sort="computed" />
      <Col name={t('costs.col.real')} num sort="real" />
      <Col name={t('costs.col.tokens')} num sort="tokens" />
      <Col name={t('costs.col.share')} />
    </TableHead>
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

/** The address of a person's page of `org` with the period `search`, or of a list below it (`/tasks` before it). */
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

/** One person: name with the link to the person's page and the number of tasks, the amounts, the hub's share of the
 *  computed costs as a bar. */
export function PersonRow({ item }: RowProps<PersonItem>) {
  const { t, locale } = useI18n();
  const money = useMoney();
  return (
    <div className={`${ROW} ${PERSON_GRID}`} data-testid="costs.person.row">
      <span className={TITLE_BESIDE_MENU}>
        <PersonLink name={item.name} id={item.person.userId} to={item.to} />
      </span>
      <span className={NUM} data-testid="costs.person.tasks">
        {item.person.tasks === 1
          ? t('costs.tasks.one')
          : t('costs.tasks.many', { count: formatNumber(item.person.tasks, locale) })}
      </span>
      <span className={NUM}>
        <Amount word={t('costs.col.real')} amount={money(item.person.realMicroUsd)} testId="costs.row.real" />
      </span>
      <span className={NUM}>
        <Amount
          word={t('costs.col.computed')}
          amount={money(item.person.computedMicroUsd)}
          testId="costs.row.computed"
        />
      </span>
      <span className={EXTRA}>
        <Meter
          value={Math.round(item.person.computedShare * 100)}
          max={100}
          label={t('costs.share.person', { name: item.name, kind: t('costs.kind.computed') })}
          testId="costs.person.computed-share"
        />
      </span>
      <span className={MENU}>
        <PersonMenu item={item} />
      </span>
    </div>
  );
}

/** The head of the full list of the people (the columns of `PersonRow`). */
export function PersonHead() {
  const { t } = useI18n();
  return (
    <TableHead grid={PERSON_GRID}>
      <Col name={t('costs.col.person')} />
      <Col name={t('costs.col.tasks')} num sort="tasks" />
      <Col name={t('costs.col.real')} num sort="real" />
      <Col name={t('costs.col.computed')} num sort="computed" />
      <Col name={t('costs.col.share')} />
      <span className="sr-only">{t('costs.col.actions')}</span>
    </TableHead>
  );
}

/** The columns of the people of the overview's card table (the DFX Work design): the person with the link to the
 *  person's page, the hub's number of tasks, the real and the computed amount apart and labeled, and the hub's share of
 *  the computed costs as the design's meter. A column orders the rows only when they are the whole list (`CostList`). */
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
          <Amount word={t('costs.col.real')} amount={money(item.person.realMicroUsd)} testId="costs.row.real" />
        ),
        sortValue: (item) => item.person.realMicroUsd,
      },
      {
        id: 'computed',
        header: t('costs.col.computed'),
        kind: 'num',
        sortable: true,
        cell: (item) => (
          <Amount
            word={t('costs.col.computed')}
            amount={money(item.person.computedMicroUsd)}
            testId="costs.row.computed"
          />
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
      { id: 'menu', header: t('costs.col.actions'), kind: 'menu', cell: (item) => <PersonMenu item={item} /> },
    ],
    [t, locale, money],
  );
}

/** The state of a task of a person's page; nothing where the hub names none or one this client has no word for. */
function TaskState({ task }: { readonly task: TaskItem['task'] }) {
  const { t } = useI18n();
  if (!('state' in task) || !isTaskState(task.state)) return null;
  return <StateLabel label={t(`tasks.state.${task.state}`)} code={task.state} testId="costs.task.state" />;
}

/** The columns of the tasks of a card table: the task, its responsible person (`person`) or, on a person's page, its
 *  state (`state`), the real and the computed amount apart and labeled. */
export function useTaskColumns(second: 'person' | 'state'): Column<TaskItem>[] {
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
      second === 'state'
        ? {
            id: 'state',
            header: t('costs.col.state'),
            kind: 'extra',
            cell: (item) => <TaskState task={item.task} />,
          }
        : {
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
          <Amount word={t('costs.col.real')} amount={money(item.task.realMicroUsd)} testId="costs.row.real" />
        ),
        sortValue: (item) => item.task.realMicroUsd,
      },
      {
        id: 'computed',
        header: t('costs.col.computed'),
        kind: 'num',
        sortable: true,
        cell: (item) => (
          <Amount
            word={t('costs.col.computed')}
            amount={money(item.task.computedMicroUsd)}
            testId="costs.row.computed"
          />
        ),
        sortValue: (item) => item.task.computedMicroUsd,
      },
      { id: 'menu', header: t('costs.col.actions'), kind: 'menu', cell: (item) => <TaskMenu item={item} /> },
    ],
    [t, money, second],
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
  const money = useMoney();
  return (
    <div className={`${ROW} ${TASK_GRID}`} data-testid="costs.task.row">
      <span className={TITLE_BESIDE_MENU}>
        <TaskName task={task} org={item.org} />
      </span>
      {/* the task's state on a person's page, its responsible person on the lists of every task */}
      <span className="order-3 min-w-0 text-sm md:order-none">
        <TaskState task={task} />
        {item.responsible !== null && (
          <PersonLink name={item.responsible.name} id={item.responsible.id} to={item.responsible.to} />
        )}
      </span>
      <span className={NUM}>
        <Amount word={t('costs.col.real')} amount={money(task.realMicroUsd)} testId="costs.row.real" />
      </span>
      <span className={NUM}>
        <Amount word={t('costs.col.computed')} amount={money(task.computedMicroUsd)} testId="costs.row.computed" />
      </span>
      <span className={MENU}>
        <TaskMenu item={item} />
      </span>
    </div>
  );
}

/** The head of a full list of tasks (the columns of `TaskRow`); `state`: the second column is the task's state (a
 *  person's page), else its responsible person. */
export function TaskHead({ state = false }: { readonly state?: boolean }) {
  const { t } = useI18n();
  return (
    <TableHead grid={TASK_GRID}>
      <Col name={t('costs.col.task')} sort="number" />
      <Col name={t(state ? 'costs.col.state' : 'costs.col.person')} />
      <Col name={t('costs.col.real')} num sort="real" />
      <Col name={t('costs.col.computed')} num sort="computed" />
      <span className="sr-only">{t('costs.col.actions')}</span>
    </TableHead>
  );
}
