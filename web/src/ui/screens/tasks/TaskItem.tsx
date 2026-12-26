// One row of a task list (06-web.md sections 5.1, 12.4): the decrypted title (or the neutral "unverifiable" label
// with its code), shown once – below it the handle of the task's main agent and its name only when a person gave it
// one (the automatic name is the title again, section 4.0a; rule E-70) –, the workgroup in lists of
// several workgroups (KOR-32), the hub situation's status mark, the owner's display name (the signed author of the
// task's first user-written `task.meta`; the hub's `owner_id` is ignored, KOR-04), and the last activity as a relative
// time without milliseconds (the calm time label, ADR-796 C7: a button that shows the exact local time on a press, by
// keyboard and by touch; it stands beside the row's link, never inside it). An analysis task carries the badge "Analysis" (ADR-097 section 6). A task the hub
// names `no_pr_at` for carries the badge "No PR" ("kein PR") once the row's clock reaches that time: ten minutes after
// its first change of a repository without a pull request (contracts/changes/DRAFT-PR.md). The badge is a small
// control below the row's link – never inside it – that shows what it means and since when on a press, by keyboard
// and by touch (C7: nothing is reachable by hover only); in the detail of a situation entry it is plain text.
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
import { memo, type ReactNode, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { exactTime } from '../../../core/calm/time';
import { type Figure, rowFigures } from '../../../core/consumption/figures';
import { parseTime } from '../../../core/encoding/time';
import { formatMoney, formatNumber, localTimeZone } from '../../../core/i18n';
import { formatBytes, formatDuration } from '../../../core/monitoring/units';
import { Disclosure } from '../../calm/Disclosure';
import { TimeLabel } from '../../calm/TimeLabel';
import type { AttentionRow } from '../../../core/store/slices/attention';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Directory, Title } from '../../../core/tasks/directory';
import { selectMeta, taskStatus, taskUrgency } from '../../../core/tasks/tickets';
import { AgentName, type AgentNameIds } from '../../agents/AgentName';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { AnalysisBadge } from '../../analysis/AnalysisBadge';
import type { RowAttributes, RowProps } from '../../lists/WindowedList';
import { ModeChips } from '../../modes/ModeChips';
import { DIALOG_BUTTON, DialogActions, Sheet as Dialog } from '../../responsive/Sheet';
import { MonitorChip } from '../../monitors/parts';
import { knownPersonName } from '../../names/names';
import { sameTitle, useOwner, useTitle } from './hooks';
import { StatusBadge, UrgencyBadge } from './tickets';
import { WorkStateWord } from './WorkStateLabel';
import { useWorkOn } from '../../work/hooks';
import { TaskKey, useTaskLabel } from '../../work/TaskName';
import { TicketParts } from '../../work/TicketParts';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

const UNITS: readonly [Intl.RelativeTimeFormatUnit, number][] = [
  ['day', 86_400_000],
  ['hour', 3_600_000],
  ['minute', 60_000],
];

/** "5 min" style duration (the largest whole unit, seconds below one minute). */
export function durationLabel(locale: string, ms: number): string {
  const past = Math.max(0, ms);
  const unit = UNITS.find(([, size]) => past >= size);
  const [name, size] = unit ?? ['second', 1000];
  return new Intl.NumberFormat(locale, { style: 'unit', unit: name, unitDisplay: 'short' }).format(
    Math.floor(past / size),
  );
}

const ROW = 'flex min-h-11 flex-col gap-1 px-2 py-2 sm:flex-row sm:items-center sm:gap-4';
/**
 * A list row on a phone: a grid of two columns and two lines. The row's link spans all of it and takes its tracks
 * (a subgrid): the title and the ticket fields use the full width, the other facts the first column of the second
 * line, and the last activity - a control of its own, beside the link in the document, never inside it - stands in
 * the second column of that line. So the time costs no width of the title (ADR-796 C2). From `sm` the row is the
 * line of columns it was.
 */
