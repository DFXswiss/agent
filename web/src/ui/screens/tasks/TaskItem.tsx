// One row of a task list (06-web.md sections 5.1, 12.4): the decrypted title (or the neutral "unverifiable" label
// with its code) with the name and handle of the task's main agent below it (section 4.0a), the workgroup in lists of
// several workgroups (KOR-32), the hub situation's status mark, the owner's display name (the signed author of the
// task's first user-written `task.meta`; the hub's `owner_id` is ignored, KOR-04), and the last activity as absolute
// local time with
// a relative label as secondary text. An analysis task carries the badge "Analysis" (ADR-097 section 6). A task the hub
// names `no_pr_at` for carries the badge "No PR" ("kein PR") once the row's clock reaches that time, with the time as
// tooltip: ten minutes after its first change of a repository without a pull request (contracts/changes/DRAFT-PR.md).
// The working modes of a task follow the agent label as small chips, only when it has any (`ModeChips`, ADR-098
// section 3) – in the task lists and the situation view alike; a monitor's task then carries the chip with the state
// word of the hub's `monitor_state` (`MonitorChip`, ADR-940 section 8). Below the title the ticket fields of ADR-107, each
// with its name:
// "Ticket: Begun" (the status, a person's bookkeeping, never a state of the agent), urgency, the person and the topic
// when set (their names come in the item).
//
// The row is the content of a `WindowedList` row (ADR-086 section 1): everything it shows comes in its item (the list
// reads titles, owners and the attention map once), it and the board card are memoized with `sameTaskItem`, and the
// time formats are created once per locale (module level), never per row; only the agent label reads the task's name
// itself (`AgentName`). The situation view (KOR-39) extends the row: its entry (`TaskEntry`) reads the one task's
// title and owner and passes `children` (the attention line, the actions, the agent tree); the row is then not one link
// but the same columns
// followed by them, without the ticket status and the status mark (the card shows its one state in the attention
// line, 06-web.md section 4.0).
import { memo, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { rowFigures } from '../../../core/consumption/figures';
import { parseTime } from '../../../core/encoding/time';
import { formatEventTime, formatMoney, formatNumber, localTimeZone } from '../../../core/i18n';
import { formatBytes, formatDuration } from '../../../core/monitoring/units';
import type { AttentionRow } from '../../../core/store/slices/attention';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Directory, Title } from '../../../core/tasks/directory';
import { AgentName, type AgentNameIds } from '../../agents/AgentName';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { AnalysisBadge } from '../../analysis/AnalysisBadge';
import type { RowAttributes, RowProps } from '../../lists/WindowedList';
import { ModeChips } from '../../modes/ModeChips';
import { MonitorChip } from '../../monitors/parts';
import { knownPersonName } from '../../names/names';
import { sameTitle, useOwner, useTitle } from './hooks';
import { StatusBadge, UrgencyBadge } from './tickets';
import { StatusMark } from './StatusMark';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

const UNITS: readonly [Intl.RelativeTimeFormatUnit, number][] = [
  ['day', 86_400_000],
  ['hour', 3_600_000],
  ['minute', 60_000],
];

const relativeFormats = new Map<string, Intl.RelativeTimeFormat>();

function relativeFormat(locale: string): Intl.RelativeTimeFormat {
  let format = relativeFormats.get(locale);
  if (format === undefined) {
    format = new Intl.RelativeTimeFormat(locale, { numeric: 'auto', style: 'short' });
    relativeFormats.set(locale, format);
  }
  return format;
}

/** "2 min ago" style label (seconds below one minute). */
export function relativeLabel(locale: string, ms: number): string {
  const format = relativeFormat(locale);
  const past = Math.max(0, ms);
  for (const [unit, size] of UNITS) if (past >= size) return format.format(-Math.floor(past / size), unit);
  return format.format(-Math.floor(past / 1000), 'second');
}

/** "5 min" style duration (the largest whole unit, seconds below one minute). */
export function durationLabel(locale: string, ms: number): string {
  const past = Math.max(0, ms);
  const unit = UNITS.find(([, size]) => past >= size);
  const [name, size] = unit ?? ['second', 1000];
  return new Intl.NumberFormat(locale, { style: 'unit', unit: name, unitDisplay: 'short' }).format(
    Math.floor(past / size),
  );
}

