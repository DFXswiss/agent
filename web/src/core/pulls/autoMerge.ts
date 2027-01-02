// Auto-merge of a linked pull request (ADR-695 sections 1 and 10, contracts/changes/ADR-695.md; the twin of the agent
// tool's `pr auto-merge`, `agent_platform/automerge.py`):
//
// - `parseAutoMerge`: the link's `auto_merge` as the hub serves it (`pr_link_auto_merge`): the setting (`on`, `off`,
//   `inherit`), the extra conditions, the hub's decision `effective`, its `state`, the `reason` of the closed list
//   `AUTO_MERGE_REASONS` with, for `not_eligible`, why the head is in no class (`classReason`, ADR-1276), the
//   `refusals` and the time; anything else is null. A link row whose field is present and
//   malformed is refused as a whole (`isAutoMergeField`, used by `isLinkRow`). Nothing here computes whether the link
//   is a candidate or what it waits for: the browser shows what the hub decided (KONZEPT E-58).
// - `parseAutoMergeHeld`: the row's `auto_merge_held` beside it (contracts/changes/PR-LINK-HELD.md): who set a link of the
//   pull request `off`, its closed task, or the head whose rules documents an admin releases (`releaseCommand`).
// - `setAutoMerge`: `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge {setting, conditions}` (`wg:write`, or an
//   admin of the organization while the workgroup is not archived; a session may only set `off`, which the hub
//   enforces); the answer replaces the link's `autoMerge` in the store.
// - `conditionsOf`: the form's text fields as conditions (approvals 0-10, at most 20 named checks, a quiet time of
//   0-1440 minutes; an empty field sets nothing), or the field that is out of range.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import {
  type AutoMerge,
  type AutoMergeConditions,
  type AutoMergeHeld,
  type AutoMergeSetting,
  type PullLink,
  parseReadDetail,
} from '../store/slices/pulls';
import type { TasksContext } from '../tasks/pull';
import type { PullRef } from './address';
import { setLinkAutoMerge } from './state';

export type {
  AutoMerge,
  AutoMergeConditions,
  AutoMergeDetail,
  AutoMergeHeld,
  AutoMergeSetting,
} from '../store/slices/pulls';

export const AUTO_MERGE_SETTINGS: readonly AutoMergeSetting[] = ['on', 'off', 'inherit'];
export const AUTO_MERGE_STATES = ['waiting', 'merging', 'merged', 'stopped'] as const;
/** `enums/auto-merge-reasons.json`, in the order the hub checks them; every one has a text in de and en. */
export const AUTO_MERGE_REASONS = [
  'workgroup_off',
  'no_merge_account',
  'read_throttled',
  'read_failed',
  'not_tied',
  'not_core',
  'not_read_yet',
  'unread',
  'not_admin',
  'not_eligible',
  'closed',
  'waits_for',
  'earlier_open',
  'no_change_yet',
  'draft',
  'fork',
  'release_base',
  'base_not_allowed',
  'draft_hold',
  'guard',
  'review1',
  'review2',
  'checks',
  'migrations',
  'not_mergeable',
  'changes_requested',
  'pr_text',
  'merge_criteria',
  'protected_path',
  'rules_mixed',
  'rules_release',
  'merge_method',
  'approvals',
  'named_checks',
  'quiet_time',
  'files_unread',
  'heavy_rows',
  'summary_missing',
  'ready_writer_unavailable',
  'ready_stopped',
  'ready_unread',
  'executor_unavailable',
  'out_of_scope',
  'constraints_unjudged',
  'refused',
  'outdated',
  'stopped',
] as const;
/** The reasons whose line also says what comes next and who does it – the hub, the task, a person
 *  (`pulls.auto-merge.next.<reason>`; the agent tool says the same, its `AUTO_MERGE_NEXT`). The words of `refused`
 *  and `outdated` say it themselves. */