const ROW_FRAME = 'grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 pr-2 sm:flex';
const ROW_LINK =
  'max-sm:col-span-2 max-sm:col-start-1 max-sm:row-span-2 max-sm:row-start-1 max-sm:grid max-sm:grid-cols-subgrid max-sm:grid-rows-subgrid';
const ROW_ACTIVITY = 'shrink-0 max-sm:relative max-sm:col-start-2 max-sm:row-start-2';
const OVERVIEW_CELL =
  'flex min-h-11 min-w-0 items-center gap-2 text-right before:mr-auto before:shrink-0 before:text-left before:text-xs before:font-normal before:text-gray-600 before:content-[attr(data-label)] md:block md:min-h-0 md:text-left md:before:content-none';

/**
 * The consumption figures of a row of a list ordered by one of them (ADR-477 sections 4 and 7; one figure per row,
 * ADR-796 C6): the figure the list is ordered by, and behind "All figures" the six of them – the USD equivalent at
 * market prices, tokens, the comparison value (never money charged), CPU core time, memory peak and runtime of the
 * sessions ("not measured" for a CPU or memory never measured, never 0); nothing for a row without them. It stands
 * below the row's link: a control never stands inside a link.
 */
export function RowFigures({
  row,
  order,
  inset = true,
}: {
  readonly row: TaskRow;
  readonly order: Figure;
  /** Below a row (the default) the line has the row's inset; in a cell (`RowFacts`) the cell's. */
  readonly inset?: boolean;
}) {
  const { t, locale } = useI18n();
  const figures = rowFigures(row.consumption);
  if (figures === null) return null;
  const shown = {
    equivalent: formatMoney(figures.equivalent / 1_000_000, locale),
    tokens: formatNumber(figures.tokens, locale),
    value: formatMoney(figures.value / 1_000_000, locale),
    core_time:
      figures.core_time === null
        ? t('tasks.row.not-measured')
        : t('tasks.row.core', { core: formatDuration(figures.core_time / 1000) }),
    memory_peak: figures.memory_peak === null ? t('tasks.row.not-measured') : formatBytes(figures.memory_peak, locale),
    runtime: formatDuration(figures.runtime / 1000),
  };
  return (
    <div
      className={`flex min-w-0 flex-wrap items-center gap-x-4 text-xs text-gray-700${inset ? ' px-4' : ''}`}
      data-testid="tasks.row.consumption"
      data-order={order}
    >
      <span data-testid="tasks.row.figure">{t(`tasks.row.figure.${order}`, { value: shown[order] })}</span>
      <Disclosure inline summary={t('tasks.row.figures')} testId="tasks.row.figures">
        {t('tasks.row.consumption', {
          equivalent: shown.equivalent,
          tokens: shown.tokens,
          value: shown.value,
          cpu: shown.core_time,
          memory: shown.memory_peak,
          runtime: shown.runtime,
        })}
      </Disclosure>
    </div>
  );
}

/** The sealed title states shared by list rows and board cards; while work management is on the task's key (or handle)
 *  stands before it (`TaskKey`, ADR-906 section 2; WM-06). */
