// The people of a task (tab "People", docs/platform/lists-hub-parts.md): one page of `GET /v1/tasks/{task}/people`, who
// created it, its person and who started its sessions, each once with every role, and the hub's number of them.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from './pull';

/** The roles a person has in a task, in the order they are named. */
export const TASK_ROLES = ['owner', 'person', 'starter'] as const;
export type TaskRole = (typeof TASK_ROLES)[number];

/** The people of one page of their list page. */
export const PEOPLE_READ = 100;

export interface TaskPerson {
  readonly user: string;
  readonly roles: readonly TaskRole[];
}

export interface TaskPeople {
  readonly people: readonly TaskPerson[];
  readonly next: string | null;
  readonly total: number | null;
}

function personOf(value: unknown): TaskPerson {
  if (!isRecord(value) || typeof value.user_id !== 'string' || !Array.isArray(value.roles))
    throw new HubError('unavailable', 200);
  const named: readonly unknown[] = value.roles;
  return { user: value.user_id, roles: TASK_ROLES.filter((role) => named.includes(role)) };
}

export async function loadTaskPeople(
  context: Pick<TasksContext, 'client'>,
  task: string,
  limit: number,
  before: string | null = null,
): Promise<TaskPeople> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (before !== null) params.set('before', before);
  const body = await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/people?${params.toString()}`);
  if (!isRecord(body) || !Array.isArray(body.people)) throw new HubError('unavailable', 200);
  return {
    people: body.people.map(personOf),
    next: typeof body.next_before === 'string' ? body.next_before : null,
    total: Number.isSafeInteger(body.total) ? (body.total as number) : null,
  };
}
