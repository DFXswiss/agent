// Slice `notifications` (06-web.md section 6.2, 03-api.md sections 4.9 and 5, ADR-020): the user's content-free
// notification rows (`GET /v1/notifications` pages and live `notification` frames), the load state of the list, the
// unread count of the bell and the live toasts.
//
// Unread count (rule E-58: the hub counts, the client shows its number): `GET /v1/me` carries `unread_notifications`,
// every `notification` frame and the answer of `POST /v1/notifications/read` the hub's `unread` at that moment and when
// it was counted (`counted_at`). The one counted last is shown, also when an answer and a frame overtake each other; one
// without the time counts as the latest. It remembers the profile count it arrived with (`base`): as long as the profile
// reports that same number the later count wins (a profile copy with unchanged count, e.g. after saving the language), a
// different number from a newer profile replaces it.
import { isRecord } from '../../registry';
import type { FrameHandlers } from '../../net/frames';
import { type Level, LEVELS } from '../../whiteboards/location';
import type { Slice, Store, StoreState } from '../store';

export const NOTIFICATION_KINDS = [
  'whiteboard.entry',
  'task.idle',
  'task.failed',
  'task.attention',
  'invite.accepted',
  'rotation.required',
  'agent.account_change',
  'org.admitted',
  'operator.request',
  'device.needed',
  'model.switched',
  // a prompt waits for the device of its session (ADR-083 section 3)
  'prompt.waiting_for_device',
  // DFX support (ADR-096 section 5): a release, a person's first access, a person joining or leaving support
  'support.release',
  'support.access',
  'support.people',
  // a subscription of the user needs a login or a check for humans (2026-12-01)
  'subscription.attention',
  // an answer or follow-up question on a task captured for another person, or its close (ADR-351)
  'task.reply',
  // the organization's skill source could not be used for a session start (ADR-433), to the admins
  'skills.failed',
  // a brake of a monitor, a stale monitor or its recovery (ADR-940 section 7), to the task's owner
  'monitor.alert',
  // a session waits for the owner's laptop bridge (ADR-904 stage S4b), to the task owner
  'host.waiting',
  // a direct message from another member of the organization (ADR-1050 C5)
  'message.direct',
  // no model access of the organization is usable until a release, to its admins once per outage (2026-12-14)
  'model.access_none',
  // a milestone turned at risk, overdue or reached, to its responsible person (ADR-1049 section 4)
  'milestone.at_risk',
  'milestone.overdue',
  'milestone.reached',
  // the hub could not order the fix of a merge conflict, to the task's assignee or owner (ADR-1088 section 8)
  'pr.conflict_unfixable',
  // the kinds of work management (ADR-906 section 9): an assignment, a status, another change and a mention (WM-16a),
  // a due day (WM-09) and a sprint's start and end (WM-07); their sentences are `core/notifications/work-kinds.ts`
  'task.assigned',
  'task.status',
  'task.changed',
  'task.mentioned',
  'task.due',
  'sprint.state',
  // an automation rule's offer to start the agent on a task and a rule's notice (WM-14)
  'task.agent_offer',
  'automation.notice',
  // an open deploy request waits for the person's approval (ADR-849 section 7), once per request and person
  'deploy.attention',
  // a measuring run of the organization stands still, to the person of its task (ADR-2852), and that is over, to whoever
  // was told, each once per standstill
  'measuring.standstill',
  'measuring.standstill_over',
  // the hub cannot merge for a workgroup without the merge rules of its newest settings (ADR-1316 D-7), to the admins
  'workgroup.merge_constraints',
  // a listed branch of a core repository turned red, and it is green again (ADR-4979), each once per red phase
  'branch.red',
  'branch.green',
  // rows of the lists of develop are soon too old and nobody renews them (ADR-2852), to the admins, once per episode
  'branch.expiring',
] as const;

