// Navigation entry of the platform invitations (06-web.md section 7.4): a page of the category "Platform" (ADR-765),
// shown only while the verified platform log grants the signed-in user the role `inviter` or opens the invitations to
// every user (`open_platform_invites`); the category is in the main navigation only while one of its pages is.
import { isInviter } from '../../../core/platform/inviter';
import type { StoreState } from '../../../core/store';
import type { NavEntry } from '../../nav';

export const invitesHidden = (state: StoreState): boolean =>
  !isInviter(state.orgs.platform?.state ?? null, state.me.userId);

export const nav: NavEntry[] = [
  {
    id: 'platform-invites',
    order: 86,
    to: '/platform/invites',
    labelKey: 'platform-invitesnav.link',
    category: 'platform',
    nested: true,
    hidden: invitesHidden,
  },
];
