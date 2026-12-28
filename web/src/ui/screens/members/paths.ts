// The addresses of the members of an organization (06-web.md section 7.1): the page with the first ten of each list and
// the list pages it leads to.
export const membersPath = (org: string): string => `/o/${encodeURIComponent(org)}/members`;
export const allMembersPath = (org: string): string => `${membersPath(org)}/all`;
/** Every passkey, agent or session of a member (`kind`, `core/org/access.ts`). */
export const memberAccessPath = (org: string, member: string, kind: string): string =>
  `${membersPath(org)}/${encodeURIComponent(member)}/access/${kind}`;
export const memberInvitesPath = (org: string): string => `${membersPath(org)}/invites`;
