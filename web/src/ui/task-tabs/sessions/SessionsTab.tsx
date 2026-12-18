// Tab "Sessions" of a task (06-web.md section 5.3): the tree of the task's sessions – main sessions and their
// subagent children by `parent_session_id`, depth ≤ 2 – with the handle (`#42`, `#42.1`, ADR-095), state, "Triggered
// by <name>" (the person whose instruction created the session, ADR-083), a subagent's purpose where readable and the
// GitHub identity of a subagent that acts with another one than the task (section 4.0a), device (its label,
// `ui/screens/devices/labels.ts`), model and usage (tokens and cost of the session, slice `usage`), "Cancelled
// because the device failed" for a session the hub ended when it moved the task to another device (ADR-087
// section 3); each node links to the session detail `/o/:org/s/:session`
// (session chat, children, browser). Below each session that has not ended is its button "tmux starten"
// (`TmuxButton`, KONZEPT E-56 change of 2026-12-04): the Terminal of the person's Mac attached to that session. The tab
// is the start tree of the task (ADR-715, rule E-61: its one place): every row also shows when the session started and
// how many subagents it started; above the tree a link leads to "Who started whom" of the organization
// (`/o/:org/starts`, the same view at the scope of the organization).
//
// Many sessions (ADR-086 section 1): the tree is flattened depth first (the depth indents a row) into a
// `WindowedList` (`WINDOW` rows at first, `PAGE` per move, at most `MAX_ROWS`); one selector delivers the task's
// sessions and their usage (the same value while neither changed, so other tasks' sessions do not re-render the tab);
// the device names and the presence of the task's devices are read once for the list, and the rows are memoized on
// their session, usage, device name and reachability (only the runtime of a running session ticks inside its row).