const ROW = 'flex min-h-11 flex-col gap-1 px-2 py-2 sm:flex-row sm:items-center sm:gap-3';
const OVERVIEW_CELL =
  'flex min-h-11 min-w-0 items-center gap-2 text-right before:mr-auto before:shrink-0 before:text-left before:text-xs before:font-normal before:text-gray-600 before:content-[attr(data-label)] md:block md:min-h-0 md:text-left md:before:content-none';

/**
 * The consumption figures of a row of a list ordered by one of them (ADR-477 sections 4 and 7): the USD equivalent at
 * market prices, tokens, the comparison value (never money charged), CPU core time, memory peak and runtime of the
 * sessions ("not measured" for a CPU or memory never measured, never 0); nothing for a row without them.
 */
function RowFigures({ row }: { readonly row: TaskRow }) {
  const { t, locale } = useI18n();
  const figures = rowFigures(row.consumption);
  if (figures === null) return null;
  return (
    <span className="text-xs text-gray-700" data-testid="tasks.row.consumption">
      {t('tasks.row.consumption', {
        equivalent: formatMoney(figures.equivalent / 1_000_000, locale),
        tokens: formatNumber(figures.tokens, locale),
        value: formatMoney(figures.value / 1_000_000, locale),
        cpu:
          figures.core_time === null
            ? t('tasks.row.not-measured')
            : t('tasks.row.core', { core: formatDuration(figures.core_time / 1000) }),
        memory: figures.memory_peak === null ? t('tasks.row.not-measured') : formatBytes(figures.memory_peak, locale),
        runtime: formatDuration(figures.runtime / 1000),
      })}
    </span>
  );
}

/** The sealed title states shared by list rows and board cards. */
function TaskTitle({ title, overview }: { readonly title: Title; readonly overview: boolean }) {
  const { t } = useI18n();
  return (
    <span
      className={`${overview ? 'text-blue-800' : ''} min-w-0 font-medium [overflow-wrap:anywhere]`}
      data-testid="tasks.row.title"
      data-status={title.status}
    >
      {title.status === 'verified' && title.text}
      {title.status === 'missing' && <span className="text-gray-500">{t('tasks.title.loading')}</span>}
      {title.status === 'unverifiable' && (
        <span className="text-gray-500">{t('tasks.title.unverifiable', { code: title.code })}</span>
      )}
    </span>
  );
}

/** Everything one row shows. */
export interface TaskItemData {
  readonly org: string;
  readonly row: TaskRow;
  readonly title: Title;
  /** The owner's display name, null when unknown. */
  readonly owner: string | null;
  /** The name of the row's workgroup, shown in lists of several workgroups. */
  readonly workgroup: string | null;
  readonly now: number;
  /** This row's attention record, selected once by the containing list. */
  readonly attention: AttentionRow | undefined;
  /** The shown name of the task's person (ADR-107), null or absent: nobody. */
  readonly assignee?: string | null;
  /** The name of the task's topic (ADR-107), null or absent: none. */
  readonly topic?: string | null;
  /** The list is ordered by a consumption figure (ADR-477 section 4): only then the row shows the figures, which the
   * store keeps from such a list (they are not refreshed in another order). */
  readonly figures?: boolean;
  /** The table/card presentation of the organization overview. */
  readonly overview?: boolean;
}

export const taskKey = (item: TaskItemData): string => item.row.task_id;

/** Whether two builds of a row render the same (the row object changes with every update of the task). */
export const sameTaskItem = (a: TaskItemData, b: TaskItemData): boolean =>
  a.row === b.row &&
  a.org === b.org &&
  a.owner === b.owner &&
  a.workgroup === b.workgroup &&
  a.attention === b.attention &&
  a.now === b.now &&
  a.assignee === b.assignee &&
  a.topic === b.topic &&
  a.figures === b.figures &&
  a.overview === b.overview &&
  sameTitle(a.title, b.title);

export const taskRowAttributes = (item: TaskItemData): RowAttributes => ({
  className: item.overview === true ? 'md:border-b md:border-gray-100' : 'border-b border-gray-100',
  'data-testid': 'tasks.row',
  'data-task': item.row.task_id,
});

/** The test IDs of the agent label of a task list row. */
export const ROW_AGENT: AgentNameIds = {
  root: 'tasks.row.agent',
  name: 'tasks.row.agent.name',
  handle: 'tasks.row.agent.handle',
};

