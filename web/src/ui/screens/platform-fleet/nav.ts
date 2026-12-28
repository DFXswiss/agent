// Navigation entry of the platform overview of devices and VMs (06-web.md section 7.6): a page of the category
// "Platform" (ADR-765), shown only while the verified platform log makes the signed-in user a platform admin (the role
// `operator` or `inviter`, 06-web.md section 1.2); the category is in the main navigation only while one of its pages is.
import { isPlatformAdmin } from '../../../core/platform/admin';
import type { StoreState } from '../../../core/store';
import type { NavEntry } from '../../nav';

export const fleetHidden = (state: StoreState): boolean =>
  !isPlatformAdmin(state.orgs.platform?.state ?? null, state.me.userId);

export const nav: NavEntry[] = [
  {
    id: 'platform-fleet',
    order: 85,
    to: '/platform/fleet',
    // also on every device, every device with central work starts and the page of one device (`/platform/fleet/all`,
    // `/platform/fleet/work-starts`, `/platform/fleet/:device`, `/platform/fleet/:device/vms`,
    // `/platform/fleet/:device/orgs`)
    nested: true,
    labelKey: 'platform-fleetnav.link',
    category: 'platform',
    hidden: fleetHidden,
  },
];
