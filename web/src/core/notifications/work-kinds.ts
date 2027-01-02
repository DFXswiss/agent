// The notification kinds of the hub's registry in the web client (ADR-906 section 9; work packages WM-16a and WM-17):
// the extension point of the client's side. The hub registers a kind as `agent_hub/<area>/notification_kinds.py:KINDS`
// with its preference key (`agent_hub.notifications.kinds`); the client registers the same kind here, once, with
//
// - `preference`: the hub's preference key of the kind (`settings.work_notifications` of `GET /v1/me`), which names the
//   switch of the kind on the page "Preferences" (`watching.preference.<key>`); several kinds may share a key;
// - `feature`: the feature beside `work_management` the preference needs (the hub takes `conflict_fixes` only while
//   `auto_fix_conflicts` is on as well), null for none;
// - `message`: the sentence of a row from the hub's `detail` and the names the client opened (`core/notifications/text.ts`
//   `Names`): a message key of the `notifications` catalog and its parameters. A detail the hub could not split (null)
//   or that names something this client does not know gives the kind's plain sentence, never the unknown kind's.
//
// A later package adds its kind here (WM-14 an offer and a rule's notice, with WM-15) and its texts to the catalogs;
// `tests/core/notifications/work-kinds.test.ts` fails while the hub's registry or the contract's `notification_kind`
// names a kind this client cannot render, and while a preference key of the contract has no switch here.
//
// | kind | sentence | `detail` | preference |
// |---|---|---|---|
// | `task.assigned` | "Z assigned task Y to you" | `{by}` | `assigned` |
// | `task.status` | "Z changed the status of task Y" | `{by, fields}` | `status` |
// | `task.changed` | "Z changed the urgency and the topic of task Y" | `{by, fields}` | `changed` |
// | `task.mentioned` | "Z mentioned you in task Y" | `{by, event}` | `mentioned` |
// | `task.due` | "Task Y is due on 2026-12-19 (UTC)" | `{day}` | `due` |
// | `sprint.state` | "Sprint S started – your task Y is in it" | `{by, state, sprint_id}` | `sprint` |
// | `pr.conflict_unfixable` | "Task Y: a merge conflict could not be fixed automatically: <reason> …" | `{order_id, pull_id, reason}` | `conflict_fixes` |
// | `task.agent_offer` | "A rule offers to start the agent on task Y" | `{rule_id, offer_id}` | `offer` |
// | `automation.notice` | "A rule notifies you about task Y" | `{rule_id, run_id}` | `rule` |
// | `branch.red` | "develop of o/r is red – cause: Code" (ADR-4979) | `{red, causes, repo, branch}` | `branches` |
// | `branch.green` | "develop of o/r is green again – cause was: Code" | `{red, causes, repo, branch}` | `branches` |
// | `branch.expiring` | "Rows of develop of o/r are not renewed in time: 3, …" (ADR-2852) | `{repo, rows, due_at, reasons}` | `branches` |
//
// `by` null is no person (the hub, an agent's session, a rule): the sentence names nobody. The due day is the hub's UTC
// day (invariant 15), said as the hub sent it.
import '../i18n/lazy/notifications';
import type { NotificationRow } from '../store/slices/notifications';
import { detailText } from '../store/slices/notifications';
import { AUTO_FIX_REASONS } from '../store/slices/pulls';
import { AUTO_FIX_CONFLICTS } from '../work/features';
import type { Message, Names } from './text';

/** One kind of the hub's registry as this client renders it (module comment). */
export interface WorkKind {
  readonly preference: string;
  readonly feature: string | null;
  /** Said also while work management is off: a kind this client rendered before WM-17 (`pr.conflict_unfixable`) or one
   *  the hub writes without that switch (`branch.*`). A kind new with work management is said as an unknown kind while
   *  the hub has the switch off, as before. */
  readonly offToo: boolean;
  readonly message: (row: NotificationRow, names: Names, fallback: Names) => Message;
}

/** The task fields the hub names in `detail.fields` that this client says in words (`notifications.field.<name>`):
 *  the fields of the hub's registry that tell the watchers (`TaskField.notifies`) and the work logs of WM-16b. */
export const FIELD_NAMES: readonly string[] = [
  'status',
  'status_id',
  'resolution_id',
  'urgency',
  'assignee_id',
  'topic_id',
  'issue_type',
  'type_id',
  'parent_id',
  'color',
  'estimate_seconds',
  'remaining_seconds',
  'worklogs',
  'sprint_id',
  'points',
  'start_date',
  'due_date',
];