/** The notification kinds of milestones (ADR-1049 section 4): detail `{milestone, seq}`, target `milestone`. */
export const MILESTONE_KINDS: readonly string[] = ['milestone.at_risk', 'milestone.overdue', 'milestone.reached'];

/** The account-level kind (no org): an account-changing action of one of the user's agents (11-agent-access.md
 *  section 8); its detail is `{action, agent, target}`. */
export const ACCOUNT_KIND = 'agent.account_change';
/** The other account-level kind: a request to the operator (ADR-079); its detail is `{reason, org}`. */
export const OPERATOR_KIND = 'operator.request';
/** An account-level kind as well: a subscription of the user needs its owner; its detail is
 *  `{blocker, subscription, cause}`. */
export const SUBSCRIPTION_KIND = 'subscription.attention';
const ACCOUNT_KINDS: readonly string[] = [ACCOUNT_KIND, OPERATOR_KIND, SUBSCRIPTION_KIND];

/** At most this many toasts at a time (the oldest leaves first). */
export const MAX_TOASTS = 3;

/** Where opening a row leads (`notification_target` of `contracts/api/objects.json`), as the hub names it. */
export interface NotificationTarget {
  readonly kind: string;
  readonly org?: string;
  readonly wg?: string;
  readonly task?: string;
  readonly level?: Level;
  readonly subscription?: string;
  /** The other person of a conversation (`messages`, ADR-1050 C5). */
  readonly with?: string;
  /** The milestone of a target `milestone` (ADR-1049 section 4). */
  readonly milestone?: string;
  /** The target and the request ID of the approval page of a target `deploy` (ADR-849 section 7). */
  readonly deploy_target?: string;
  readonly request?: string;
  /** The GitHub owner and the name of the repository of a target `repo_branches` (ADR-4979). */
  readonly owner?: string;
  readonly name?: string;
}

type TargetId = 'org' | 'wg' | 'task' | 'with' | 'milestone' | 'deploy_target' | 'request' | 'owner' | 'name';

/** The IDs each target kind needs; a target without them is refused like a malformed row. */
export const TARGET_IDS: Readonly<Record<string, readonly TargetId[]>> = {
  subscriptions: [],
  settings: [],
  board: ['org'],
  task: ['org', 'task'],
  org: ['org'],
  members: ['org'],
  devices: ['org'],
  workgroups: ['org'],
  workgroup_settings: ['org', 'wg'],
  org_skills: ['org'],
  messages: ['org', 'with'],
  // the page of a milestone (ADR-1049 section 4)
  milestone: ['org', 'milestone'],
  // the approval page of an open deploy request (ADR-849 section 7)
  deploy: ['org', 'deploy_target', 'request'],
  // the page of the measuring runs (ADR-2852)
  measuring: ['org'],
  // the page of the branches of a repository (ADR-4979)
  repo_branches: ['org', 'owner', 'name'],
};

/** One row (`notification_row` of `contracts/api/objects.json`). */
export interface NotificationRow {
  readonly notification_id: string;
  readonly kind: string;
  /** Null only for the account-level kinds (`ACCOUNT_KINDS`). */
  readonly org_id: string | null;
  readonly wg_id: string | null;
  readonly task_id: string | null;
  /** Kept by the hub for clients of before E-58; this client reads `detail`. */
  readonly ref: string | null;
  /** The hub's split of the reference (`core/notifications/text.ts`); null when the hub could not split it. */
  readonly detail: Readonly<Record<string, unknown>> | null;
  readonly target: NotificationTarget;
  readonly created_at: string;
  readonly read_at: string | null;
}

export interface NotificationList {
  readonly status: 'idle' | 'loading' | 'ready' | 'error';
  readonly code: string | null;
  readonly nextBefore: string | null;
}

export interface NotificationsState {
  readonly rows: Readonly<Record<string, NotificationRow>>;
  readonly list: NotificationList;
  /** The adjusted unread count, the profile count it is based on and the newest time of a count so far, null before one
   *  (module comment); null: the profile's. */
  readonly unread: { readonly count: number; readonly base: number; readonly at: number | null } | null;
  /** Notification IDs of the open toasts, oldest first. */
  readonly toasts: readonly string[];
}