export const AUTO_MERGE_NEXT = [
  'draft',
  'draft_hold',
  'review1',
  'review2',
  'checks',
  'not_mergeable',
  'changes_requested',
  'pr_text',
  'merge_method',
  'files_unread',
  'heavy_rows',
  'summary_missing',
  'ready_writer_unavailable',
  'ready_stopped',
  'ready_unread',
  'stopped',
] as const;

/** Whether the line names the next step: only while the hub waits or has stopped, for a reason of the list above. */
export const hasNextStep = ({ state, reason }: Pick<AutoMerge, 'state' | 'reason'>): boolean =>
  (state === 'waiting' || state === 'stopped') && AUTO_MERGE_NEXT.some((known) => known === reason);

/**
 * `auto_merge_class_reason` (ADR-1276 and its correction of 2026-12-16): why a head is in no class, also why the class
 * its pull request declares does not hold; every one has a text in de and en.
 */
export const AUTO_MERGE_CLASS_REASONS = [
  'unread',
  'no_class',
  'not_asked',
  'class_declaration',
  'class_unconfirmed',
  'class_paths',
  'bugfix_without_test',
  'switch_on',
  'switch_unread',
] as const;

/**
 * The codes a detail names (`auto_merge_read_detail.code`): the hub's GitHub App client's (`hub.core_repo.read_failure`
 * of `20261215194512_auto_merge_read_reasons`), why the reader cannot read a repository at all (`not_configured`,
 * `read_error`), and the watching device's client's (`auto_merge_read_error`). Each has words in de and en; a code outside the list is shown as "another error", the code itself only
 * on demand (calm pages C8).
 */
export const READ_DETAIL_CODES = [
  'unauthorized',
  'forbidden',
  'not_found',
  'rate_limited',
  'unavailable',
  'timeout',
  'unreachable',
  'invalid_answer',
  'refused',
  'not_configured',
  'not_installed',
  'alias_unmapped',
  // the hub's own read of a closed task's named pull request before GitHub named the installation's repositories once
  // (ADR-1316 D-2)
  'failed',
  // the watching device's client (`auto_merge_read_error`, `agent_runner.github.client.KINDS`)
  'server_error',
  'conflict',
  'gone',
  'unprocessable',
  'invalid_response',
  'not_connected',
] as const;

export const APPROVALS_MAX = 10;
export const CHECKS_MAX = 20;
export const QUIET_MAX = 1440;
const CHECK_NAME = /^\S(?:.{0,198}\S)?$/;

const count = (value: unknown, max: number): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= max;
const isCheck = (value: unknown): value is string => typeof value === 'string' && CHECK_NAME.test(value);

function parseConditions(value: unknown): AutoMergeConditions | null | undefined {
  if (value === null) return null;
  if (!isRecord(value)) return undefined;
  const { github_approvals: approvals, checks, quiet_minutes: quiet, ...rest } = value;
  if (Object.keys(rest).length > 0) return undefined;
  if (approvals !== undefined && !count(approvals, APPROVALS_MAX)) return undefined;
  if (quiet !== undefined && !count(quiet, QUIET_MAX)) return undefined;
  if (checks !== undefined && !(Array.isArray(checks) && checks.length <= CHECKS_MAX && checks.every(isCheck))) {
    return undefined;
  }
  return {
    ...(approvals === undefined ? {} : { githubApprovals: approvals }),
    ...(checks === undefined ? {} : { checks: [...(checks as string[])] }),
    ...(quiet === undefined ? {} : { quietMinutes: quiet }),
  };
}

const KEYS = ['setting', 'conditions', 'effective', 'state', 'reason', 'refusals', 'updated_at'];
/**
 * Optional: `detail` only with a reason without facts (contracts/changes/ADR-695.md, "Reasons without facts"),
 * `class_reason` only with `not_eligible` (ADR-1276), `merge_order` only while a person's merge order covers the link
 * (ADR-1433); a hub before them sends none of them.
 */
const OPTIONAL_KEYS = ['detail', 'class_reason', 'merge_order'];
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
/** `auto_merge_read_detail` (ADR-1316 P5), also the cause of the untold reason `reader` (`parseUntold`). */
const parseDetail = parseReadDetail;