export function TaskTitle({
  title,
  overview,
  row,
  oneLine = false,
  withKey = true,
}: {
  readonly title: Title;
  readonly overview: boolean;
  readonly row: TaskRow;
  /** One line, cut with an ellipsis, the whole title on hover, in the weight of the row's control (the rows of the
   *  card table, the prototype's title cell: `.row-hit`, semibold). */
  readonly oneLine?: boolean;
  /** The task's key before the title (absent: shown while work management is on). */
  readonly withKey?: boolean;
}) {
  const { t } = useI18n();
  return (
    <span
      className={`${overview ? 'text-blue-800' : ''} min-w-0 ${
        oneLine ? 'block truncate' : 'font-medium [overflow-wrap:anywhere]'
      }`}
      {...(oneLine && title.status === 'verified' && { title: title.text })}
      data-testid="tasks.row.title"
      data-status={title.status}
    >
      {withKey && <TaskKey row={row} testId="tasks.row.key" />}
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
  /** The name of the row's organization in a list of several organizations (the preview names it), else absent. */
  readonly organization?: string | null;
  readonly now: number;
  /** This row's attention record, selected once by the containing list. */
  readonly attention: AttentionRow | undefined;
  /** The shown name of the task's person (ADR-107), null or absent: nobody. */
  readonly assignee?: string | null;
  /** The name of the task's topic (ADR-107), null or absent: none. */
  readonly topic?: string | null;
  /** The consumption figure the list is ordered by (ADR-477 section 4), null or absent in any other order: only then
   * the row shows the figures, which the store keeps from such a list (they are not refreshed in another order). */
  readonly figures?: Figure | null;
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

/** "No PR" in words (the DFX Work design shows no pills, 06-web.md section 12.3a). */
const NO_PR = 'text-xs font-medium text-gray-900';

/**
 * The state of a row's task in the five words of the DFX Work design with its ring (`WorkStateWord`): the hub's
 * `work_state` of the task's attention record, which the list selected once for the row (`item.attention`, the record
 * `selectWorkState` reads); empty while the hub names none - the client derives no state. `label` names the cell on a
 * phone card of the overview.
 */
export function RowState({ item, label }: { readonly item: TaskItemData; readonly label?: string }) {
  const state = item.attention?.work_state ?? null;
  return (
    <span
      className={
        label === undefined
          ? 'inline-flex min-h-8 items-center'
          : 'flex min-h-11 min-w-0 items-center before:mr-auto before:shrink-0 before:text-xs before:font-normal before:text-gray-600 before:content-[attr(data-label)] md:inline-flex md:min-h-0 md:before:content-none'
      }
      data-testid="tasks.row.state"
      data-state={item.row.state}
      data-work-state={state ?? ''}
      data-agent={item.attention?.agent_state ?? ''}
      data-label={label}
    >
      {state !== null && <WorkStateWord state={state} reason={item.attention?.reason} />}
    </span>
  );
}

/** What "No PR" means for the row and since when, once the row's clock reached the hub's time; null before that and
 *  for a row the hub names no time for. */
function useNoPr(item: TaskItemData): string | null {
  const { t, locale } = useI18n();
  const marked = item.row.no_pr_at;
  if (marked === undefined || item.now < parseTime(marked)) return null;
  return t('tasks.no-pr.title', { time: exactTime(parseTime(marked), { locale, timeZone: localTimeZone() }) });
}

/**
 * "No PR" of a row that is one link: the badge as a small control below the link (a control never stands inside a
 * link) that opens what it means and since when (C7: by keyboard and by touch, not by hover).
 */
function NoPr({ text }: { readonly text: string }) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 px-4 text-xs text-gray-700">
      <Disclosure
        inline
        summary={<span className={`inline-block ${NO_PR}`}>{t('tasks.no-pr')}</span>}
        testId="tasks.row.no_pr"
      >
        {text}
      </Disclosure>
    </div>
  );
}

/**
 * The last activity of a row: the relative time as the calm time label, whose button shows the exact local time (C7).
 * In the overview it is the row's last cell (labelled on a phone, where the cells stand one below the other).
 */
function Activity({ item }: { readonly item: TaskItemData }) {
  const { t } = useI18n();
  return (
    <span
      className={`${item.overview === true ? OVERVIEW_CELL : ROW_ACTIVITY} text-xs text-gray-600`}
      data-label={item.overview === true ? t('tasks.column.activity') : undefined}
    >
      <TimeLabel at={parseTime(item.row.last_activity_at)} now={item.now} testId="tasks.row.activity" />
    </span>
  );
}

/**
 * One wrapping line of what the task is besides its title: the agent's handle (its name only when a person gave it
 * one), the working modes, the ticket fields in words and the badges; "No PR" as plain text where the line stands
 * outside a link (`link` false), else below the row's link (`NoPr`). A card of the start page (`card`) leaves out the
 * ticket status.
 */