/** The fields of a `task.status` or `task.changed` row, null when the hub sent none or one this client cannot name. */
export function fieldsOf(row: Pick<NotificationRow, 'detail'>): string[] | null {
  const fields = row.detail?.fields;
  if (!Array.isArray(fields) || fields.length === 0) return null;
  const names = fields.filter((field): field is string => typeof field === 'string' && FIELD_NAMES.includes(field));
  return names.length === fields.length ? [...new Set(names)] : null;
}

/** Whether a person made the change (`detail.by` a user ID); the hub, a session or a rule is nobody. */
const byPerson = (row: Pick<NotificationRow, 'detail'>): boolean => detailText(row, 'by') !== '';

/** The sentence with the acting person (`<key>.by`) or without one (`<key>`). */
function withBy(row: NotificationRow, names: Names, fallback: Names, key: string, params: Record<string, string>) {
  if (!byPerson(row)) return { key, params };
  return { key: `${key}.by`, params: { ...params, by: names.by ?? fallback.subject! } };
}

function task(names: Names, fallback: Names): string {
  return names.task ?? fallback.task!;
}

/** The states of a `sprint.state` row (`agent_hub.workplan.notification_kinds.STATES`). */
export const SPRINT_STATES: readonly string[] = ['started', 'completed'];

/** The causes of a red branch this client says in words (`agent_hub.pulls.redbranch.rules.KINDS`). */
export const BRANCH_CAUSES: readonly string[] = ['code', 'rows', 'infrastructure', 'unclear'];

/** The sentence of `branch.red` and `branch.green` (ADR-4979): branch, repository and causes of the detail, or the
 *  plain one with the organization when the hub sent none or a cause this client cannot name. */
function branchMessage(row: NotificationRow, names: Names, fallback: Names): Message {
  const key = `notifications.text.${row.kind}`;
  const branch = detailText(row, 'branch');
  const repo = detailText(row, 'repo');
  const named = row.detail?.causes;
  const sent: readonly unknown[] = Array.isArray(named) ? named : [];
  const causes = sent.filter((cause): cause is string => typeof cause === 'string' && BRANCH_CAUSES.includes(cause));
  if (branch === '' || repo === '' || causes.length === 0 || causes.length < sent.length) {
    return { key, params: { org: names.org ?? fallback.org! } };
  }
  return {
    key: `${key}.causes`,
    params: { branch, repo },
    fields: causes.map((cause) => `notifications.cause.${cause}`),
  };
}

/** Why a row is not renewed in time (`agent_hub.pulls.notification_kinds.REASONS`). */
export const EXPIRING_REASONS: readonly string[] = [
  'ignore_ends',
  'not_measured',
  'no_task',
  'to_merge',
  'tries_spent',
  'stopped',
  'no_device',
  'stands_still',
  'no_result',
  'lists_refused',
  'lists_not_read',
  'run_under_way',
  'not_started',
];

/** The sentence of `branch.expiring` (ADR-2852): repository, number of rows, when the first one turns it red and why, or
 *  the plain one with the organization when the hub sent none or a reason this client cannot name. */
function expiringMessage(row: NotificationRow, names: Names, fallback: Names): Message {
  const key = 'notifications.text.branch.expiring';
  const repo = detailText(row, 'repo');
  const rows = row.detail?.rows;
  const until = Date.parse(detailText(row, 'due_at'));
  const named = row.detail?.reasons;
  const sent: readonly unknown[] = Array.isArray(named) ? named : [];
  const reasons = sent.filter((one): one is string => typeof one === 'string' && EXPIRING_REASONS.includes(one));
  const whole = reasons.length > 0 && reasons.length === sent.length;
  if (repo === '' || typeof rows !== 'number' || !Number.isFinite(until) || !whole) {
    return { key, params: { org: names.org ?? fallback.org! } };
  }
  return {
    key: `${key}.reasons`,
    params: { repo, rows: String(rows) },
    until,
    fields: reasons.map((one) => `notifications.expiring.${one}`),
  };
}

