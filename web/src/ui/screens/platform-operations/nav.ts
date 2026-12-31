// Navigation entry of the operations page (06-web.md section 7.8): a page of the category "Platform" (ADR-765), shown
// to platform admins only, by the same right of the verified platform log as the overview of devices and VMs. It
// stands after that overview, so the category still leads there, and before the operations sources.
import type { NavEntry } from '../../nav';
import { fleetHidden } from '../platform-fleet/nav';

export const nav: NavEntry[] = [
  {
    id: 'platform-operations',
    order: 86.5,
    to: '/platform/operations',
    // the list page of every item; not `nested`, because `/platform/operations/sources` has its own entry (ADR-4755)
    also: ['/platform/operations/all'],
    labelKey: 'platform-operationsnav.link',
    category: 'platform',
    hidden: fleetHidden,
  },
];