function FactsLine({
  item,
  agentIds = ROW_AGENT,
  card = false,
  link = false,
}: {
  readonly item: TaskItemData;
  readonly agentIds?: AgentNameIds;
  readonly card?: boolean;
  readonly link?: boolean;
}) {
  const { t } = useI18n();
  const { row, assignee = null, topic = null } = item;
  const noPr = useNoPr(item);
  // work management on: the key or handle of the task (null while off; `TaskKey` shows it before the title)
  const label = useTaskLabel(row);
  const topicChip = topic !== null && (
    <span className="text-xs text-gray-700" data-testid="tasks.row.topic" data-topic={row.topic_id}>
      {t('tickets.row.topic', { name: topic })}
    </span>
  );
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
      <AgentName
        row={row}
        ids={agentIds}
        className="text-sm text-gray-700"
        titled
        handle={label === null || label.kind !== 'handle'}
      />
      <ModeChips row={row} testId="tasks.row.modes" />
      <MonitorChip row={row} testId="tasks.row.monitor" />
      {label !== null ? (
        // work management (ADR-906 section 10; WM-06): the ticket parts beside the agent's status mark
        <TicketParts row={row} person={assignee} status={!card} testId="tasks.row.ticket">
          {topicChip}
        </TicketParts>
      ) : (
        <span className="contents" data-testid="tasks.row.ticket">
          {!card && <StatusBadge row={row} testId="tasks.row.status" />}
          <UrgencyBadge row={row} testId="tasks.row.urgency" />
          {assignee !== null && (
            <span className="text-xs text-gray-700" data-testid="tasks.row.person" data-person={row.assignee_id}>
              {t('tickets.row.person', { name: assignee })}
            </span>
          )}
          {topicChip}
        </span>
      )}
      <AnalysisBadge row={row} testId="tasks.row.analysis" />
      {!link && noPr !== null && (
        <>
          <span className={`self-start ${NO_PR}`} data-testid="tasks.row.no_pr">
            {t('tasks.no-pr')}
          </span>
          <span className="text-xs text-gray-700" data-testid="tasks.row.no_pr.text">
            {noPr}
          </span>
        </>
      )}
    </span>
  );
}

/**
 * The columns of a row (`agentIds`: the test IDs of the agent label). A card of the start page (`card`) leaves out the
 * ticket status and the status mark: it shows its one state itself (`AgentStateLine`, 06-web.md section 4.0).
 */
function Columns({
  item,
  agentIds = ROW_AGENT,
  card = false,
  link = false,
  untitled = false,
}: {
  readonly item: TaskItemData;
  readonly agentIds?: AgentNameIds;
  readonly card?: boolean;
  /** The columns stand inside the row's link: the last activity, a control of its own, stands beside the link then
   *  (`Activity`), never inside it. */
  readonly link?: boolean;
  /** The caller shows the title itself (the entry of the situation view): the title is never shown twice. */
  readonly untitled?: boolean;
}) {
  const { t } = useI18n();
  const { row, title, owner, workgroup } = item;
  const titleFacts = (
    <span className="flex min-w-0 flex-col gap-1">
      {!untitled && <TaskTitle title={title} overview={item.overview === true} row={row} />}
      <FactsLine item={item} agentIds={agentIds} card={card} link={link} />
    </span>
  );
  const activityCell = link ? null : <Activity item={item} />;
  if (item.overview === true) {
    const workgroupLabel = t('tasks.column.workgroup');
    const ownerLabel = t('tasks.column.owner');
    return (
      <>
        <span className="min-w-0 border-b border-gray-100 pb-4 md:border-0 md:pb-0">{titleFacts}</span>
        <span
          className={`${OVERVIEW_CELL} text-sm text-gray-700 [overflow-wrap:anywhere]`}
          data-label={workgroupLabel}
          data-testid={workgroup === null ? undefined : 'tasks.row.wg'}
          data-wg={workgroup === null ? undefined : row.wg_id}
          aria-label={`${workgroupLabel}: ${workgroup ?? ''}`}
        >
          {workgroup}
        </span>
        <RowState item={item} label={t('tasks.column.status')} />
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
      <span className="flex min-w-0 flex-1 flex-col max-sm:col-span-2">{titleFacts}</span>
      {/* on a phone the other facts share one wrapping line below the title; from `sm` they are the row's columns */}
      <span className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 max-sm:col-start-1 sm:contents">
        {workgroup !== null && (
          <span
            className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]"
            data-testid="tasks.row.wg"
            data-wg={row.wg_id}
          >
            {workgroup}
          </span>
        )}
        {!card && <RowState item={item} />}
        <span className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]" data-testid="tasks.row.owner">
          {owner ?? t('tasks.owner.unknown')}
        </span>
        {activityCell}
      </span>
    </>
  );
}

