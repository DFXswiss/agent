// Rights profiles of sessions (ADR-094; 03-api.md section 4.13): a voluntary restriction - without one a session may
// do what its human may (A1, E-11).
//
// - `profileOf(value)`: a well-formed `agent_profile` snapshot of a task or session row (kept as received), else null.
// - The profile a session works with is the hub's `effective_profile` of its row (contracts/changes/
//   TASK-SESSION-FACTS.md, `ui/profiles/RoleBadge.tsx`).
// - `listProfiles` (`GET /v1/workgroups/{wg}/agent-profiles`): the built-in roles and the own profiles usable in the
//   workgroup; `saveProfile` / `deleteProfile` (`PUT`/`DELETE …/agent-profiles/{name}` of a workgroup or an
//   organization); `setTaskProfile` (`PUT /v1/tasks/{task}/agent-profile`; the task row in the store follows).
import type { RequestsContext } from '../requests/client';
import { pageTotal } from '../org/pages';
import { isRecord } from '../registry';
import { putTasks } from '../store/slices/tasks';

export const NAME_RE = /^[a-z][a-z0-9_-]{0,39}$/;
export const REACHES = ['task', 'workgroup', 'all'] as const;
export type Reach = (typeof REACHES)[number];
/** The built-in roles (derived from the operation classes by the hub; `analysis`: ADR-097 section 2; `orchestrator`:
 *  the hosted orchestrator, ADR-320 section 3; `task_orchestrator`: the main session of a task handled by an
 *  orchestrator session, ADR-1012 section 2). */
export const ROLES = [
  'read_only',
  'development',
  'security',
  'review',
  'merge',
  'analysis',
  'orchestrator',
  'task_orchestrator',
] as const;
/** The built-in roles only the platform gives (the twin of the hub's `ASSIGNED_ONLY_BY_THE_PLATFORM`): `orchestrator`
 *  comes only with the creation of a hosted orchestrator (ADR-320 section 3), `task_orchestrator` only with a task's
 *  handling (ADR-1012 section 2). Never a choice for a task's profile: the hub refuses both, `403 forbidden` with the
 *  reason `orchestrator` or `task_orchestrator`. */
export const PLATFORM_ONLY: ReadonlySet<string> = new Set(['orchestrator', 'task_orchestrator']);

export interface AgentProfile {
  readonly name: string;
  readonly operations: readonly string[];
  readonly reads: Reach;
}

export interface ListedProfile extends AgentProfile {
  readonly scope: 'builtin' | 'org' | 'wg';
  readonly updated_at: string | null;
}

export interface ProfileList {
  readonly profiles: readonly ListedProfile[];
  readonly classes: Readonly<Record<string, string>>;
  /** Only with a `limit`: every profile usable in the workgroup as the hub counted them. */
  readonly total?: number;
}

const isReach = (value: unknown): value is Reach => REACHES.includes(value as Reach);

/** A well-formed snapshot, else null. */
export function profileOf(value: unknown): AgentProfile | null {
  if (!isRecord(value)) return null;
  const { name, operations, reads } = value;
  if (typeof name !== 'string' || !NAME_RE.test(name) || !isReach(reads)) return null;
  if (!Array.isArray(operations) || !operations.every((item) => typeof item === 'string')) return null;
  return { name, operations, reads };
}

/** The text of a profile: its name, else `none` (every right, E-11). */
export function profileLabel(profile: AgentProfile | null, none: string): string {
  return profile === null ? none : profile.name;
}

function listed(value: unknown): ListedProfile | null {
  const profile = profileOf(
    isRecord(value) ? { name: value.name, operations: value.operations, reads: value.reads } : null,
  );
  if (profile === null || !isRecord(value)) return null;
  const { scope, updated_at: updated } = value;
  if (scope !== 'builtin' && scope !== 'org' && scope !== 'wg') return null;
  return { ...profile, scope, updated_at: typeof updated === 'string' ? updated : null };
}

/** `GET /v1/workgroups/{wg}/agent-profiles` (entries that do not fit the contract are left out); `limit`: only the
 *  first ones by name, with the number of them all. */
export async function listProfiles(context: RequestsContext, wg: string, limit?: number): Promise<ProfileList> {
  const query = limit === undefined ? '' : `?limit=${limit}`;
  const answer = await context.client.request('GET', `/v1/workgroups/${encodeURIComponent(wg)}/agent-profiles${query}`);
  const profiles = isRecord(answer) && Array.isArray(answer.profiles) ? answer.profiles : [];
  const classes = isRecord(answer) && isRecord(answer.classes) ? answer.classes : {};
  return {
    profiles: profiles.map(listed).filter((item): item is ListedProfile => item !== null),
    classes: Object.fromEntries(
      Object.entries(classes).filter((entry): entry is [string, string] => typeof entry[1] === 'string'),
    ),
    ...(isRecord(answer) && pageTotal(answer)),
  };
}

/** `PUT …/agent-profiles/{name}` of a workgroup (writers) or an organization (admins). */
export async function saveProfile(
  context: RequestsContext,
  scope: 'org' | 'wg',
  id: string,
  profile: AgentProfile,
): Promise<void> {
  const body = { body: { operations: [...new Set(profile.operations)].sort(), reads: profile.reads } };
  const [owner, name] = [encodeURIComponent(id), encodeURIComponent(profile.name)];
  if (scope === 'org') await context.client.request('PUT', `/v1/orgs/${owner}/agent-profiles/${name}`, body);
  else await context.client.request('PUT', `/v1/workgroups/${owner}/agent-profiles/${name}`, body);
}

/** `DELETE …/agent-profiles/{name}`; assignments keep their snapshot. */
export async function deleteProfile(context: RequestsContext, scope: 'org' | 'wg', id: string, name: string) {
  const [owner, profile] = [encodeURIComponent(id), encodeURIComponent(name)];
  if (scope === 'org') await context.client.request('DELETE', `/v1/orgs/${owner}/agent-profiles/${profile}`);
  else await context.client.request('DELETE', `/v1/workgroups/${owner}/agent-profiles/${profile}`);
}

/** `PUT /v1/tasks/{task}/agent-profile` (null clears it); the task row in the store follows. */
export async function setTaskProfile(context: RequestsContext, task: string, name: string | null): Promise<void> {
  const generation = context.store.generation;
  const answer = await context.client.request('PUT', `/v1/tasks/${encodeURIComponent(task)}/agent-profile`, {
    body: { profile: name },
  });
  const row = context.store.getState().tasks.tasks[task];
  if (row !== undefined && context.store.generation === generation) {
    putTasks(context.store, [{ ...row, agent_profile: isRecord(answer) ? profileOf(answer.profile) : null }]);
  }
}