export const WORK_KINDS: Readonly<Record<string, WorkKind>> = {
  'task.assigned': {
    preference: 'assigned',
    feature: null,
    offToo: false,
    message: (row, names, fallback) =>
      withBy(row, names, fallback, 'notifications.text.work.assigned', { task: task(names, fallback) }),
  },
  'task.status': {
    preference: 'status',
    feature: null,
    offToo: false,
    message: (row, names, fallback) =>
      withBy(row, names, fallback, 'notifications.text.work.status', { task: task(names, fallback) }),
  },
  'task.changed': {
    preference: 'changed',
    feature: null,
    offToo: false,
    message: (row, names, fallback) => {
      const fields = fieldsOf(row);
      const params = { task: task(names, fallback) };
      if (fields === null) return withBy(row, names, fallback, 'notifications.text.work.changed', params);
      const said = withBy(row, names, fallback, 'notifications.text.work.changed.fields', params);
      return { ...said, fields: fields.map((field) => `notifications.field.${field}`) };
    },
  },
  'task.mentioned': {
    preference: 'mentioned',
    feature: null,
    offToo: false,
    message: (row, names, fallback) =>
      withBy(row, names, fallback, 'notifications.text.work.mentioned', { task: task(names, fallback) }),
  },
  'task.due': {
    preference: 'due',
    feature: null,
    offToo: false,
    message: (row, names, fallback) => {
      const day = detailText(row, 'day');
      const params = { task: task(names, fallback) };
      return /^\d{4}-\d{2}-\d{2}$/.test(day)
        ? { key: 'notifications.text.work.due.day', params: { ...params, day } }
        : { key: 'notifications.text.work.due', params };
    },
  },
  'sprint.state': {
    preference: 'sprint',
    feature: null,
    offToo: false,
    message: (row, names, fallback) => {
      const state = detailText(row, 'state');
      const params = { task: task(names, fallback) };
      if (!SPRINT_STATES.includes(state)) return { key: 'notifications.text.work.sprint', params };
      const sprint = names.sprint ?? null;
      return sprint === null
        ? { key: `notifications.text.work.sprint.${state}.unnamed`, params }
        : { key: `notifications.text.work.sprint.${state}`, params: { ...params, sprint } };
    },
  },
  'pr.conflict_unfixable': {
    preference: 'conflict_fixes',
    feature: AUTO_FIX_CONFLICTS,
    offToo: true,
    message: (row, names, fallback) => {
      // the reason the hub could not order the fix (ADR-1088 section 8); the step stands on the pull request's row
      const params = { task: task(names, fallback), org: names.org ?? fallback.org! };
      const reason = detailText(row, 'reason');
      if (!(AUTO_FIX_REASONS as readonly string[]).includes(reason)) {
        return { key: 'notifications.text.pr.conflict_unfixable', params };
      }
      return {
        key: 'notifications.text.pr.conflict_unfixable.reason',
        params,
        reason: `notifications.conflict-fix.${reason}`,
      };
    },
  },
  // WM-14 (`agent_hub.automation.notification_kinds`): a rule is no person, so neither sentence names one
  'task.agent_offer': {
    preference: 'offer',
    feature: null,
    offToo: false,
    message: (_row, names, fallback) => ({
      key: 'notifications.text.work.offer',
      params: { task: task(names, fallback) },
    }),
  },
  'automation.notice': {
    preference: 'rule',
    feature: null,
    offToo: false,
    message: (_row, names, fallback) => ({
      key: 'notifications.text.work.rule',
      params: { task: task(names, fallback) },
    }),
  },
  // ADR-4979 (`agent_hub.pulls.notification_kinds`): a listed branch turned red, and it is green again
  'branch.red': { preference: 'branches', feature: null, offToo: true, message: branchMessage },
  'branch.green': { preference: 'branches', feature: null, offToo: true, message: branchMessage },
  // ADR-2852 (the same module of the hub): rows of develop are soon too old and nobody renews them
  'branch.expiring': { preference: 'branches', feature: null, offToo: true, message: expiringMessage },
};

/** One switch of the page "Preferences": a preference key, the kinds it covers, the feature it needs beside work
 *  management, and its label (`watching.preference.<key>`). */
export interface Preference {
  readonly key: string;
  readonly kinds: readonly string[];
  readonly feature: string | null;
}

/** The switches of `kinds` in their order, one per preference key: kinds that share a key share its switch. */
export function preferencesOf(kinds: Readonly<Record<string, WorkKind>>): Preference[] {
  return Object.entries(kinds).reduce<Preference[]>((found, [kind, entry]) => {
    const known = found.find((item) => item.key === entry.preference);
    if (known === undefined) return [...found, { key: entry.preference, kinds: [kind], feature: entry.feature }];
    return found.map((item) => (item === known ? { ...item, kinds: [...item.kinds, kind] } : item));
  }, []);
}

/** The switches of the registry. */
export const PREFERENCES: readonly Preference[] = preferencesOf(WORK_KINDS);

/** Whether `kind` is one of the registry (its sentence and its switch are here). */
export const isWorkKind = (kind: string): boolean => Object.hasOwn(WORK_KINDS, kind);
