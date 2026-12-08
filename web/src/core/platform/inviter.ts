// The inviter right (06-web.md section 7.4): the platform role `inviter`, or every user while the switch
// `open_platform_invites` is on (ADR-079), in the verified platform log. A module of its own so the navigation entry of
// the first load (`screens/platform-invites/nav.ts`, ADR-765) does not pull the invitation code (`invites.ts`, which
// re-exports it) into the first load (06-web.md section 12.2).
import type { PlatformState } from '../log/platform';

export const INVITER = 'inviter';

/** The switch that lets every user invite (ADR-079). */
export const OPEN_INVITES = 'open_platform_invites';

/**
 * The user may create platform invitations as the verified platform log says (false while it is not verified): the
 * platform role `inviter`, or anybody while the switch `open_platform_invites` is on (ADR-079; without the role the
 * hub lists and revokes only the user's own invitations).
 */
export function isInviter(platform: PlatformState | null, userId: string | null): boolean {
  return platform !== null && userId !== null && (platform.hasRole(userId, INVITER) || platform.policy(OPEN_INVITES));
}
