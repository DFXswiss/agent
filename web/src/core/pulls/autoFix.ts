// Automatic resolution of merge conflicts of a linked pull request (ADR-1088 sections 7, 8, 10 and 13; the twin of the
// agent tool's `pr auto-fix`, `agent_platform/pulls.py`):
//
// - the `auto_fix` of the link's pull request as the hub serves it (`parseAutoFix` of the slice, which the `pr_watch`
//   frame uses too): the setting (`on`, `off`), the hub's decision `effective`, its `state` (`idle`, `ordered`,
//   `handed`, `taken`, `blocked`), the `reason` of a blocked state, when it last fired, the newest order and the `step`
//   that unblocks a blocked state (its reason and, for an unwritable fork, the hub's install link of the platform's
//   GitHub App). Nothing here computes whether auto-fix is in effect, why it is blocked or the link: the browser shows
//   what the hub decided (KONZEPT E-58).
// - `setAutoFix`: `PUT /v1/orgs/{org}/pulls/{pull_id}/auto-fix {setting}` (`wg:write` on the pull request's workgroup,
//   a person only: the hub refuses a session); the setting belongs to the pull request (the link's `pullId`, the hub's
//   `pull_id` of the row), so the hub's answer (its `auto_fix`) replaces the `autoFix` of every held link that names it.
// - `autoFixShown`: the hub publishes the feature `auto_fix_conflicts` (`GET /v1/config`) and the link carries an
//   `auto_fix` - else the pull request view shows nothing of it.
// - `stepUrl`: the step's link only when it is an absolute `https:` URL (any other is shown as no link).
import { safeUrl } from '../chat/links';
import { HubError } from '../net/signedFetch';
import { type AutoFix, type AutoFixSetting, parseAutoFix, type PullLink } from '../store/slices/pulls';
import type { TasksContext } from '../tasks/pull';
import { setPullAutoFix } from './state';

export { AUTO_FIX_ORDER_STATES, AUTO_FIX_REASONS, AUTO_FIX_STATES, parseAutoFix } from '../store/slices/pulls';
export type { AutoFix, AutoFixReason, AutoFixSetting, AutoFixStep } from '../store/slices/pulls';

export { autoFixOn } from '../work/features';

/** The link's auto-fix while the hub has the feature on (`autoFixOn` of the store), else null (module comment). */
export function autoFixShown(featureOn: boolean, link: PullLink): AutoFix | null {
  if (!featureOn || link.autoFix === undefined) return null;
  return link.autoFix;
}

/** The link of a step when the hub sent an absolute `https:` URL, else null (module comment). */
export function stepUrl(autoFix: AutoFix): string | null {
  const url = autoFix.step?.url ?? null;
  const safe = url === null ? null : safeUrl(url);
  return safe !== null && new URL(safe).protocol === 'https:' ? safe : null;
}

/** Sets the auto-fix of the pull request `pullId` in organization `org` (module comment); the hub's answer is stored
 *  on every held link of it and returned. */
export async function setAutoFix(
  context: TasksContext,
  org: string,
  pullId: string,
  setting: AutoFixSetting,
): Promise<AutoFix> {
  const answer = await context.client.request(
    'PUT',
    `/v1/orgs/${encodeURIComponent(org)}/pulls/${encodeURIComponent(pullId)}/auto-fix`,
    { body: { setting } },
  );
  const parsed = parseAutoFix(answer);
  if (parsed === null || parsed === undefined) throw new HubError('unavailable', 200);
  setPullAutoFix(context.store, pullId, parsed);
  return parsed;
}
