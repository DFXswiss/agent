// Navigation entry of the device screen (06-web.md section 7.3): a page of the category "Organization"
// (ADR-642), also the current page on its list pages and on the page of one device.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'devices',
    order: 62,
    to: '/o/:org/devices',
    labelKey: 'shell.page.devices',
    category: 'org',
    nested: true,
  },
];
