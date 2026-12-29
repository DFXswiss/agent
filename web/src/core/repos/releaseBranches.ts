// The release branches of an organization (ADR-3800, amendment of 2026-12-29): its setting of the branches whose workflow
// runs a session never re-runs outside the pull requests of its own task, in the clear.
//
// - `loadReleaseBranches`: `GET /v1/orgs/{org}/release-branches` - the names in lower case; `branches` null where the
//   organization has no setting, and every branch counts as a release branch.
// - `saveReleaseBranches`: `PUT /v1/orgs/{org}/release-branches` - the whole list (an admin); the answer is the setting
//   after it.
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { OverviewError } from './overview';

export interface ReleaseBranches {
  readonly branches: readonly string[] | null;
  readonly setAt: string | null;
}

const path = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}/release-branches`;

function invalid(): never {
  throw new OverviewError('response_invalid');
}

function answer(value: unknown): ReleaseBranches {
  if (!isRecord(value)) invalid();
  const { branches, set_at: setAt } = value;
  if (branches === null && setAt === null) return { branches: null, setAt: null };
  if (!Array.isArray(branches) || !branches.every((name) => typeof name === 'string')) invalid();
  if (typeof setAt !== 'string') invalid();
  return { branches: branches as string[], setAt };
}

/** The organization's release branches (module comment). */
export async function loadReleaseBranches(context: TasksContext, org: string): Promise<ReleaseBranches> {
  return answer(await context.client.request('GET', path(org)));
}

/** Saves the whole list (an admin); the setting as the hub stored it. */
export async function saveReleaseBranches(
  context: TasksContext,
  org: string,
  branches: readonly string[],
): Promise<ReleaseBranches> {
  return answer(await context.client.request('PUT', path(org), { body: { branches } }));
}