declare module '../store' {
  interface StoreState {
    notifications: NotificationsState;
  }
}

export const slice: Slice<'notifications'> = {
  name: 'notifications',
  initial: () => ({ rows: {}, list: { status: 'idle', code: null, nextBefore: null }, unread: null, toasts: [] }),
};

const isId = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isIdOrNull = (value: unknown): boolean => value === null || isId(value);

function isTarget(value: unknown): value is NotificationTarget {
  if (!isRecord(value) || typeof value.kind !== 'string' || !Object.hasOwn(TARGET_IDS, value.kind)) return false;
  const names = ['org', 'wg', 'task', 'subscription', 'with', 'milestone', 'deploy_target', 'request', 'owner', 'name'];
  const optional = names.every((name) => value[name] === undefined || isId(value[name]));
  const level = value.level === undefined || LEVELS.includes(value.level as Level);
  // a board names its level and the workgroup (and task) the level needs
  const board =
    value.kind !== 'board' ||
    value.level === 'org' ||
    (isId(value.wg) && (value.level === 'workgroup' || (value.level === 'task' && isId(value.task))));
  return optional && level && board && TARGET_IDS[value.kind]!.every((name) => isId(value[name]));
}

export function isNotificationRow(value: unknown): value is NotificationRow {
  return (
    isRecord(value) &&
    isId(value.notification_id) &&
    isId(value.kind) &&
    (isId(value.org_id) || (value.org_id === null && ACCOUNT_KINDS.includes(value.kind))) &&
    isIdOrNull(value.wg_id) &&
    isIdOrNull(value.task_id) &&
    isIdOrNull(value.ref) &&
    (value.detail === null || isRecord(value.detail)) &&
    isTarget(value.target) &&
    typeof value.created_at === 'string' &&
    (value.read_at === null || typeof value.read_at === 'string')
  );
}

/** A text field of the row's detail, '' when the hub sent none. */
export function detailText(row: Pick<NotificationRow, 'detail'>, name: string): string {
  const value = row.detail?.[name];
  return typeof value === 'string' ? value : '';
}

/** A count the hub sent (`unread`), null for anything else. */
export function hubCount(value: unknown): number | null {
  return Number.isSafeInteger(value) && (value as number) >= 0 ? (value as number) : null;
}

/** An unread count of the hub and when it was counted, null for a hub that does not say when. */
export interface HubUnread {
  readonly count: number;
  readonly at: number | null;
}

/** `unread` and `counted_at` of a frame or an answer, null without a count. */
export function hubUnread(body: { readonly unread?: unknown; readonly counted_at?: unknown }): HubUnread | null {
  const count = hubCount(body.unread);
  return count === null ? null : { count, at: hubCount(body.counted_at) };
}

/** `unread_notifications` of the `GET /v1/me` body (0 when absent). */
export function profileUnread(state: StoreState): number {
  return hubCount(state.me.profile?.unread_notifications) ?? 0;
}

/** The bell's count (module comment). */
export function selectUnread(state: StoreState): number {
  const base = profileUnread(state);
  const unread = state.notifications.unread;
  return unread !== null && unread.base === base ? unread.count : base;
}

/** The hub's newest count; null (no number from the hub) and one counted before the shown one keep that. */
function withUnread(state: StoreState, notifications: NotificationsState, told: HubUnread | null): NotificationsState {
  if (told === null) return notifications;
  const newest = notifications.unread?.at ?? null;
  if (told.at !== null && newest !== null && told.at < newest) return notifications;
  return { ...notifications, unread: { count: told.count, base: profileUnread(state), at: told.at ?? newest } };
}

