// One row of a task list (06-web.md sections 5.1, 12.4): the decrypted title (or the neutral "unverifiable" label
// with its code) with the name and handle of the task's main agent below it (section 4.0a), the workgroup in lists of
// several workgroups (KOR-32), the state badge in the words of the start page (`core/attention/agent-state.ts`:
// "Result ready – waiting for you", never "Ready"), the owner's display name (the signed author of the task's first
// user-written `task.meta`; the hub's `owner_id` is ignored, KOR-04) and the last activity as absolute local time with
// a relative label as secondary text. An analysis task carries the badge "Analysis" (ADR-097 section 6). A task the hub
// names `no_pr_at` for carries the badge "No PR" ("kein PR") once the row's clock reaches that time, with the time as
// tooltip: ten minutes after its first change of a repository without a pull request (contracts/changes/DRAFT-PR.md).
// The working modes of a task follow the agent label as small chips, only when it has any (`ModeChips`, ADR-098
// section 3) – in the task lists and the situation view alike. Below the title the ticket fields of ADR-107, each with its name:
// "Ticket: Begun" (the status, a person's bookkeeping, never a state of the agent), urgency, the person and the topic
// when set (their names come in the item).
//
// The row is the content of a `WindowedList` row (ADR-086 section 1): everything it shows comes in its item (the list
// reads titles and owners with one selector), it is memoized with `sameTaskItem`, and the time formats are created
// once per locale (module level), never per row; only the agent label reads the task's name itself (`AgentName`), and
// the state badge combines the item's attention record with one selector for the main session. The
// situation view (KOR-39) extends the row: its entry (`TaskEntry`) reads the one task's title and owner and passes
// `children` (the attention line, the actions, the agent tree); the row is then not one link but the same columns
// followed by them, without the ticket status and the state badge (the card shows its one state in the attention line,
// 06-web.md section 4.0).
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { type AgentState, agentState, overviewHint } from '../../../core/attention/agent-state';
import { rowFigures } from '../../../core/consumption/figures';
import { parseTime } from '../../../core/encoding/time';
import { formatEventTime, formatMoney, formatNumber, localTimeZone } from '../../../core/i18n';
import { formatBytes, formatDuration } from '../../../core/monitoring/units';
import { overviewOf, type AttentionRow } from '../../../core/store/slices/attention';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Directory, Title } from '../../../core/tasks/directory';
import { AgentName, type AgentNameIds } from '../../agents/AgentName';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { AnalysisBadge } from '../../analysis/AnalysisBadge';
import type { RowAttributes, RowProps } from '../../lists/WindowedList';
import { ModeChips } from '../../modes/ModeChips';
import { knownPersonName } from '../../names/names';
import { sameTitle, useOwner, useTitle } from './hooks';
import { StatusBadge, UrgencyBadge } from './tickets';

/** The colour of the state badge per state of the agent (`core/attention/agent-state.ts`). */
const BADGE: Readonly<Partial<Record<AgentState, string>>> = {
  question: 'bg-amber-100 text-amber-900',
  assigned: 'bg-amber-100 text-amber-900',
  starting: 'bg-blue-100 text-blue-900',
  working: 'bg-green-100 text-green-900',
  failed: 'bg-red-100 text-red-900',
};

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

export const taskHref = (item: TaskItemData): string =>
  `/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(item.row.task_id)}?tab=details`;

/**
 * The consumption figures of a row of a list ordered by one of them (ADR-477 sections 4 and 7): the USD equivalent at
 * market prices, tokens, the comparison value (never money charged), CPU core time, memory peak and runtime of the
 * sessions ("not measured" for a CPU or memory never measured, never 0); nothing for a row without them.
 */
export function RowFigures({ row }: { readonly row: TaskRow }) {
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
  /** An already verified attention record when one is present in the signed-in store; never fetched for a card. */
  readonly attention: AttentionRow | null;
  /** The shown name of the task's person (ADR-107), null or absent: nobody. */
  readonly assignee?: string | null;
  /** The name of the task's topic (ADR-107), null or absent: none. */
  readonly topic?: string | null;
  /** The overview the list is filtered by (`waiting`, `working`, `no_agent`), null or absent: none. */
  readonly overview?: string | null;
  /** The list is ordered by a consumption figure (ADR-477 section 4): only then the row shows the figures, which the
   * store keeps from such a list (they are not refreshed in another order). */
  readonly figures?: boolean;
}

export const taskKey = (item: TaskItemData): string => item.row.task_id;

/** Whether two builds of a row render the same (the row object changes with every update of the task). */
export const sameTaskItem = (a: TaskItemData, b: TaskItemData): boolean =>
  a.row === b.row &&
  a.org === b.org &&
  a.owner === b.owner &&
  a.workgroup === b.workgroup &&
  a.now === b.now &&
  a.attention === b.attention &&
  a.assignee === b.assignee &&
  a.topic === b.topic &&
  a.overview === b.overview &&
  a.figures === b.figures &&
  sameTitle(a.title, b.title);

export const taskRowAttributes = (item: TaskItemData): RowAttributes => ({
  className: 'border-b border-gray-100',
  'data-testid': 'tasks.row',
  'data-task': item.row.task_id,
});

/** The test IDs of the agent label of a task list row. */
export const ROW_AGENT: AgentNameIds = {
  root: 'tasks.row.agent',
  name: 'tasks.row.agent.name',
  handle: 'tasks.row.agent.handle',
};

