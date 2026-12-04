// Who took part in a pull request (ADR-650; twin of `src/agent_platform/involvement.py`): every task and session that
// touched a linked pull request, with its roles and times, for the "Who worked on it" part of a row of the
// "Pull requests" views.
//
// - `readInvolvement`: `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` of the link's tag. Every row is opened
//   with the workgroup key of the epoch, bound to the row's workgroup, epoch, tag, task and origin (`device:<session>`
//   or, for `asked`, `user:<person>`) with its tag recomputed (`openPrLink`): a row that does not open or does not fit
//   the row shape is left out and counted (`unverified`). The link is an entry too: a person's link `linked`, a
//   device's link `created` unless a row of its session says so. An older hub without the route (`404`) gives the
//   link alone. Any other failure is thrown.
// - The tasks come in the order of their first entry (the link's task first), each with its roles, first and last
//   time, the people who asked it and every session the hub names for it (main sessions and the subagents under them)
//   with the roles of that session; a review carries its number within the task (`review`), a push after any review of
//   the pull request is marked (`afterReview`, a fix of findings). The commits of a push are read in the tool (`pr
//   show`); the task's operations show them in the browser.
// - `recordAsk`: the `asked` row of "Fix conflicts" (`fix.ts`), like `pr fix-conflicts` of the tool.
import { openPrLink, prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../crypto/context';
import { isUuid7, uuid7 } from '../encoding/ids';
import { epochKey, WG } from '../log/state';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import type { PullRef } from './address';
import { currentKey } from './links';
import type { PullLink } from './state';

export const ROLES = [
  'created',
  'pushed',
  'rebased',
  'resolved_conflicts',
  'commented',
  'reviewed',
  'updated',
  'merged',
  'read',
  'asked',
] as const;
export type Role = (typeof ROLES)[number] | 'linked';

export interface Entry {
  readonly taskId: string;
  readonly sessionId: string | null;
  readonly userId: string | null;
  readonly role: Role;
  readonly at: string;
  /** The number of a review within its task. */
  review?: number;
  /** A push after a review of the pull request. */
  afterReview?: boolean;
}

export interface InvolvedSession {
  readonly sessionId: string;
  readonly kind: 'main' | 'subagent';
  readonly parentSessionId: string | null;
  readonly modelId: string | null;
  readonly roles: readonly Entry[];
}

export interface InvolvedTask {
  readonly taskId: string;
  readonly state: string | null;
  readonly roles: readonly Role[];
  readonly firstAt: string;
  readonly lastAt: string;
  readonly asked: readonly string[];
  readonly sessions: readonly InvolvedSession[];
  /** The entries of no listed session: a person's link or request, or a session the hub did not name. */
  readonly unplaced: readonly Entry[];
}

export interface Involvement {
  readonly tasks: readonly InvolvedTask[];
  readonly unverified: number;
}

const isRole = (value: unknown): value is Role => (ROLES as readonly unknown[]).includes(value);

/** The origin of a row in the body's AAD, null when the row has no valid one. */
function originOf(row: Record<string, unknown>): string | null {
  if (isUuid7(row.session_id) && row.user_id === null) return `device:${row.session_id}`;
  if (isUuid7(row.user_id) && row.session_id === null && row.role === 'asked') return `user:${row.user_id}`;
  return null;
}

async function openEntry(
  link: PullLink,
  key: Parameters<typeof prLinkKey>[0],
  row: Record<string, unknown>,
): Promise<Entry | null> {
  const origin = originOf(row);
  if (
    origin === null ||
    !isUuid7(row.task_id) ||
    !isRole(row.role) ||
    typeof row.at !== 'string' ||
    typeof row.sealed !== 'string'
  ) {
    return null;
  }
  const binding = { wgId: link.wg, epoch: link.epoch, tag: link.tag, taskId: row.task_id, origin };
  try {
    await openPrLink(await prLinkBodyKey(key), await prLinkKey(key), binding, row.sealed);
  } catch {
    return null;
  }
  return {
    taskId: row.task_id,
    sessionId: row.session_id as string | null,
    userId: row.user_id as string | null,
    role: row.role,
    at: row.at,
  };
}

/** The hub's answer for the link's tag; from an older hub without the route an answer without rows. */
async function answerOf(context: TasksContext, link: PullLink): Promise<Record<string, unknown>> {
  try {
    const body = await context.client.request(
      'GET',
      `/v1/workgroups/${encodeURIComponent(link.wg)}/pr-involvement/${link.epoch}/${encodeURIComponent(link.tag)}`,
    );
    if (!isRecord(body) || !Array.isArray(body.involved) || !Array.isArray(body.tasks)) {
      throw new HubError('unavailable', 200);
    }
    return body;
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return { involved: [], tasks: [] };
    throw error;
  }
}

function sessionsOf(row: Record<string, unknown> | undefined, mine: readonly Entry[]): InvolvedSession[] {
  const listed = Array.isArray(row?.sessions) ? (row.sessions as unknown[]) : [];
  return listed.filter(isRecord).flatMap((session) => {
    if (!isUuid7(session.session_id)) return [];
    const parent = isUuid7(session.parent_session_id) ? session.parent_session_id : null;
    return [
      {
        sessionId: session.session_id,
        kind: parent === null ? ('main' as const) : ('subagent' as const),
        parentSessionId: parent,
        modelId: typeof session.model_id === 'string' ? session.model_id : null,
        roles: mine.filter((entry) => entry.sessionId === session.session_id),
      },
    ];
  });
}

/** Every task and session involved in the pull request of `link` (module comment). */
export async function readInvolvement(context: TasksContext, org: string, link: PullLink): Promise<Involvement> {
  const key = orgEntry(context.store.getState().orgs, org).keys.get(epochKey(WG, link.wg, link.epoch)) ?? null;
  const answer = await answerOf(context, link);
  const rows = (answer.involved as unknown[]).filter(isRecord);
  const entries: Entry[] = [];
  let unverified = 0;
  for (const row of rows) {
    const entry = key === null ? null : await openEntry(link, key, row);
    if (entry === null) unverified += 1;
    else entries.push(entry);
  }
  if (link.linkedBy !== null) {
    entries.push({ taskId: link.taskId, sessionId: null, userId: link.linkedBy, role: 'linked', at: link.createdAt });
  } else if (!entries.some((entry) => entry.role === 'created' && entry.sessionId === link.sessionId)) {
    entries.push({ taskId: link.taskId, sessionId: link.sessionId, userId: null, role: 'created', at: link.createdAt });
  }
  entries.sort((a, b) => a.at.localeCompare(b.at));
  const reviews = new Map<string, number>();
  let reviewed = false;
  for (const entry of entries) {
    if (entry.role === 'reviewed') {
      reviewed = true;
      const number = (reviews.get(entry.taskId) ?? 0) + 1;
      reviews.set(entry.taskId, number);
      entry.review = number;
    }
    if (entry.role === 'pushed') entry.afterReview = reviewed;
  }
  const hubTasks = new Map(
    (answer.tasks as unknown[]).filter(isRecord).map((row) => [row.task_id, row] as [unknown, Record<string, unknown>]),
  );
  const order = [...new Set([link.taskId, ...entries.map((entry) => entry.taskId)])];
  const tasks = order.map((taskId): InvolvedTask => {
    const mine = entries.filter((entry) => entry.taskId === taskId);
    const row = hubTasks.get(taskId);
    const sessions = sessionsOf(row, mine);
    const listed = new Set(sessions.map((session) => session.sessionId));
    return {
      taskId,
      state: typeof row?.state === 'string' ? row.state : null,
      roles: [...new Set(mine.map((entry) => entry.role))],
      firstAt: mine[0]!.at,
      lastAt: mine[mine.length - 1]!.at,
      asked: mine.filter((entry) => entry.role === 'asked').map((entry) => entry.userId!),
      sessions,
      unplaced: mine.filter((entry) => entry.sessionId === null || !listed.has(entry.sessionId)),
    };
  });
  return { tasks, unverified };
}

/**
 * Records that the person asked `task` to work on `ref` (`POST /v1/workgroups/{wg}/pr-involvement`, role `asked`,
 * under the workgroup's current epoch with the origin `user:<me>`); whether the hub took it – a refusal (an older
 * hub, no key, no right) is never thrown, the instruction went out already.
 */
export async function recordAsk(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  ref: PullRef,
): Promise<boolean> {
  try {
    const [epoch, key] = await currentKey(context, org, wg);
    const tag = await prLinkTag(await prLinkKey(key), ref.repo, ref.number);
    const sealed = await sealPrLink(await prLinkBodyKey(key), {
      wgId: wg,
      epoch,
      tag,
      taskId: task,
      origin: `user:${context.store.getState().me.userId}`,
      repo: ref.repo,
      number: ref.number,
    });
    await context.client.request('POST', `/v1/workgroups/${encodeURIComponent(wg)}/pr-involvement`, {
      body: { id: uuid7(), epoch, tag, sealed, task_id: task, role: 'asked' },
    });
    return true;
  } catch {
    return false;
  }
}