/** Rows newest first (`created_at`, then ID, both descending). */
export function sortedRows(rows: Readonly<Record<string, NotificationRow>>): NotificationRow[] {
  return Object.values(rows).sort(
    (a, b) =>
      Number(b.created_at > a.created_at) - Number(b.created_at < a.created_at) ||
      Number(b.notification_id > a.notification_id) - Number(b.notification_id < a.notification_id),
  );
}

export function setListLoading(store: Store): void {
  store.update('notifications', (state) => ({ ...state, list: { ...state.list, status: 'loading', code: null } }));
}

/** A page of the list; rows already known are replaced by the hub's version (`read_at` may have changed). */
export function putPage(store: Store, rows: readonly NotificationRow[], nextBefore: string | null): void {
  store.update('notifications', (state) => {
    const next = { ...state.rows };
    for (const row of rows) next[row.notification_id] = row;
    return { ...state, rows: next, list: { status: 'ready', code: null, nextBefore } };
  });
}

export function setListError(store: Store, code: string): void {
  store.update('notifications', (state) => ({ ...state, list: { ...state.list, status: 'error', code } }));
}

/** A live notification: the bell takes the frame's `unread`; a new unread row opens a toast, a known row is only
 *  updated, and a row the hub marked read by itself (ADR-4686) closes its toast. */
export function receive(store: Store, data: unknown): void {
  if (!isNotificationRow(data)) return;
  const { unread, counted_at, ...row } = data as NotificationRow & {
    readonly unread?: unknown;
    readonly counted_at?: unknown;
  };
  const whole = store.getState();
  store.update('notifications', (state) => {
    const known = Object.hasOwn(state.rows, row.notification_id);
    const counted = withUnread(whole, state, hubUnread({ unread, counted_at }));
    const rows = { ...state.rows, [row.notification_id]: row };
    if (row.read_at !== null) {
      return { ...counted, rows, toasts: state.toasts.filter((id) => id !== row.notification_id) };
    }
    if (known) return { ...counted, rows };
    return { ...counted, rows, toasts: [...state.toasts, row.notification_id].slice(-MAX_TOASTS) };
  });
}

/** The newest `subscription.attention` row's ID, null without one: a new one makes "My subscriptions" load again at
 *  once (`ui/subscriptions/useSubscriptions.ts`). */
export function selectSubscriptionSignal(state: StoreState): string | null {
  let newest: NotificationRow | null = null;
  for (const row of Object.values(state.notifications.rows)) {
    if (row.kind === SUBSCRIPTION_KIND && (newest === null || row.created_at > newest.created_at)) newest = row;
  }
  return newest?.notification_id ?? null;
}

/** Marks rows read (the hub accepted `POST /v1/notifications/read`); the bell takes the answer's `unread`. */
export function markRead(store: Store, ids: readonly string[], at: string, unread: HubUnread | null): void {
  const whole = store.getState();
  store.update('notifications', (state) => {
    const rows = { ...state.rows };
    for (const id of ids.filter((item) => state.rows[item]?.read_at === null)) rows[id] = { ...rows[id]!, read_at: at };
    return { ...withUnread(whole, state, unread), rows };
  });
}

/** Every row read (`{all:true}`); the bell takes the answer's `unread`. */
export function markAllRead(store: Store, at: string, unread: HubUnread | null): void {
  const whole = store.getState();
  store.update('notifications', (state) => {
    const rows = Object.fromEntries(
      Object.entries(state.rows).map(([id, row]) => [id, row.read_at === null ? { ...row, read_at: at } : row]),
    );
    return { ...withUnread(whole, state, unread), rows };
  });
}

export function dismissToast(store: Store, id: string): void {
  store.update('notifications', (state) =>
    state.toasts.includes(id) ? { ...state, toasts: state.toasts.filter((item) => item !== id) } : state,
  );
}

/** Live frames of the org channel (registration of `core/net/frames.ts`). */
export const frames: FrameHandlers = {
  notification: (store, data) => receive(store, data),
};
