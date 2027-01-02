// Tab "Sessions" of a task (06-web.md section 5.3): the ten newest sessions of the task – main sessions and their
// subagents – and "Show all {n}" with the hub's number, which leads to the page of all of them
// (`screens/task/SessionsScreen.tsx`). Each is named by its place (`#42`, `#42.1`, ADR-095), so a row needs no row of
// its parent; the session page (`/o/:org/s/:session`) is its link. Which session started which is the tree of the
// organization (`/o/:org/starts`, ADR-715), one link away in the head.
//
// The design's card table (the prototype's `pages/task.js`): the columns Session (the name, the link), Id (`ShortId`),
// Model, Started (the kit's relative time) and Status (ring and word), and the row menu with "Start tmux" for a session
// that has not ended (`useTmux`, KONZEPT E-56 change of 2026-12-04: the Terminal of the person's Mac attached to that
// session) and "Details": the sheet with what the row does not show - the device (`ui/screens/devices/labels.ts`) and
// its reachability, the runtime, the usage (tokens and cost of the session, slice `usage`), how many subagents it
// started (the hub's number), its role, why the hub ended it ("Cancelled because the device failed", ADR-087 section
// 3), "Triggered by <name>" (the person whose instruction created the session, ADR-083), a subagent's purpose where
// readable and the GitHub identity of a subagent that acts with another one than the task (section 4.0a).
//
// One selector delivers the task's sessions and their usage (the same value while neither changed, so other tasks'
// sessions do not re-render the tab); the device names and the presence of the devices are read once for the list.

import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { taskNumber } from '../../../core/agents/name';
import { labelledModel } from '../../../core/chat/claude';
import { OPERATION_KINDS } from '../../../core/operations/load';
import { pullOnce } from '../../../core/tasks/pull';
import { formatMoney, formatNumber, type I18n } from '../../../core/i18n';
import type { Locale } from '../../../core/i18n/locale';
import { parseTime } from '../../../core/encoding/time';
import { formatDuration } from '../../../core/monitoring/units';
import { runtimeRuns, runtimeSeconds } from '../../../core/sessions/runtime';
import { nodeFacts, nodeHandle, selectSessionIndex, sessionMeta, type SessionNode } from '../../../core/sessions/tree';
import { loadTaskSessions, SESSIONS_FIRST, STARTED_COUNTED, TASK_SESSIONS_COUNTED } from '../../../core/tasks/sessions';
import type { SessionEntry, SessionRow, TaskRow, TasksState } from '../../../core/store/slices/tasks';
import type { SessionUsage } from '../../../core/store/slices/usage';
import type { StoreState } from '../../../core/store/store';
import { useNow } from '../../countdown/useNow';
import { sessionVm } from '../../../core/tasks/placement';
import { type LiveList, useLiveList } from '../../hooks/useLiveList';
import { endWaitsSince, shownState, type Shown as ShownRow } from '../../../core/sessions/shown';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowAttributes } from '../../lists/WindowedList';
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
import { INSTALL_COMMAND } from '../../window-link';
import { NO_PANE, useTmux } from './TmuxButton';
import { Card } from '../../calm/Card';
import { Overview } from '../../calm/Overview';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { ShortId } from '../../calm/ShortId';
import { TimeLabel } from '../../calm/TimeLabel';
import { Sheet } from '../../responsive/Sheet';
import { BUTTON } from '../../screens/task/look';

/** The runtime of a running session is redrawn once a second. */
export const RUNTIME_TICK_MS = 1000;

/** The ring of a session's state (the calm state label with the design's ring, `ui/calm/ring.tsx`); a state
 *  without its own ring (starting, queued) has the idle ring. */
export const STATE_RING: Readonly<Record<string, RingKind>> = {
  working: 'work',
  idle: 'wait',
  failed: 'bad',
  stopped: 'done',
  pending: 'wait',
  unknown: 'cancel',
  running_job: 'wait',
};