/**
 * The columns of a row (`agentIds`: the test IDs of the agent label). A card of the start page (`card`) leaves out the
 * ticket status and the status mark: it shows its one state itself (`AgentStateLine`, 06-web.md section 4.0).
 */
function Columns({
  item,
  agentIds = ROW_AGENT,
  card = false,
}: {
  readonly item: TaskItemData;
  readonly agentIds?: AgentNameIds;
  readonly card?: boolean;
}) {
  const { t, locale } = useI18n();
  const { row, title, owner, workgroup, now, assignee = null, topic = null, figures = false } = item;
  const activity = parseTime(row.last_activity_at);
  // The hub situation and its status mark from the task's attention record; loading while the hub has no record.
  const attention = item.attention;
  const titleFacts = (
    <span className="flex min-w-0 flex-col gap-1">
      <TaskTitle title={title} overview={item.overview === true} />
      <AgentName row={row} ids={agentIds} className="text-sm text-gray-700" />
      <ModeChips row={row} testId="tasks.row.modes" />
      <MonitorChip row={row} testId="tasks.row.monitor" />
      <span className="flex flex-wrap items-center gap-x-2 gap-y-1" data-testid="tasks.row.ticket">
        {!card && <StatusBadge row={row} testId="tasks.row.status" />}
        <UrgencyBadge row={row} testId="tasks.row.urgency" />
        {assignee !== null && (
          <span className="text-xs text-gray-700" data-testid="tasks.row.person" data-person={row.assignee_id}>
            {t('tickets.row.person', { name: assignee })}
          </span>
        )}
        {topic !== null && (
          <span className="text-xs text-gray-700" data-testid="tasks.row.topic" data-topic={row.topic_id}>
            {t('tickets.row.topic', { name: topic })}
          </span>
        )}
      </span>
      <span className="flex flex-wrap items-center gap-2">
        <AnalysisBadge row={row} testId="tasks.row.analysis" />
        {row.no_pr_at !== undefined && now >= parseTime(row.no_pr_at) && (
          <span
            className="self-start rounded bg-red-100 px-2 text-xs text-red-900"
            data-testid="tasks.row.no_pr"
            title={t('tasks.no-pr.title', {
              time: formatEventTime(parseTime(row.no_pr_at), { locale, timeZone: localTimeZone(), now }),
            })}
          >
            {t('tasks.no-pr')}
          </span>
        )}
      </span>
      {figures && <RowFigures row={row} />}
    </span>
  );
  const activityText = formatEventTime(activity, { locale, timeZone: localTimeZone(), now });
  const relativeActivity = relativeLabel(locale, now - activity);
  const activityCell = (
    <span
      className={`${item.overview === true ? OVERVIEW_CELL : ''} text-xs text-gray-600`}
      data-label={item.overview === true ? t('tasks.column.activity') : undefined}
      aria-label={
        item.overview === true ? `${t('tasks.column.activity')}: ${activityText} (${relativeActivity})` : undefined
      }
    >
      <time dateTime={row.last_activity_at} data-testid="tasks.row.activity">
        {activityText}
      </time>{' '}
      ({relativeActivity})
    </span>
  );
  if (item.overview === true) {
    const workgroupLabel = t('tasks.column.workgroup');
    const ownerLabel = t('tasks.column.owner');
    return (
      <>
        <span className="min-w-0 border-b border-gray-100 pb-3 md:border-0 md:pb-0">{titleFacts}</span>
        <span
          className={`${OVERVIEW_CELL} text-sm text-gray-700 [overflow-wrap:anywhere]`}
          data-label={workgroupLabel}
          data-testid={workgroup === null ? undefined : 'tasks.row.wg'}
          data-wg={workgroup === null ? undefined : row.wg_id}
          aria-label={`${workgroupLabel}: ${workgroup ?? ''}`}
        >
          {workgroup}
        </span>
        <StatusMark row={row} attention={attention} testId="tasks.row.state" label={t('tasks.column.status')} />
        <span
          className={`${OVERVIEW_CELL} text-sm text-gray-700 [overflow-wrap:anywhere]`}
          data-label={ownerLabel}
          data-testid="tasks.row.owner"
          aria-label={`${ownerLabel}: ${owner ?? t('tasks.owner.unknown')}`}
        >
          {owner ?? t('tasks.owner.unknown')}
        </span>
        {activityCell}
      </>
    );
  }
  return (
    <>
      <span className="flex min-w-0 flex-1 flex-col">{titleFacts}</span>
      {workgroup !== null && (
        <span
          className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]"
          data-testid="tasks.row.wg"
          data-wg={row.wg_id}
        >
          {workgroup}
        </span>
      )}
      {!card && <StatusMark row={row} attention={attention} testId="tasks.row.state" />}
      <span className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]" data-testid="tasks.row.owner">
        {owner ?? t('tasks.owner.unknown')}
      </span>
      {activityCell}
    </>
  );
}

