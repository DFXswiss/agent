// The release of the user's own GitHub connection to workgroups (KONZEPT E-72 point 1B, ADR-636; twin of the agent
// tool's `agent-platform credentials release-github`). The agent of a task acts with the task owner's own connection
// only in the workgroups the owner released it to, like a mailbox (ADR-099 section 3); nothing released = it acts for
// no task, and only company accounts enabled for the workgroup or the operator's account act there.
//
// - `releaseGithub`: the primary `github` record (`GET /v1/me/credentials/github`) is verified and opened like the
//   settings section opens it (`connection.openGithubBody`), its release `use {wgs}` replaced (none: the body has no
//   `use`) and the body sealed again under the newest own `CK` as the user (version + 1), `PUT
//   /v1/me/credentials/github` with `expected_version`. The token is never asked for again and leaves this function
//   only sealed. A version a device wrote meanwhile (`version_conflict`, `epoch_stale`) is opened and changed once
//   more, never overwritten with the older body; a second conflict is `version_conflict`. No record is `not_found`.
//   Afterwards the settings state is read again (`loadGithub`).
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { newHeader, sealCredential } from '../crypto/credential';
import { listOwnKeys } from '../credentials/records';
import { CryptoError } from '../crypto/errors';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { isUuid7 } from '../encoding/ids';
import { RequestError, type RequestsContext } from '../requests/client';
import { setGithubNotMoved } from '../store/slices/githubIdentities';
import { KIND, loadGithub, openGithubBody } from './connection';

/** At most this many workgroups (`contracts/credentials/github.json` `use.wgs`). */
export const MAX_GITHUB_WGS = 50;

const CONCURRENT = new Set(['version_conflict', 'epoch_stale']);

function refuse(code: string): never {
  throw new RequestError(code);
}

/** The release as stored: distinct, sorted workgroup IDs (module comment). */
export function releaseOf(wgs: readonly string[]): string[] {
  const found = [...new Set(wgs)].sort();
  if (found.length > MAX_GITHUB_WGS || !found.every((wg) => isUuid7(wg))) refuse('invalid_argument');
  return found;
}

async function releaseOnce(context: RequestsContext, wgs: readonly string[]): Promise<boolean> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  let answer: unknown;
  try {
    answer = await context.client.request('GET', `/v1/me/credentials/${KIND}`);
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') refuse('not_found');
    throw error;
  }
  const { header, body } = await openGithubBody(context, isRecord(answer) ? answer.record : null);
  const next: Record<string, unknown> = { ...body };
  delete next.use;
  if (wgs.length > 0) next.use = { wgs: [...wgs] };
  const latest = (await listOwnKeys(context, userId, identity)).keys[0] ?? refuse('epoch_stale');
  const version = header.version as number;
  const record = await sealCredential(
    latest.key,
    newHeader({
      id: header.id as string,
      owner: userId,
      kind: KIND,
      version: version + 1,
      epoch: latest.epoch,
      author: userId,
      ts: formatTime(context.now()),
    }),
    bodyJson(next),
    identity.sig.privateKey,
  );
  try {
    await context.client.request('PUT', `/v1/me/credentials/${KIND}`, { body: { record, expected_version: version } });
    return true;
  } catch (error) {
    if (error instanceof HubError && CONCURRENT.has(error.code)) return false;
    throw error;
  }
}

/** Writes the release (a version written meanwhile is changed once more), without reading the settings state again. */
async function writeRelease(context: RequestsContext, wgs: readonly string[]): Promise<void> {
  const release = releaseOf(wgs);
  if (!(await releaseOnce(context, release)) && !(await releaseOnce(context, release))) refuse('version_conflict');
}

/** Releases the own GitHub connection to exactly the workgroups `wgs` (none: to no workgroup); module comment. A release
 *  a change of the primary account left off is settled with it. */
export async function releaseGithub(context: RequestsContext, wgs: readonly string[]): Promise<void> {
  const generation = context.store.generation;
  await writeRelease(context, wgs);
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation === generation) setGithubNotMoved(context.store, null);
  await loadGithub(context);
}

const NOTHING = { id: null, wgs: [] } as const;

/** The release taken off for a move could not be written again: the connection is released to no workgroup now, and
 *  `wgs` names the workgroups to release it to again. `promoted`: the mark moved, but the release could not be given to
 *  the new primary record (the agent tool's `github_release_not_moved`); else the promotion was refused and the release
 *  could not be given back (`github_release_not_given_back`). */
export class ReleaseNotMoved extends RequestError {
  readonly wgs: readonly string[];
  readonly promoted: boolean;

  constructor(wgs: readonly string[], promoted: boolean) {
    super(promoted ? 'github_release_not_moved' : 'github_release_not_given_back');
    this.wgs = wgs;
    this.promoted = promoted;
  }
}

/** The record ID of the primary `github` record and its release; none of either when there is none or it does not
 *  open on this device (a refusal of its checks or of its cryptography: nothing of it can be read, carried or taken
 *  off). Any other failure - of the hub, also while the record's key is read, or of the network - fails the call, as
 *  the agent tool's `creds.github_release`: a "make primary" that could not read the release never leaves it on the
 *  demoted record. */
async function primaryRelease(context: RequestsContext): Promise<{ id: unknown; wgs: readonly string[] }> {
  let answer: unknown;
  try {
    answer = await context.client.request('GET', `/v1/me/credentials/${KIND}`);
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return NOTHING;
    throw error;
  }
  try {
    const { header, body } = await openGithubBody(context, isRecord(answer) ? answer.record : null);
    return { id: header.id, wgs: body.use?.wgs ?? [] };
  } catch (error) {
    if (error instanceof RequestError || error instanceof CryptoError) return NOTHING;
    throw error;
  }
}

/**
 * `promote` makes the own record `id` the primary one, and the release follows the mark (KONZEPT E-72 point 1B, twin
 * of the agent tool's `creds.move_github_release`): it is taken off the record that stops being primary first and
 * given to the new primary record afterwards, so a demoted record never keeps a release it no longer shows - made
 * primary again, it would release every own account once more. A refused `promote` gives the release back to the record
 * that stays primary; a release that cannot be given back, or given afterwards, is `ReleaseNotMoved` with its
 * workgroups (less released, never more). A primary record this device cannot open has no release to move: it keeps its `use` (ADR-636, Rollout).
 * The three writes read nothing back (`writeRelease`), so only a failed write counts as one; the caller reads the
 * settings state again afterwards.
 */
export async function moveGithubRelease(
  context: RequestsContext,
  id: string,
  promote: () => Promise<void>,
): Promise<void> {
  const { id: current, wgs } = await primaryRelease(context);
  if (wgs.length === 0 || current === id) {
    await promote();
    return;
  }
  await writeRelease(context, []);
  try {
    await promote();
  } catch (error) {
    try {
      await writeRelease(context, wgs);
    } catch {
      throw new ReleaseNotMoved(wgs, false);
    }
    throw error;
  }
  try {
    await writeRelease(context, wgs);
  } catch {
    throw new ReleaseNotMoved(wgs, true);
  }
}
