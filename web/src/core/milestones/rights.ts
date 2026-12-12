// Which controls of milestones a person sees (ADR-1049 section 5; 06-web.md section 1: controls a user may not use are
// not rendered), from the verified log as every other control of the client: the hub checks the same rights again and
// refuses what they do not allow.
//
// | | of the organization | of a workgroup |
// |---|---|---|
// | create | an admin | `wg:write` |
// | edit target, responsible, title and goal; cancel (a manager) | an admin, or the responsible person | `wg:write` |
// | link and unlink, add, tick and remove items (a contributor) | a member | `wg:write` |
//
// A reached or cancelled milestone takes no change of its scope, items, target or responsible person; a manager may
// still correct its title and goal (the hub's state, `ended`).
import { type OrgState, USER } from '../log/state';
import type { Milestone } from './model';

type Scope = Pick<Milestone, 'wg_id'>;

/** Whether `user` may create a milestone of the organization (`wg` null) or of the workgroup `wg`. */
export function canCreate(state: OrgState, user: string, wg: string | null): boolean {
  return wg === null ? state.isAdmin(user) : state.canWriteWg(user, wg);
}

/** The scopes `user` may create a milestone in: the organization first (null), then the writable workgroups. */
export function creatableScopes(state: OrgState, user: string): (string | null)[] {
  const workgroups = [...state.workgroups.keys()].filter((wg) => state.canWriteWg(user, wg)).sort();
  return [...(state.isAdmin(user) ? [null] : []), ...workgroups];
}

/** Whether `user` manages the milestone (edit, cancel). */
export function canManage(
  state: OrgState,
  user: string,
  milestone: Scope & Pick<Milestone, 'responsible_id'>,
): boolean {
  if (milestone.wg_id !== null) return state.canWriteWg(user, milestone.wg_id);
  return state.isAdmin(user) || (state.member(user) !== null && state.acting(user) === milestone.responsible_id);
}

/** Whether `user` contributes to the milestone (links, checklist). */
export function canContribute(state: OrgState, user: string, milestone: Scope): boolean {
  return milestone.wg_id === null ? state.member(user) !== null : state.canWriteWg(user, milestone.wg_id);
}

/** The persons who may be responsible (section 5): active users of the organization, of a workgroup those with
 *  `wg:write` there; sorted by ID (the page names them). */
export function responsibleCandidates(state: OrgState, wg: string | null): string[] {
  return [...state.principals.values()]
    .filter((principal) => principal.kind === USER && state.member(principal.id) !== null)
    .map((principal) => principal.id)
    .filter((id) => wg === null || state.canWriteWg(id, wg))
    .sort();
}