const FOCUS = 'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
/** The columns of an overview row from `md` (the header of `TaskTable` has the same ones). */
const OVERVIEW_COLUMNS =
  'md:grid-cols-[minmax(0,3fr)_minmax(7rem,1fr)_minmax(10rem,1.35fr)_minmax(7rem,1fr)_minmax(10rem,1.2fr)]';

/**
 * The row of a task list: the link to the task's tab "Details" (06-web.md section 5.2b) over every column but the
 * last activity, which stands beside it as a control of its own (the exact time on a press, C7: no control inside a
 * link) and, below it, "No PR" where the hub marks the task (`NoPr`) and, in a list ordered by a consumption figure,
 * that figure with the other five on request (`RowFigures`). In the overview the row is a card on a phone and the columns of the table from `md`: the link spans
 * the first four of them and takes their widths from the row (a subgrid).
 */
export function TaskItem({ item }: RowProps<TaskItemData>) {
  const noPr = useNoPr(item);
  const to = `/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(item.row.task_id)}?tab=details`;
  const row =
    item.overview === true ? (
      <div
        className={`grid grid-cols-1 gap-2 rounded-lg border border-gray-200 bg-white px-4 py-4 ${OVERVIEW_COLUMNS} md:items-center md:gap-4 md:rounded-none md:border-0`}
      >
        <Link
          className={`grid min-h-11 min-w-0 grid-cols-1 gap-2 rounded ${FOCUS} md:col-span-4 md:items-center md:gap-4 md:[grid-template-columns:subgrid]`}
          to={to}
        >
          <Columns item={item} link />
        </Link>
        <Activity item={item} />
      </div>
    ) : (
      <div className={ROW_FRAME}>
        <Link className={`${ROW} ${ROW_LINK} min-w-0 flex-1`} to={to}>
          <Columns item={item} link />
        </Link>
        <Activity item={item} />
      </div>
    );
  const figures = item.figures ?? null;
  if (noPr === null && figures === null) return row;
  return (
    <div className="flex min-w-0 flex-col">
      {row}
      {noPr !== null && <NoPr text={noPr} />}
      {figures !== null && <RowFigures row={item.row} order={figures} />}
    </div>
  );
}

/** One fact of the preview: its label (160 px, secondary) and its value; below `md` the label above the value. */
function Fact({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <div className="grid min-w-0 grid-cols-1 gap-1 px-4 py-2 md:grid-cols-[160px_minmax(0,1fr)] md:gap-4">
      <dt className="text-sm text-gray-600">{label}</dt>
      <dd className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-sm text-gray-900 [overflow-wrap:anywhere]">
        {children}
      </dd>
    </div>
  );
}

/**
 * The preview of the Tasks page (the prototype's `task-detail`, from 1100 px beside the table): the task's title, its
 * state as ring and word, then every fact the rows of before showed, each with its name - workgroup, owner, last
 * activity, creation, the agent with its working modes, its monitor and the badge of an analysis, the ticket fields (the
 * ticket parts while work management is on), "No PR" with what it means on a press (C7) and, in a list ordered by a
 * consumption figure, that figure with the others on request - and "Open task", the way to the task's tab "Details".
 * The card grows with its facts and scrolls inside only when it is taller than the viewport.
 */
