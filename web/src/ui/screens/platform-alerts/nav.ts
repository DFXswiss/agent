// Navigation entry of the platform's alert rules (06-web.md section 7.6a): a page of the category "Platform" (ADR-765),
// shown to platform admins alone like the overview of devices and VMs before it.
import type { NavEntry } from '../../nav';
import { fleetHidden } from '../platform-fleet/nav';

export const nav: NavEntry[] = [
  {
    id: 'platform-alerts',
    order: 85.5,
    to: '/platform/alerts',
    labelKey: 'platform-alertsnav.link',
    category: 'platform',
    hidden: fleetHidden,
  },
];