/** The hub's `auto_merge` of a link, null when it is not of the contract's form (module comment). */
export function parseAutoMerge(value: unknown): AutoMerge | null {
  if (!isRecord(value) || !KEYS.every((key) => key in value)) return null;
  if (!Object.keys(value).every((key) => KEYS.includes(key) || OPTIONAL_KEYS.includes(key))) return null;
  const { setting, effective, state, reason, refusals, updated_at: updatedAt } = value;
  const classReason = value.class_reason ?? null;
  const mergeOrder = value.merge_order;
  const conditions = parseConditions(value.conditions);
  const detail = parseDetail(value.detail);
  if (
    !AUTO_MERGE_SETTINGS.includes(setting as AutoMergeSetting) ||
    conditions === undefined ||
    detail === undefined ||
    typeof effective !== 'boolean' ||
    !(state === null || (AUTO_MERGE_STATES as readonly unknown[]).includes(state)) ||
    !(reason === null || (AUTO_MERGE_REASONS as readonly unknown[]).includes(reason)) ||
    !(classReason === null || (AUTO_MERGE_CLASS_REASONS as readonly unknown[]).includes(classReason)) ||
    !(mergeOrder === undefined || (typeof mergeOrder === 'string' && UUID.test(mergeOrder))) ||
    !count(refusals, Number.MAX_SAFE_INTEGER) ||
    !(updatedAt === null || typeof updatedAt === 'string')
  ) {
    return null;
  }
  return {
    setting: setting as AutoMergeSetting,
    conditions,
    effective,
    state: state as AutoMerge['state'],
    reason: reason as string | null,
    classReason: reason === 'not_eligible' ? (classReason as string | null) : null,
    detail,
    refusals,
    updatedAt,
    ...(mergeOrder === undefined ? {} : { mergeOrder: mergeOrder as string }),
  };
}

/** A link row's `auto_merge`: absent or null (a hub before ADR-695, or no record), or of the contract's form. */
export const isAutoMergeField = (value: unknown): boolean =>
  value === undefined || value === null || parseAutoMerge(value) !== null;

const HELD_KEYS: Readonly<Record<AutoMergeHeld['kind'], readonly string[]>> = {
  off: ['kind', 'link', 'by', 'at', 'via', 'task_id', 'reason'],
  task_closed: ['kind', 'at', 'reason'],
  rules_release: ['kind', 'head_sha'],
};
const HEAD = /^[0-9a-f]{40}$/;

/** What holds the link's auto-merge where `auto_merge` cannot say it (`pr_link_auto_merge_held`,
 *  contracts/changes/PR-LINK-HELD.md), or null: nothing does, an older hub, or a form the browser does not know - the row
 *  then says what `auto_merge` says. */
export function parseAutoMergeHeld(value: unknown): AutoMergeHeld | null {
  if (!isRecord(value) || typeof value.kind !== 'string' || !Object.hasOwn(HELD_KEYS, value.kind)) return null;
  const kind = value.kind as AutoMergeHeld['kind'];
  const keys = HELD_KEYS[kind];
  if (Object.keys(value).length !== keys.length || !keys.every((key) => key in value)) return null;
  const { at, reason, link, by, via, task_id: taskId, head_sha: headSha } = value;
  if (kind === 'rules_release') {
    return typeof headSha === 'string' && HEAD.test(headSha) ? { kind, headSha } : null;
  }
  if (typeof at !== 'string' || Number.isNaN(Date.parse(at))) return null;
  if (!(reason === null || (AUTO_MERGE_REASONS as readonly unknown[]).includes(reason))) return null;
  const last = { at, reason: reason as string | null };
  if (kind === 'task_closed') return { kind, ...last };
  if (link !== 'own' && link !== 'other' && link !== 'other_workgroup') return null;
  if (via !== null && via !== 'person' && via !== 'session') return null;
  // only a link of another workgroup names no task, and to a support person not who set it
  const elsewhere = link === 'other_workgroup';
  if (!(typeof by === 'string' && UUID.test(by)) && !(by === null && elsewhere)) return null;
  if (elsewhere ? taskId !== null : !(typeof taskId === 'string' && UUID.test(taskId))) return null;
  return { kind, link, by: by as string | null, via, taskId: taskId as string | null, ...last };
}