/** The row of a windowed task list: one link to the task's tab "Details" (06-web.md section 5.2b). */
export function TaskItem({ item }: RowProps<TaskItemData>) {
  return (
    <Link
      className={
        item.overview === true
          ? 'grid min-h-11 grid-cols-1 gap-2 rounded-lg border border-gray-200 bg-white px-4 py-3 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:grid-cols-[minmax(0,3fr)_minmax(7rem,1fr)_minmax(10rem,1.35fr)_minmax(7rem,1fr)_minmax(10rem,1.2fr)] md:items-center md:gap-4 md:rounded-none md:border-0'
          : ROW
      }
      to={`/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(item.row.task_id)}?tab=details`}
    >
      <Columns item={item} />
    </Link>
  );
}

interface BoardCardProps {
  readonly item: TaskItemData;
  readonly position: number;
  readonly setsize: number;
}

/** One board card: the same loaded row, reduced to the facts the board needs. */
function BoardCard({ item, position, setsize }: BoardCardProps) {
  const { t, locale } = useI18n();
  const activity = parseTime(item.row.last_activity_at);
  return (
    <div
      className="min-w-0 rounded-lg focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
      data-key={item.row.task_id}
      role="listitem"
      tabIndex={-1}
      aria-setsize={setsize}
      aria-posinset={position}
    >
      <Link
        className="flex min-h-11 min-w-0 flex-col gap-2 rounded-lg border border-gray-200 bg-white p-3 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
        to={`/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(item.row.task_id)}?tab=details`}
        data-testid="tasks.board.card"
        data-task={item.row.task_id}
      >
        <TaskTitle title={item.title} overview />
        <span className="min-w-0 text-xs text-gray-600 [overflow-wrap:anywhere]">{item.workgroup}</span>
        <StatusMark row={item.row} attention={item.attention} />
        <span className="flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-1 text-xs text-gray-600">
          <span className="min-w-0 [overflow-wrap:anywhere]">{item.owner ?? t('tasks.owner.unknown')}</span>
          <time className="ml-auto shrink-0" dateTime={item.row.last_activity_at}>
            {formatEventTime(activity, { locale, timeZone: localTimeZone(), now: item.now })}
          </time>
        </span>
      </Link>
    </div>
  );
}

export const TaskBoardCard = memo(
  BoardCard,
  (a, b) => a.position === b.position && a.setsize === b.setsize && sameTaskItem(a.item, b.item),
);

/**
 * One task outside a task list (the situation view's entry): reads its title and owner itself; the columns are
 * followed by `children` and the row is not a link.
 */
export function TaskEntry({
  org,
  row,
  directory,
  now,
  workgroup,
  testId = 'tasks.row',
  agentIds = ROW_AGENT,
  children,
}: {
  readonly org: string;
  readonly row: TaskRow;
  readonly directory: Directory;
  readonly now: number;
  /** The name of the row's workgroup (the situation view lists several workgroups). */
  readonly workgroup: string;
  /** The test ID of the row (the situation view's entries are `attention.item`). */
  readonly testId?: string;
  /** The test IDs of the agent label (the person view's agents have their own). */
  readonly agentIds?: AgentNameIds;
  /** Content below the columns (the situation view). */
  readonly children: ReactNode;
}) {
  const { t } = useI18n();
  const title = useTitle(row);
  const owner = useOwner(row);
  const { app } = useAppEnv();
  const attention = useStore((store) => store.attention.rows[row.task_id], app.store);
  const item: TaskItemData = {
    org,
    row,
    title,
    owner: knownPersonName(t, directory, owner) ?? null,
    workgroup,
    now,
    attention,
  };
  return (
    <li className="border-b border-gray-100" data-testid={testId} data-task={row.task_id}>
      <div className={ROW}>
        <Columns item={item} agentIds={agentIds} card />
      </div>
      {children}
    </li>
  );
}