export function TaskPreview({ item }: { readonly item: TaskItemData }) {
  const { t } = useI18n();
  const { row } = item;
  const headingId = `tasks-preview-${row.task_id}`;
  return (
    <aside
      className="flex min-w-0 flex-col rounded-lg border border-gray-200 bg-white lg:sticky lg:top-0 lg:max-h-[calc(100vh-128px)] lg:overflow-y-auto lg:overscroll-contain"
      aria-labelledby={headingId}
      data-testid="tasks.preview"
      data-task={row.task_id}
    >
      <div className="flex min-w-0 flex-col gap-2 px-4 pb-2 pt-4">
        <h2 id={headingId} className="min-w-0 text-lg font-bold tracking-tight [overflow-wrap:anywhere]">
          {/* the title alone, as the prototype's preview; the task's key stands in the fact "Agent" */}
          <TaskTitle title={item.title} overview={false} row={row} withKey={false} />
        </h2>
        <RowState item={item} />
      </div>
      <PreviewFacts item={item} className="pb-2" />
      <div className="flex min-w-0 px-4 pb-4">
        <Link className={OPEN_TASK} to={taskDetails(item)} data-testid="tasks.preview.open">
          {t('tickets.capture.show')}
        </Link>
      </div>
    </aside>
  );
}

/** The primary action "Open task" of the preview and of its dialog. */
const OPEN_TASK =
  'inline-flex min-h-11 items-center rounded bg-blue-700 px-4 text-sm font-medium text-white focus-visible:outline ' +
  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700 md:min-h-10';

/** The task's tab "Details", where "Open task" leads. */
const taskDetails = (item: TaskItemData): string =>
  `/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(item.row.task_id)}?tab=details`;

/**
 * The preview as a dialog (the prototype's `task-preview`): below 1100 px, where no preview stands beside the table, and
 * on the board at every width, choosing a task opens it - the title as the dialog's title, the state, the same facts,
 * then "Cancel" and "Open task" (`PROTO.dialogActions('Open task', { href })`).
 */
export function TaskPreviewDialog({ item, onClose }: { readonly item: TaskItemData; readonly onClose: () => void }) {
  const { t } = useI18n();
  const title =
    item.title.status === 'verified'
      ? item.title.text
      : item.title.status === 'missing'
        ? t('tasks.title.loading')
        : t('tasks.title.unverifiable', { code: item.title.code });
  return (
    <Dialog title={title} testId="tasks.preview-dialog" onClose={onClose}>
      <div className="flex min-w-0 flex-col gap-4" data-testid="tasks.preview" data-task={item.row.task_id}>
        <RowState item={item} />
        {/* the dialog's body has its own inset: the facts take none of their own */}
        <PreviewFacts item={item} className="[&>div]:px-0" />
      </div>
      <DialogActions>
        <button type="button" className={DIALOG_BUTTON} onClick={onClose} data-testid="tasks.preview-dialog.cancel">
          {t('tickets.capture.cancel')}
        </button>
        <Link className={OPEN_TASK} to={taskDetails(item)} data-testid="tasks.preview.open">
          {t('tickets.capture.show')}
        </Link>
      </DialogActions>
    </Dialog>
  );
}

/**
 * The facts of the preview, each with its name and as plain words, in the prototype's order (`previewBody`):
 * workgroup (with the organization in a list of several), person, last activity, agent, ticket status, urgency, topic,
 * creation, repository and pull request - no badge and no chip (the working modes, the monitor and the ticket parts
 * stand on the task's page).
 */
