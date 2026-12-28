// Navigation entry of the workgroup screen (06-web.md section 7.2): a page of the category "Organization" (ADR-642);
// the outdated VMs and the settings of one workgroup (`/o/:org/w/:wg/settings`) are below it.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'workgroups',
    order: 61,
    to: '/o/:org/workgroups',
    labelKey: 'workgroupnav.nav',
    category: 'org',
    also: [
      '/o/:org/workgroups/:wg/vms',
      '/o/:org/w/:wg/settings',
      '/o/:org/w/:wg/settings/logs',
      '/o/:org/w/:wg/settings/profiles',
    ],
  },
];
