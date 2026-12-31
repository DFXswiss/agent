// Navigation entry of the operations page (06-web.md section 7.7): a page of the category "Platform" (ADR-765), shown
// to platform admins only, by the same right of the verified platform log as the overview of devices and VMs. It is
// the last page of the category, so the category still leads to that overview.
import type { NavEntry } from '../../nav';
import { fleetHidden } from '../platform-fleet/nav';

export const nav: NavEntry[] = [
  {
    id: 'platform-operations',
    order: 87,
    to: '/platform/operations',
    // also on the list page of every item (`/platform/operations/all`)
    nested: true,
    labelKey: 'platform-operationsnav.link',
    category: 'platform',
    hidden: fleetHidden,
  },
];
