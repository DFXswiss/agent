// The platform admin right (06-web.md section 7.6): the platform role `operator` or `inviter` in the verified platform
// log. A module of its own so the navigation entry of the first load (`screens/platform-fleet/nav.ts`, ADR-765) does
// not pull the fleet reader (`fleet.ts`, which re-exports it) into the first load (06-web.md section 12.2).
import type { PlatformState } from '../log/platform';

/** The platform roles that make a platform admin. */
export const ADMIN_ROLES = ['operator', 'inviter'] as const;

/** The platform role `operator`, the one definition of it: it acts on the devices of the platform (pause, retire;
 *  ADR-1006) and sees the operator's subscriptions (`core/subscriptions`, which re-exports it). */
export const OPERATOR_ROLE = 'operator';

/** The user is a platform admin as the verified platform log says (false while it is not verified). */
export function isPlatformAdmin(platform: PlatformState | null, userId: string | null): boolean {
  return platform !== null && userId !== null && ADMIN_ROLES.some((role) => platform.hasRole(userId, role));
}

/** The user holds the platform role `operator` as the verified platform log says (false while it is not verified): an
 *  inviter reads the overview but retires no device there (ADR-1006 C9). */
export function isPlatformOperator(platform: PlatformState | null, userId: string | null): boolean {
  return platform !== null && userId !== null && platform.hasRole(userId, OPERATOR_ROLE);
}