import { useEffect, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { taskNumber } from '../../../core/agents/name';
import { OPERATION_KINDS } from '../../../core/operations/load';
import { pullOnce } from '../../../core/tasks/pull';
import { formatEventTime, formatMoney, formatNumber, type I18n, localTimeZone } from '../../../core/i18n';
import { parseTime } from '../../../core/encoding/time';
import { formatDuration } from '../../../core/monitoring/units';
import { runtimeRuns, runtimeSeconds } from '../../../core/sessions/runtime';
import {
  flatten,
  indentLevel,
  nodeFacts,
  nodeHandle,
  sessionMeta,
  type SessionNode,
  sessionTree,
} from '../../../core/sessions/tree';
import type { SessionEntry, TaskRow, TasksState } from '../../../core/store/slices/tasks';
import type { SessionUsage } from '../../../core/store/slices/usage';
import type { StoreState } from '../../../core/store/store';
import { useNow } from '../../countdown/useNow';
import { sessionVm } from '../../../core/tasks/placement';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { type RowAttributes, WindowedList } from '../../lists/WindowedList';
import { useDeviceNames } from '../../screens/devices/labels';
import { useDevicePresence } from '../../screens/devices/presence';
import { useAppEnv } from '../../shell/context';
import type { TaskTabProps } from '../../registries/task-tabs';
import '../../../core/i18n/lazy/model';
import { TriggeredBy } from '../people';
import { RoleBadge } from '../../profiles/RoleBadge';
import { IdentityName } from '../../settings/sections/github/identities';
import { Purpose } from '../../screens/session/children/Purpose';
import '../../../core/i18n/lazy/mainagent';
// the start times and the link to "Who started whom" (ADR-715): texts of the area `starts`, not of the first load
import '../../../core/i18n/lazy/starts';
import type { RingKind } from '../../calm/ring';
import { StateLabel } from '../../calm/StateLabel';
import { TmuxButton } from './TmuxButton';
import { BUTTON, CAPPED_FRAME, CARD, CARD_HEAD, CARD_TITLE, COUNT, TOOLS } from '../../screens/task/look';

/** Rows rendered at first, rows added by a move, the cap. */
export const WINDOW = 100;
export const PAGE = 50;
export const MAX_ROWS = 200;

/** The runtime of a running session is redrawn once a second. */
export const RUNTIME_TICK_MS = 1000;

/** The ring of a session's state (the calm state label with the design's ring, `ui/calm/ring.tsx`); a state without its own ring
 *  (starting, queued) has the idle ring. */
export const STATE_RING: Readonly<Record<string, RingKind>> = {
  working: 'work',
  idle: 'wait',
  failed: 'bad',
  stopped: 'done',
};

/** The state of a session: its ring and its word. */
export function SessionState({ state }: { readonly state: string }) {
  const { t } = useI18n();
  return (
    <StateLabel
      label={t(`task.state.${state}`)}
      ring={STATE_RING[state] ?? 'idle'}
      code={state}
      testId="session.state"
    />
  );
}

/** "<device> · vm-…" (the VM once the session has one, ADR-075 section 6). */
export const placementText = (device: string, vm: string | null): string =>
  vm === null ? device : `${device} · ${vm}`;

/** The runtime of a session the hub serves; one whose clock runs is redrawn every `RUNTIME_TICK_MS` (only this
 * element). */
function Runtime({ row }: { readonly row: SessionEntry['row'] }) {
  const { t } = useI18n();
  const now = useNow(runtimeRuns(row), RUNTIME_TICK_MS);
  const seconds = runtimeSeconds(row, now);
  return seconds === null ? null : (
    <span data-testid="session.runtime">{t('task.sessions.runtime', { duration: formatDuration(seconds) })}</span>
  );
}

/** What a row shows besides the session itself: its device's name and reachability and its usage. */
interface Shown {
  /** The device's name with the session's VM, null without a device. */
  readonly device: string | null;
  /** Whether the hub reaches the device; undefined while unknown. */
  readonly reachable: boolean | undefined;
  readonly usage: SessionUsage | null;
}

/** The device (by name, and whether the hub reaches it), the runtime, the model and the usage counter of a session. */
function Facts({ entry, device, reachable, usage }: Shown & { readonly entry: SessionEntry }) {
  const { t, locale } = useI18n();
  const model = sessionMeta(entry).modelId;
  return (
    <span className="flex flex-wrap gap-x-4 text-xs text-gray-600">
      <span data-testid="session.device">
        {device === null ? t('task.sessions.device.none') : t('task.sessions.device', { device })}
        {reachable !== undefined && (
          <span
            className={reachable ? 'text-gray-600' : 'text-red-800'}
            data-testid="session.device.reachable"
            data-reachable={reachable}
          >
            {' '}
            {t(reachable ? 'task.sessions.device.reachable' : 'task.sessions.device.unreachable')}
          </span>
        )}
      </span>
      <Runtime row={entry.row} />
      <span data-testid="session.model">
        {model === null ? t('task.sessions.model.none') : t('task.sessions.model', { model })}
      </span>
      <span data-testid="session.usage">
        {usage === null
          ? t('task.sessions.usage.none')
          : t('task.sessions.usage', {
              input: formatNumber(usage.input_tokens, locale),
              output: formatNumber(usage.output_tokens, locale),
              cost: formatMoney(usage.cost_micro_usd / 1_000_000, locale),
              basis: t(`model.usage.basis.${usage.cost_basis}`),
            })}
      </span>
    </span>
  );
}

/** The facts of one session read from the store and the hub (the session screens; the tab reads them for all rows). */
export function SessionFacts({ node }: { readonly node: Pick<SessionNode, 'entry'> }) {
  const { app } = useAppEnv();
  const row = node.entry.row;
  const name = useDeviceNames([row.org_id]);
  const presence = useDevicePresence(row.org_id, row.device_id === null ? [] : [row.device_id]);
  const usage = useStore((state) => state.usage.bySession[row.session_id]?.usage ?? null, app.store);
  return (
    <Facts
      entry={node.entry}
      device={row.device_id === null ? null : placementText(name(row.device_id), sessionVm(row))}
      reachable={row.device_id === null ? undefined : presence?.get(row.device_id)}
      usage={usage}
    />
  );
}

type Sessions = TasksState['sessions'];
type Usages = Readonly<Record<string, SessionUsage | null>>;

/** What the tab shows of its task: the task's sessions and the usage of each. */
export interface TaskSessions {
  readonly sessions: Sessions;
  readonly usage: Usages;
}

function sameRecord<T>(a: Readonly<Record<string, T>>, b: Readonly<Record<string, T>>): boolean {
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length && keys.every((id) => id in b && a[id] === b[id]);
}

/** The sessions of `task` and their usage; the same value while neither changed (module comment). */
export function selectTaskSessions(task: string): (state: StoreState) => TaskSessions {
  let last: TaskSessions = { sessions: {}, usage: {} };
  let input: readonly unknown[] = [];
  return (state) => {
    // other changes of the store pass without a look at the sessions
    if (input[0] === state.tasks.sessions && input[1] === state.usage.bySession) return last;
    input = [state.tasks.sessions, state.usage.bySession];
    const sessions: Record<string, SessionEntry> = {};
    const usage: Record<string, SessionUsage | null> = {};
    for (const [id, entry] of Object.entries(state.tasks.sessions)) {
      if (entry.row.task_id !== task) continue;
      sessions[id] = entry;
      usage[id] = state.usage.bySession[id]?.usage ?? null;
    }
    const keep = sameRecord(sessions, last.sessions);
    const keepUsage = sameRecord(usage, last.usage);
    if (keep && keepUsage) return last;
    last = { sessions: keep ? last.sessions : sessions, usage: keepUsage ? last.usage : usage };
    return last;
  };
}

interface Item extends Shown {
  readonly node: SessionNode;
  readonly org: string;
  /** `#42` / `#42.1` (null while the task row or its number is not known). */
  readonly handle: string | null;
  /** The task's GitHub identity (a subagent with another one shows its own). */
  readonly taskIdentity: string | null;
  /** The session of the page that shows the tree (the session page). */
  readonly current: boolean;
}

/** A subagent's own GitHub identity and its purpose, below its link (nothing for a main session without them). */
function NodeFacts({ node, taskIdentity }: { readonly node: SessionNode; readonly taskIdentity: string | null }) {
  const { t } = useI18n();
  const { identities, origins } = nodeFacts(node, taskIdentity);
  if (identities.length + origins.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-2 px-2 text-xs text-gray-700">
      {identities.map((identity) => (
        <span key={identity} data-testid="sessions.identity">
          {t('mainagent.tree.identity')} <IdentityName id={identity} orgName={null} />
        </span>
      ))}
      {origins.map((origin) => (
        <Purpose key={origin} wg={node.entry.row.wg_id} operation={origin} child={node.entry.row.session_id} />
      ))}
    </div>
  );
}

/** When the session started and how many subagents it started (who started whom in this task, ADR-715). */
function StartedAt({ node }: { readonly node: SessionNode }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  let time: string;
  try {
    time = formatEventTime(parseTime(node.entry.row.created_at), {
      locale,
      timeZone: localTimeZone(),
      now: app.tasks.now(),
    });
  } catch {
    time = node.entry.row.created_at;
  }
  const count = node.children.length;
  return (
    <span className="text-xs text-gray-600" data-testid="sessions.started" data-count={count}>
      {count === 0
        ? t('starts.tab.started_at', { time })
        : t('starts.tab.started_count', { time, count: formatNumber(count, locale) })}
    </span>
  );
}

/** The name of a session in the tree: "Main session #42", "Subagent #42.1" (the handle of ADR-095 where the task has a
 *  number, else the position path); also the name of a session in the card "Sessions" of the session page. */
export function sessionName(t: I18n['t'], node: Pick<SessionNode, 'depth' | 'path'>, handle: string | null): string {
  return node.depth === 0
    ? [t('task.sessions.main'), handle].filter((part) => part !== null).join(' ')
    : t('task.chat.subagent', { path: handle ?? node.path.join('.') });
}

function Node({ item }: { readonly item: Item }) {
  const { t } = useI18n();
  const { node, org, handle } = item;
  const id = node.entry.row.session_id;
  return (
    <>
      <Link
        className={`flex min-h-11 flex-wrap items-center gap-x-4 gap-y-2 rounded-lg px-2 py-2 ${
          item.current ? 'bg-blue-50' : 'hover:bg-gray-50'
        }`}
        to={`/o/${encodeURIComponent(org)}/s/${encodeURIComponent(id)}`}
        aria-current={item.current ? 'page' : undefined}
        data-testid="sessions.link"
      >
        <span className="font-semibold text-gray-900">{sessionName(t, node, handle)}</span>
        <SessionState state={node.entry.row.state} />
        <StartedAt node={node} />
        <RoleBadge session={id} />
        {node.entry.row.state === 'stopped' && node.entry.row.state_reason === 'device_failed' && (
          <span className="text-xs text-gray-600" data-testid="sessions.device-failed">
            {t('task.sessions.device_failed')}
          </span>
        )}
        <Facts entry={node.entry} device={item.device} reachable={item.reachable} usage={item.usage} />
        <TriggeredBy org={org} user={node.entry.row.triggered_by} testId="session.triggered-by" />
      </Link>
      <NodeFacts node={node} taskIdentity={item.taskIdentity} />
      <TmuxButton task={node.entry.row.task_id} session={id} state={node.entry.row.state} />
    </>
  );
}

export const sameItem = (a: Item, b: Item): boolean =>
  a.node.entry === b.node.entry &&
  a.node.depth === b.node.depth &&
  a.node.children.length === b.node.children.length &&
  a.node.path.join('.') === b.node.path.join('.') &&
  a.org === b.org &&
  a.handle === b.handle &&
  a.taskIdentity === b.taskIdentity &&
  a.device === b.device &&
  a.reachable === b.reachable &&
  a.usage === b.usage &&
  a.current === b.current;

const key = (item: Item): string => item.node.entry.row.session_id;

/** Indentation of a subagent row by its depth (static classes, `indentLevel`: deeper rows keep the last one). */
const INDENT: readonly string[] = ['pl-2', 'pl-6', 'pl-10', 'pl-14', 'pl-[72px]'];

/** A row of the card table: a hairline below it (none below the last), 8 px of the card's inset beside the link's own. */
const ROW = 'min-w-0 border-b border-gray-100 py-1 pr-2 last:border-b-0';

const attributes = (item: Item): RowAttributes => ({
  className: `${ROW} ${INDENT[indentLevel(item.node.depth)]!}`,
  'data-testid': 'sessions.node',
  'data-session': key(item),
  'data-depth': item.node.depth,
  'data-handle': item.handle ?? '',
});

/** The sessions of a task in their tree order, with what the rows show (the one source of `TaskSessionTree`). */
function useTreeItems(orgId: string, taskId: string, current: string | null): readonly Item[] {
  const { app } = useAppEnv();
  const own = useStore(
    useMemo(() => selectTaskSessions(taskId), [taskId]),
    app.store,
  );
  const task: TaskRow | null = useStore((state) => state.tasks.tasks[taskId] ?? null, app.store);
  const number = task === null ? null : taskNumber(task);
  const taskIdentity = task?.github_identity ?? null;
  const wg = task?.wg_id ?? null;
  // the purposes of the subagents (the sealed parameters of their `subagent.request`)
  useEffect(() => {
    if (wg !== null) pullOnce(app.tasks, orgId, wg, { kinds: OPERATION_KINDS, task: taskId }).catch(() => 0);
  }, [app, orgId, wg, taskId]);
  const name = useDeviceNames([orgId]);
  const nodes = useMemo(() => flatten(sessionTree(own.sessions, taskId)), [own.sessions, taskId]);
  // the devices of the task's sessions (a handful): their presence is read once for the list
  const devices = useMemo(
    () => nodes.flatMap((node) => (node.entry.row.device_id === null ? [] : [node.entry.row.device_id])),
    [nodes],
  );
  const presence = useDevicePresence(orgId, devices);
  const items = useMemo(
    () =>
      nodes.map((node): Item => {
        const row = node.entry.row;
        return {
          node,
          org: orgId,
          handle: nodeHandle(node, number),
          taskIdentity,
          device: row.device_id === null ? null : placementText(name(row.device_id), sessionVm(row)),
          reachable: row.device_id === null ? undefined : presence?.get(row.device_id),
          usage: own.usage[row.session_id]!,
          current: row.session_id === current,
        };
      }),
    [nodes, orgId, number, taskIdentity, name, presence, own.usage, current],
  );
  return items;
}

/**
 * The tree of a task's sessions: the one implementation of it (rule E-61), the body of the task tab "Sessions" and of
 * the expanded card "Sessions" of the session page (`screens/session/SessionGraph.tsx`), where `current` marks the
 * page's own session. Its rows have the card table's look: a hairline between them, the depth as an indent.
 */
export function TaskSessionTree({
  orgId,
  taskId,
  current = null,
}: {
  readonly orgId: string;
  readonly taskId: string;
  /** The session of the page that shows the tree (`aria-current`), null on the task tab. */
  readonly current?: string | null;
}) {
  const { t } = useI18n();
  const items = useTreeItems(orgId, taskId, current);
  return (
    <WindowedList
      listId="task.sessions"
      items={items}
      getKey={key}
      Row={Node}
      same={sameItem}
      newest="start"
      size={WINDOW}
      page={PAGE}
      maxRows={MAX_ROWS}
      as="ul"
      className="flex min-w-0 flex-col border-t border-gray-200"
      rowHeight="sm"
      rowAttributes={attributes}
      testId="sessions.tree"
      empty={
        <p className="px-4 py-4 text-sm text-gray-500" data-testid="sessions.empty">
          {t('task.sessions.empty')}
        </p>
      }
    />
  );
}

/** The number of a task's sessions in its tree (the count beside the title of a card "Sessions"). */
export function useSessionCount(taskId: string): number {
  const { app } = useAppEnv();
  const own = useStore(
    useMemo(() => selectTaskSessions(taskId), [taskId]),
    app.store,
  );
  return useMemo(() => flatten(sessionTree(own.sessions, taskId)).length, [own.sessions, taskId]);
}

export function SessionsTab({ orgId, taskId }: TaskTabProps) {
  const { t, locale } = useI18n();
  const count = useSessionCount(taskId);
  return (
    // the design's card "Sessions" (the prototype's `pages/task.js`): its title with the count, the way to who started
    // whom in its head, the tree below
    <section aria-label={t('task.sessions.label')} className={CARD} data-testid="sessions">
      <div className={CARD_HEAD}>
        <h2 className={CARD_TITLE}>{t('task.sessions.label')}</h2>
        <span className={COUNT} data-testid="sessions.count">
          {formatNumber(count, locale)}
        </span>
        <div className={TOOLS}>
          <Link
            className={`${BUTTON} min-h-11 md:min-h-8`}
            to={`/o/${encodeURIComponent(orgId)}/starts`}
            data-testid="sessions.starts"
          >
            {t('starts.tab.link')}
          </Link>
        </div>
      </div>
      {/* the design's capped card table (`CAPPED_FRAME`): at most 480 px from `md`, scrollable by mouse and keyboard */}
      <div
        className={CAPPED_FRAME}
        tabIndex={0}
        role="region"
        aria-label={t('task.sessions.label')}
        data-capped=""
        data-testid="sessions.frame"
      >
        <TaskSessionTree orgId={orgId} taskId={taskId} />
      </div>
    </section>
  );
}