/** The state of a session: its ring and its word; one that waits or whose device is silent never reads as working
 *  (`core/sessions/shown.ts`, ADR-4759). */
export function SessionState({ row }: { readonly row: ShownRow }) {
  const { t } = useI18n();
  const shown = shownState(row);
  return (
    <StateLabel
      label={t(`task.state.${shown}`)}
      ring={STATE_RING[shown] ?? 'idle'}
      code={shown}
      testId="session.state"
    />
  );
}

/** Why a session that is being ended has not ended yet, and since when: a job still runs that its end would end
 *  (`endWaitsSince`, ADR-088). Nothing for every other session. */
export function EndWait({ row }: { readonly row: ShownRow }) {
  const { t } = useI18n();
  const since = endWaitsSince(row);
  return since === null ? null : (
    <span data-testid="session.end-waits">
      {t('task.sessions.end_waits')} <TimeLabel at={parseTime(since)} testId="session.end-waits.since" />
    </span>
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
      <EndWait row={entry.row} />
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

/** A session with its place below its main session. */
type Place = Pick<SessionNode, 'entry' | 'depth' | 'path'>;

export interface SessionItem extends Shown {
  readonly node: Place;
  /** How many sessions it started itself, the hub's number; null for one the hub has not listed yet. */
  readonly started: number | null;
  readonly org: string;
  /** `#42` / `#42.1` (null while the task row or its number is not known). */
  readonly handle: string | null;
  /** The task's GitHub identity (a subagent with another one shows its own). */
  readonly taskIdentity: string | null;
  /** The session the reader came from (the session page's link to the list). */
  readonly current: boolean;
}

/** A subagent's own GitHub identity and its purpose, below its link (nothing for a main session without them). */
function NodeFacts({ node, taskIdentity }: { readonly node: Place; readonly taskIdentity: string | null }) {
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

/** When the session started, as the kit's relative time with the exact time on demand (the column "Started"). */
export function StartedAt({ item }: { readonly item: SessionItem }) {
  const { app } = useAppEnv();
  let at: number | null;
  try {
    at = parseTime(item.node.entry.row.created_at);
  } catch {
    at = null;
  }
  return (
    <span data-testid="sessions.started" data-count={item.started ?? ''}>
      {at === null ? (
        item.node.entry.row.created_at
      ) : (
        <TimeLabel at={at} now={app.tasks.now()} testId="sessions.started.time" />
      )}
    </span>
  );
}

/** How many subagents a session started, in words: the hub counts them up to a bound (`STARTED_COUNTED`). */
export const startedText = (t: I18n['t'], count: number, locale: Locale): string =>
  count > STARTED_COUNTED
    ? t('task.sessions.started-count.over', { count: formatNumber(STARTED_COUNTED, locale) })
    : t('task.sessions.started-count', { count: formatNumber(count, locale) });

/** How many subagents a session started, in the words of "Who started whom" (the sheet of the row). */
function StartedCount({ count }: { readonly count: number | null }) {
  const { t, locale } = useI18n();
  if (count === null || count === 0) return null;
  return (
    <span className="text-xs text-gray-600" data-testid="sessions.started-count" data-count={count}>
      {startedText(t, count, locale)}
    </span>
  );
}

/** The name of a session: "Main session #42", "Subagent #42.1" (the handle of ADR-095 where the task has a
 *  number, else the position path); also the name of a session in the card "Sessions" of the session page. */
export function sessionName(t: I18n['t'], node: Pick<SessionNode, 'depth' | 'path'>, handle: string | null): string {
  return node.depth === 0
    ? [t('task.sessions.main'), handle].filter((part) => part !== null).join(' ')
    : t('task.chat.subagent', { path: handle ?? node.path.join('.') });
}

/** What a row says besides its columns, in the sheet of its row menu ("Details"): its device, runtime, model and usage,
 *  how many subagents it started, its role, why the hub ended it, who triggered it, a subagent's identity and purpose. */
function NodeSheet({ item, onClose }: { readonly item: SessionItem; readonly onClose: () => void }) {
  const { t } = useI18n();
  const { node, org, handle } = item;
  const row = node.entry.row;
  return (
    <Sheet
      title={sessionName(t, node, handle)}
      testId="sessions.sheet"
      onClose={onClose}
      dismiss={t('task.sessions.sheet.close')}
    >
      <div className="flex min-w-0 flex-col gap-2 text-sm">
        <Facts entry={node.entry} device={item.device} reachable={item.reachable} usage={item.usage} />
        <StartedCount count={item.started} />
        <RoleBadge session={row.session_id} />
        {row.state === 'stopped' && row.state_reason === 'device_failed' && (
          <span className="text-xs text-gray-600" data-testid="sessions.device-failed">
            {t('task.sessions.device_failed')}
          </span>
        )}
        {row.state === 'stopped' && row.state_reason === 'runner_not_updated' && (
          <span className="text-xs text-gray-600" data-testid="sessions.runner-not-updated">
            {t('task.sessions.runner_not_updated')}
          </span>
        )}
        <TriggeredBy org={org} user={row.triggered_by} testId="session.triggered-by" />
        <NodeFacts node={node} taskIdentity={item.taskIdentity} />
      </div>
    </Sheet>
  );
}

/** The name of a row: the link to the session page; the hint of "Start tmux" below it when no handler took the link. */
export function SessionLink({ item, missing }: { readonly item: SessionItem; readonly missing: boolean }) {
  const { t } = useI18n();
  const { node, org, handle } = item;
  const id = node.entry.row.session_id;
  return (
    <span className="flex min-w-0 flex-col">
      <Link
        className="inline-flex min-h-11 min-w-0 items-center truncate font-semibold text-gray-900 hover:underline md:min-h-0"
        to={`/o/${encodeURIComponent(org)}/s/${encodeURIComponent(id)}`}
        aria-current={item.current ? 'page' : undefined}
        data-testid="sessions.link"
      >
        {sessionName(t, node, handle)}
      </Link>
      {missing && (
        <span className="text-xs font-normal text-gray-600" data-testid="sessions.tmux.missing">
          {t('task.sessions.tmux.missing', { command: INSTALL_COMMAND })}
        </span>
      )}
    </span>
  );
}

/** What the rows of one list share: the sessions whose "Start tmux" no handler took and the actions of their row menus
 *  (`useSessionRows`). */
export interface SessionRows {
  readonly missing: ReadonlySet<string>;
  readonly tmux: (task: string, session: string) => void;
  readonly details: (session: string) => void;
}

/** The row menu of a session: "Start tmux" while it has a pane (KONZEPT E-56), "Details" (the sheet). */
export function SessionMenu({ item, rows }: { readonly item: SessionItem; readonly rows: SessionRows }) {
  const { t } = useI18n();
  const { node, handle } = item;
  const row = node.entry.row;
  const items: RowMenuItem[] = [];
  if (!NO_PANE.has(row.state))
    items.push({
      id: 'tmux',
      label: t('task.sessions.tmux'),
      title: t('task.sessions.tmux.title'),
      onSelect: () => rows.tmux(row.task_id, row.session_id),
      testId: 'sessions.tmux',
    });
  items.push({
    id: 'details',
    label: t('task.sessions.details'),
    onSelect: () => rows.details(row.session_id),
    testId: 'sessions.details',
  });
  return <RowMenu name={sessionName(t, node, handle)} items={items} testId="sessions.menu" />;
}

/** The columns of the session table, as the prototype's: Session, Id, Model, Started, Status and the row menu. */
function columns(t: I18n['t'], rows: SessionRows): readonly Column<SessionItem>[] {
  return [
    {
      id: 'session',
      header: t('task.sessions.col.session'),
      kind: 'title',
      cell: (item) => <SessionLink item={item} missing={rows.missing.has(sessionKey(item))} />,
    },
    {
      id: 'id',
      header: t('task.sessions.col.id'),
      kind: 'extra',
      cell: (item) => <ShortId id={sessionKey(item)} testId="sessions.id" />,
    },
    {
      id: 'model',
      header: t('task.sessions.col.model'),
      kind: 'extra',
      cell: (item) => <SessionModel item={item} />,
    },
    {
      id: 'started',
      header: t('task.sessions.col.started'),
      kind: 'time',
      cell: (item) => <StartedAt item={item} />,
    },
    {
      id: 'status',
      header: t('task.sessions.col.status'),
      kind: 'status',
      cell: ({ node }) => <SessionState row={node.entry.row} />,
    },
    {
      id: 'menu',
      header: t('task.sessions.col.menu'),
      kind: 'menu',
      cell: (item) => <SessionMenu item={item} rows={rows} />,
    },
  ];
}

/** A session's model by its name, as the conversation's head names it ("Opus 5.5"), "–" without one. */
export function SessionModel({ item }: { readonly item: SessionItem }) {
  const { entry } = item.node;
  const id = sessionMeta(entry).modelId;
  return (
    <span className="whitespace-nowrap font-normal" data-testid="sessions.model">
      {id === null ? '–' : labelledModel(id, entry.row.model_label)}
    </span>
  );
}

export function sessionKey(item: SessionItem): string {
  return item.node.entry.row.session_id;
}

export const sessionAttributes = (item: SessionItem): RowAttributes => ({
  className: item.current ? 'bg-blue-50' : '',
  'data-testid': 'sessions.node',
  'data-session': sessionKey(item),
  'data-depth': item.node.depth,
  'data-handle': item.handle ?? '',
});

/** Newest first, as the hub lists them: `created_at`, then the session's ID. */
const newestFirst = (a: SessionRow, b: SessionRow): number =>
  Number(a.created_at < b.created_at) - Number(a.created_at > b.created_at) ||
  Number(a.session_id < b.session_id) - Number(a.session_id > b.session_id);

const LIVE = {
  id: (row: SessionRow): string => row.session_id,
  rowOf: (entry: SessionEntry): SessionRow => entry.row,
  order: newestFirst,
};

/** The newest sessions of a task with what their rows show, `limit` per page of the hub; `current` is marked, `parent`
 *  leaves only the ones that session started itself. */
export function useSessionItems(
  orgId: string,
  taskId: string,
  limit: number,
  current: string | null = null,
  parent: string | null = null,
): { readonly live: LiveList<SessionRow, SessionEntry>; readonly items: readonly SessionItem[] } {
  const { app } = useAppEnv();
  const own = useStore(
    useMemo(() => selectTaskSessions(taskId), [taskId]),
    app.store,
  );
  // the place of a session whose row names none (`agent_path`): the one the store's rows give it
  const index = useStore(
    useMemo(() => selectSessionIndex(taskId), [taskId]),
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
  const stored = useMemo(
    () =>
      Object.values(own.sessions)
        .filter((entry) => parent === null || sessionMeta(entry).parent === parent)
        .sort((a, b) => newestFirst(a.row, b.row)),
    [own.sessions, parent],
  );
  // the hub's number of sessions each one started, kept over the pages read
  const [started, setStarted] = useState<ReadonlyMap<string, number>>(new Map());
  const read = useCallback(
    async (before: string | null) => {
      const page = await loadTaskSessions(app.tasks, taskId, limit, before, parent);
      setStarted((known) => new Map([...known, ...page.started]));
      return page;
    },
    [app, taskId, limit, parent],
  );
  const live = useLiveList(read, stored, LIVE);
  const { shown } = live;
  const name = useDeviceNames([orgId]);
  const devices = useMemo(
    () => shown.flatMap((entry) => (entry.row.device_id === null ? [] : [entry.row.device_id])),
    [shown],
  );
  const presence = useDevicePresence(orgId, devices);
  const items = useMemo(
    () =>
      shown.map((entry): SessionItem => {
        const row = entry.row;
        const { depth, agentPath } = sessionMeta(entry);
        const node = { entry, depth, path: agentPath ?? index.get(row.session_id)?.path ?? [] };
        return {
          node,
          started: started.get(row.session_id) ?? null,
          org: orgId,
          handle: nodeHandle(node, number),
          taskIdentity,
          device: row.device_id === null ? null : placementText(name(row.device_id), sessionVm(row)),
          reachable: row.device_id === null ? undefined : presence?.get(row.device_id),
          usage: own.usage[row.session_id]!,
          current: row.session_id === current,
        };
      }),
    [shown, started, index, orgId, number, taskIdentity, name, presence, own.usage, current],
  );
  return { live, items };
}

/** The actions the rows of a list share, and the sheet "Details" opens for one of `items`. */
export function useSessionRows(items: readonly SessionItem[]): {
  readonly rows: SessionRows;
  readonly sheet: ReactNode;
} {
  const [open, setOpen] = useState<string | null>(null);
  const [missing, tmux] = useTmux();
  const rows = useMemo<SessionRows>(() => ({ missing, tmux, details: setOpen }), [missing, tmux]);
  const item = open === null ? undefined : items.find((found) => sessionKey(found) === open);
  return { rows, sheet: item === undefined ? null : <NodeSheet item={item} onClose={() => setOpen(null)} /> };
}

/** The list page of the task's sessions. */
export const sessionsPath = (org: string, task: string): string =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}/sessions`;

export function SessionsTab({ orgId, taskId }: TaskTabProps) {
  const { t, error } = useI18n();
  const { live, items } = useSessionItems(orgId, taskId, SESSIONS_FIRST);
  const { rows, sheet } = useSessionRows(items);
  const { list, total } = live;
  return (
    // the design's card "Sessions" (the prototype's `pages/task.js`): its title - no number beside it, the link below
    // names the hub's -, the way to who started whom in its head, the newest sessions below
    <Card
      title={t('task.sessions.label')}
      titleId={`${taskId}-sessions`}
      testId="sessions"
      tools={
        <Link
          className={`${BUTTON} min-h-11 md:min-h-8`}
          to={`/o/${encodeURIComponent(orgId)}/starts`}
          data-testid="sessions.starts"
        >
          {t('starts.tab.link')}
        </Link>
      }
    >
      <div className="min-w-0">
        {list.code !== null && (
          <p role="alert" className="px-4 pb-4 text-sm text-red-800" data-testid="sessions.failed">
            {t('task.sessions.failed', { reason: error(list.code).title })}
          </p>
        )}
        {items.length === 0 && list.rows === null && list.code === null && (
          <p className="px-4 py-4 text-sm text-gray-500" data-testid="sessions.loading">
            {t('task.sessions.loading')}
          </p>
        )}
        {items.length === 0 && list.rows !== null && (
          <p className="px-4 py-4 text-sm text-gray-500" data-testid="sessions.empty">
            {t('task.sessions.empty')}
          </p>
        )}
        {items.length > 0 && (
          <div className="px-4 pb-4">
            <Overview
              total={total}
              bound={TASK_SESSIONS_COUNTED}
              more={list.more}
              limit={SESSIONS_FIRST}
              allTo={sessionsPath(orgId, taskId)}
              testId="sessions.overview"
            >
              <div className="-mx-4">
                <ResponsiveTable
                  label={t('task.sessions.label')}
                  columns={columns(t, rows)}
                  rows={items}
                  getKey={sessionKey}
                  limit={SESSIONS_FIRST}
                  rowAttributes={sessionAttributes}
                  testId="sessions.table"
                />
              </div>
            </Overview>
          </div>
        )}
        {sheet}
      </div>
    </Card>
  );
}