/** The verified title, or the same neutral loading/unverifiable text used by every task presentation. */
export function TaskTitle({ title, testId = 'tasks.row.title' }: { readonly title: Title; readonly testId?: string }) {
  const { t } = useI18n();
  return (
    <span className="font-medium" data-testid={testId} data-status={title.status}>
      {title.status === 'verified' && title.text}
      {title.status === 'missing' && <span className="text-gray-500">{t('tasks.title.loading')}</span>}
      {title.status === 'unverifiable' && (
        <span className="text-gray-500">{t('tasks.title.unverifiable', { code: title.code })}</span>
      )}
    </span>
  );
}

/** The agent state the row badge used to show, including an overview hint that overrides a contradictory record. */
export function useTaskAgent(item: TaskItemData): AgentState {
  const { app } = useAppEnv();
  const { row, attention, overview = null } = item;
  const main = row.main_session_id;
  const session = useStore(
    (store) => (main === null ? null : (store.tasks.sessions[main]?.row.state ?? null)),
    app.store,
  );
  const syntheticHint = overview !== null && (attention === null || overviewOf(attention) !== overview);
  return agentState({
    attention: syntheticHint ? overviewHint(overview, row) : attention,
    task: row,
    session: syntheticHint ? null : session,
  });
}

/** The agent state from the real attention/session data, or from the authoritative overview that listed the row. */
export function TaskState({
  item,
  testId = 'tasks.row.state',
}: {
  readonly item: TaskItemData;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  const state = useTaskAgent(item);
  return (
    <span
      className={`self-start rounded px-2 text-xs ${BADGE[state] ?? 'bg-gray-100 text-gray-800'}`}
      data-testid={testId}
      data-state={item.row.state}
      data-agent={state}
    >
      {t(`attention.state.${state}`)}
    </span>
  );
}

/** Absolute and relative last activity, shared by rows, cards and previews. */
export function TaskActivity({
  item,
  testId = 'tasks.row.activity',
}: {
  readonly item: TaskItemData;
  readonly testId?: string;
}) {
  const { locale } = useI18n();
  const activity = parseTime(item.row.last_activity_at);
  return (
    <span className="text-xs text-gray-600">
      <time dateTime={item.row.last_activity_at} data-testid={testId}>
        {formatEventTime(activity, { locale, timeZone: localTimeZone(), now: item.now })}
      </time>{' '}
      <span>({relativeLabel(locale, item.now - activity)})</span>
    </span>
  );
}

/** Agent, modes and captured-task fields shared by the linked row and the overview's selectable row/card. */
export function TaskDetails({
  item,
  agentIds = ROW_AGENT,
  card = false,
  dedupeAutomaticAgentName = false,
}: {
  readonly item: TaskItemData;
  readonly agentIds?: AgentNameIds;
  /** A situation card has its own state line and leaves out the person's ticket status. */
  readonly card?: boolean;
  /** The situation card already presents a matching automatic agent name as its task title. */
  readonly dedupeAutomaticAgentName?: boolean;
}) {
  const { t } = useI18n();
  const { row, title, assignee = null, topic = null } = item;
  return (
    <>
      <AgentName
        row={row}
        ids={agentIds}
        className="text-sm text-gray-700"
        dedupeAutomaticAgainst={dedupeAutomaticAgentName && title.status === 'verified' ? title.text : undefined}
      />
      <ModeChips row={row} testId="tasks.row.modes" />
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
    </>
  );
}

/**
 * The columns of a row. A situation card leaves out its duplicate ticket status and agent-state badge because its
 * attention line presents that state itself.
 */
function Columns({
  item,
  agentIds = ROW_AGENT,
  card = false,
  dedupeAutomaticAgentName = false,
}: {
  readonly item: TaskItemData;
  readonly agentIds?: AgentNameIds;
  readonly card?: boolean;
  readonly dedupeAutomaticAgentName?: boolean;
}) {
  const { t, locale } = useI18n();
  const { row, title, owner, workgroup, now, figures = false } = item;
  return (
    <>
      <span className="flex flex-1 flex-col">
        <TaskTitle title={title} />
        <TaskDetails item={item} agentIds={agentIds} card={card} dedupeAutomaticAgentName={dedupeAutomaticAgentName} />
        {figures && <RowFigures row={row} />}
      </span>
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
      {workgroup !== null && (
        <span className="text-sm text-gray-700" data-testid="tasks.row.wg" data-wg={row.wg_id}>
          {workgroup}
        </span>
      )}
      {!card && <TaskState item={item} />}
      <span className="text-sm text-gray-700" data-testid="tasks.row.owner">
        {owner ?? t('tasks.owner.unknown')}
      </span>
      <TaskActivity item={item} />
    </>
  );
}

/** The row of a windowed task list: one link to the task's tab "Details" (06-web.md section 5.2b). */
export function TaskItem({ item }: RowProps<TaskItemData>) {
  return (
    <Link className={ROW} to={taskHref(item)}>
      <Columns item={item} />
    </Link>
  );
}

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
  dedupeAutomaticAgentName = false,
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
  /** Suppress a matching automatic agent name when this is the situation card. */
  readonly dedupeAutomaticAgentName?: boolean;
  /** Content below the columns (the situation view). */
  readonly children: ReactNode;
}) {
  const { t } = useI18n();
  const title = useTitle(row);
  const owner = useOwner(row);
  const item: TaskItemData = {
    org,
    row,
    title,
    owner: knownPersonName(t, directory, owner) ?? null,
    workgroup,
    now,
    attention: null,
  };
  return (
    <li className="border-b border-gray-100" data-testid={testId} data-task={row.task_id}>
      <div className={ROW}>
        <Columns item={item} agentIds={agentIds} card dedupeAutomaticAgentName={dedupeAutomaticAgentName} />
      </div>
      {children}
    </li>
  );
}