/** The one command with which an admin of the repository releases the rules documents of `ref` at `headSha` (ADR-4767);
 *  the agent tool's line names the same one (`release_command` of `agent_platform/pulls.py`). */
export const releaseCommand = (ref: PullRef, headSha: string): string =>
  `agent-platform pr release-rules --repo ${ref.repo} --pr ${ref.number} --head ${headSha}`;

/** The conditions as the hub takes them (`github_approvals`, `checks`, `quiet_minutes`). */
export function conditionsBody(conditions: AutoMergeConditions): Record<string, unknown> {
  return {
    ...(conditions.githubApprovals === undefined ? {} : { github_approvals: conditions.githubApprovals }),
    ...(conditions.checks === undefined ? {} : { checks: conditions.checks }),
    ...(conditions.quietMinutes === undefined ? {} : { quiet_minutes: conditions.quietMinutes }),
  };
}

/** Sets the link's auto-merge (module comment); the hub's answer is stored (not after a sign-out) and returned. */
export async function setAutoMerge(
  context: TasksContext,
  link: PullLink,
  setting: AutoMergeSetting,
  conditions: AutoMergeConditions,
): Promise<AutoMerge> {
  const generation = context.store.generation;
  const answer = await context.client.request(
    'PUT',
    `/v1/workgroups/${encodeURIComponent(link.wg)}/pr-links/${link.epoch}/${encodeURIComponent(link.tag)}/auto-merge`,
    { body: { setting, conditions: conditionsBody(conditions) } },
  );
  const parsed = parseAutoMerge(answer);
  if (parsed === null) throw new HubError('unavailable', 200);
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return parsed;
  setLinkAutoMerge(context.store, link, parsed);
  return parsed;
}

/** The text fields of the form. */
export interface ConditionsInput {
  readonly approvals: string;
  /** Check names, one per line or separated by commas. */
  readonly checks: string;
  readonly quietMinutes: string;
}

export type ConditionsResult =
  | { readonly ok: true; readonly conditions: AutoMergeConditions }
  | { readonly ok: false; readonly field: keyof ConditionsInput };

const WHOLE = /^\d{1,4}$/;

/** The form's fields as conditions, or the field that is out of range (module comment). */
export function conditionsOf(input: ConditionsInput): ConditionsResult {
  const approvals = input.approvals.trim();
  const quiet = input.quietMinutes.trim();
  const checks = [
    ...new Set(
      input.checks
        .split(/[\n,]/)
        .map((item) => item.trim())
        .filter((item) => item !== ''),
    ),
  ];
  if (approvals !== '' && !(WHOLE.test(approvals) && Number(approvals) <= APPROVALS_MAX)) {
    return { ok: false, field: 'approvals' };
  }
  if (checks.length > CHECKS_MAX || !checks.every(isCheck)) return { ok: false, field: 'checks' };
  if (quiet !== '' && !(WHOLE.test(quiet) && Number(quiet) <= QUIET_MAX)) return { ok: false, field: 'quietMinutes' };
  return {
    ok: true,
    conditions: {
      ...(approvals === '' ? {} : { githubApprovals: Number(approvals) }),
      ...(checks.length === 0 ? {} : { checks }),
      ...(quiet === '' ? {} : { quietMinutes: Number(quiet) }),
    },
  };
}

/** The form's fields of stored conditions (empty fields for none). */
export function inputOf(conditions: AutoMergeConditions | null): ConditionsInput {
  return {
    approvals: conditions?.githubApprovals === undefined ? '' : String(conditions.githubApprovals),
    checks: (conditions?.checks ?? []).join('\n'),
    quietMinutes: conditions?.quietMinutes === undefined ? '' : String(conditions.quietMinutes),
  };
}