function PreviewFacts({ item, className }: { readonly item: TaskItemData; readonly className: string }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const noPr = useNoPr(item);
  const label = useTaskLabel(item.row);
  const { row, assignee = null, topic = null } = item;
  const figures = item.figures ?? null;
  const meta = useStore(
    useMemo(() => selectMeta(row.wg_id, row.task_id), [row.wg_id, row.task_id]),
    app.store,
  );
  const repository = meta?.github_repo || null;
  const none = t('tasks.preview.none');
  const links = row.pr_links ?? 0;
  return (
    <dl className={`flex min-w-0 flex-col ${className}`} data-testid="tasks.preview.facts">
      {item.organization != null && <Fact label={t('tasks.preview.org')}>{item.organization}</Fact>}
      {item.workgroup !== null && <Fact label={t('tasks.column.workgroup')}>{item.workgroup}</Fact>}
      <Fact label={t('tickets.field.person')}>
        <span data-testid="tasks.row.person" data-person={row.assignee_id}>
          {assignee ?? t('tickets.person.none')}
        </span>
      </Fact>
      <Fact label={t('tasks.column.activity')}>
        <TimeLabel at={parseTime(row.last_activity_at)} now={item.now} testId="tasks.preview.activity" />
      </Fact>
      <Fact label={t('tasks.preview.agent')}>
        <AgentName
          row={row}
          ids={ROW_AGENT}
          className="text-sm text-gray-900"
          titled
          handle={label?.kind !== 'handle'}
        />
        {/* the task's key (or handle) beside the agent, as the prototype's "Agent" (`model + PROTO.id(task.id)`) */}
        <TaskKey row={row} testId="tasks.preview.key" />
      </Fact>
      <Fact label={t('tickets.field.status')}>
        <span data-testid="tasks.row.status" data-status={taskStatus(row)}>
          {t(`tickets.status.${taskStatus(row)}`)}
        </span>
      </Fact>
      <Fact label={t('tickets.field.urgency')}>
        <span data-testid="tasks.row.urgency" data-urgency={taskUrgency(row)}>
          {t(`tickets.urgency.${taskUrgency(row)}`)}
        </span>
      </Fact>
      <Fact label={t('tickets.field.topic')}>
        <span data-testid="tasks.row.topic" data-topic={row.topic_id}>
          {topic ?? t('tickets.topic.none')}
        </span>
      </Fact>
      <Fact label={t('tasks.preview.created')}>
        <TimeLabel at={parseTime(row.created_at)} now={item.now} testId="tasks.preview.created" />
      </Fact>
      <Fact label={t('tasks.preview.repo')}>
        <span data-testid="tasks.preview.repo">{repository ?? none}</span>
      </Fact>
      <Fact label={t('tasks.preview.pull')}>
        {/* the hub's numbers of the linked pull requests; for a task whose time has come (`no_pr_at`) "No PR" as a
            quiet control that shows what it means and since when on a press (C7: by keyboard and by touch, no
            tooltip) */}
        <span data-testid="tasks.preview.pulls" data-links={links}>
          {links > 0 ? (
            t('tasks.preview.pulls', { count: links, open: row.pr_open ?? 0 })
          ) : noPr !== null ? (
            <Disclosure inline summary={t('tasks.no-pr')} testId="tasks.row.no_pr">
              {noPr}
            </Disclosure>
          ) : (
            none
          )}
        </span>
      </Fact>
      {figures !== null && (
        <Fact label={t(`tasks.order.${figures}`)}>
          <RowFigures row={row} order={figures} inset={false} />
        </Fact>
      )}
    </dl>
  );
}

/** The ticket parts of a board card while work management is on (ADR-906 section 10; WM-06); nothing while off. */
function CardTicket({ item }: { readonly item: TaskItemData }) {
  const on = useWorkOn();
  if (!on) return null;
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
      <TicketParts row={item.row} person={item.assignee ?? null} testId="tasks.board.card.ticket" />
    </span>
  );
}

interface BoardCardProps {
  readonly item: TaskItemData;
  readonly position: number;
  readonly setsize: number;
  /** Choosing the card shows its task in the preview dialog (the Tasks page's board, the prototype's `tasks-select`);
   *  absent: the card is the link to the task. A stable function: the memo below does not compare it. */
  readonly onSelect?: (task: string) => void;
}

/** One board card: the same loaded row, reduced to the facts the board needs. The card's link (or, with `onSelect`, its
 *  button) holds the title, the workgroup, the state and the owner; the last activity stands below it, a control of its
 *  own (C7). */
