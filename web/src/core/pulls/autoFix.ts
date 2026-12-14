// Automatic resolution of merge conflicts of a linked pull request (ADR-1088 sections 7, 8 and 10; the twin of the
// agent tool's `pr auto-fix`, `agent_platform/pulls.py`):
//
// - the link's `auto_fix` as the hub serves it (`parseAutoFix` of the slice, which the `pr_watch` frame uses too): the
//   setting (`on`, `off`), the hub's decision `effective`, its `state` (`idle`, `ordered`, `handed`, `taken`,
//   `blocked`), the `reason` of a blocked state, when it last fired and the newest order. Nothing here computes whether
//   auto-fix is in effect or why it is blocked: the browser shows what the hub decided (KONZEPT E-58).
// - `setAutoFix`: `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-fix {setting}` (`wg:write`, a person only: the
//   hub refuses a session); the hub's answer (the link's `auto_fix`) replaces the link's `autoFix` in the store.
// - `autoFixShown`: the hub publishes the feature `auto_fix_conflicts` (`GET /v1/config`) and the link carries an
//   `auto_fix` - else the pull request view shows nothing of it.
import { HubError } from '../net/signedFetch';
import { type AutoFix, type AutoFixSetting, parseAutoFix, type PullLink } from '../store/slices/pulls';
import type { TasksContext } from '../tasks/pull';
import { setLinkAutoFix } from './state';

export { AUTO_FIX_ORDER_STATES, AUTO_FIX_REASONS, AUTO_FIX_STATES, parseAutoFix } from '../store/slices/pulls';
export type { AutoFix, AutoFixSetting } from '../store/slices/pulls';

export { autoFixOn } from '../work/features';

/** The link's auto-fix while the hub has the feature on (`autoFixOn` of the store), else null (module comment). */
export function autoFixShown(featureOn: boolean, link: PullLink): AutoFix | null {
  if (!featureOn || link.autoFix === undefined) return null;
  return link.autoFix;
}

/** Sets the link's auto-fix (module comment); the hub's answer is stored and returned. */
export async function setAutoFix(context: TasksContext, link: PullLink, setting: AutoFixSetting): Promise<AutoFix> {
  const answer = await context.client.request(
    'PUT',
    `/v1/workgroups/${encodeURIComponent(link.wg)}/pr-links/${link.epoch}/${encodeURIComponent(link.tag)}/auto-fix`,
    { body: { setting } },
  );
  const parsed = parseAutoFix(answer);
  if (parsed === null || parsed === undefined) throw new HubError('unavailable', 200);
  setLinkAutoFix(context.store, link, parsed);
  return parsed;
}
