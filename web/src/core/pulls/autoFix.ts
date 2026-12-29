// Automatic resolution of merge conflicts of a linked pull request (ADR-1088 sections 7, 8, 10 and 13,
// contracts/changes/PR-AUTO-FIX.md; the twin of the agent tool's `pr auto-fix`, `agent_platform/pulls.py`):
//
// - `auto_fix` of a pull request as the hub serves it (`parseAutoFix` of the slice): the setting (`on`, `off`), the
//   hub's decision `effective`, its `state` (`idle`, `ordered`, `handed`, `taken`, `blocked`), the `reason` of a blocked
//   state, when it last fired, the newest order and the `step` that unblocks a blocked state (its reason and, for an
//   unwritable fork, the hub's install link of the platform's GitHub App). Nothing here computes whether auto-fix is in
//   effect, why it is blocked or the link: the browser shows what the hub decided (KONZEPT E-58).
// - `readAutoFix`: the link rows carry nothing of it, so after the links are opened (the browser holds each pull
//   request as `owner/name#n`) the auto-fix of their pull requests is read from the hub by repository and number,
//   `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner>/<name>%23<n>&pull=…` (`org:member`), one request per load for up to
//   `AUTO_FIX_BATCH` pull requests (each further 50 one more). The hub answers `{items: [{pull, auto_fix}]}` in the
//   order asked, `pull` in lower case, `auto_fix` null for a pull request its central state does not hold. The answers
//   replace what the browser held (no cache of the client: every load reads anew, CONTRIBUTING "The frontend shows what
//   the database holds"); a failed or malformed read leaves those pull requests without an entry, so nothing older is
//   shown. Nothing is read while the hub has the feature `auto_fix_conflicts` off (the route does not exist then).
// - `setAutoFix`: `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix {setting}` (`wg:write` on the pull
//   request's workgroup, or an admin of the organization while that workgroup is not archived or no task is linked, a
//   person only: the hub refuses a session; `404` only for a pull request its central state does not hold in the organization); the
//   setting belongs to the pull request, so the hub's answer replaces its entry and every row of it shows it.
// - `autoFixShown`: the hub publishes the feature (`GET /v1/config`) and answered an `auto_fix` for the pull request -
//   else the pull request view shows nothing of it.
// - `stepUrl`: the step's link only when it is an absolute `https:` URL (any other is shown as no link).
import { safeUrl } from '../chat/links';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type AutoFix, type AutoFixSetting, parseAutoFix } from '../store/slices/pulls';
import type { TasksContext } from '../tasks/pull';
import { autoFixOn } from '../work/features';
import { type PullRef, pullKey } from './address';
import { setAutoFixes } from './state';

export { AUTO_FIX_ORDER_STATES, AUTO_FIX_REASONS, AUTO_FIX_STATES, parseAutoFix } from '../store/slices/pulls';
export type { AutoFix, AutoFixReason, AutoFixSetting, AutoFixStep } from '../store/slices/pulls';

export { autoFixOn } from '../work/features';

/** Pull requests per read (`pull` 1 to 50 times, `org-pulls-auto-fix.request.json`). */
export const AUTO_FIX_BATCH = 50;

/** The auto-fix of a pull request while the hub has the feature on (`autoFixOn` of the store) and answered one, else
 *  null (module comment). */
export function autoFixShown(featureOn: boolean, autoFix: AutoFix | null | undefined): AutoFix | null {
  return featureOn && autoFix !== undefined ? autoFix : null;
}

/** The link of a step when the hub sent an absolute `https:` URL, else null (module comment). */
export function stepUrl(autoFix: AutoFix): string | null {
  const url = autoFix.step?.url ?? null;
  const safe = url === null ? null : safeUrl(url);
  return safe !== null && new URL(safe).protocol === 'https:' ? safe : null;
}

/** The hub's answer of one batch, in the order asked; undefined for any other form (the read counts as failed). */
function answerOf(body: unknown, batch: readonly PullRef[]): (AutoFix | null)[] | undefined {
  if (!isRecord(body) || !Array.isArray(body.items) || body.items.length !== batch.length) return undefined;
  const values: (AutoFix | null)[] = [];
  for (const [index, item] of (body.items as unknown[]).entries()) {
    if (!isRecord(item) || item.pull !== pullKey(batch[index]!) || !Object.hasOwn(item, 'auto_fix')) return undefined;
    const value = parseAutoFix(item.auto_fix);
    if (value === undefined) return undefined;
    values.push(value);
  }
  return values;
}

/** Reads the auto-fix of `refs` (pull requests of organization `org`) from the hub, one request per `AUTO_FIX_BATCH`
 *  distinct pull requests, and stores the answers (module comment); never throws. */
export async function readAutoFix(context: TasksContext, org: string, refs: readonly PullRef[]): Promise<void> {
  const { store } = context;
  if (!autoFixOn(store.getState())) return;
  const distinct = [...new Map(refs.map((ref) => [pullKey(ref), ref])).values()];
  const generation = store.generation;
  for (let start = 0; start < distinct.length; start += AUTO_FIX_BATCH) {
    const batch = distinct.slice(start, start + AUTO_FIX_BATCH);
    const query = new URLSearchParams(batch.map((ref) => ['pull', `${ref.repo}#${ref.number}`])).toString();
    let values: (AutoFix | null)[] | undefined;
    try {
      values = answerOf(
        await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/pulls/auto-fix?${query}`),
        batch,
      );
    } catch {
      values = undefined;
    }
    if (store.generation !== generation) return;
    setAutoFixes(
      store,
      org,
      batch.map((ref, index) => [ref, values?.[index]]),
    );
  }
}

/** Sets the auto-fix of the pull request `ref` in organization `org` (module comment); the hub's answer is stored (not
 *  after a sign-out) and returned. */
export async function setAutoFix(
  context: TasksContext,
  org: string,
  ref: PullRef,
  setting: AutoFixSetting,
): Promise<AutoFix> {
  const generation = context.store.generation;
  const [owner, name] = ref.repo.split('/') as [string, string];
  const answer = await context.client.request(
    'PUT',
    `/v1/orgs/${encodeURIComponent(org)}/pulls/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/${ref.number}/auto-fix`,
    { body: { setting } },
  );
  const parsed = parseAutoFix(answer);
  if (parsed === null || parsed === undefined) throw new HubError('unavailable', 200);
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return parsed;
  setAutoFixes(context.store, org, [[ref, parsed]]);
  return parsed;
}
