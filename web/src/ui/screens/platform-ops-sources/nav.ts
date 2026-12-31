// Navigation entry of the operations sources (06-web.md section 7.7): a page of the category "Platform" (ADR-765),
// shown only while the verified platform log makes the signed-in user a platform admin.
import { isPlatformAdmin } from '../../../core/platform/admin';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'platform-ops-sources',
    order: 87,
    to: '/platform/operations/sources',
    labelKey: 'platform-ops-sourcesnav.link',
    category: 'platform',
    hidden: (state) => !isPlatformAdmin(state.orgs.platform?.state ?? null, state.me.userId),
  },
];