function BoardCard({ item, position, setsize, onSelect }: BoardCardProps) {
  const { t } = useI18n();
  const activity = parseTime(item.row.last_activity_at);
  const face = (
    <>
      <TaskTitle title={item.title} overview row={item.row} />
      <span className="min-w-0 text-xs text-gray-600 [overflow-wrap:anywhere]">{item.workgroup}</span>
      <RowState item={item} />
      <CardTicket item={item} />
      <span className="min-w-0 text-xs text-gray-600 [overflow-wrap:anywhere]">
        {item.owner ?? t('tasks.owner.unknown')}
      </span>
    </>
  );
  const hit = `flex min-h-11 min-w-0 flex-col gap-2 rounded-lg px-4 pt-4 ${FOCUS}`;
  return (
    <div
      className={`flex min-w-0 flex-col rounded-lg border border-gray-200 bg-white ${FOCUS}`}
      data-key={item.row.task_id}
      role="listitem"
      tabIndex={-1}
      aria-setsize={setsize}
      aria-posinset={position}
    >
      {onSelect === undefined ? (
        <Link className={hit} to={taskDetails(item)} data-testid="tasks.board.card" data-task={item.row.task_id}>
          {face}
        </Link>
      ) : (
        <button
          type="button"
          className={`${hit} text-left`}
          aria-haspopup="dialog"
          onClick={() => onSelect(item.row.task_id)}
          data-testid="tasks.board.card"
          data-task={item.row.task_id}
        >
          {face}
        </button>
      )}
      <span className="flex min-w-0 justify-end px-4 pb-2 text-xs text-gray-600">
        <TimeLabel at={activity} now={item.now} testId="tasks.board.card.activity" />
      </span>
    </div>
  );
}

export const TaskBoardCard = memo(
  BoardCard,
  (a, b) => a.position === b.position && a.setsize === b.setsize && sameTaskItem(a.item, b.item),
);

/**
 * One task outside a task list (the situation view's entry, an agent of the person view): reads its title and owner
 * itself. The entry is one calm line (ADR-796): the title once, as the link to the task, and beside it what the
 * caller says about it now (`summary`: its one state, since when). Everything else is the entry's detail, closed
 * until it is asked for (C6): the other columns of a task row (the agent's handle, the working modes, the ticket
 * fields, the workgroup, the owner, the last activity) followed by `children` (the next step, the pull requests, the
 * agent tree).
 */
export function TaskEntry({
  org,
  row,
  directory,
  now,
  workgroup,
  testId = 'tasks.row',
  agentIds = ROW_AGENT,
  openId,
  summary,
  detail,
  as: Tag = 'li',
  plain = false,
  children,
}: {
  /** The entry's element: an item of the caller's list (the default), or the content of a row the shared windowed
   *  list renders (`div`). */
  readonly as?: 'li' | 'div';
  /** The entry is the content of an item of a list that frames its items itself (the calm overview list): no line
   *  and no padding of its own. */
  readonly plain?: boolean;
  readonly org: string;
  readonly row: TaskRow;
  readonly directory: Directory;
  readonly now: number;
  /** The name of the row's workgroup (the situation view lists several workgroups). */
  readonly workgroup: string;
  /** The test ID of the row (the situation view's entries are `attention.item`); the detail is `<testId>.detail`. */
  readonly testId?: string;
  /** The test ID of the title's link to the task (default `<testId>.open`). */
  readonly openId?: string;
  /** The test IDs of the agent label (the person view's agents have their own). */
  readonly agentIds?: AgentNameIds;
  /** Beside the title: what the entry says at first sight. */
  readonly summary: ReactNode;
  /** The words of the control that opens the detail (default "Details"). */
  readonly detail?: string;
  /** The detail below the task's other columns. */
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
    <Tag
      className={plain ? 'min-w-0' : 'min-w-0 border-b border-gray-100 px-2 py-1'}
      data-testid={testId}
      data-task={row.task_id}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        <Link
          className="inline-flex min-h-11 min-w-0 items-center text-base focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
          to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(row.task_id)}`}
          data-testid={openId ?? `${testId}.open`}
        >
          <TaskTitle title={title} overview row={row} />
        </Link>
        {summary}
        <Disclosure inline summary={detail ?? t('tasks.entry.details')} testId={`${testId}.detail`}>
          <div className="flex min-w-0 flex-col gap-2">
            <div className={ROW}>
              <Columns item={item} agentIds={agentIds} card untitled />
            </div>
            {children}
          </div>
        </Disclosure>
      </div>
    </Tag>
  );
}
